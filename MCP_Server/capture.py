"""Record a stretch of the set onto an audio track, so it becomes a file.

Live has no export call. An audio track whose input is Resampling records the
main output (any other input records that instead), and the Remote Script's
record_arrangement arms it, records and puts everything back. This module
does the waiting in between and says where in the file the stretch is: Live
writes a lead-in before the first beat it was asked for.
"""
import math
import time

MAX_SECONDS = 3600.0
TAIL_SECONDS = 0.5              # the stretch checked for free space is this much longer than what is recorded


class Refused(ValueError):
    """Nothing was sent to Live."""


def record(send, track, start, seconds, sleep=None):
    """Record `seconds` from beat `start` onto `track` ({track_index, target_id}).

    `send(command, params)` talks to Live. Returns what record_arrangement's
    stop returns (the new clip and its file_path) with file_start_s and
    file_end_s, the stretch's place in that file. Live is stopped again and
    its playhead, arm states and start marker are back where they were, also
    when the wait is cut short."""
    sleep = sleep or time.sleep
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or not 0 < seconds <= MAX_SECONDS:
        raise Refused("seconds must be a number above 0 and at most %g" % MAX_SECONDS)
    if isinstance(start, bool) or not isinstance(start, (int, float)) or not math.isfinite(start) or start < 0:
        raise Refused("start must be a beat, 0 or later")
    transport = send("get_transport", {})
    if transport.get("is_playing"):
        raise Refused("Stop playback first: recording starts and stops Live itself")
    tempo = float(transport["tempo"])
    send("record_arrangement", dict(track, action="start", start=float(start), length=(seconds + TAIL_SECONDS) * tempo / 60.0))
    try:
        sleep(seconds)
    finally:
        result = send("record_arrangement", {"action": "stop"})
    result["seconds"] = seconds
    try:
        clip = send("get_clip_properties", {"track_index": result["track_index"], "location": "arrangement",
                                            "clip_index": result["clip_index"]})
        scale = 60.0 / tempo if clip.get("warping", True) else 1.0          # a warped clip's markers are beats
        result["file_start_s"] = round(float(clip["start_marker"]) * scale, 4)
        result["file_end_s"] = round(float(clip["end_marker"]) * scale, 4)
    except Exception as error:
        result["file_start_s"] = result["file_end_s"] = None
        result["file_place_unknown"] = str(error)
    return result
