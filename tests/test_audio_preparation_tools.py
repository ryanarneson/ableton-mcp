"""The command and the tools that prepare audio files, hold a folder to its
naming convention and keep the licence log. They work on files on the machine
the server runs on and never talk to Live."""
import json
import os

import pytest
from mcp.server.fastmcp.exceptions import ToolError

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy.signal")

from MCP_Server import audio_files, server  # noqa: E402
from tests.fake_live_set import TOOLS, call  # noqa: F401,E402
from tests.test_whole_file_loudness import RATE, sine, stereo, write  # noqa: E402


@pytest.fixture
def no_live(monkeypatch):
    def refuse():
        raise AssertionError("a file tool must not talk to Live")
    monkeypatch.setattr(server, "get_ableton_connection", refuse)


@pytest.fixture
def tone(tmp_path):
    return write(tmp_path, sine(-12.0, 2.0, hz=440.0), name="in.wav")


def seconds(path):
    info = sf.info(path)
    return info.frames / float(info.samplerate)


# ── the tool ─────────────────────────────────────────────────────────────────

def test_a_file_is_stretched(tmp_path, tone, no_live):
    target = str(tmp_path / "TXR_Cold.wav")
    report = json.loads(call("prepare_audio_file", action="stretch", source=tone, target=target, factor=5, window_s=0.2, highpass_hz=200))
    assert report["path"] == target and seconds(target) == pytest.approx(10.0, abs=0.3) and report["factor"] == 5


def test_each_action_does_its_work(tmp_path, tone, no_live):
    made = lambda name: str(tmp_path / name)
    assert json.loads(call("prepare_audio_file", action="pitch_down", source=tone, target=made("p.wav"), semitones=-12))["length_factor"] == 2.0
    assert seconds(made("p.wav")) == pytest.approx(4.0, abs=0.01)
    assert json.loads(call("prepare_audio_file", action="reverse", source=tone, target=made("r.wav")))["duration_s"] == 2.0
    assert json.loads(call("prepare_audio_file", action="normalise", source=tone, target=made("n.wav"), peak_dbfs=-3))["gain_db"] == pytest.approx(9.0, abs=0.01)
    assert json.loads(call("prepare_audio_file", action="impulse_response", source=tone, target=made("i.wav"), start_s=0.5, length_s=1, fade_s=0.2))["duration_s"] == 1.0
    assert json.loads(call("prepare_audio_file", action="silence", source=tone, target=made("s.wav"), start_s=1.5))["zero_samples"] == RATE // 2
    assert json.loads(call("prepare_audio_file", action="silent_file", target=made("z.wav"), seconds=3, sample_rate=96000, channels=1))["duration_s"] == 3.0
    joined = json.loads(call("prepare_audio_file", action="join", sources=[tone, made("p.wav")], target=made("j.wav"), equal_parts=True))
    assert [part["from_position"] for part in joined["parts"]] == [0.0, 0.5]


@pytest.mark.parametrize("arguments,said", [
    ({"action": "reverse", "factor": 4}, "factor does not go with reverse"),
    ({"action": "stretch"}, "stretch needs factor"),
    ({"action": "silent_file", "source": "SOURCE", "seconds": 2}, "source does not go with silent_file"),
    ({"action": "join"}, "join needs sources"),
    ({"action": "pitch_down", "semitones": 3}, "semitones must be"),
    ({"action": "shuffle"}, "action"),
])
def test_what_does_not_fit_the_action_is_refused_and_nothing_is_written(tmp_path, tone, no_live, arguments, said):
    arguments = dict(arguments)
    if arguments["action"] not in ("silent_file", "join"):
        arguments.setdefault("source", tone)
    elif arguments.get("source") == "SOURCE":
        arguments["source"] = tone
    target = str(tmp_path / "out.wav")
    with pytest.raises(ToolError, match=said):
        call("prepare_audio_file", target=target, **arguments)
    assert not os.path.exists(target)


def test_paths_must_be_absolute(tmp_path, tone, no_live):
    with pytest.raises(ToolError, match="absolute"):
        call("prepare_audio_file", action="reverse", source="in.wav", target=str(tmp_path / "o.wav"))
    with pytest.raises(ToolError, match="absolute"):
        call("prepare_audio_file", action="reverse", source=tone, target="o.wav")


def test_names_are_checked(tmp_path, no_live):
    for name in ("TXR_Cold.wav", "cold v2.wav"):
        (tmp_path / name).write_bytes(b"x")
    report = json.loads(call("check_file_names", folder=str(tmp_path), allow=["TXR_*"], require=["TXR_TheDim"]))
    assert not report["passed"] and report["unexpected"] == ["cold v2.wav"] and report["missing"] == ["TXR_TheDim"]
    with pytest.raises(ToolError, match="folder"):
        call("check_file_names", folder=str(tmp_path / "none"), allow=["*"])


def test_the_licence_log_is_kept_and_checked(tmp_path, no_live):
    (tmp_path / "SRC_Whale.wav").write_bytes(b"x")
    (tmp_path / "SRC_Geiger.wav").write_bytes(b"x")
    folder = str(tmp_path)
    assert json.loads(call("licence_log", action="check", folder=folder))["unlogged"] == ["SRC_Geiger.wav", "SRC_Whale.wav"]
    added = json.loads(call("licence_log", action="add", folder=folder, file="SRC_Whale.wav", author="NOAA", licence="Public domain"))
    assert added["terms"] == "free" and added["log"] == os.path.join(folder, "licence-log.csv")
    call("licence_log", action="add", folder=folder, file="SRC_Geiger.wav", author="someone", licence="CC BY-NC 4.0")
    report = json.loads(call("licence_log", action="check", folder=folder))
    assert not report["passed"] and report["non_commercial"] == ["SRC_Geiger.wav"] and report["unlogged"] == []
    assert [row["file"] for row in json.loads(call("licence_log", action="list", folder=folder))["entries"]] == ["SRC_Whale.wav", "SRC_Geiger.wav"]
    with pytest.raises(ToolError, match="author"):
        call("licence_log", action="add", folder=folder, file="x.wav", licence="CC0")
    with pytest.raises(ToolError, match="does not go with check"):
        call("licence_log", action="check", folder=folder, author="x")


# ── the command ──────────────────────────────────────────────────────────────

def test_the_command_stretches_and_says_what_it_wrote(tmp_path, tone, capsys):
    target = str(tmp_path / "out.wav")
    assert audio_files.main(["stretch", tone, target, "--factor", "4", "--window", "0.2", "--semitones", "-12", "--lowpass", "800", "--wide", "--seed", "3"]) == 0
    said = capsys.readouterr().out
    assert "out.wav" in said and "0:08.0" in said and "48000 Hz" in said and seconds(target) == pytest.approx(8.0, abs=0.3)


def test_the_command_has_every_action(tmp_path, tone, capsys):
    made = lambda name: str(tmp_path / name)
    assert audio_files.main(["pitch", tone, made("p.wav"), "--semitones", "-24", "--highpass", "30"]) == 0
    assert seconds(made("p.wav")) == pytest.approx(8.0, abs=0.01)
    assert audio_files.main(["reverse", tone, made("r.wav")]) == 0
    assert audio_files.main(["normalise", tone, made("n.wav"), "--lufs", "-20"]) == 0
    assert audio_files.main(["ir", tone, made("i.wav"), "--from", "0.5", "--length", "1", "--fade", "0.25", "--peak", "-3"]) == 0
    assert audio_files.main(["silence", tone, made("s.wav"), "--from", "1", "--to", "1.5", "--fade", "0.05"]) == 0
    assert audio_files.main(["silent", made("z.wav"), "--seconds", "2", "--rate", "96000", "--channels", "1", "--bits", "16"]) == 0
    assert sf.info(made("z.wav")).subtype == "PCM_16"
    capsys.readouterr()
    assert audio_files.main(["join", made("j.wav"), tone, made("p.wav"), "--equal", "--json"]) == 0
    assert [part["from_position"] for part in json.loads(capsys.readouterr().out)["parts"]] == [0.0, 0.5]


def test_the_command_will_not_write_over_a_file_unless_told(tmp_path, tone, capsys):
    target = write(tmp_path, sine(-30.0, 1.0), name="out.wav")
    assert audio_files.main(["reverse", tone, target]) == 2 and "already exists" in capsys.readouterr().err
    assert audio_files.main(["reverse", tone, target, "--replace"]) == 0


def test_the_command_takes_paths_from_the_current_folder(tmp_path, tone, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert audio_files.main(["reverse", "in.wav", "back.wav"]) == 0 and os.path.exists(tmp_path / "back.wav")


def test_the_command_checks_names(tmp_path, capsys):
    for name in ("TXR_Cold.wav", "cold v2.wav"):
        (tmp_path / name).write_bytes(b"x")
    assert audio_files.main(["names", str(tmp_path), "--allow", "TXR_*", "--allow", "IR_*", "--require", "IR_T1"]) == 1
    said = capsys.readouterr().out
    assert "cold v2.wav" in said and "IR_T1" in said and "do NOT" in said
    os.remove(tmp_path / "cold v2.wav")
    assert audio_files.main(["names", str(tmp_path), "--allow", "TXR_*"]) == 0


def test_the_command_keeps_and_checks_the_licence_log(tmp_path, capsys):
    (tmp_path / "SRC_Geiger.wav").write_bytes(b"x")
    folder = str(tmp_path)
    assert audio_files.main(["licences", folder]) == 1 and "SRC_Geiger.wav" in capsys.readouterr().out
    assert audio_files.main(["licence-add", folder, "SRC_Geiger.wav", "--author", "someone", "--licence", "CC BY 4.0", "--source", "https://example.org/1"]) == 0
    assert audio_files.main(["licences", folder]) == 0
    said = capsys.readouterr().out
    assert "SRC_Geiger.wav: someone, CC BY 4.0, https://example.org/1" in said
    assert audio_files.main(["licence-add", folder, "x.wav", "--author", "", "--licence", "CC0"]) == 2
