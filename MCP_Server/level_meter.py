"""Measuring levels: play a stretch of the set and report the highest level
each track's meter reached.

Live's scripting interface gives no audio, only the track meters, and those
only move while Live plays. So a measurement starts playback, waits, stops,
and puts the playhead back. What is read is the meter's peak in dBFS at each
track's output (after its devices and fader), from -70 to +6.
"""
import math
import time

MAX_SECONDS = 300.0


class Refused(Exception):
    """The measurement was not started; nothing in Live was touched."""


def measure(send, seconds, start=None, tracks=None, sleep=None):
    """Play for `seconds` from beat `start` (or the playhead) and return the peaks.

    `send(command, params)` talks to Live. Live is left stopped with the
    playhead where it was, also when something fails on the way."""
    sleep = sleep or time.sleep
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or not 0 < seconds <= MAX_SECONDS:
        raise Refused("seconds must be a number above 0 and at most %g" % MAX_SECONDS)
    if start is not None and (isinstance(start, bool) or not isinstance(start, (int, float)) or not math.isfinite(start) or start < 0):
        raise Refused("start must be a beat, 0 or later")
    transport = send("get_transport", {})
    if transport.get("is_playing"):
        raise Refused("Stop playback first: a measurement starts and stops Live itself")
    home = float(transport["current_song_time"])
    from_beat = home if start is None else float(start)
    watching = False
    try:
        if start is not None:
            send("set_current_song_time", {"time": from_beat})
        send("watch_meters", {"action": "start", "tracks": tracks} if tracks is not None else {"action": "start"})
        watching = True
        send("start_playback", {"from_playhead": True})      # a plain start plays from Live's start marker
        try:
            sleep(seconds)
        finally:
            send("stop_playback", {})
        report = send("watch_meters", {"action": "stop"})
        watching = False
    finally:
        if watching:
            try:
                send("watch_meters", {"action": "stop"})
            except Exception:
                pass
        try:
            send("set_current_song_time", {"time": home})      # playing moved it, whether or not start was given
        except Exception:
            pass
    report["from_beat"] = from_beat
    return report
