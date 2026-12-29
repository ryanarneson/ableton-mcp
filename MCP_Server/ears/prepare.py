"""Prepare audio files for a session, without Live.

Each function reads a source file and writes a new one; the source is never
changed, and nothing is written over an existing file unless asked. Results
keep the source's sample rate and channels and are 24-bit unless asked.

``stretch`` is the Paulstretch method (Nasca Octavian Paul, public domain):
the sound is cut into overlapping windows, each window keeps the strength of
its frequencies and loses their timing, and the windows are laid out further
apart than they were taken. Pitch stays; attacks dissolve. ``pitch_down`` is
the opposite tool: the file is played slower, as tape is, so pitch and length
change together and attacks survive.

Everything is held in memory, so a source or a result is limited to
``MAX_SAMPLES`` samples (about half an hour of 48 kHz stereo).
"""

from __future__ import annotations

import math
import os
import tempfile
from fractions import Fraction
from typing import Dict, List, Optional, Sequence

import numpy as np
import soundfile as sf
from scipy import signal

from . import whole_file
from ._dsp import amp_db, num

MAX_SAMPLES = 180_000_000                  # frames times channels, of a source or of a result
EXTENSIONS = (".wav", ".flac", ".aif", ".aiff")
_SUBTYPES = {16: "PCM_16", 24: "PCM_24", 32: "FLOAT"}
FULL_SCALE_DBFS = -0.1                     # where a result that came out above full scale is brought to


def _number(value, name, low, high, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError("%s must be %s" % (name, what))
    return float(value)


def _length_text(seconds):
    return "%.1f hours" % (seconds / 3600.0) if seconds >= 3600 else "%.1f minutes" % (seconds / 60.0)


def _target(target, sources: Sequence[str], replace: bool, bit_depth: int):
    """Everything about the file to be written is checked before any work."""
    path = os.fspath(target)
    if not os.path.isabs(path):
        raise ValueError("the file to write must be an absolute path (got %r)" % path)
    if os.path.splitext(path)[1].lower() not in EXTENSIONS:
        raise ValueError("the file to write must end in .wav, .flac, .aif or .aiff (got %r)" % os.path.basename(path))
    if bit_depth not in _SUBTYPES or isinstance(bit_depth, bool):
        raise ValueError("bit_depth must be 16, 24 or 32 (32 is floating point)")
    extension = os.path.splitext(path)[1].lower()
    kind = {".wav": "WAV", ".flac": "FLAC"}.get(extension, "AIFF")
    if not sf.check_format(kind, _SUBTYPES[bit_depth]):
        raise ValueError("a %s file cannot be %d bit" % (extension, bit_depth))
    if not os.path.isdir(os.path.dirname(path)):
        raise ValueError("the folder to write into does not exist: %s" % os.path.dirname(path))
    for source in sources:
        if os.path.exists(source) and os.path.realpath(source) == os.path.realpath(path):
            raise ValueError("the file to write is the source itself; a source is never changed")
    if os.path.exists(path) and not replace:
        raise ValueError("%s already exists; give replace to write over it" % path)
    return path, kind, _SUBTYPES[bit_depth]


def _read(path, start_s=None, end_s=None):
    for name, value in (("start_s", start_s), ("end_s", end_s)):
        if value is not None:
            _number(value, name, 0.0, 1e9, "seconds, 0 or more")
    if start_s is not None and end_s is not None and end_s <= start_s:
        raise ValueError("end_s must be greater than start_s")
    p, handle = whole_file._open(path)
    with handle:
        rate, frames = int(handle.samplerate), int(handle.frames)
        first = 0 if start_s is None else int(round(start_s * rate))
        last = frames if end_s is None else min(frames, int(round(end_s * rate)))
        if first >= last:
            raise ValueError("The stretch asked for is outside the file, which is %.2f s long" % (frames / float(rate)))
        _room((last - first), handle.channels, rate, "The source")
        handle.seek(first)
        data = handle.read(last - first, dtype="float64", always_2d=True)
    if not np.all(np.isfinite(data)):
        raise ValueError("Audio contains nonfinite samples")
    return data, rate


def _room(frames, channels, rate, what):
    if frames * channels > MAX_SAMPLES:
        raise ValueError("%s would be %s of audio; the most that is handled at %d Hz with %d channel%s is %s. Take a shorter stretch with start_s and end_s." % (
            what, _length_text(frames / float(rate)), rate, channels, "" if channels == 1 else "s",
            _length_text(MAX_SAMPLES / float(channels) / rate)))


def _write(target, data, rate, fit=True) -> Dict:
    """Write through a temporary file, so a failed write leaves nothing half done."""
    path, kind, subtype = target
    peak = float(np.abs(data).max()) if data.size else 0.0
    lowered = None
    if peak > 1.0:
        if not fit:
            raise ValueError("The result would clip (its peak would be %+.1f dBFS); nothing was written" % amp_db(peak))
        lowered = FULL_SCALE_DBFS - amp_db(peak)
        data = data * 10.0 ** (lowered / 20.0)
        peak = float(np.abs(data).max())
    handle, temporary = tempfile.mkstemp(suffix=os.path.splitext(path)[1], dir=os.path.dirname(path))
    os.close(handle)
    try:
        sf.write(temporary, data, rate, subtype=subtype, format=kind)
        os.replace(temporary, path)
    except Exception as error:
        if os.path.exists(temporary):
            os.remove(temporary)
        raise ValueError("Could not write %s: %s" % (path, error))
    report = {"path": path, "file_name": os.path.basename(path), "sample_rate": rate, "channels": int(data.shape[1]),
              "bit_depth": {"PCM_16": 16, "PCM_24": 24, "FLOAT": 32}[subtype],
              "duration_s": num(data.shape[0] / float(rate), 3), "peak_dbfs": None if peak == 0 else num(amp_db(peak), 2)}
    if lowered is not None:
        report["lowered_db"] = num(lowered, 2)
        report["note"] = "The result came out above full scale and was lowered by %.1f dB to fit." % -lowered
    return report


def _filters(rate, highpass_hz, lowpass_hz):
    for name, value in (("highpass_hz", highpass_hz), ("lowpass_hz", lowpass_hz)):
        if value is not None:
            _number(value, name, 1.0, rate / 2.0 - 1.0, "a frequency from 1 Hz to just under half the sample rate")
    if highpass_hz is not None and lowpass_hz is not None and highpass_hz >= lowpass_hz:
        raise ValueError("highpass_hz must be below lowpass_hz")
    made = []
    if highpass_hz is not None:
        made.append(signal.butter(4, highpass_hz, btype="high", fs=rate, output="sos"))
    if lowpass_hz is not None:
        made.append(signal.butter(4, lowpass_hz, btype="low", fs=rate, output="sos"))
    return made


def _filtered(data, filters):
    for sos in filters:
        data = signal.sosfiltfilt(sos, data, axis=0) if data.shape[0] > 64 else data
    return data


def _slowed(data, length_factor):
    """Played at another speed: the length is multiplied, the pitch divided."""
    ratio = Fraction(length_factor).limit_denominator(2000)
    if ratio == 1:
        return data
    return signal.resample_poly(data, ratio.numerator, ratio.denominator, axis=0)


def _paulstretch(data, rate, factor, window_s, random, wide):
    frames, channels = data.shape
    width = max(16, int(window_s * rate))
    width -= width % 2
    half = width // 2
    window = np.power(1.0 - np.square(np.linspace(-1.0, 1.0, width)), 1.25)[:, None]
    # windows of sound whose timing was scattered add up with a ripple; this takes it out
    level = (1.0 + math.sqrt(0.5)) * 0.5
    ripple = (level - (1.0 - level) * np.cos(np.arange(half) * 2.0 * math.pi / half))[:, None]
    # Each window is shaped going in and coming out, which costs level: about 4.5 dB with this shape. Put it back.
    kept = float(np.mean(np.square(window)) * np.mean((np.square(window[:half]) + np.square(window[half:])) * np.square(ripple)))
    ripple = ripple / math.sqrt(kept)
    total = int(round(frames * factor))
    steps = -(-total // half)
    result = np.zeros((steps * half, channels))
    padded = np.concatenate([data, np.zeros((width, channels))])
    before = np.zeros((width, channels))
    bins = half + 1
    for step in range(steps):
        start = min(int(step * half / factor), frames)
        piece = padded[start:start + width] * window
        spectrum = np.fft.rfft(piece, axis=0)
        turn = random.uniform(0.0, 2.0 * math.pi, (bins, channels if wide else 1))
        piece = np.fft.irfft(spectrum * np.exp(1j * turn), n=width, axis=0) * window
        result[step * half:(step + 1) * half] = (piece[:half] + before[half:]) * ripple
        before = piece
    return result[:total]


def stretch(source, target, factor, window_s: float = 0.25, semitones: float = 0.0, width: str = "keep",
            seed: int = 0, start_s: Optional[float] = None, end_s: Optional[float] = None,
            highpass_hz: Optional[float] = None, lowpass_hz: Optional[float] = None,
            bit_depth: int = 24, replace: bool = False) -> Dict:
    """Make a sound `factor` times longer at the same pitch, its attacks dissolved.

    window_s is how much sound each window holds: longer is smoother and
    blurs more. semitones moves the pitch as well, without changing the
    length. width "keep" holds the stereo image; "wide" scatters the two
    sides apart. The same seed gives the same file again."""
    factor = _number(factor, "factor", 1.0, 10000.0, "a number from 1 to 10000")
    window_s = _number(window_s, "window_s", 0.01, 10.0, "a number of seconds from 0.01 to 10")
    semitones = _number(semitones, "semitones", -48.0, 48.0, "a number from -48 to 48")
    if width not in ("keep", "wide"):
        raise ValueError("width must be 'keep' or 'wide'")
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError("seed must be a whole number, 0 or more")
    ratio = 2.0 ** (semitones / 12.0)          # the pitch is moved by stretching more or less and then changing speed
    if factor * ratio < 1.0:
        raise ValueError("semitones %g needs a factor of at least %.1f: the pitch is lowered by slowing a shorter stretch down" % (semitones, 1.0 / ratio))
    where = _target(target, [source], replace, bit_depth)
    info = whole_file._open(source)[1]
    with info:
        rate, channels, frames = int(info.samplerate), int(info.channels), int(info.frames)
    filters = _filters(rate, highpass_hz, lowpass_hz)
    first = 0 if start_s is None else int(round(_number(start_s, "start_s", 0.0, 1e9, "seconds, 0 or more") * rate))
    last = frames if end_s is None else min(frames, int(round(_number(end_s, "end_s", 0.0, 1e9, "seconds, 0 or more") * rate)))
    if first < last:
        _room(int((last - first) * max(factor, factor * ratio)), channels, rate, "The result")
    data, rate = _read(source, start_s, end_s)
    total = int(round(data.shape[0] * factor))
    result = _paulstretch(data, rate, factor * ratio, window_s * ratio, np.random.default_rng(seed), width == "wide")
    result = _slowed(result, 1.0 / ratio)
    if result.shape[0] < total:
        result = np.concatenate([result, np.zeros((total - result.shape[0], result.shape[1]))])
    result = _filtered(result[:total], filters)
    report = _write(where, result, rate)
    report.update(source_duration_s=num(data.shape[0] / float(rate), 3), factor=factor, window_s=window_s, semitones=semitones,
                  width=width, seed=seed)
    return report


def pitch_down(source, target, semitones, start_s: Optional[float] = None, end_s: Optional[float] = None,
               highpass_hz: Optional[float] = None, bit_depth: int = 24, replace: bool = False) -> Dict:
    """Lower a sound as tape does: slower, so longer. -12 doubles the length."""
    if isinstance(semitones, bool) or not isinstance(semitones, (int, float)) or not math.isfinite(semitones) or not -60 <= semitones < 0:
        raise ValueError("semitones must be a number below 0, down to -60")
    where = _target(target, [source], replace, bit_depth)
    length_factor = 2.0 ** (-semitones / 12.0)
    info = whole_file._open(source)[1]
    with info:
        rate = int(info.samplerate)
    filters = _filters(rate, highpass_hz, None)
    data, rate = _read(source, start_s, end_s)
    _room(int(data.shape[0] * length_factor), data.shape[1], rate, "The result")
    report = _write(where, _filtered(_slowed(data, length_factor), filters), rate)
    report.update(source_duration_s=num(data.shape[0] / float(rate), 3), semitones=float(semitones), length_factor=num(length_factor, 4))
    return report


def reverse(source, target, bit_depth: int = 24, replace: bool = False) -> Dict:
    """The file played backwards."""
    where = _target(target, [source], replace, bit_depth)
    data, rate = _read(source)
    return _write(where, data[::-1], rate)


def normalise(source, target, peak_dbfs: Optional[float] = None, lufs: Optional[float] = None,
              bit_depth: int = 24, replace: bool = False) -> Dict:
    """Bring the file to a peak level (-1 dBFS unless given) or to a loudness.
    One gain for the whole file: the balance between channels is kept."""
    if peak_dbfs is not None and lufs is not None:
        raise ValueError("give one of peak_dbfs and lufs, not both")
    if lufs is not None:
        _number(lufs, "lufs", -70.0, 0.0, "a loudness from -70 to 0 LUFS")
    else:
        peak_dbfs = _number(-1.0 if peak_dbfs is None else peak_dbfs, "peak_dbfs", -120.0, 24.0, "a level in dBFS")
    where = _target(target, [source], replace, bit_depth)
    data, rate = _read(source)
    peak = float(np.abs(data).max())
    if peak < 1e-9:
        raise ValueError("The file is silent; there is nothing to bring up")
    if lufs is not None:
        measured = whole_file.measure_file(os.fspath(source))["loudness"]["integrated_lufs"]
        if measured is None:
            raise ValueError("The file is too quiet for its loudness to be measured")
        gain = lufs - measured
    else:
        gain = peak_dbfs - amp_db(peak)
    report = _write(where, data * 10.0 ** (gain / 20.0), rate, fit=False)
    report["gain_db"] = num(gain, 2)
    return report


def _fade_out(count):
    return np.square(np.cos(np.linspace(0.0, math.pi / 2.0, count)))[:, None] if count > 1 else np.zeros((count, 1))


def impulse_response(source, target, start_s: Optional[float] = None, length_s: Optional[float] = None,
                     fade_s: Optional[float] = None, peak_dbfs: float = -1.0, bit_depth: int = 24, replace: bool = False) -> Dict:
    """Cut a recording down to an impulse response: from just before the pop
    to where its tail reaches the noise floor, the tail faded out, the peak
    brought to peak_dbfs. start_s and length_s cut where they say instead,
    for a decay taken out of a finished track."""
    if length_s is not None:
        _number(length_s, "length_s", 0.01, 60.0, "a number of seconds above 0, at most 60")
    if fade_s is not None:
        _number(fade_s, "fade_s", 0.0, 60.0, "a number of seconds, 0 or more")
    if length_s is not None and fade_s is not None and fade_s > length_s:
        raise ValueError("fade_s cannot be longer than length_s")
    peak_dbfs = _number(peak_dbfs, "peak_dbfs", -60.0, 0.0, "a level from -60 to 0 dBFS")
    where = _target(target, [source], replace, bit_depth)
    data, rate = _read(source, start_s)
    loud = np.abs(data).max(axis=1)
    peak = float(loud.max())
    if peak < 1e-6:
        raise ValueError("The recording is silent; there is no impulse in it")
    block = max(1, int(0.05 * rate))
    blocks = loud.shape[0] // block
    levels = np.sqrt(np.mean(np.square(data[:blocks * block]).reshape(blocks, block, -1), axis=(1, 2))) if blocks else np.array([peak])
    floor = max(float(levels.min()), 1e-7)
    first = 0
    if start_s is None:                          # just before the first sound within 20 dB of the pop
        first = max(0, int(np.argmax(loud >= 0.1 * peak)) - int(0.002 * rate))
    if length_s is not None:
        last = min(data.shape[0], first + int(round(length_s * rate)))
    else:                                        # the last 50 ms that still stands 6 dB above the noise floor
        above = np.flatnonzero(levels > 2.0 * floor)
        last = min(data.shape[0], (int(above[-1]) + 1) * block) if above.size else data.shape[0]
        last = min(max(last, first + block), first + 60 * rate)
    cut = data[first:last].copy()
    fade = int(round((0.25 * cut.shape[0] / rate if fade_s is None else fade_s) * rate))
    if fade > cut.shape[0]:
        raise ValueError("fade_s is longer than the impulse response, which is %.2f s" % (cut.shape[0] / float(rate)))
    if fade:
        cut[-fade:] *= _fade_out(fade)
    cut *= 10.0 ** (peak_dbfs / 20.0) / float(np.abs(cut).max())
    report = _write(where, cut, rate, fit=False)
    report.update(trimmed_from_s=num((0 if start_s is None else start_s) + first / float(rate), 3), fade_s=num(fade / float(rate), 3),
                  noise_floor_dbfs=num(amp_db(floor), 1))
    return report


def silence(source, target, start_s: float = 0.0, end_s: Optional[float] = None, fade_s: float = 0.0,
            bit_depth: int = 24, replace: bool = False) -> Dict:
    """A copy of the file in which a stretch is true silence: every sample 0.
    fade_s fades the sound down into the silence and up out of it."""
    start_s = _number(start_s, "start_s", 0.0, 1e9, "seconds, 0 or more")
    fade_s = _number(fade_s, "fade_s", 0.0, 600.0, "a number of seconds, 0 or more")
    if end_s is not None and _number(end_s, "end_s", 0.0, 1e9, "seconds, 0 or more") <= start_s:
        raise ValueError("end_s must be greater than start_s")
    where = _target(target, [source], replace, bit_depth)
    data, rate = _read(source)
    first = int(round(start_s * rate))
    last = data.shape[0] if end_s is None else min(data.shape[0], int(round(end_s * rate)))
    if first >= last:
        raise ValueError("The stretch asked for is outside the file, which is %.2f s long" % (data.shape[0] / float(rate)))
    data = data.copy()
    data[first:last] = 0.0
    fade = int(round(fade_s * rate))
    down = min(fade, first)
    if down:
        data[first - down:first] *= _fade_out(down)
    up = min(fade, data.shape[0] - last)
    if up:
        data[last:last + up] *= _fade_out(up)[::-1]
    report = _write(where, data, rate)
    report.update(zeroed_from_s=num(first / float(rate), 4), zeroed_to_s=num(last / float(rate), 4), zero_samples=last - first)
    return report


def silent_file(target, seconds, sample_rate: int = 48000, channels: int = 2, bit_depth: int = 24, replace: bool = False) -> Dict:
    """A file of true silence."""
    seconds = _number(seconds, "seconds", 0.001, 3600.0, "a number above 0, at most 3600")
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) or not 8000 <= sample_rate <= 384000:
        raise ValueError("sample_rate must be a whole number from 8000 to 384000")
    if isinstance(channels, bool) or not isinstance(channels, int) or not 1 <= channels <= 8:
        raise ValueError("channels must be a whole number from 1 to 8")
    path, kind, subtype = _target(target, [], replace, bit_depth)
    frames = int(round(seconds * sample_rate))
    handle, temporary = tempfile.mkstemp(suffix=os.path.splitext(path)[1], dir=os.path.dirname(path))
    os.close(handle)
    try:
        with sf.SoundFile(temporary, "w", samplerate=sample_rate, channels=channels, subtype=subtype, format=kind) as out:
            left = frames
            while left:
                count = min(left, 1 << 18)
                out.write(np.zeros((count, channels)))
                left -= count
        os.replace(temporary, path)
    except Exception as error:
        if os.path.exists(temporary):
            os.remove(temporary)
        raise ValueError("Could not write %s: %s" % (path, error))
    return {"path": path, "file_name": os.path.basename(path), "sample_rate": sample_rate, "channels": channels, "bit_depth": bit_depth,
            "duration_s": num(frames / float(sample_rate), 3), "peak_dbfs": None}


def join(sources: List, target, equal_parts: bool = False, bit_depth: int = 24, replace: bool = False) -> Dict:
    """Several files end to end in one. A granular device whose file position
    is automated can then move from one sound to the next: the report gives
    where each part starts, in seconds and as a position from 0 to 1.
    equal_parts follows each shorter part by silence so all are as long as
    the longest."""
    if not isinstance(sources, (list, tuple)) or len(sources) < 2:
        raise ValueError("join takes two or more files")
    where = _target(target, sources, replace, bit_depth)
    parts, rate = [], None
    for source in sources:
        data, this_rate = _read(source)
        if rate is not None and this_rate != rate:
            raise ValueError("The files do not have the same sample rate (%d and %d Hz); bring them to one rate first" % (rate, this_rate))
        rate = this_rate
        parts.append(data)
    channels = max(part.shape[1] for part in parts)
    if any(part.shape[1] not in (1, channels) for part in parts):
        raise ValueError("The files do not have the same number of channels, and only a mono file can be put on every channel")
    parts = [np.repeat(part, channels, axis=1) if part.shape[1] != channels else part for part in parts]
    longest = max(part.shape[0] for part in parts)
    slots = [longest if equal_parts else part.shape[0] for part in parts]
    _room(sum(slots), channels, rate, "The result")
    result = np.zeros((sum(slots), channels))
    listed, at = [], 0
    for source, part, slot in zip(sources, parts, slots):
        result[at:at + part.shape[0]] = part
        listed.append({"file_name": os.path.basename(os.fspath(source)), "from_s": num(at / float(rate), 4),
                       "to_s": num((at + part.shape[0]) / float(rate), 4), "from_position": num(at / float(result.shape[0]), 6)})
        at += slot
    report = _write(where, result, rate)
    report["parts"] = listed
    return report
