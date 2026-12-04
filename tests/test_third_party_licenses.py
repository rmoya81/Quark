import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "third_party_licenses.py"


def load():
    spec = importlib.util.spec_from_file_location("third_party_licenses", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_lists_every_runtime_dependency_with_its_license_text(tmp_path):
    module = load()
    names = {d.metadata["Name"].lower() for d in module.runtime_dependencies()}
    assert {"httpx", "textual", "rich"} <= names
    assert "quark-ai" not in names

    out = tmp_path / "THIRD-PARTY-LICENSES.txt"
    module.main([str(out)])
    text = out.read_text(encoding="utf-8")
    assert "httpx " in text and "BSD-3-Clause" in text
    assert "textual " in text and "Permission is hereby granted" in text
    assert "Python " in text
