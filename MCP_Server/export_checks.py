"""What an exported audio file is asked to be, and whether a measured file is that.

No audio is read here and nothing but the standard library is needed: the
figures come from ears.whole_file.measure_file. Kept apart so a session spec
can be checked on a machine without the analysis extras installed.
"""
import fnmatch

CHECKS = ("sample_rate", "bit_depth", "channels", "length", "length_tolerance_s", "lufs", "lufs_tolerance", "true_peak_max_dbtp",
          "peak_max_dbfs", "head_silence_max_s", "tail_silence_min_s", "tail_silence_max_s", "file_name", "mono_compatible")


def _seconds(value, name):
    """Seconds as a number, or a clock string such as '4:00' or '1:02:30'."""
    if isinstance(value, str):
        parts = value.strip().split(":")
        try:
            if not 2 <= len(parts) <= 3:
                raise ValueError
            numbers = [int(part) for part in parts[:-1]] + [float(parts[-1])]
            if any(number < 0 for number in numbers) or numbers[-1] >= 60:
                raise ValueError
        except ValueError:
            raise ValueError("%s must be seconds as a number or a clock string such as '4:00'" % name)
        return numbers[-1] + 60 * numbers[-2] + (3600 * numbers[0] if len(numbers) == 3 else 0)
    return _number(value, name, 0)


def _number(value, name, low=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) == float("inf"):
        raise ValueError("%s must be a number" % name)
    if low is not None and value < low:
        raise ValueError("%s must be %g or more" % (name, low))
    return float(value)


def expectations(expect):
    """The checks asked for, each checked itself. Raises ValueError naming what is wrong."""
    if not isinstance(expect, dict):
        raise ValueError("expect must be an object of check: value; the checks are %s" % ", ".join(CHECKS))
    for key in expect:
        if key not in CHECKS:
            raise ValueError("%s is not a known check; the checks are %s" % (key, ", ".join(CHECKS)))
    want = {}
    for key in ("sample_rate", "bit_depth", "channels"):
        if key in expect:
            if isinstance(expect[key], bool) or not isinstance(expect[key], int) or expect[key] <= 0:
                raise ValueError("%s must be a whole number above 0" % key)
            want[key] = expect[key]
    if "length" in expect:
        want["length"] = (_seconds(expect["length"], "length"), _number(expect.get("length_tolerance_s", 0.05), "length_tolerance_s", 0))
    if "lufs" in expect:
        target = expect["lufs"]
        if isinstance(target, list) and len(target) == 2 and all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in target) \
                and target[0] <= target[1]:
            want["lufs"] = (float(target[0]), float(target[1]), None)
        elif isinstance(target, (int, float)) and not isinstance(target, bool):
            tolerance = _number(expect.get("lufs_tolerance", 0.5), "lufs_tolerance", 0)
            want["lufs"] = (target - tolerance, target + tolerance, (float(target), tolerance))
        else:
            raise ValueError("lufs must be a number or [low, high]")
    for key in ("true_peak_max_dbtp", "peak_max_dbfs"):
        if key in expect:
            want[key] = _number(expect[key], key)
    for key in ("head_silence_max_s", "tail_silence_min_s", "tail_silence_max_s"):
        if key in expect:
            want[key] = _seconds(expect[key], key)
    if "file_name" in expect:
        if not isinstance(expect["file_name"], str) or not expect["file_name"]:
            raise ValueError("file_name must be a name or a pattern such as 'T?_OUT_4min.wav'")
        want["file_name"] = expect["file_name"]
    if "mono_compatible" in expect:
        if expect["mono_compatible"] is not True:
            raise ValueError("mono_compatible must be true (leave it out not to check)")
        want["mono_compatible"] = True
    return want


def judge(report, want):
    """Hold a measured file (ears.whole_file.measure_file) against checked
    expectations. Returns {file, passed, checks: [{check, wanted, found, ok}], measured}.
    Clipped samples fail a file whether or not anything else was asked."""
    loud, checks = report["loudness"], []
    def add(name, wanted, found, ok):
        checks.append({"check": name, "wanted": wanted, "found": found, "ok": bool(ok)})
    for key in ("sample_rate", "bit_depth", "channels"):
        if key in want:
            add(key, want[key], report["format"][key], report["format"][key] == want[key])
    if "length" in want:
        seconds, tolerance = want["length"]
        add("length", "%g s (within %g s)" % (seconds, tolerance), "%g s" % report["duration_s"],
            abs(report["duration_s"] - seconds) <= tolerance + 1e-9)
    if "lufs" in want:
        low, high, single = want["lufs"]
        found = loud["integrated_lufs"]
        wanted = "%g LUFS (within %g)" % single if single else "%g to %g LUFS" % (low, high)
        add("lufs", wanted, "silent" if found is None else found, found is not None and low - 1e-9 <= found <= high + 1e-9)
    for key, field in (("true_peak_max_dbtp", "true_peak_dbtp"), ("peak_max_dbfs", "sample_peak_dbfs")):
        if key in want:
            found = loud[field]
            add(key, "at most %g" % want[key], "silent" if found is None else found, found is None or found <= want[key] + 1e-9)
    silence = report["silence"]
    if "head_silence_max_s" in want:
        add("head_silence_max_s", "at most %g s" % want["head_silence_max_s"], silence["head_s"], silence["head_s"] <= want["head_silence_max_s"] + 1e-9)
    if "tail_silence_min_s" in want:
        add("tail_silence_min_s", "at least %g s" % want["tail_silence_min_s"], silence["tail_s"], silence["tail_s"] >= want["tail_silence_min_s"] - 1e-9)
    if "tail_silence_max_s" in want:
        add("tail_silence_max_s", "at most %g s" % want["tail_silence_max_s"], silence["tail_s"], silence["tail_s"] <= want["tail_silence_max_s"] + 1e-9)
    if "file_name" in want:
        add("file_name", want["file_name"], report["file_name"], fnmatch.fnmatchcase(report["file_name"], want["file_name"]))
    if "mono_compatible" in want:
        stereo = report.get("stereo")
        add("mono_compatible", True, True if stereo is None else stereo["mono_compatible"], stereo is None or stereo["mono_compatible"])
    add("no_clipping", "0 samples at full scale", report["clipped_samples"], report["clipped_samples"] == 0)
    return {"file": report["path"], "passed": all(item["ok"] for item in checks), "checks": checks, "measured": report}
