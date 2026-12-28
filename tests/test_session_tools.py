"""The audit_session and build_session tools take a spec as a file or inline,
run it against Live, and say plainly why when nothing was written."""
import json
import types

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from MCP_Server import server, session_builder
from tests.fake_built_set import FakeSet
from tests.fake_live_set import TOOLS, call  # noqa: F401
from tests.test_clip_notes import _script_capabilities_available  # noqa: F401  (autouse fixture)

SPEC = {"name": "Tiny", "tracks": [{"name": "Pad", "kind": "midi", "volume_db": -6}]}


@pytest.fixture
def live(monkeypatch):
    fake = FakeSet()
    monkeypatch.setattr(server, "get_ableton_connection", lambda: types.SimpleNamespace(send_command=fake))
    return fake


def test_build_session_takes_an_inline_spec_and_returns_the_report(live):
    report = json.loads(call("build_session", spec=SPEC))
    assert report["complete"] and [t["name"] for t in live.tracks] == ["Pad"]
    assert {"where": "track 'Pad'", "what": "created"} in report["applied"]


def test_audit_session_reads_a_spec_file_and_writes_nothing(live, tmp_path):
    path = tmp_path / "tiny.json"
    path.write_text(json.dumps(SPEC))
    report = json.loads(call("audit_session", spec_path=str(path)))
    assert not report["complete"] and live.writes() == []
    assert report["differences"][0]["where"] == "track 'Pad'"


@pytest.mark.parametrize("arguments", [{}, {"spec": SPEC, "spec_path": "x.json"}])
def test_exactly_one_of_spec_and_spec_path_is_needed(live, arguments):
    with pytest.raises(ToolError, match="exactly one"):
        call("build_session", **arguments)
    assert live.sent == []


def test_a_bad_spec_is_reported_without_contacting_live(live):
    with pytest.raises(ToolError, match="tracks\\[0\\].kind"):
        call("build_session", spec={"tracks": [{"name": "Pad", "kind": "drums"}]})
    assert live.sent == []


def test_a_missing_spec_file_is_reported(live, tmp_path):
    with pytest.raises(ToolError, match="cannot read"):
        call("audit_session", spec_path=str(tmp_path / "nope.json"))


def test_a_refusal_says_nothing_was_written(live):
    live.playing = True
    with pytest.raises(ToolError, match="Nothing was written.*Stop playback"):
        call("build_session", spec=SPEC)
    assert live.writes() == []


def test_a_live_error_during_an_audit_is_a_tool_error(live):
    live.fail_on["get_structure"] = "Live went away"
    with pytest.raises(ToolError, match="Live went away"):
        call("audit_session", spec=SPEC)


def test_the_tools_are_described():
    for name in ("audit_session", "build_session"):
        assert "spec" in TOOLS[name].description and "docs/session-spec.md" in TOOLS[name].description


def test_the_command_line_checks_a_spec_without_live(tmp_path, capsys):
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps(SPEC))
    bad.write_text(json.dumps({"tracks": [{"name": "Pad"}]}))
    assert session_builder.main(["check", str(good)]) == 0
    assert session_builder.main(["check", str(bad)]) == 2
    assert "tracks[0].kind" in capsys.readouterr().err


def test_the_command_line_builds_and_reports_in_words(live, tmp_path, capsys):
    path = tmp_path / "tiny.json"
    path.write_text(json.dumps(SPEC))
    assert session_builder.main(["build", str(path)]) == 0
    out = capsys.readouterr().out
    assert "Tiny: matches the spec" in out and "did   track 'Pad': created" in out
    assert session_builder.main(["audit", str(path)]) == 0


def test_the_command_line_exit_code_says_when_the_set_differs(live, tmp_path, capsys):
    path = tmp_path / "tiny.json"
    path.write_text(json.dumps(SPEC))
    assert session_builder.main(["audit", str(path)]) == 1
    assert "diff  track 'Pad': exists is false, wanted true" in capsys.readouterr().out
