"""reload_script: a running Remote Script re-reads its file from disk and
switches to the new code, so a new version can be tried without restarting
Live. A development convenience: listeners and threads keep their old code
until Live restarts."""
import importlib
import shutil
import sys

import pytest

from MCP_Server import remote_script_install as installer
from tests.fake_live_set import policy  # noqa: F401  (fixture)
from tests.test_remote_script_bridge import BUNDLED_SCRIPT, _load_script_module, make_instance

NAME = "ableton_mcp_script_being_reloaded"


@pytest.fixture
def installed(tmp_path, policy, monkeypatch):
    """The script loaded from a file that can be rewritten, as in Live's Remote Scripts folder."""
    _load_script_module()                                    # stubs _Framework
    path = tmp_path / NAME / "__init__.py"
    path.parent.mkdir()
    shutil.copy(BUNDLED_SCRIPT, path)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)    # a stale .pyc must not hide the rewrite
    module = importlib.import_module(NAME)
    inst = make_instance(module)
    yield module, inst, path
    del sys.modules[NAME]


def rewrite(path, old, new):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def send(inst, command, **params):
    return inst._execute_command({"type": command, "params": params})


def test_a_new_version_on_disk_takes_over_without_a_restart(installed):
    module, inst, path = installed
    old = module.SCRIPT_VERSION
    rewrite(path, 'SCRIPT_VERSION = "%s"' % old, 'SCRIPT_VERSION = "99.0.0"')
    result = send(inst, "reload_script")["result"]
    assert result["script_version"] == "99.0.0" and result["previous_version"] == old
    assert send(inst, "get_script_info")["result"]["script_version"] == "99.0.0"


def test_new_command_code_is_what_runs_afterwards(installed):
    module, inst, path = installed
    rewrite(path, "    def _cmd_get_changes(self, params):",
            "    def _cmd_get_changes(self, params):\n        return {'new_code': True}\n\n    def _old_get_changes(self, params):")
    send(inst, "reload_script")
    assert send(inst, "get_changes")["result"] == {"new_code": True}


def test_a_file_that_does_not_parse_leaves_the_running_script_alone(installed):
    module, inst, path = installed
    old = module.SCRIPT_VERSION
    path.write_text(path.read_text() + "\ndef broken(:\n")
    response = send(inst, "reload_script")
    assert response["status"] == "error" and "restart" not in response["message"].lower()
    assert send(inst, "get_script_info")["result"]["script_version"] == old


def test_it_is_allowed_under_a_read_only_policy(installed, policy):
    module, inst, path = installed
    policy({"read_only": True})
    assert send(inst, "reload_script")["status"] == "success"


# ── installer ────────────────────────────────────────────────────────────────

@pytest.fixture
def install(monkeypatch):
    monkeypatch.setattr(installer, "install_remote_script",
                        lambda *a, **k: [{"status": "updated", "path": "/x", "detail": "d"}])
    return lambda *argv: installer.main(list(argv))


def test_install_with_reload_tells_live_to_load_the_new_script(install, monkeypatch, capsys):
    monkeypatch.setattr(installer, "reload_in_live", lambda: {
        "script_version": installer.EXPECTED_REMOTE_SCRIPT_VERSION, "previous_version": "1.0.0"})
    assert install("--reload") == 0
    out = capsys.readouterr().out
    assert "1.0.0" in out and installer.EXPECTED_REMOTE_SCRIPT_VERSION in out and "no restart" in out.lower()


def test_install_with_reload_falls_back_to_asking_for_a_restart(install, monkeypatch, capsys):
    def unreachable():
        raise RuntimeError("Unknown command: reload_script")
    monkeypatch.setattr(installer, "reload_in_live", unreachable)
    assert install("--reload") == 0
    out = capsys.readouterr().out
    assert "Unknown command: reload_script" in out and "restart Live" in out


def test_a_reload_that_did_not_load_the_expected_version_says_so(install, monkeypatch, capsys):
    monkeypatch.setattr(installer, "reload_in_live", lambda: {"script_version": "0.0.1", "previous_version": "0.0.1"})
    assert install("--reload") == 0
    assert "restart Live" in capsys.readouterr().out


def test_without_the_option_live_is_not_contacted(install, monkeypatch, capsys):
    monkeypatch.setattr(installer, "reload_in_live", lambda: pytest.fail("contacted Live"))
    assert install() == 0
    assert "restart Live" in capsys.readouterr().out
