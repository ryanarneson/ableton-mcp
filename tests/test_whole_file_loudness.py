"""A whole exported file is measured from start to end, however long it is:
loudness, true peak, format and silence. Read in pieces, so a 24-minute
track costs no more memory than a short one."""
import math

import pytest

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy.signal")

from MCP_Server.ears import loudness, whole_file  # noqa: E402

RATE = 48000


def sine(db, seconds, hz=997.0, rate=RATE, phase=0.0):
    t = np.arange(int(seconds * rate)) / rate
    return 10 ** (db / 20.0) * np.sin(2 * np.pi * hz * t + phase)


def write(tmp_path, data, name="mix.wav", rate=RATE, subtype="PCM_24"):
    path = str(tmp_path / name)
    sf.write(path, data, rate, subtype=subtype)
    return path


def stereo(left, right=None):
    return np.stack([left, left if right is None else right], axis=1)


def test_a_stereo_tone_at_minus_23_reads_minus_23_lufs(tmp_path):
    report = whole_file.measure_file(write(tmp_path, stereo(sine(-23.0, 20.0))))
    assert report["loudness"]["integrated_lufs"] == pytest.approx(-23.0, abs=0.1)
    assert report["loudness"]["short_term_max_lufs"] == pytest.approx(-23.0, abs=0.1)
    assert report["loudness"]["momentary_max_lufs"] == pytest.approx(-23.0, abs=0.1)
    assert report["loudness"]["sample_peak_dbfs"] == pytest.approx(-23.0, abs=0.05)
    assert report["loudness"]["loudness_range_lu"] == pytest.approx(0.0, abs=0.1)


def test_the_format_and_length_are_reported(tmp_path):
    report = whole_file.measure_file(write(tmp_path, stereo(sine(-20.0, 2.5)), name="T1_OUT_4min.wav"))
    assert report["file_name"] == "T1_OUT_4min.wav"
    assert report["format"] == {"sample_rate": 48000, "bit_depth": 24, "channels": 2, "container": "WAV", "encoding": "PCM_24"}
    assert report["duration_s"] == pytest.approx(2.5, abs=0.001)
    assert whole_file.measure_file(write(tmp_path, sine(-20.0, 1.0), name="m.wav", rate=44100, subtype="PCM_16"))["format"][
        "bit_depth"] == 16
    assert whole_file.measure_file(write(tmp_path, sine(-20.0, 1.0), name="f.wav", subtype="FLOAT"))["format"]["bit_depth"] == 32


def test_reading_in_pieces_gives_the_same_figures_as_reading_at_once(tmp_path):
    rng = np.random.default_rng(7)
    seconds = 14.3
    left = sine(-18.0, seconds, 110.0) * np.linspace(0.2, 1.0, int(seconds * RATE)) + 0.02 * rng.standard_normal(int(seconds * RATE))
    right = sine(-21.0, seconds, 331.0) + 0.02 * rng.standard_normal(int(seconds * RATE))
    data = stereo(left, right)
    path = write(tmp_path, data, subtype="FLOAT")
    whole = loudness.measure(sf.read(path, dtype="float64", always_2d=True)[0], RATE)
    for block in (4096, 50001, 1 << 20):
        pieces = whole_file.measure_file(path, block_frames=block)["loudness"]
        for key in ("integrated_lufs", "short_term_max_lufs", "loudness_range_lu", "sample_peak_dbfs", "rms_dbfs"):
            assert pieces[key] == pytest.approx(whole[key], abs=0.02), (key, block)
        assert pieces["true_peak_dbtp"] == pytest.approx(whole["true_peak_dbtp"], abs=0.05), block


def test_true_peak_is_found_between_samples(tmp_path):
    # A tone at a quarter of the sample rate, sampled 45 degrees off its peaks: every sample is 3 dB under the real peak.
    report = whole_file.measure_file(write(tmp_path, sine(-1.0, 2.0, RATE / 4.0, phase=math.pi / 4), subtype="FLOAT"))
    assert report["loudness"]["sample_peak_dbfs"] == pytest.approx(-4.01, abs=0.05)
    assert report["loudness"]["true_peak_dbtp"] == pytest.approx(-1.0, abs=0.2)


def test_silence_at_the_head_and_tail_is_timed(tmp_path):
    data = np.concatenate([np.zeros(RATE // 2), sine(-12.0, 3.0), np.zeros(RATE * 2)])
    report = whole_file.measure_file(write(tmp_path, stereo(data)), block_frames=10000)
    assert report["silence"]["head_s"] == pytest.approx(0.5, abs=0.01)
    assert report["silence"]["tail_s"] == pytest.approx(2.0, abs=0.01)


def test_a_silent_file_has_no_loudness_and_is_all_silence(tmp_path):
    report = whole_file.measure_file(write(tmp_path, np.zeros((RATE * 4, 2))))
    assert report["loudness"]["integrated_lufs"] is None and report["loudness"]["true_peak_dbtp"] is None
    assert report["silence"] == {"head_s": 4.0, "tail_s": 4.0, "tail_zero_s": 4.0, "threshold_dbfs": -70.0, "all": True}


def test_the_loudest_three_seconds_are_located(tmp_path):
    data = np.concatenate([sine(-30.0, 10.0), sine(-10.0, 5.0), sine(-30.0, 10.0)])
    report = whole_file.measure_file(write(tmp_path, stereo(data)))
    assert 10.0 <= report["loudness"]["short_term_max_at_s"] <= 12.1
    assert 10.0 <= report["loudness"]["true_peak_at_s"] <= 15.0


def test_stereo_image_and_clipping_are_reported(tmp_path):
    wide = whole_file.measure_file(write(tmp_path, stereo(sine(-12.0, 4.0, 220.0), sine(-12.0, 4.0, 220.0, phase=math.pi))))
    assert wide["stereo"]["correlation"] == pytest.approx(-1.0, abs=0.01) and wide["stereo"]["mono_compatible"] is False
    mono = whole_file.measure_file(write(tmp_path, stereo(sine(-12.0, 4.0, 60.0))))
    assert mono["stereo"]["correlation"] == pytest.approx(1.0, abs=0.01) and mono["stereo"]["mono_compatible"] is True
    clipped = whole_file.measure_file(write(tmp_path, np.clip(stereo(sine(6.0, 1.0)), -1.0, 1.0)))
    assert clipped["clipped_samples"] > 1000 and mono["clipped_samples"] == 0
    assert "stereo" not in whole_file.measure_file(write(tmp_path, sine(-12.0, 2.0)))


def test_the_tonal_balance_names_where_the_energy_is(tmp_path):
    report = whole_file.measure_file(write(tmp_path, stereo(sine(-12.0, 6.0, 46.25) + sine(-32.0, 6.0, 3000.0))))
    bands = report["bands_db"]
    assert list(bands) == ["sub", "bass", "low_mid", "mid", "high_mid", "high"]
    assert bands["sub"] == pytest.approx(0.0, abs=0.2) and bands["high_mid"] == pytest.approx(-20.0, abs=0.5)
    assert bands["mid"] < -40


def test_a_long_file_is_measured_without_a_length_limit(tmp_path):
    path = str(tmp_path / "long.wav")
    block = stereo(sine(-20.0, 10.0, 100.0, rate=8000))
    with sf.SoundFile(path, "w", samplerate=8000, channels=2, subtype="PCM_16") as handle:
        for _ in range(45):                                  # seven and a half minutes: past the 120 s limit of analyze()
            handle.write(block)
    report = whole_file.measure_file(path)
    assert report["duration_s"] == pytest.approx(450.0, abs=0.01)
    assert report["loudness"]["integrated_lufs"] == pytest.approx(loudness.integrated_loudness(block, 8000), abs=0.05)


@pytest.mark.parametrize("make,said", [
    (lambda tmp: str(tmp / "missing.wav"), "not found"),
    (lambda tmp: str((tmp / "empty.wav").write_bytes(b"") or tmp / "empty.wav"), "empty"),
    (lambda tmp: str((tmp / "text.wav").write_text("not audio") and tmp / "text.wav"), "Could not read"),
    (lambda tmp: "relative.wav", "absolute path"),
])
def test_a_file_that_cannot_be_measured_says_why(tmp_path, make, said):
    with pytest.raises(ValueError, match=said):
        whole_file.measure_file(make(tmp_path))


def test_a_stretch_of_a_file_can_be_measured_alone(tmp_path):
    data = np.concatenate([sine(-6.0, 2.0), sine(-30.0, 6.0), sine(-6.0, 2.0)])
    path = write(tmp_path, stereo(data))
    report = whole_file.measure_file(path, start_s=2.0, end_s=8.0, block_frames=30000)
    assert report["duration_s"] == pytest.approx(6.0, abs=0.001) and report["measured_from_s"] == 2.0 and report["measured_to_s"] == 8.0
    assert report["loudness"]["integrated_lufs"] == pytest.approx(-30.0, abs=0.1)
    assert report["loudness"]["sample_peak_dbfs"] == pytest.approx(-30.0, abs=0.05)
    assert report["loudness"]["true_peak_dbtp"] == pytest.approx(-30.0, abs=0.1)
    whole = whole_file.measure_file(path)
    assert whole["duration_s"] == pytest.approx(10.0, abs=0.001) and "measured_from_s" not in whole


@pytest.mark.parametrize("start,end,said", [(-1, None, "start_s"), (5, 4, "end_s must be greater"), (60, None, "outside the file")])
def test_a_stretch_that_is_not_in_the_file_is_refused(tmp_path, start, end, said):
    path = write(tmp_path, stereo(sine(-20.0, 10.0)))
    with pytest.raises(ValueError, match=said):
        whole_file.measure_file(path, start_s=start, end_s=end)
