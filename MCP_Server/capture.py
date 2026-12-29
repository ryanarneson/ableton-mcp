"""Record a stretch of the set onto an audio track, so it becomes a file.

Live has no export call. An audio track whose input is Resampling records the
main output (any other input records that instead), and the Remote Script's
record_arrangement arms it, records and puts everything back. This module
does the waiting in between. The file Live writes holds the stretch and
nothing else. (The new clip's start_marker is its place in the bar, not an
offset into the file.)
"""
import math
import time

MAX_SECONDS = 3600.0
TAIL_SECONDS = 0.5              # the stretch checked for free space is this much longer than what is recorded


class Refused(ValueError):
    """Nothing was sent to Live."""


def record(send, track, start, seconds, sleep=None, keep=True):
    """Record `seconds` from beat `start` onto `track` ({track_index, target_id}).

    `send(command, params)` talks to Live. Returns what record_arrangement's
    stop returns (the new clip and its file_path). Live is stopped again and
    its playhead, arm states and start marker are back where they were, also
    when the wait is cut short. keep=False takes the new clip off the track
    again once its file is written, so the same stretch can be recorded
    again; the file stays."""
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
        result = send("record_arrangement", {"action": "stop"} if keep else {"action": "stop", "keep": False})
    result["seconds"] = seconds
    return result
