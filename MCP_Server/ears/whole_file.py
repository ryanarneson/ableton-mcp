"""Measure a whole audio file, read in pieces so its length does not matter.

``analyze()`` loads its audio at once and stops at two minutes. An exported
track is twenty minutes or more, so this module keeps running sums instead:
the K-weighting filter carries its state from one piece to the next, the
energy of every 100 ms is kept (a few thousand numbers for an hour), and the
loudness figures are worked out from those at the end. The figures are the
same ones ``loudness.measure`` gives for a short signal.
"""

from __future__ import annotations

import os
from typing import Dict, Optional

import numpy as np
import soundfile as sf
from scipy import signal

from . import loudness
from ._dsp import amp_db, num, power_db

BLOCK_FRAMES = 1 << 18
MAX_HOURS = 12
SILENCE_DBFS = -70.0
CLIP_LEVEL = 0.9999
LOW_SPLIT_HZ = 150.0
BANDS = (("sub", 20.0, 60.0), ("bass", 60.0, 250.0), ("low_mid", 250.0, 500.0), ("mid", 500.0, 2000.0),
         ("high_mid", 2000.0, 6000.0), ("high", 6000.0, 20000.0))
_BITS = {"PCM_S8": 8, "PCM_U8": 8, "PCM_16": 16, "PCM_24": 24, "PCM_32": 32, "FLOAT": 32, "DOUBLE": 64}
_PAD = 64                                   # frames of context each side of a true-peak piece
_OVERSAMPLE = 4


def _open(path):
    p = os.fspath(path)
    if not os.path.isabs(p):
        raise ValueError("path must be an absolute path (got %r)" % p)
    if not os.path.isfile(p):
        raise ValueError("Audio file not found: %s" % p)
    if os.path.getsize(p) == 0:
        raise ValueError("Audio file is empty (0 bytes): %s" % p)
    try:
        handle = sf.SoundFile(p)
    except Exception as error:               # libsndfile raises its own error types
        raise ValueError("Could not read audio file %s: %s" % (p, error))
    if not 8000 <= handle.samplerate <= 384000 or not 1 <= handle.channels <= 8:
        handle.close()
        raise ValueError("Unsupported sample rate or channel count")
    if handle.frames > MAX_HOURS * 3600 * handle.samplerate:
        handle.close()
        raise ValueError("Audio file is longer than %d hours" % MAX_HOURS)
    return p, handle


class _Windows:
    """Loudness of every window of `width` hops, from the energy of each hop."""
    def __init__(self, hop_energy, weights, hop, width, total_energy, frames):
        count = hop_energy.shape[0]
        if count < width:                    # shorter than one window: measured as one, as loudness.measure does
            power = (total_energy / max(frames, 1))[None, :]
        else:
            sums = np.concatenate([np.zeros((1, hop_energy.shape[1])), np.cumsum(hop_energy, axis=0)])
            power = (sums[width:] - sums[:-width]) / float(width * hop)
        with np.errstate(divide="ignore"):
            self.lufs = -0.691 + 10.0 * np.log10(np.maximum(power, 0.0) @ weights)

    def loudest(self):
        finite = np.isfinite(self.lufs)
        if not finite.any():
            return None, None
        index = int(np.argmax(np.where(finite, self.lufs, -np.inf)))
        return float(self.lufs[index]), index


def measure_file(path, block_frames: int = BLOCK_FRAMES, silence_dbfs: float = SILENCE_DBFS,
                 start_s: Optional[float] = None, end_s: Optional[float] = None) -> Dict:
    """Loudness, true peak, format, silence, stereo image and tonal balance of
    a whole file, or of the stretch from start_s to end_s (seconds)."""
    for name, value in (("start_s", start_s), ("end_s", end_s)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value < 0):
            raise ValueError("%s must be seconds, 0 or more" % name)
    if start_s is not None and end_s is not None and end_s <= start_s:
        raise ValueError("end_s must be greater than start_s")
    p, handle = _open(path)
    with handle:
        rate, channels, frames = int(handle.samplerate), int(handle.channels), int(handle.frames)
        if frames == 0:
            raise ValueError("No audio samples in %s" % p)
        first = 0 if start_s is None else int(round(start_s * rate))
        last = frames if end_s is None else min(frames, int(round(end_s * rate)))
        if first >= last:
            raise ValueError("The stretch asked for is outside the file, which is %.2f s long" % (frames / float(rate)))
        handle.seek(first)
        frames = last - first
        hop = int(round(0.1 * rate))
        sos = loudness.k_weighting_sos(rate)
        k_state = np.zeros((sos.shape[0], 2, channels))
        k_left = np.zeros((0, channels))
        hop_energy, k_total = [], np.zeros(channels)
        threshold = 10.0 ** (silence_dbfs / 20.0)
        first_sound = last_sound = last_nonzero = None
        sample_peak, squares, clipped = 0.0, 0.0, 0
        true_peak, true_peak_frame, carry, carry_start = 0.0, 0, np.zeros((0, channels)), 0
        sums = np.zeros(5)                    # l, r, ll, rr, lr
        low_sums = np.zeros(5)
        low_sos = signal.butter(4, LOW_SPLIT_HZ, btype="low", fs=rate, output="sos") if channels == 2 else None
        low_state = np.zeros((low_sos.shape[0], 2, 2)) if channels == 2 else None
        n_fft = 1 << int(np.ceil(np.log2(rate / 3.0)))
        window = signal.get_window("hann", n_fft)
        spectrum, mid_left = np.zeros(n_fft // 2 + 1), np.zeros(0)
        position = 0
        while position < frames:
            x = handle.read(min(block_frames, frames - position), dtype="float64", always_2d=True)
            if x.shape[0] == 0:
                break
            if not np.all(np.isfinite(x)):
                raise ValueError("Audio contains nonfinite samples")
            last_piece = position + x.shape[0] >= frames
            # levels and silence
            loud = np.abs(x).max(axis=1)
            sample_peak = max(sample_peak, float(loud.max()))
            squares += float(np.sum(np.square(x)))
            clipped += int(np.sum(np.abs(x) >= CLIP_LEVEL))
            heard = np.flatnonzero(loud > threshold)
            if heard.size:
                first_sound = position + int(heard[0]) if first_sound is None else first_sound
                last_sound = position + int(heard[-1])
            nonzero = np.flatnonzero(loud)
            if nonzero.size:
                last_nonzero = position + int(nonzero[-1])
            # loudness: K-weighted energy of each 100 ms
            xk, k_state = signal.sosfilt(sos, x, axis=0, zi=k_state)
            k_total += np.sum(np.square(xk), axis=0)
            xk = np.concatenate([k_left, xk]) if k_left.shape[0] else xk
            whole = xk.shape[0] // hop
            if whole:
                hop_energy.append(np.square(xk[:whole * hop]).reshape(whole, hop, channels).sum(axis=1))
            k_left = xk[whole * hop:]
            # true peak: each piece is upsampled with context on both sides
            piece = np.concatenate([carry, x]) if carry.shape[0] else x
            up = np.abs(signal.resample_poly(piece, _OVERSAMPLE, 1, axis=0)).max(axis=1)
            low = 0 if carry_start == 0 and not carry.shape[0] else _PAD
            high = piece.shape[0] if last_piece else max(low, piece.shape[0] - _PAD)
            if high > low:
                part = up[low * _OVERSAMPLE:high * _OVERSAMPLE]
                index = int(np.argmax(part))
                if float(part[index]) > true_peak:
                    true_peak, true_peak_frame = float(part[index]), carry_start + low + index // _OVERSAMPLE
            keep = min(piece.shape[0], 2 * _PAD)
            carry, carry_start = piece[piece.shape[0] - keep:], carry_start + piece.shape[0] - keep
            # stereo image
            if channels == 2:
                for pair, held in ((x, sums), (None, low_sums)):
                    if pair is None:
                        pair, low_state = signal.sosfilt(low_sos, x, axis=0, zi=low_state)
                    left, right = pair[:, 0], pair[:, 1]
                    held += (left.sum(), right.sum(), np.dot(left, left), np.dot(right, right), np.dot(left, right))
            # tonal balance: averaged spectrum of the mono sum
            mid = x.mean(axis=1)
            mid = np.concatenate([mid_left, mid]) if mid_left.size else mid
            whole = mid.size // n_fft
            if whole:
                spectrum += (np.abs(np.fft.rfft(mid[:whole * n_fft].reshape(whole, n_fft) * window, axis=1)) ** 2).sum(axis=0)
            mid_left = mid[whole * n_fft:]
            position += x.shape[0]
        info_format, subtype = handle.format, handle.subtype
    if not spectrum.any() and mid_left.size:               # shorter than one spectrum frame
        padded = np.zeros(n_fft)
        padded[:mid_left.size] = mid_left * signal.get_window("hann", mid_left.size)
        spectrum = np.abs(np.fft.rfft(padded)) ** 2

    weights = loudness.channel_weights(channels)
    energy = np.concatenate(hop_energy) if hop_energy else np.zeros((0, channels))
    momentary = _Windows(energy, weights, hop, 4, k_total, frames)
    short = _Windows(energy, weights, hop, 30, k_total, frames)
    integrated = loudness._gated_integrated(momentary.lufs)
    short_max, short_at = short.loudest()
    momentary_max, _ = momentary.loudest()
    silent = sample_peak <= 0.0
    mean_square = squares / float(frames * channels)
    report = {
        "path": p, "file_name": os.path.basename(p),
        "format": {"sample_rate": rate, "bit_depth": _BITS.get(subtype), "channels": channels, "container": info_format, "encoding": subtype},
        "duration_s": num(frames / float(rate), 3), "frames": frames,
        "loudness": {
            "integrated_lufs": num(integrated, 2),
            "short_term_max_lufs": num(short_max, 2),
            "short_term_max_at_s": None if short_at is None else num(short_at * hop / float(rate), 1),
            "momentary_max_lufs": num(momentary_max, 2),
            "loudness_range_lu": num(loudness._loudness_range(short.lufs), 2) if energy.shape[0] >= 30 else None,
            "true_peak_dbtp": None if silent else num(amp_db(max(true_peak, sample_peak)), 2),
            "true_peak_at_s": None if silent else num(true_peak_frame / float(rate), 2),
            "sample_peak_dbfs": None if silent else num(amp_db(sample_peak), 2),
            "rms_dbfs": None if silent else num(power_db(mean_square), 2),
            "crest_db": None if silent else num(amp_db(sample_peak) - power_db(mean_square), 2),
        },
        "silence": {"head_s": num((frames if first_sound is None else first_sound) / float(rate), 3),
                    "tail_s": num((frames if last_sound is None else frames - 1 - last_sound) / float(rate), 3),
                    "tail_zero_s": num((frames if last_nonzero is None else frames - 1 - last_nonzero) / float(rate), 3),
                    "threshold_dbfs": float(silence_dbfs), "all": first_sound is None},
        "clipped_samples": clipped,
    }
    if start_s is not None or end_s is not None:
        report["measured_from_s"], report["measured_to_s"] = num(first / float(rate), 3), num(last / float(rate), 3)
    if channels == 2:
        report["stereo"] = _stereo(sums, low_sums, frames)
    report["bands_db"] = _bands(spectrum, rate, n_fft)
    return report


def _correlation(held, count) -> Optional[float]:
    left, right, ll, rr, lr = held
    var_l, var_r = ll - left * left / count, rr - right * right / count
    if var_l <= 1e-20 * count or var_r <= 1e-20 * count:
        return None
    return float((lr - left * right / count) / np.sqrt(var_l * var_r))


def _stereo(sums, low_sums, frames):
    _, _, ll, rr, lr = sums
    mid, side = (ll + rr + 2.0 * lr) / 4.0, (ll + rr - 2.0 * lr) / 4.0
    total = mid + side
    width = None if total <= 1e-20 * frames else float(10.0 * np.log10((side + 1e-10 * total) / (mid + 1e-10 * total)))
    overall, low = _correlation(sums, frames), _correlation(low_sums, frames)
    return {"correlation": num(overall, 3), "width_db": num(width, 2), "low_correlation": num(low, 3),
            # What cancels when the two channels are summed: the low end above all.
            "mono_compatible": bool((low is None or low > 0.7) and (overall is None or overall > 0.0))}


def _bands(spectrum, rate, n_fft):
    freqs = np.fft.rfftfreq(n_fft, 1.0 / rate)
    top = min(20000.0, rate / 2.0)
    total = float(spectrum[(freqs >= 20.0) & (freqs < top)].sum())
    out = {}
    for name, low, high in BANDS:
        part = float(spectrum[(freqs >= low) & (freqs < min(high, top))].sum())
        out[name] = None if total <= 0.0 else num(power_db(part / total), 1)
    return out


# ── checking an export ───────────────────────────────────────────────────────

def check_file(path, expect, measured=None) -> Dict:
    """Measure a file and hold it against `expect` (see export_checks). Returns
    {file, passed, checks: [{check, wanted, found, ok}], measured}."""
    from .. import export_checks
    want = export_checks.expectations(expect)
    return export_checks.judge(measured or measure_file(path), want)


# ── comparing with a reference ───────────────────────────────────────────────

LOUDNESS_WORTH_SAYING_LU = 1.0
BAND_WORTH_SAYING_DB = 3.0
BAND_RANGES = dict((name, "%g-%g Hz" % (low, high)) for name, low, high in BANDS)


def _brief(report):
    out = dict(report["loudness"], file_name=report["file_name"], duration_s=report["duration_s"])
    if "stereo" in report:
        out["width_db"] = report["stereo"]["width_db"]
    return out


def compare_files(path, reference) -> Dict:
    """Hold a file against a reference: how far apart they are in loudness,
    the gain that would match them, and how their tonal balance, loudness
    range and width differ once loudness is out of the picture. Differences
    are file minus reference."""
    mine, theirs = measure_file(path), measure_file(reference)
    a, b = mine["loudness"], theirs["loudness"]
    def difference(x, y, places=2):
        return None if x is None or y is None else num(x - y, places)
    offset = difference(a["integrated_lufs"], b["integrated_lufs"])
    gain = None if offset is None else num(-offset, 2)
    bands = dict((name, difference(mine["bands_db"][name], theirs["bands_db"][name], 1)) for name, _, _ in BANDS)
    width = difference(mine.get("stereo", {}).get("width_db"), theirs.get("stereo", {}).get("width_db"))
    summary = []
    if a["integrated_lufs"] is None or b["integrated_lufs"] is None:
        summary.append("%s is silent, so loudness cannot be matched" % (mine["file_name"] if a["integrated_lufs"] is None else theirs["file_name"]))
    elif abs(offset) >= LOUDNESS_WORTH_SAYING_LU:
        summary.append("The file is %.1f LU %s than the reference (%.1f against %.1f LUFS); a gain of %+.1f dB matches them, "
                       "which would put its true peak at %.1f dBTP" % (abs(offset), "quieter" if offset < 0 else "louder", a["integrated_lufs"],
                                                                       b["integrated_lufs"], gain, a["true_peak_dbtp"] + gain))
    for name, _, _ in BANDS:
        if bands[name] is not None and abs(bands[name]) >= BAND_WORTH_SAYING_DB:
            summary.append("At matched loudness, %s (%s) is %.1f dB %s than in the reference" % (
                name, BAND_RANGES[name], abs(bands[name]), "lower" if bands[name] < 0 else "higher"))
    spread = difference(a["loudness_range_lu"], b["loudness_range_lu"])
    if spread is not None and abs(spread) >= BAND_WORTH_SAYING_DB:
        summary.append("Its loudness range is %.1f LU %s than the reference's" % (abs(spread), "narrower" if spread < 0 else "wider"))
    if width is not None and abs(width) >= BAND_WORTH_SAYING_DB:
        summary.append("Its stereo image is %.1f dB %s than the reference's" % (abs(width), "narrower" if width < 0 else "wider"))
    return {"file": _brief(mine), "reference": _brief(theirs), "loudness_difference_lu": offset, "gain_to_match_db": gain,
            "true_peak_after_match_dbtp": None if gain is None or a["true_peak_dbtp"] is None else num(a["true_peak_dbtp"] + gain, 2),
            "loudness_range_difference_lu": spread, "width_difference_db": width, "bands_difference_db": bands, "summary": summary}
