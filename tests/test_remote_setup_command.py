"""ableton-mcp-remote: writes remote.json on the Live machine and targets.json
on the Claude machine, so neither file has to be written by hand."""
import json
import os
import re
import stat

import pytest

from MCP_Server import remote_setup, targets
from tests.test_remote_script_bridge import _load_script_module

SECRET = "correct-horse-battery-staple-0123456789"


@pytest.fixture
def paths(monkeypatch, tmp_path):
    remote, target = tmp_path / "live" / "remote.json", tmp_path / "claude" / "targets.json"
    monkeypatch.setenv("ABLETON_MCP_REMOTE_CONFIG", str(remote))
    monkeypatch.setenv("ABLETON_MCP_TARGETS_CONFIG", str(target))
    monkeypatch.delenv("ABLETON_TARGET", raising=False)
    return remote, target


@pytest.fixture(autouse=True)
def live_answer(monkeypatch):
    """What the Live at the target says about a secret; unreachable unless a test sets it."""
    answer = {"is": "unreachable", "asked": []}

    def check(host, port, secret):
        answer["asked"].append((host, port, secret))
        return answer["is"]

    monkeypatch.setattr(remote_setup, "check_secret", check)
    return answer


def run(*argv):
    return remote_setup.main(list(argv))


# ── on the Live machine ──────────────────────────────────────────────────────

def test_enable_writes_a_config_the_remote_script_accepts(paths):
    remote, _ = paths
    assert run("enable", "--allow", "10.0.0.12", "--allow", "10.0.0.13") == 0
    config = _load_script_module().validate_remote_config(json.loads(remote.read_text()))
    assert config["listen"] == "0.0.0.0" and config["allow_clients"] == ["10.0.0.12", "10.0.0.13"]


def test_the_generated_secret_is_a_four_digit_pin(paths):
    """The two machines share no clipboard, so it has to be typed by hand."""
    remote, _ = paths
    seen = set()
    for _ in range(40):
        run("enable", "--allow", "10.0.0.12", "--new-secret")
        secret = json.loads(remote.read_text())["secret"]
        assert re.fullmatch(r"[0-9]{4}", secret), secret
        seen.add(secret)
    assert len(seen) > 20


def test_enable_can_take_a_secret_of_the_users_own(paths):
    remote, _ = paths
    assert run("enable", "--allow", "10.0.0.12", "--secret", "a longer passphrase") == 0
    assert json.loads(remote.read_text())["secret"] == "a longer passphrase"
    with pytest.raises(SystemExit):
        run("enable", "--allow", "10.0.0.12", "--secret", "123")
    assert json.loads(remote.read_text())["secret"] == "a longer passphrase"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_the_config_holding_the_secret_is_private_to_the_user(paths):
    remote, _ = paths
    run("enable", "--allow", "10.0.0.12")
    assert stat.S_IMODE(remote.stat().st_mode) == 0o600


def test_enable_tells_the_user_what_to_run_on_the_other_machine(paths, capsys):
    remote, _ = paths
    run("enable", "--allow", "10.0.0.12")
    out = capsys.readouterr().out
    assert json.loads(remote.read_text())["secret"] in out
    assert "add-target" in out and "restart Live" in out


def test_enable_again_changes_the_allowlist_but_keeps_the_secret(paths):
    remote, _ = paths
    run("enable", "--allow", "10.0.0.12")
    first = json.loads(remote.read_text())
    run("enable", "--allow", "10.0.0.50", "--listen", "10.0.0.20")
    second = json.loads(remote.read_text())
    assert second == {"listen": "10.0.0.20", "allow_clients": ["10.0.0.50"], "secret": first["secret"]}


def test_new_secret_replaces_the_secret(paths):
    remote, _ = paths
    run("enable", "--allow", "10.0.0.12")
    first = json.loads(remote.read_text())["secret"]
    run("enable", "--allow", "10.0.0.12", "--new-secret")
    assert json.loads(remote.read_text())["secret"] != first


@pytest.mark.parametrize("argv", [
    ["enable"], ["enable", "--allow", "pc.local"], ["enable", "--allow", "10.0.0.0/24"],
    ["enable", "--allow", "10.0.0.12", "--listen", "everywhere"],
])
def test_enable_with_bad_addresses_writes_nothing(paths, argv):
    remote, _ = paths
    with pytest.raises(SystemExit) as stop:
        run(*argv)
    assert stop.value.code != 0 and not remote.exists()


def test_enable_does_not_replace_a_file_it_cannot_read(paths):
    remote, _ = paths
    remote.parent.mkdir(parents=True)
    remote.write_text("{hand-edited, broken")
    assert run("enable", "--allow", "10.0.0.12") != 0
    assert remote.read_text() == "{hand-edited, broken"


def test_disable_removes_the_config_and_is_harmless_twice(paths):
    remote, _ = paths
    run("enable", "--allow", "10.0.0.12")
    assert run("disable") == 0 and not remote.exists()
    assert run("disable") == 0


def test_config_option_writes_somewhere_else(paths, tmp_path):
    """From WSL the file has to land in the Windows home, where Live looks."""
    remote, _ = paths
    elsewhere = tmp_path / "winhome" / ".config" / "ableton-mcp" / "remote.json"
    assert run("enable", "--allow", "10.0.0.12", "--config", str(elsewhere)) == 0
    assert elsewhere.exists() and not remote.exists()


# ── on the Claude machine ────────────────────────────────────────────────────

def test_add_target_writes_an_entry_the_server_resolves(paths, monkeypatch):
    assert run("add-target", "pc", "--host", "10.0.0.20", "--secret", SECRET) == 0
    monkeypatch.setenv("ABLETON_TARGET", "pc")
    target = targets.load_target()
    assert (target.host, target.port, target.secret) == ("10.0.0.20", 9877, SECRET)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_the_targets_file_is_private_to_the_user(paths):
    _, target = paths
    run("add-target", "pc", "--host", "10.0.0.20", "--secret", SECRET)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_add_target_keeps_the_other_targets(paths):
    _, target = paths
    run("add-target", "pc", "--host", "10.0.0.20", "--secret", SECRET)
    run("add-target", "mac", "--host", "10.0.0.30", "--port", "9900", "--secret", "m" * 40)
    run("add-target", "pc", "--host", "10.0.0.21", "--secret", SECRET)
    assert json.loads(target.read_text()) == {"targets": {
        "pc": {"host": "10.0.0.21", "port": 9877, "secret": SECRET},
        "mac": {"host": "10.0.0.30", "port": 9900, "secret": "m" * 40}}}


def test_add_target_asks_for_the_secret_and_shows_it_as_it_is_typed(paths, monkeypatch):
    """A hidden prompt makes a hand-typed code impossible to check."""
    _, target = paths
    monkeypatch.setattr("builtins.input", lambda prompt: SECRET)
    assert run("add-target", "pc", "--host", "10.0.0.20") == 0
    assert json.loads(target.read_text())["targets"]["pc"]["secret"] == SECRET


def test_spaces_around_a_typed_pin_are_dropped(paths, monkeypatch):
    _, target = paths
    monkeypatch.setattr("builtins.input", lambda prompt: " 4827 ")
    assert run("add-target", "pc", "--host", "10.0.0.20") == 0
    assert json.loads(target.read_text())["targets"]["pc"]["secret"] == "4827"


def test_add_target_checks_the_secret_with_live_straight_away(paths, live_answer, capsys):
    live_answer["is"] = "accepted"
    assert run("add-target", "pc", "--host", "10.0.0.20", "--port", "9900", "--secret", SECRET) == 0
    assert live_answer["asked"] == [("10.0.0.20", 9900, SECRET)]
    assert "accepted" in capsys.readouterr().out


def test_any_other_refusal_from_live_is_shown_and_nothing_saved(paths, live_answer, capsys):
    _, target = paths
    answer = live_answer["is"] = "Live at 10.0.0.20 runs an older Remote Script"
    assert run("add-target", "pc", "--host", "10.0.0.20", "--secret", SECRET) != 0
    assert not target.exists()
    assert answer in capsys.readouterr().err


def test_a_secret_that_live_rejects_is_not_saved(paths, live_answer, capsys):
    """A typo is caught here, not later as a failing tool call."""
    _, target = paths
    live_answer["is"] = "rejected"
    assert run("add-target", "pc", "--host", "10.0.0.20", "--secret", SECRET) != 0
    assert not target.exists()
    assert "rejected" in capsys.readouterr().err


def test_a_live_that_cannot_be_reached_still_gets_saved_with_a_warning(paths, capsys):
    _, target = paths
    assert run("add-target", "pc", "--host", "10.0.0.20", "--secret", SECRET) == 0
    assert target.exists()
    assert "not checked" in capsys.readouterr().out


def test_a_secret_that_live_would_refuse_is_not_saved(paths):
    _, target = paths
    assert run("add-target", "pc", "--host", "10.0.0.20", "--secret", "123") != 0
    assert not target.exists()


def test_add_target_does_not_replace_a_file_it_cannot_read(paths):
    _, target = paths
    target.parent.mkdir(parents=True)
    target.write_text("{hand-edited, broken")
    assert run("add-target", "pc", "--host", "10.0.0.20", "--secret", SECRET) != 0
    assert target.read_text() == "{hand-edited, broken"


# ── status ───────────────────────────────────────────────────────────────────

def test_status_shows_both_sides_without_any_secret(paths, capsys):
    run("enable", "--allow", "10.0.0.12")
    run("add-target", "pc", "--host", "10.0.0.20", "--secret", SECRET)
    live_secret = json.loads(paths[0].read_text())["secret"]
    capsys.readouterr()
    assert run("status") == 0
    out = capsys.readouterr().out
    assert "10.0.0.12" in out and "pc" in out and "10.0.0.20" in out
    assert SECRET not in out and live_secret not in out


def test_status_with_nothing_configured_says_local_only(paths, capsys):
    assert run("status") == 0
    assert "this machine only" in capsys.readouterr().out


def test_status_can_look_at_a_config_somewhere_else(paths, tmp_path, capsys):
    elsewhere = tmp_path / "winhome" / "remote.json"
    run("enable", "--allow", "10.0.0.77", "--config", str(elsewhere))
    capsys.readouterr()
    assert run("status", "--config", str(elsewhere)) == 0
    assert "10.0.0.77" in capsys.readouterr().out


def test_without_a_terminal_to_ask_on_it_says_to_pass_the_secret(paths, monkeypatch, capsys):
    """Run from a place with no keyboard input, the prompt cannot be answered."""
    _, target = paths

    def no_input(prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", no_input)
    assert run("add-target", "pc", "--host", "10.0.0.20") != 0
    assert "--secret" in capsys.readouterr().err and not target.exists()
