"""A session spec lists the files the session is exported to and what each
must be; the exports action measures the files in a folder against that."""
import json

import pytest

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy.signal")

from MCP_Server import session_builder as sb  # noqa: E402
from tests.fake_built_set import FakeSet  # noqa: E402
from tests.test_whole_file_loudness import RATE, sine, stereo, write  # noqa: E402

EXPORTS = [{"name": "Transition stem", "file": "T1_OUT_4min.wav", "expect": {"length": 8, "peak_max_dbfs": -6, "bit_depth": 24}},
           {"name": "Track", "file": "01 PERIHELION.wav", "expect": {"lufs": [-22, -20], "true_peak_max_dbtp": -1}}]


def spec(exports=None):
    return {"name": "Exports", "tracks": [{"name": "Drone", "kind": "midi"}], "exports": EXPORTS if exports is None else exports}


def problems(data):
    with pytest.raises(sb.SpecError) as caught:
        sb.parse_spec(data)
    return " | ".join(caught.value.problems)


def test_each_file_in_the_folder_is_held_against_its_expectations(tmp_path):
    write(tmp_path, stereo(sine(-12.0, 8.0)), name="T1_OUT_4min.wav")
    write(tmp_path, stereo(sine(-21.0, 6.0)), name="01 PERIHELION.wav")
    report = sb.exports(sb.parse_spec(spec()), str(tmp_path))
    assert report["complete"] and [item["status"] for item in report["exports"]] == ["ok", "ok"]
    assert report["exports"][1]["integrated_lufs"] == pytest.approx(-21.0, abs=0.2)
    assert report["exports"][0]["file"] == "T1_OUT_4min.wav" and report["folder"] == str(tmp_path)


def test_a_file_that_misses_is_reported_with_its_failed_checks(tmp_path):
    write(tmp_path, stereo(sine(-3.0, 5.0)), name="T1_OUT_4min.wav")
    write(tmp_path, stereo(sine(-21.0, 6.0)), name="01 PERIHELION.wav")
    report = sb.exports(sb.parse_spec(spec()), str(tmp_path))
    assert not report["complete"]
    stem = report["exports"][0]
    assert stem["status"] == "failed" and [check["check"] for check in stem["checks"] if not check["ok"]] == ["length", "peak_max_dbfs"]
    text = sb.describe_exports(report)
    assert "do NOT pass" in text and "Transition stem (T1_OUT_4min.wav): length is 5 s, wanted 8 s (within 0.05 s)" in text
    assert "ok    Track (01 PERIHELION.wav)" in text


def test_a_file_that_is_not_there_yet_is_missing_not_an_error(tmp_path):
    write(tmp_path, stereo(sine(-12.0, 8.0)), name="T1_OUT_4min.wav")
    report = sb.exports(sb.parse_spec(spec()), str(tmp_path))
    assert not report["complete"] and [item["status"] for item in report["exports"]] == ["ok", "missing"]
    assert "not exported yet" in sb.describe_exports(report)


def test_a_file_that_cannot_be_read_is_reported_and_the_rest_still_checked(tmp_path):
    (tmp_path / "T1_OUT_4min.wav").write_text("not audio")
    write(tmp_path, stereo(sine(-21.0, 6.0)), name="01 PERIHELION.wav")
    report = sb.exports(sb.parse_spec(spec()), str(tmp_path))
    assert [item["status"] for item in report["exports"]] == ["unreadable", "ok"] and "Could not read" in report["exports"][0]["reason"]


def test_a_spec_without_exports_or_a_folder_that_is_not_there_is_refused(tmp_path):
    with pytest.raises(sb.Refused, match="no exports"):
        sb.exports(sb.parse_spec(spec([])), str(tmp_path))
    with pytest.raises(sb.Refused, match="is not a folder"):
        sb.exports(sb.parse_spec(spec()), str(tmp_path / "nowhere"))


@pytest.mark.parametrize("entry,said", [
    ({"name": "A", "file": "a.wav"}, "expect: is required"),
    ({"name": "A", "file": "sub/a.wav", "expect": {}}, "file: must be a plain file name"),
    ({"name": "A", "file": "a.wav", "expect": {"loudness": -20}}, "expect: loudness is not a known check"),
    ({"name": "A", "file": "a.wav", "expect": {"lufs": "loud"}}, "expect: lufs must be a number or [low, high]"),
    ({"file": "a.wav", "expect": {}}, "name: is required"),
])
def test_an_export_that_makes_no_sense_is_refused(entry, said):
    assert said in problems(spec([entry]))


def test_two_exports_cannot_share_a_file():
    assert "is the file of another export" in problems(spec([EXPORTS[0], dict(EXPORTS[1], file="T1_OUT_4min.wav")]))


def test_a_build_says_that_exports_are_not_checked_by_it():
    report = sb.build(sb.parse_spec(spec()), FakeSet())
    assert any(item.startswith("exports") for item in report["skipped"])


def test_the_command_line_checks_a_folder(tmp_path, capsys):
    write(tmp_path, stereo(sine(-12.0, 8.0)), name="T1_OUT_4min.wav")
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec()))
    assert sb.main(["exports", str(path), "--folder", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "ok    Transition stem" in out and "Track (01 PERIHELION.wav): not exported yet" in out
    assert RATE == 48000
