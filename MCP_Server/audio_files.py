"""ableton-mcp-audio: measure, check, compare and prepare audio files from a terminal.

    ableton-mcp-audio measure FILE
    ableton-mcp-audio check FILE --expect '{"lufs": [-22, -20], "true_peak_max_dbtp": -1}'
    ableton-mcp-audio compare FILE REFERENCE

    ableton-mcp-audio stretch SOURCE NEW --factor 80 --window 3 [--semitones -24] [--lowpass 800]
    ableton-mcp-audio pitch SOURCE NEW --semitones -12 [--highpass 30]
    ableton-mcp-audio ir SOURCE NEW [--from S --length S --fade S]
    ableton-mcp-audio reverse | normalise | silence SOURCE NEW ...
    ableton-mcp-audio silent NEW --seconds 10
    ableton-mcp-audio join NEW FILE FILE ...

    ableton-mcp-audio names FOLDER --allow 'TXR_*' --allow 'IR_T?' [--require IR_T1]
    ableton-mcp-audio licences FOLDER
    ableton-mcp-audio licence-add FOLDER FILE --author NAME --licence 'CC BY 4.0'

A source file is never changed, and nothing is written over a file without
--replace. Exit code 0 when done (and, for a check, passed), 1 when a check
failed, 2 when it could not be done. Measuring and preparing need the
analysis extras; Live is not involved.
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


def describe_prepared(report):
    lines = ["%s: %d Hz, %d bit, %d channel%s, %s, peak %s" % (
        report["file_name"], report["sample_rate"], report["bit_depth"], report["channels"], "" if report["channels"] == 1 else "s",
        _clock(report["duration_s"]), _figure(report["peak_dbfs"], "dBFS"))]
    if "note" in report:
        lines.append("  " + report["note"])
    if "gain_db" in report:
        lines.append("  gain %+.2f dB" % report["gain_db"])
    if "length_factor" in report:
        lines.append("  %g times the length of the source" % report["length_factor"])
    if "trimmed_from_s" in report:
        lines.append("  cut from %.3f s of the source, last %.2f s faded, noise floor %.1f dBFS" % (
            report["trimmed_from_s"], report["fade_s"], report["noise_floor_dbfs"]))
    if "zero_samples" in report:
        lines.append("  silent from %s to %s" % (_clock(report["zeroed_from_s"]), _clock(report["zeroed_to_s"])))
    for part in report.get("parts", []):
        lines.append("  %s from %s to %s, position %.4f" % (part["file_name"], _clock(part["from_s"]), _clock(part["to_s"]), part["from_position"]))
    lines.append("  written to %s" % report["path"])
    return "\n".join(lines)


def describe_names(report):
    lines = ["%s: %d audio file%s, names %s" % (report["folder"], report["files"], "" if report["files"] == 1 else "s",
                                                 "are as agreed" if report["passed"] else "do NOT all fit")]
    lines += ["  not a name that was agreed: %s" % name for name in report["unexpected"]]
    lines += ["  no file named: %s" % pattern for pattern in report["missing"]]
    return "\n".join(lines)


def describe_licences(report):
    lines = ["%s: %d audio file%s, %s" % (report["folder"], report["files"], "" if report["files"] == 1 else "s",
                                          "all on record and free to release" if report["passed"] else "NOT cleared for release")]
    for key, text in (("unlogged", "not in the log"), ("non_commercial", "non-commercial licence"),
                      ("no_derivatives", "no-derivatives licence (a stretched or lowered recording is a derivative)"),
                      ("unrecognised", "licence not recognised: read its terms"), ("library_terms", "a library's own terms apply"),
                      ("logged_but_not_found", "in the log, not in the folder")):
        lines += ["  %s: %s" % (text, name) for name in report[key]]
    if report["credits"]:
        lines.append("  to be credited:")
        lines += ["    " + credit for credit in report["credits"]]
    lines.append("  log: %s" % report["log"])
    return "\n".join(lines)


def _parser():
    parser = argparse.ArgumentParser(prog="ableton-mcp-audio", description="Measure, check, compare and prepare audio files. Live is not needed.")
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--json", action="store_true", help="print the result as JSON")
    writes = argparse.ArgumentParser(add_help=False)
    writes.add_argument("--bits", type=int, default=24, help="16, 24 (default) or 32 (floating point)")
    writes.add_argument("--replace", action="store_true", help="write over the new file if it exists")

    def action(name, help, takes_source=True, writes_file=True, new_first=False):
        made = actions.add_parser(name, help=help, parents=[shared] + ([writes] if writes_file else []))
        if takes_source and not new_first:
            made.add_argument("source", help="the file to read; it is not changed")
        if writes_file:
            made.add_argument("target", metavar="new", help="the file to write")
        return made

    one = actions.add_parser("measure", help="loudness, peaks, format, silence, stereo image and bands", parents=[shared])
    one.add_argument("file")
    one = actions.add_parser("check", help="hold a file against what is asked of it", parents=[shared])
    one.add_argument("file")
    one.add_argument("--expect", required=True, help="the checks as JSON, e.g. '{\"lufs\": [-22, -20], \"true_peak_max_dbtp\": -1}'")
    one = actions.add_parser("compare", help="compare a file with a reference at matched loudness", parents=[shared])
    one.add_argument("file")
    one.add_argument("reference")

    one = action("stretch", "make a sound many times longer at the same pitch, its attacks dissolved")
    one.add_argument("--factor", type=float, required=True, help="how many times longer, 1 to 10000")
    one.add_argument("--window", type=float, default=0.25, dest="window_s", help="seconds of sound in each window (default 0.25; 2 to 3 for a smooth bed)")
    one.add_argument("--semitones", type=float, default=0.0, help="move the pitch as well; the length stays")
    one.add_argument("--wide", action="store_true", help="scatter the two sides apart instead of keeping the stereo image")
    one.add_argument("--seed", type=int, default=0, help="another whole number gives another version of the same stretch")
    one.add_argument("--from", type=float, dest="start_s", help="take the source from this many seconds in")
    one.add_argument("--to", type=float, dest="end_s", help="take the source up to this many seconds in")
    one.add_argument("--highpass", type=float, dest="highpass_hz")
    one.add_argument("--lowpass", type=float, dest="lowpass_hz")
    one = action("pitch", "lower a sound as tape does: slower, so longer")
    one.add_argument("--semitones", type=float, required=True, help="below 0; -12 doubles the length")
    one.add_argument("--from", type=float, dest="start_s")
    one.add_argument("--to", type=float, dest="end_s")
    one.add_argument("--highpass", type=float, dest="highpass_hz")
    action("reverse", "the file played backwards")
    one = action("normalise", "bring the file to a peak level (-1 dBFS unless given) or a loudness")
    one.add_argument("--peak", type=float, dest="peak_dbfs")
    one.add_argument("--lufs", type=float)
    one = action("ir", "cut a recording down to an impulse response")
    one.add_argument("--from", type=float, dest="start_s", help="cut from here instead of from just before the pop")
    one.add_argument("--length", type=float, dest="length_s", help="this long instead of to the noise floor")
    one.add_argument("--fade", type=float, dest="fade_s", help="seconds of fade at the end (default: the last quarter)")
    one.add_argument("--peak", type=float, dest="peak_dbfs", default=-1.0)
    one = action("silence", "make a stretch of a file true silence")
    one.add_argument("--from", type=float, dest="start_s", default=0.0)
    one.add_argument("--to", type=float, dest="end_s")
    one.add_argument("--fade", type=float, dest="fade_s", default=0.0, help="fade into the silence and out of it")
    one = action("silent", "a file of true silence", takes_source=False)
    one.add_argument("--seconds", type=float, required=True)
    one.add_argument("--rate", type=int, default=48000, dest="sample_rate")
    one.add_argument("--channels", type=int, default=2)
    one = action("join", "several files end to end in one", new_first=True)
    one.add_argument("sources", nargs="+", metavar="file")
    one.add_argument("--equal", action="store_true", dest="equal_parts", help="follow shorter files by silence so every part is as long as the longest")

    one = actions.add_parser("names", help="hold a folder's audio files against a naming convention", parents=[shared])
    one.add_argument("folder")
    one.add_argument("--allow", action="append", required=True, metavar="PATTERN", help="a name that is allowed, e.g. 'TXR_*' or 'IR_T?'; give it once per pattern")
    one.add_argument("--require", action="append", metavar="PATTERN", help="a name at least one file must have")
    one.add_argument("--below", action="store_true", dest="recursive", help="also look in the folders below")
    one = actions.add_parser("licences", help="hold a folder's audio files against its licence log", parents=[shared])
    one.add_argument("folder")
    one.add_argument("--log", help="the log, if it is not licence-log.csv in the folder")
    one = actions.add_parser("licence-add", help="put a file's author and licence on record", parents=[shared])
    one.add_argument("folder")
    one.add_argument("file")
    one.add_argument("--author", required=True)
    one.add_argument("--licence", required=True, help="e.g. 'CC BY 4.0', 'CC0', 'own recording', 'Library: NAME'")
    one.add_argument("--source", default="", help="where it came from")
    one.add_argument("--note", default="")
    one.add_argument("--log", help="the log, if it is not licence-log.csv in the folder")
    return parser


_PREPARE = {"stretch": ("stretch", ("factor", "window_s", "semitones", "seed", "start_s", "end_s", "highpass_hz", "lowpass_hz")),
            "pitch": ("pitch_down", ("semitones", "start_s", "end_s", "highpass_hz")),
            "reverse": ("reverse", ()), "normalise": ("normalise", ("peak_dbfs", "lufs")),
            "ir": ("impulse_response", ("start_s", "length_s", "fade_s", "peak_dbfs")),
            "silence": ("silence", ("start_s", "end_s", "fade_s")),
            "silent": ("silent_file", ("seconds", "sample_rate", "channels")), "join": ("join", ("equal_parts",))}


def _files(options):
    from . import source_files
    if options.action == "names":
        report = source_files.check_names(os.path.abspath(options.folder), options.allow, options.require, options.recursive)
        return report, describe_names, 0 if report["passed"] else 1
    folder = os.path.abspath(options.folder)
    log = os.path.abspath(options.log) if options.log else os.path.join(folder, source_files.LOG_NAME)
    if options.action == "licences":
        report = source_files.check_licences(folder, log)
        return report, describe_licences, 0 if report["passed"] else 1
    report = source_files.add_licence(log, options.file, options.author, options.licence, options.source, options.note)
    return report, lambda r: "%s: %s, %s (%s). %d entr%s in %s" % (
        r["entry"]["file"], r["entry"]["author"], r["entry"]["licence"], r["terms"].replace("_", " "), r["entries"],
        "y" if r["entries"] == 1 else "ies", r["log"]), 0


def main(argv=None):
    options = _parser().parse_args(argv)
    try:
        if options.action in ("names", "licences", "licence-add"):
            result, text, code = _files(options)
        else:
            expect = None
            if options.action == "check":
                from . import export_checks
                try:
                    expect = json.loads(options.expect)
                except ValueError as error:
                    raise ValueError("--expect is not valid JSON: %s" % error)
                export_checks.expectations(expect)
            try:
                from .ears import prepare, whole_file
            except ImportError:
                raise ValueError("measuring and preparing audio files need the analysis extras: install ableton-mcp[analysis]")
            if options.action == "measure":
                result, text, code = whole_file.measure_file(os.path.abspath(options.file)), describe, 0
            elif options.action == "check":
                result, text = whole_file.check_file(os.path.abspath(options.file), expect), describe_check
                code = 0 if result["passed"] else 1
            elif options.action == "compare":
                result = whole_file.compare_files(os.path.abspath(options.file), os.path.abspath(options.reference))
                text, code = describe_comparison, 0
            else:
                name, fields = _PREPARE[options.action]
                given = {field: getattr(options, field) for field in fields}
                if options.action == "stretch":
                    given["width"] = "wide" if options.wide else "keep"
                first = [[os.path.abspath(path) for path in options.sources]] if options.action == "join" else \
                    [] if options.action == "silent" else [os.path.abspath(options.source)]
                result = getattr(prepare, name)(*first, os.path.abspath(options.target), bit_depth=options.bits, replace=options.replace, **given)
                text, code = describe_prepared, 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2) if options.json else text(result))
    return code


if __name__ == "__main__":
    sys.exit(main())
