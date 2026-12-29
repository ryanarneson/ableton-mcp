"""The tools that measure an exported file, hold it against what is asked of
it, and compare it with a reference. They read files on the machine the
server runs on and never talk to Live."""
import json

import pytest
from mcp.server.fastmcp.exceptions import ToolError

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy.signal")

from MCP_Server import integration_tools, server  # noqa: E402
from tests.fake_live_set import TOOLS, call  # noqa: F401,E402
from tests.test_whole_file_loudness import sine, stereo, write  # noqa: E402


@pytest.fixture
def no_live(monkeypatch):
    def refuse():
        raise AssertionError("an audio file tool must not talk to Live")
    monkeypatch.setattr(server, "get_ableton_connection", refuse)


def test_a_file_is_measured(tmp_path, no_live):
    path = write(tmp_path, stereo(sine(-20.0, 6.0)), name="mix.wav")
    report = json.loads(call("measure_audio_file", path=path))
    assert report["loudness"]["integrated_lufs"] == pytest.approx(-20.0, abs=0.2) and report["format"]["bit_depth"] == 24


def test_a_file_is_checked(tmp_path, no_live):
    path = write(tmp_path, stereo(sine(-20.0, 6.0)), name="mix.wav")
    result = json.loads(call("check_audio_file", path=path, expect={"lufs": -16, "sample_rate": 48000}))
    assert not result["passed"] and {c["check"]: c["ok"] for c in result["checks"]} == {"sample_rate": True, "lufs": False, "no_clipping": True}


def test_a_wrong_check_is_refused_before_the_file_is_read(tmp_path, no_live):
    with pytest.raises(ToolError, match="loudness is not a known check"):
        call("check_audio_file", path=str(tmp_path / "not there.wav"), expect={"loudness": -16})


def test_two_files_are_compared(tmp_path, no_live):
    mine = write(tmp_path, stereo(sine(-26.0, 6.0)), name="mine.wav")
    reference = write(tmp_path, stereo(sine(-20.0, 6.0)), name="ref.wav")
    result = json.loads(call("compare_audio_files", path=mine, reference=reference))
    assert result["gain_to_match_db"] == pytest.approx(6.0, abs=0.1)


def test_exports_of_a_spec_are_checked_in_a_folder(tmp_path, no_live):
    write(tmp_path, stereo(sine(-12.0, 4.0)), name="stem.wav")
    spec = {"tracks": [], "exports": [{"name": "Stem", "file": "stem.wav", "expect": {"peak_max_dbfs": -6}}]}
    report = json.loads(call("check_exports", spec=spec, folder=str(tmp_path)))
    assert report["complete"] and report["exports"][0]["status"] == "ok"
    with pytest.raises(ToolError, match="is not a folder"):
        call("check_exports", spec=spec, folder=str(tmp_path / "nowhere"))
    with pytest.raises(ToolError, match="exactly one of spec_path or spec"):
        call("check_exports", folder=str(tmp_path))


@pytest.mark.parametrize("tool,arguments", [
    ("measure_audio_file", {"path": "mix.wav"}),
    ("check_audio_file", {"path": "mix.wav", "expect": {}}),
    ("compare_audio_files", {"path": "/tmp/a.wav", "reference": "ref.wav"}),
    ("check_exports", {"spec": {"tracks": []}, "folder": "exports"}),
])
def test_a_relative_path_is_refused(tool, arguments, no_live):
    with pytest.raises(ToolError, match="absolute path on the machine running the MCP server"):
        call(tool, **arguments)


def test_a_missing_file_says_so(tmp_path, no_live):
    with pytest.raises(ToolError, match="not found"):
        call("measure_audio_file", path=str(tmp_path / "nothing.wav"))


def test_a_windows_path_is_read_through_wsl_when_the_server_runs_there():
    seen = lambda folder: folder == "/mnt/g"                # noqa: E731
    assert integration_tools.server_path("G:\\Music\\Out\\T1.wav", seen) == "/mnt/g/Music/Out/T1.wav"
    assert integration_tools.server_path("g:/Music/T1.wav", seen) == "/mnt/g/Music/T1.wav"
    assert integration_tools.server_path("C:\\Users\\me\\T1.wav", seen) == "C:\\Users\\me\\T1.wav"      # no such drive mounted
    assert integration_tools.server_path("/home/me/T1.wav", seen) == "/home/me/T1.wav"


def test_the_descriptions_say_where_the_files_are_read():
    for name in ("measure_audio_file", "check_audio_file", "compare_audio_files", "check_exports"):
        assert "machine running the MCP server" in TOOLS[name].description
