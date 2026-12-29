"""Files are prepared for a session without Live: stretched far beyond their
length, lowered as tape lowers them, made into impulse responses, silenced,
reversed, levelled and joined. The source file is never changed."""
import os

import pytest

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy.signal")

from MCP_Server.ears import prepare  # noqa: E402
from tests.test_whole_file_loudness import RATE, sine, stereo, write  # noqa: E402


def read(path):
    data, rate = sf.read(path, always_2d=True)
    return data, rate


def loudest_hz(data, rate):
    spectrum = np.abs(np.fft.rfft(data[:, 0] * np.hanning(len(data))))
    return float(np.fft.rfftfreq(len(data), 1.0 / rate)[int(np.argmax(spectrum))])


def out(tmp_path, name="out.wav"):
    return str(tmp_path / name)


# ── stretch ──────────────────────────────────────────────────────────────────

def test_a_stretch_makes_the_file_that_many_times_longer_at_the_same_pitch(tmp_path):
    source = write(tmp_path, sine(-12.0, 2.0, hz=440.0), name="in.wav")
    report = prepare.stretch(source, out(tmp_path), factor=8.0, window_s=0.25)
    data, rate = read(report["path"])
    assert rate == RATE and data.shape[1] == 1
    assert len(data) / rate == pytest.approx(16.0, abs=0.3) and report["duration_s"] == pytest.approx(16.0, abs=0.3)
    assert loudest_hz(data[RATE:-RATE], rate) == pytest.approx(440.0, abs=3.0)
    assert report["source_duration_s"] == pytest.approx(2.0) and report["factor"] == 8.0


def test_a_stretch_dissolves_an_attack(tmp_path):
    click = np.zeros(RATE)
    click[RATE // 2:RATE // 2 + 48] = 0.9
    report = prepare.stretch(write(tmp_path, click, name="in.wav"), out(tmp_path), factor=10.0, window_s=0.25)
    data, rate = read(report["path"])
    loud = np.flatnonzero(np.abs(data[:, 0]) > 0.1 * np.abs(data).max())
    assert (loud[-1] - loud[0]) / rate > 1.0              # 1 ms of click became more than a second of sound


def test_the_same_stretch_gives_the_same_file_and_a_seed_gives_another(tmp_path):
    source = write(tmp_path, sine(-12.0, 1.0, hz=300.0), name="in.wav")
    first, _ = read(prepare.stretch(source, out(tmp_path, "a.wav"), factor=4.0, window_s=0.2)["path"])
    again, _ = read(prepare.stretch(source, out(tmp_path, "b.wav"), factor=4.0, window_s=0.2)["path"])
    other, _ = read(prepare.stretch(source, out(tmp_path, "c.wav"), factor=4.0, window_s=0.2, seed=7)["path"])
    assert np.array_equal(first, again) and not np.array_equal(first, other)


def test_a_stretch_keeps_the_stereo_image_unless_asked_to_widen_it(tmp_path):
    source = write(tmp_path, stereo(sine(-12.0, 2.0, hz=200.0)), name="in.wav")
    kept, _ = read(prepare.stretch(source, out(tmp_path, "k.wav"), factor=4.0, window_s=0.2)["path"])
    wide, _ = read(prepare.stretch(source, out(tmp_path, "w.wav"), factor=4.0, window_s=0.2, width="wide")["path"])
    assert np.corrcoef(kept[:, 0], kept[:, 1])[0, 1] > 0.99
    assert np.corrcoef(wide[:, 0], wide[:, 1])[0, 1] < 0.9


def test_a_stretch_can_take_one_phrase_and_lower_it(tmp_path):
    source = write(tmp_path, np.concatenate([sine(-12.0, 2.0, hz=1000.0), sine(-12.0, 2.0, hz=440.0)]), name="in.wav")
    report = prepare.stretch(source, out(tmp_path), factor=6.0, window_s=0.25, start_s=2.0, end_s=4.0, semitones=-12)
    data, rate = read(report["path"])
    assert len(data) / rate == pytest.approx(12.0, abs=0.5)                 # six times the phrase, whatever the pitch
    assert loudest_hz(data[RATE:-RATE], rate) == pytest.approx(220.0, abs=3.0)


def test_a_stretch_can_be_filtered(tmp_path):
    source = write(tmp_path, sine(-12.0, 2.0, hz=100.0) + sine(-12.0, 2.0, hz=4000.0), name="in.wav")
    low, rate = read(prepare.stretch(source, out(tmp_path, "l.wav"), factor=4.0, window_s=0.2, lowpass_hz=500.0)["path"])
    high, _ = read(prepare.stretch(source, out(tmp_path, "h.wav"), factor=4.0, window_s=0.2, highpass_hz=500.0)["path"])
    assert loudest_hz(low[RATE:-RATE], rate) == pytest.approx(100.0, abs=5.0)
    assert loudest_hz(high[RATE:-RATE], rate) == pytest.approx(4000.0, abs=10.0)


@pytest.mark.parametrize("options,said", [
    ({"factor": 0.5}, "factor"), ({"factor": 20000}, "factor"), ({"factor": 4, "window_s": 0.001}, "window_s"),
    ({"factor": 4, "width": "huge"}, "width"), ({"factor": 2, "semitones": -24}, "semitones"),
    ({"factor": 4, "lowpass_hz": 100, "highpass_hz": 500}, "highpass_hz"), ({"factor": 4, "start_s": 9}, "outside the file")])
def test_a_stretch_that_makes_no_sense_is_refused_and_writes_nothing(tmp_path, options, said):
    source = write(tmp_path, sine(-12.0, 1.0), name="in.wav")
    with pytest.raises(ValueError, match=said):
        prepare.stretch(source, out(tmp_path), **options)
    assert not os.path.exists(out(tmp_path))


def test_a_result_too_long_to_write_is_refused_before_any_work(tmp_path):
    source = write(tmp_path, sine(-12.0, 60.0), name="in.wav")
    with pytest.raises(ValueError, match="hours"):
        prepare.stretch(source, out(tmp_path), factor=1000.0)


# ── the rules every action keeps ─────────────────────────────────────────────

def test_nothing_is_written_over_a_file_unless_asked(tmp_path):
    source = write(tmp_path, sine(-12.0, 1.0), name="in.wav")
    target = write(tmp_path, sine(-30.0, 1.0), name="out.wav")
    with pytest.raises(ValueError, match="already exists"):
        prepare.reverse(source, target)
    assert np.abs(read(target)[0]).max() < 0.05
    prepare.reverse(source, target, replace=True)
    assert np.abs(read(target)[0]).max() > 0.2


def test_the_source_is_never_the_target_and_targets_are_audio_files(tmp_path):
    source = write(tmp_path, sine(-12.0, 1.0), name="in.wav")
    with pytest.raises(ValueError, match="source"):
        prepare.reverse(source, source, replace=True)
    with pytest.raises(ValueError, match=r"\.wav"):
        prepare.reverse(source, str(tmp_path / "out.txt"))
    with pytest.raises(ValueError, match="absolute"):
        prepare.reverse(source, "out.wav")
    with pytest.raises(ValueError, match="folder"):
        prepare.reverse(source, str(tmp_path / "missing" / "out.wav"))


def test_the_result_keeps_rate_and_channels_and_is_24_bit_unless_asked(tmp_path):
    source = write(tmp_path, stereo(sine(-12.0, 1.0, rate=96000)), name="in.wav", rate=96000, subtype="PCM_16")
    report = prepare.reverse(source, out(tmp_path))
    info = sf.info(report["path"])
    assert (info.samplerate, info.channels, info.subtype) == (96000, 2, "PCM_24")
    assert report["sample_rate"] == 96000 and report["channels"] == 2 and report["bit_depth"] == 24
    assert sf.info(prepare.reverse(source, out(tmp_path, "f.wav"), bit_depth=32)["path"]).subtype == "FLOAT"
    with pytest.raises(ValueError, match="bit_depth"):
        prepare.reverse(source, out(tmp_path, "x.wav"), bit_depth=12)


def test_a_result_that_would_clip_is_refused(tmp_path):
    source = write(tmp_path, sine(-1.0, 1.0), name="in.wav")
    with pytest.raises(ValueError, match="clip"):
        prepare.normalise(source, out(tmp_path), peak_dbfs=3.0)


# ── pitch-down, reverse, level ───────────────────────────────────────────────

def test_lowering_by_an_octave_doubles_the_length_as_tape_does(tmp_path):
    source = write(tmp_path, sine(-12.0, 2.0, hz=880.0), name="in.wav")
    report = prepare.pitch_down(source, out(tmp_path), semitones=-12)
    data, rate = read(report["path"])
    assert rate == RATE and len(data) / rate == pytest.approx(4.0, abs=0.01)
    assert loudest_hz(data, rate) == pytest.approx(440.0, abs=1.0)
    assert report["length_factor"] == pytest.approx(2.0)


def test_lowering_by_a_fifth_and_by_three_octaves(tmp_path):
    source = write(tmp_path, sine(-12.0, 1.0, hz=1200.0), name="in.wav")
    fifth, rate = read(prepare.pitch_down(source, out(tmp_path, "a.wav"), semitones=-7)["path"])
    deep, _ = read(prepare.pitch_down(source, out(tmp_path, "b.wav"), semitones=-36, highpass_hz=30.0)["path"])
    assert loudest_hz(fifth, rate) == pytest.approx(1200.0 * 2 ** (-7 / 12.0), abs=2.0)
    assert len(deep) / rate == pytest.approx(8.0, abs=0.01) and loudest_hz(deep, rate) == pytest.approx(150.0, abs=1.0)


def test_pitch_down_refuses_what_it_is_not_for(tmp_path):
    source = write(tmp_path, sine(-12.0, 1.0), name="in.wav")
    for semitones in (0, 60, -61, "low", True):
        with pytest.raises(ValueError, match="semitones"):
            prepare.pitch_down(source, out(tmp_path), semitones=semitones)


def test_reversing_plays_the_file_backwards(tmp_path):
    ramp = np.linspace(0.0, 0.5, RATE)
    data, _ = read(prepare.reverse(write(tmp_path, ramp, name="in.wav"), out(tmp_path))["path"])
    assert data[0, 0] == pytest.approx(0.5, abs=1e-4) and data[-1, 0] == pytest.approx(0.0, abs=1e-4)


def test_normalising_brings_the_peak_to_the_level_asked(tmp_path):
    source = write(tmp_path, stereo(sine(-30.0, 1.0), sine(-36.0, 1.0)), name="in.wav")
    report = prepare.normalise(source, out(tmp_path), peak_dbfs=-3.0)
    data, _ = read(report["path"])
    assert 20 * np.log10(np.abs(data).max()) == pytest.approx(-3.0, abs=0.01)
    assert 20 * np.log10(np.abs(data[:, 1]).max()) == pytest.approx(-9.0, abs=0.01)      # the balance is kept
    assert report["gain_db"] == pytest.approx(27.0, abs=0.01) and report["peak_dbfs"] == pytest.approx(-3.0, abs=0.01)


def test_normalising_to_a_loudness(tmp_path):
    source = write(tmp_path, stereo(sine(-30.0, 5.0)), name="in.wav")
    report = prepare.normalise(source, out(tmp_path), lufs=-20.0)
    from MCP_Server.ears import whole_file
    assert whole_file.measure_file(report["path"])["loudness"]["integrated_lufs"] == pytest.approx(-20.0, abs=0.1)
    with pytest.raises(ValueError, match="one of"):
        prepare.normalise(source, out(tmp_path, "x.wav"), peak_dbfs=-3.0, lufs=-20.0)
    with pytest.raises(ValueError, match="silent"):
        prepare.normalise(write(tmp_path, np.zeros(RATE), name="z.wav"), out(tmp_path, "y.wav"))


# ── impulse responses ────────────────────────────────────────────────────────

def pop(lead_s=0.5, decay_s=1.5, noise_db=-70.0, rate=RATE, seed=1):
    random = np.random.default_rng(seed)
    total = int((lead_s + decay_s + 1.0) * rate)
    data = 10 ** (noise_db / 20.0) * random.standard_normal(total)
    start = int(lead_s * rate)
    t = np.arange(total - start) / rate
    data[start:] += 0.5 * random.standard_normal(total - start) * np.exp(-t * 6.9 / (decay_s / 2))
    return data


def test_an_impulse_response_starts_just_before_the_pop_and_ends_in_the_noise_floor(tmp_path):
    report = prepare.impulse_response(write(tmp_path, pop(), name="in.wav"), out(tmp_path))
    data, rate = read(report["path"])
    assert report["trimmed_from_s"] == pytest.approx(0.5, abs=0.01)
    assert int(np.argmax(np.abs(data[:, 0]) > 0.05)) / rate < 0.01            # the pop is at the very start
    assert 0.5 < len(data) / rate < 2.2 and report["duration_s"] == pytest.approx(len(data) / rate, abs=0.001)
    assert 20 * np.log10(np.abs(data).max()) == pytest.approx(-1.0, abs=0.01)
    assert abs(data[-1, 0]) < 1e-6 and np.abs(data[-48:]).max() < 1e-3        # faded right out


def test_a_harvested_decay_is_cut_where_it_is_told(tmp_path):
    source = write(tmp_path, stereo(sine(-20.0, 10.0, hz=200.0)), name="in.wav")
    report = prepare.impulse_response(source, out(tmp_path), start_s=4.0, length_s=3.0, fade_s=1.0, peak_dbfs=-6.0)
    data, rate = read(report["path"])
    assert len(data) / rate == pytest.approx(3.0, abs=0.001) and data.shape[1] == 2
    assert 20 * np.log10(np.abs(data).max()) == pytest.approx(-6.0, abs=0.01)
    assert np.abs(data[: 2 * rate]).max() == pytest.approx(np.abs(data).max()) and abs(data[-1, 0]) < 1e-6


def test_an_impulse_response_needs_a_sound_and_sensible_lengths(tmp_path):
    with pytest.raises(ValueError, match="silent"):
        prepare.impulse_response(write(tmp_path, np.zeros(RATE), name="z.wav"), out(tmp_path))
    source = write(tmp_path, pop(), name="in.wav")
    for options, said in (({"length_s": 0}, "length_s"), ({"length_s": 61}, "length_s"), ({"fade_s": -1}, "fade_s"),
                          ({"start_s": 30}, "outside the file"), ({"length_s": 1.0, "fade_s": 2.0}, "fade_s")):
        with pytest.raises(ValueError, match=said):
            prepare.impulse_response(source, out(tmp_path), **options)


# ── silence ──────────────────────────────────────────────────────────────────

def test_a_stretch_of_a_file_is_made_truly_silent(tmp_path):
    source = write(tmp_path, stereo(sine(-12.0, 4.0)), name="in.wav")
    report = prepare.silence(source, out(tmp_path), start_s=3.0)
    data, rate = read(report["path"])
    assert len(data) == 4 * rate and not data[3 * rate:].any() and np.abs(data[: 3 * rate - 4800]).max() > 0.2
    assert report["zeroed_from_s"] == 3.0 and report["zeroed_to_s"] == 4.0 and report["zero_samples"] == rate


def test_the_sound_can_be_faded_into_the_silence_and_out_of_it(tmp_path):
    source = write(tmp_path, sine(-12.0, 4.0, hz=100.0), name="in.wav")
    data, rate = read(prepare.silence(source, out(tmp_path), start_s=1.0, end_s=2.0, fade_s=0.1)["path"])
    assert not data[rate:2 * rate].any()
    assert np.abs(data[int(0.99 * rate):rate]).max() < 0.05 and np.abs(data[2 * rate:int(2.01 * rate)]).max() < 0.05
    assert np.abs(data[: int(0.85 * rate)]).max() > 0.2 and np.abs(data[int(2.2 * rate):]).max() > 0.2


def test_a_silent_file_is_made_from_nothing(tmp_path):
    report = prepare.silent_file(out(tmp_path), seconds=2.5, sample_rate=96000, channels=2)
    data, rate = read(report["path"])
    assert (rate, data.shape) == (96000, (240000, 2)) and not data.any()
    for options, said in (({"seconds": 0}, "seconds"), ({"seconds": 2, "sample_rate": 100}, "sample_rate"), ({"seconds": 2, "channels": 9}, "channels")):
        with pytest.raises(ValueError, match=said):
            prepare.silent_file(out(tmp_path, "x.wav"), **options)


def test_measuring_tells_true_silence_from_very_quiet_sound(tmp_path):
    from MCP_Server.ears import whole_file
    quiet = np.concatenate([sine(-12.0, 1.0), sine(-90.0, 1.0)])
    zeroed = np.concatenate([sine(-12.0, 1.0), np.zeros(RATE)])
    assert whole_file.measure_file(write(tmp_path, quiet, name="q.wav"))["silence"]["tail_zero_s"] < 0.01
    report = whole_file.measure_file(write(tmp_path, zeroed, name="z.wav"), block_frames=10000)
    assert report["silence"]["tail_zero_s"] == pytest.approx(1.0, abs=0.001) and report["silence"]["tail_s"] == pytest.approx(1.0, abs=0.001)
    assert whole_file.measure_file(write(tmp_path, np.zeros(RATE), name="n.wav"))["silence"]["tail_zero_s"] == pytest.approx(1.0)


# ── joining ──────────────────────────────────────────────────────────────────

def test_files_are_joined_end_to_end_and_the_joins_are_reported(tmp_path):
    first = write(tmp_path, sine(-12.0, 1.0, hz=300.0), name="a.wav")
    second = write(tmp_path, stereo(sine(-12.0, 3.0, hz=900.0)), name="b.wav")
    report = prepare.join([first, second], out(tmp_path))
    data, rate = read(report["path"])
    assert data.shape == (4 * rate, 2)                                       # a mono file is put on both sides
    assert loudest_hz(data[:rate], rate) == pytest.approx(300.0, abs=2.0) and loudest_hz(data[rate:], rate) == pytest.approx(900.0, abs=2.0)
    assert [(part["file_name"], part["from_s"], part["to_s"]) for part in report["parts"]] == [("a.wav", 0.0, 1.0), ("b.wav", 1.0, 4.0)]
    assert [part["from_position"] for part in report["parts"]] == [0.0, 0.25]          # where a file position control finds it


def test_joined_halves_can_be_made_the_same_length(tmp_path):
    first = write(tmp_path, sine(-12.0, 1.0), name="a.wav")
    second = write(tmp_path, sine(-12.0, 3.0), name="b.wav")
    report = prepare.join([first, second], out(tmp_path), equal_parts=True)
    data, rate = read(report["path"])
    assert len(data) == 6 * rate and not data[rate:3 * rate].any()            # the short one is followed by silence
    assert [part["from_position"] for part in report["parts"]] == [0.0, 0.5]


def test_files_that_do_not_go_together_are_not_joined(tmp_path):
    first = write(tmp_path, sine(-12.0, 1.0), name="a.wav")
    other = write(tmp_path, sine(-12.0, 1.0, rate=44100), name="b.wav", rate=44100)
    with pytest.raises(ValueError, match="sample rate"):
        prepare.join([first, other], out(tmp_path))
    with pytest.raises(ValueError, match="two"):
        prepare.join([first], out(tmp_path))


@pytest.mark.parametrize("window_s", [0.1, 0.5, 2.0])
def test_a_stretch_is_about_as_loud_as_its_source(tmp_path, window_s):
    noise = 0.1 * np.random.default_rng(2).standard_normal(4 * RATE)
    data, _ = read(prepare.stretch(write(tmp_path, noise, name="in.wav"), out(tmp_path), factor=6.0, window_s=window_s)["path"])
    middle = data[2 * RATE:-2 * RATE, 0]
    assert 20 * np.log10(np.sqrt(np.mean(middle ** 2)) / 0.1) == pytest.approx(0.0, abs=1.5)
