"""An exported file is checked against what the session asks of it (format,
length, loudness, peak, silence, name), and two files are compared at
matched loudness."""
import pytest

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy.signal")

from MCP_Server.ears import whole_file  # noqa: E402
from tests.test_whole_file_loudness import RATE, sine, stereo, write  # noqa: E402


@pytest.fixture
def stem(tmp_path):
    data = np.concatenate([sine(-20.0, 8.0), np.zeros(RATE)])
    return write(tmp_path, stereo(data), name="T1_OUT_4min.wav")


def outcome(result):
    return {item["check"]: item["ok"] for item in result["checks"]}


def test_a_file_that_meets_everything_passes(stem):
    result = whole_file.check_file(stem, {"sample_rate": 48000, "bit_depth": 24, "channels": 2, "length": 9, "lufs": [-21, -19],
                                          "true_peak_max_dbtp": -1, "peak_max_dbfs": -6, "tail_silence_min_s": 0.5,
                                          "head_silence_max_s": 0.1, "file_name": "T?_OUT_4min.wav", "mono_compatible": True})
    assert result["passed"], result["checks"]
    assert set(outcome(result)) == {"sample_rate", "bit_depth", "channels", "length", "lufs", "true_peak_max_dbtp", "peak_max_dbfs",
                                    "tail_silence_min_s", "head_silence_max_s", "file_name", "mono_compatible", "no_clipping"}
    assert result["measured"]["loudness"]["integrated_lufs"] == pytest.approx(-20.0, abs=0.2)


def test_each_miss_is_named_with_what_was_wanted_and_found(stem):
    result = whole_file.check_file(stem, {"sample_rate": 96000, "bit_depth": 16, "length": "4:00", "lufs": -16,
                                          "true_peak_max_dbtp": -25, "tail_silence_min_s": 3, "file_name": "T2_*.wav"})
    assert not result["passed"]
    assert outcome(result) == {"sample_rate": False, "bit_depth": False, "length": False, "lufs": False, "true_peak_max_dbtp": False,
                               "tail_silence_min_s": False, "file_name": False, "no_clipping": True}
    by_name = {item["check"]: item for item in result["checks"]}
    assert (by_name["sample_rate"]["wanted"], by_name["sample_rate"]["found"]) == (96000, 48000)
    assert by_name["length"]["wanted"] == "240 s (within 0.05 s)" and by_name["length"]["found"] == "9 s"
    assert by_name["lufs"]["wanted"] == "-16 LUFS (within 0.5)" and by_name["lufs"]["found"] == pytest.approx(-20.0, abs=0.2)
    assert by_name["file_name"]["found"] == "T1_OUT_4min.wav"


def test_a_loudness_target_is_a_figure_with_a_tolerance_or_a_range(stem):
    assert whole_file.check_file(stem, {"lufs": -20.3})["passed"]
    assert not whole_file.check_file(stem, {"lufs": -20.9})["passed"]
    assert whole_file.check_file(stem, {"lufs": -20.9, "lufs_tolerance": 1.0})["passed"]
    assert not whole_file.check_file(stem, {"lufs": [-19.5, -18]})["passed"]


def test_clipping_fails_without_being_asked_for(tmp_path):
    path = write(tmp_path, np.clip(stereo(sine(6.0, 2.0)), -1.0, 1.0))
    result = whole_file.check_file(path, {})
    assert not result["passed"] and outcome(result) == {"no_clipping": False}


def test_a_silent_file_fails_a_loudness_or_peak_check(tmp_path):
    path = write(tmp_path, np.zeros((RATE * 4, 2)))
    result = whole_file.check_file(path, {"lufs": -20, "true_peak_max_dbtp": -1})
    assert outcome(result)["lufs"] is False and outcome(result)["true_peak_max_dbtp"] is True
    assert {item["check"]: item["found"] for item in result["checks"]}["lufs"] == "silent"


@pytest.mark.parametrize("expect,said", [
    ({"loudness": -20}, "loudness is not a known check"),
    ({"lufs": "loud"}, "lufs must be a number or \\[low, high\\]"),
    ({"lufs": [-18, -20]}, "lufs must be a number or \\[low, high\\]"),
    ({"length": "soon"}, "length"),
    ({"sample_rate": 48000.5}, "sample_rate must be a whole number"),
    ({"mono_compatible": "yes"}, "mono_compatible must be true"),
    ("everything", "must be an object"),
])
def test_a_check_that_makes_no_sense_is_refused(stem, expect, said):
    with pytest.raises(ValueError, match=said):
        whole_file.check_file(stem, expect)


def test_two_files_are_compared_at_matched_loudness(tmp_path):
    mine = write(tmp_path, stereo(sine(-26.0, 12.0, 60.0) + sine(-46.0, 12.0, 3000.0)), name="mine.wav")
    reference = write(tmp_path, stereo(sine(-20.0, 12.0, 60.0) + sine(-25.0, 12.0, 3000.0)), name="ref.wav")
    result = whole_file.compare_files(mine, reference)
    mine_lufs, ref_lufs = result["file"]["integrated_lufs"], result["reference"]["integrated_lufs"]
    assert result["loudness_difference_lu"] == pytest.approx(mine_lufs - ref_lufs, abs=0.02) and result["loudness_difference_lu"] < -3
    assert result["gain_to_match_db"] == pytest.approx(-result["loudness_difference_lu"], abs=0.02)
    assert result["true_peak_after_match_dbtp"] == pytest.approx(result["file"]["true_peak_dbtp"] + result["gain_to_match_db"], abs=0.02)
    assert result["bands_difference_db"]["high_mid"] < -10 and abs(result["bands_difference_db"]["sub"]) < 2      # the reference gives 1.2 dB of its energy to the 3 kHz tone
    assert any("high_mid" in line for line in result["summary"])
    assert any("quieter" in line for line in result["summary"])


def test_a_file_compared_with_itself_differs_in_nothing(stem):
    result = whole_file.compare_files(stem, stem)
    assert result["loudness_difference_lu"] == 0 and result["gain_to_match_db"] == 0 and result["summary"] == []


def test_a_silent_file_cannot_be_matched(tmp_path, stem):
    silent = write(tmp_path, np.zeros((RATE * 4, 2)), name="silent.wav")
    result = whole_file.compare_files(silent, stem)
    assert result["gain_to_match_db"] is None and "silent" in result["summary"][0]
