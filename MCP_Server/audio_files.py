"""ableton-mcp-audio: measure, check and compare audio files from a terminal.

    ableton-mcp-audio measure FILE
    ableton-mcp-audio check FILE --expect '{"lufs": [-22, -20], "true_peak_max_dbtp": -1}'
    ableton-mcp-audio compare FILE REFERENCE

Exit code 0 when done (and, for check, passed), 1 when a check failed, 2 when
it could not be done. Needs the analysis extras; Live is not involved.
"""
import argparse
import json
import os
import sys


def _clock(seconds):
    return "%d:%04.1f" % (int(seconds // 60), seconds - 60 * int(seconds // 60))


def _figure(value, unit):
    return "silent" if value is None else "%.1f %s" % (value, unit)


def describe(report):
    """A measurement as lines a person can read."""
    form, loud, silence = report["format"], report["loudness"], report["silence"]
    lines = ["%s: %d Hz, %s bit, %d channel%s, %s (%s)" % (
        report["file_name"], form["sample_rate"], form["bit_depth"] or "?", form["channels"], "" if form["channels"] == 1 else "s",
        _clock(report["duration_s"]), form["encoding"])]
    lines.append("  integrated  %s" % _figure(loud["integrated_lufs"], "LUFS"))
    lines.append("  short-term  %s at most%s" % (_figure(loud["short_term_max_lufs"], "LUFS"),
                                              "" if loud["short_term_max_at_s"] is None else ", at %s" % _clock(loud["short_term_max_at_s"])))
    lines.append("  range       %s" % _figure(loud["loudness_range_lu"], "LU"))
    lines.append("  true peak   %s%s" % (_figure(loud["true_peak_dbtp"], "dBTP"),
                                         "" if loud["true_peak_at_s"] is None else ", at %s" % _clock(loud["true_peak_at_s"])))
    lines.append("  sample peak %s, RMS %s" % (_figure(loud["sample_peak_dbfs"], "dBFS"), _figure(loud["rms_dbfs"], "dBFS")))
    lines.append("  silence     %.2f s at the head, %.2f s at the tail (under %g dBFS)" % (silence["head_s"], silence["tail_s"], silence["threshold_dbfs"]))
    if report["clipped_samples"]:
        lines.append("  CLIPPED     %d samples at full scale" % report["clipped_samples"])
    if "stereo" in report:
        stereo = report["stereo"]
        lines.append("  stereo      correlation %s, width %s dB, low end %s" % (
            stereo["correlation"], stereo["width_db"], "mono compatible" if stereo["mono_compatible"] else "NOT mono compatible"))
    lines.append("  bands       " + ", ".join("%s %s" % (name, "-" if value is None else "%.1f" % value) for name, value in report["bands_db"].items()) + " dB")
    return "\n".join(lines)


def describe_check(result):
    lines = ["%s: %s" % (result["measured"]["file_name"], "passes" if result["passed"] else "does NOT pass")]
    for check in result["checks"]:
        lines.append("  %s %s: %s, wanted %s" % ("ok   " if check["ok"] else "diff ", check["check"], check["found"], check["wanted"]))
    return "\n".join(lines)


def describe_comparison(result):
    mine, theirs = result["file"], result["reference"]
    lines = ["%s against %s" % (mine["file_name"], theirs["file_name"]),
             "  loudness      %s against %s" % (_figure(mine["integrated_lufs"], "LUFS"), _figure(theirs["integrated_lufs"], "LUFS"))]
    if result["gain_to_match_db"] is not None:
        lines.append("  gain to match: %+.1f dB (true peak would be %.1f dBTP)" % (result["gain_to_match_db"], result["true_peak_after_match_dbtp"]))
    lines.append("  bands (file minus reference, dB): " + ", ".join(
        "%s %s" % (name, "-" if value is None else "%+.1f" % value) for name, value in result["bands_difference_db"].items()))
    lines += ["  " + line for line in result["summary"]] or ["  nothing differs enough to act on"]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ableton-mcp-audio", description="Measure, check and compare audio files. Live is not needed.")
    parser.add_argument("action", choices=("measure", "check", "compare"))
    parser.add_argument("file", help="the audio file")
    parser.add_argument("reference", nargs="?", help="with compare: the file to compare with")
    parser.add_argument("--expect", help="with check: the checks as JSON, e.g. '{\"lufs\": [-22, -20], \"true_peak_max_dbtp\": -1}'")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    options = parser.parse_args(argv)
    if (options.action == "compare") != (options.reference is not None):
        parser.error("compare takes two files; measure and check take one")
    if (options.action == "check") != (options.expect is not None):
        parser.error("--expect goes with check, and check needs it")
    try:
        expect = None
        if options.expect is not None:
            from . import export_checks
            try:
                expect = json.loads(options.expect)
            except ValueError as error:
                raise ValueError("--expect is not valid JSON: %s" % error)
            export_checks.expectations(expect)
        try:
            from .ears import whole_file
        except ImportError:
            raise ValueError("measuring audio files needs the analysis extras: install ableton-mcp[analysis]")
        path = os.path.abspath(options.file)
        if options.action == "measure":
            result, text, code = whole_file.measure_file(path), describe, 0
        elif options.action == "check":
            result, text = whole_file.check_file(path, expect), describe_check
            code = 0 if result["passed"] else 1
        else:
            result, text, code = whole_file.compare_files(path, os.path.abspath(options.reference)), describe_comparison, 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2) if options.json else text(result))
    return code


if __name__ == "__main__":
    sys.exit(main())
