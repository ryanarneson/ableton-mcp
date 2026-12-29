"""ableton-mcp-audio measures, checks and compares audio files from a terminal."""
import json

import pytest

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy.signal")

from MCP_Server import audio_files  # noqa: E402
from tests.test_whole_file_loudness import sine, stereo, write  # noqa: E402


@pytest.fixture
def mix(tmp_path):
    return write(tmp_path, stereo(sine(-20.0, 6.0)), name="mix.wav")


def test_measure_prints_the_figures_a_person_looks_for(mix, capsys):
    assert audio_files.main(["measure", mix]) == 0
    out = capsys.readouterr().out
    assert "mix.wav" in out and "48000 Hz, 24 bit, 2 channels, 0:06.0" in out
    assert "integrated  -20.0 LUFS" in out and "true peak" in out and "dBTP" in out


def test_measure_can_print_json(mix, capsys):
    assert audio_files.main(["measure", mix, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["format"]["sample_rate"] == 48000


def test_check_passes_or_fails_by_exit_code(mix, capsys):
    assert audio_files.main(["check", mix, "--expect", '{"lufs": -20, "bit_depth": 24}']) == 0
    assert "passes" in capsys.readouterr().out
    assert audio_files.main(["check", mix, "--expect", '{"lufs": -14}']) == 1
    out = capsys.readouterr().out
    assert "does NOT pass" in out and "diff  lufs" in out and "wanted -14 LUFS (within 0.5)" in out


def test_compare_says_how_to_match(tmp_path, mix, capsys):
    quiet = write(tmp_path, stereo(sine(-26.0, 6.0)), name="quiet.wav")
    assert audio_files.main(["compare", quiet, mix]) == 0
    out = capsys.readouterr().out
    assert "6.0 LU quieter" in out and "gain to match: +6.0 dB" in out


@pytest.mark.parametrize("arguments,said", [
    (["measure", "/nowhere/at/all.wav"], "not found"),
    (["check", "/nowhere/at/all.wav", "--expect", "{not json"], "--expect is not valid JSON"),
    (["check", "/nowhere/at/all.wav", "--expect", '{"loudness": 1}'], "not a known check"),
])
def test_what_cannot_be_done_is_said_and_exits_with_2(arguments, said, capsys):
    assert audio_files.main(arguments) == 2
    assert said in capsys.readouterr().err


def test_a_relative_path_is_taken_from_the_current_folder(mix, monkeypatch, capsys):
    import os
    monkeypatch.chdir(os.path.dirname(mix))
    assert audio_files.main(["measure", "mix.wav"]) == 0
