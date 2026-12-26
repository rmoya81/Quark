from pathlib import Path

import pytest

# Test fixtures across the suite call Path.write_text(...) with plain "\n" in
# the content and expect to read back exactly that. Path.write_text's default
# newline=None translates "\n" to os.linesep on write, which is "\r\n" on
# Windows — fixtures would then round-trip as CRLF while every assertion is
# written against LF. Quark's own writer (_atomic_write in quark/tools/fs.py)
# already opens with newline="" for this reason; fixtures should behave the
# same way, so pin write_text's newline here instead of touching every
# call site in the suite.
_original_write_text = Path.write_text


def _write_text_lf(self, data, encoding=None, errors=None, newline=None):
    if newline is None:
        newline = ""
    return _original_write_text(self, data, encoding=encoding, errors=errors, newline=newline)


Path.write_text = _write_text_lf


@pytest.fixture(autouse=True)
def isolate_quark_home(tmp_path, monkeypatch):
    """Every quark.config.* persistent-storage path gets redirected into a
    per-test tmp_path, so tests never read or write a developer's real
    ~/.quark/config.json or ~/.quark/.env."""
    quark_home = tmp_path / ".quark"
    monkeypatch.setattr("quark.config.CONFIG_DIR", quark_home)
    monkeypatch.setattr("quark.config.SAVED_CONFIG_PATH", quark_home / "config.json")
    monkeypatch.setattr("quark.config.GLOBAL_ENV_PATH", quark_home / ".env")
    monkeypatch.setattr("quark.config.MCP_CONFIG_PATH", quark_home / "mcp.json")
    monkeypatch.setattr("quark.config.PROJECT_ENV_NAMES", set())


@pytest.fixture(autouse=True)
def isolate_checkpoints(tmp_path, monkeypatch):
    """File snapshots (quark/checkpoints.py) go to a per-test folder, never ~/.quark/checkpoints."""
    monkeypatch.setattr("quark.checkpoints.CHECKPOINTS_DIR", tmp_path / ".quark-checkpoints")


@pytest.fixture(autouse=True)
def _own_sessions_dir(tmp_path, monkeypatch):
    """No test reads or writes the sessions in the real home."""
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / ".quark-sessions")


@pytest.fixture(autouse=True)
def keep_temp_files_in_tmp_path(tmp_path_factory, monkeypatch):
    """Copies a test leaves behind on purpose (a side agent's work it couldn't merge) go in a
    per-test folder under pytest's own temp root, which pytest cleans up, instead of piling up in the system temp folder."""
    import tempfile

    # A folder of its own next to the test's tmp_path (never inside it: tests use tmp_path as
    # the workspace, and a side agent copying the workspace mustn't find its copy inside).
    temp = tmp_path_factory.mktemp("tmp")
    monkeypatch.setattr(tempfile, "tempdir", str(temp))


@pytest.fixture(autouse=True)
def _no_language_servers(monkeypatch):
    """Tests don't start whatever language servers the machine has (tests/test_lsp.py turns
    them on itself, with a fake one)."""
    monkeypatch.setenv("QUARK_LSP", "off")


@pytest.fixture(autouse=True)
def no_update_checks(monkeypatch):
    """The background check for a newer Quark (quark/updates.py) never reaches PyPI from tests."""
    monkeypatch.setenv("QUARK_UPDATE_CHECK", "0")


@pytest.fixture(autouse=True)
def english_terminal(monkeypatch):
    """The terminal speaks the computer's language (quark/i18n.py); the suite expects English
    wherever it runs. Tests of the other languages set it themselves."""
    from quark import i18n

    monkeypatch.setenv("QUARK_LANG", "en")
    i18n.set_language(None)
    yield
    i18n.set_language(None)
