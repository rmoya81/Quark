"""android/scripts/update_manifest.py reads the APK's signing certificate from apksigner's output,
which changed format between build-tools versions."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "android" / "scripts" / "update_manifest.py"
CERT = "50a9c517c06746a15d548972d642baef0a3c77776389bb0bd395462cd0f623e9"


@pytest.fixture
def manifest(monkeypatch):
    spec = importlib.util.spec_from_file_location("update_manifest", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "apksigner", lambda: "apksigner")

    def signer(output):
        monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=output))
        return module.signer_sha256("quark-android.apk")

    return signer


NEW = (f"V2 Signer: certificate DN: CN=Quark\nV2 Signer: certificate SHA-256 digest: {CERT}\n"
       "V2 Signer: certificate SHA-1 digest: 73468bae98dafd92bf1e99882be654acd31ade6e\n")
OLD = f"Signer #1 certificate DN: CN=Quark\nSigner #1 certificate SHA-256 digest: {CERT}\n"


@pytest.mark.parametrize("output", [OLD, NEW, NEW + NEW.replace("V2", "V3")], ids=["old", "new", "v2-and-v3"])
def test_reads_the_certificate_in_every_apksigner_format(manifest, output):
    assert manifest(output) == CERT


@pytest.mark.parametrize("output", ["", NEW + f"V3 Signer: certificate SHA-256 digest: {'1' * 64}\n"], ids=["none", "two-keys"])
def test_refuses_no_signer_or_two_different_keys(manifest, output):
    with pytest.raises(SystemExit):
        manifest(output)
