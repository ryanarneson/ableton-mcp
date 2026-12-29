"""Some things Live's scripting interface cannot write at all, because the
objects have nowhere to hold them: automation on return tracks and the master
(they have no clips to carry it), a send's pre/post switch, a clip's Follow
Action, a clip's fades. They are all plain entries in the set file. A copy of
a saved set is patched and opened; the set that is open is never touched."""
import gzip

import pytest

from MCP_Server import set_file


def parameter(tag, target, value, low=None, high=None, pad="\t\t\t\t\t\t"):
    span = [pad + "\t<MidiControllerRange>", pad + '\t\t<Min Value="%s" />' % low, pad + '\t\t<Max Value="%s" />' % high,
            pad + "\t</MidiControllerRange>"] if low is not None else []
    return [pad + "<%s>" % tag, pad + '\t<LomId Value="0" />', pad + '\t<Manual Value="%s" />' % value] + span + [
        pad + '\t<AutomationTarget Id="%d">' % target, pad + '\t\t<LockEnvelope Value="0" />', pad + "\t</AutomationTarget>",
        pad + '\t<ModulationTarget Id="%d">' % (target + 1), pad + '\t\t<LockEnvelope Value="0" />', pad + "\t</ModulationTarget>",
        pad + "</%s>" % tag]


def clip(number, time, name, audio):
    pad = "\t\t\t\t\t\t\t\t\t"
    tag = "AudioClip" if audio else "MidiClip"
    lines = [pad + '<%s Id="%d" Time="%s">' % (tag, number, time), pad + '\t<CurrentStart Value="%s" />' % time,
             pad + '\t<CurrentEnd Value="%s" />' % (time + 16), pad + '\t<Name Value="%s" />' % name,
             pad + "\t<FollowAction>", pad + '\t\t<FollowTime Value="4" />', pad + '\t\t<IsLinked Value="true" />',
             pad + '\t\t<LoopIterations Value="1" />', pad + '\t\t<FollowActionA Value="4" />', pad + '\t\t<FollowActionB Value="0" />',
             pad + '\t\t<FollowChanceA Value="100" />', pad + '\t\t<FollowChanceB Value="0" />', pad + '\t\t<JumpIndexA Value="1" />',
             pad + '\t\t<JumpIndexB Value="1" />', pad + '\t\t<FollowActionEnabled Value="false" />', pad + "\t</FollowAction>"]
    if audio:
        lines += [pad + '\t<Fade Value="false" />', pad + "\t<Fades>", pad + '\t\t<FadeInLength Value="0" />',
                  pad + '\t\t<FadeOutLength Value="0" />', pad + '\t\t<ClipFadesAreInitialized Value="true" />',
                  pad + '\t\t<CrossfadeInState Value="0" />', pad + '\t\t<IsDefaultFadeIn Value="false" />',
                  pad + '\t\t<IsDefaultFadeOut Value="false" />', pad + "\t</Fades>"]
    return lines + [pad + "</%s>" % tag]


def track(tag, number, name, first_target, sends=2, device=None, envelopes=None, clips=()):
    opening = "\t\t\t<%s Id=\"%d\" SelectedToolPanel=\"7\">" % (tag, number) if tag != "MainTrack" else "\t\t<MainTrack SelectedToolPanel=\"7\">"
    pad = "\t\t\t\t" if tag != "MainTrack" else "\t\t\t"
    lines = [opening, pad + "<Name>", pad + '\t<EffectiveName Value="%s" />' % name, pad + '\t<UserName Value="" />', pad + "</Name>",
             pad + "<AutomationEnvelopes>"]
    lines += [pad + "\t<Envelopes />"] if envelopes is None else [pad + "\t<Envelopes>"] + envelopes + [pad + "\t</Envelopes>"]
    lines += [pad + "</AutomationEnvelopes>", pad + "<DeviceChain>", pad + "\t<Mixer>", pad + "\t\t<Sends>"]
    for send in range(sends):
        lines += [pad + '\t\t\t<TrackSendHolder Id="%d">' % send] + parameter("Send", first_target + 10 + 2 * send, "0.0003162277571",
                                                                             "0.0003162277571", "1", pad + "\t\t\t\t") + [pad + "\t\t\t</TrackSendHolder>"]
    lines += [pad + "\t\t</Sends>"] + parameter("Pan", first_target + 2, "0", "-1", "1", pad + "\t\t")
    lines += parameter("Volume", first_target, "1", "0.0003162277571", "1.99526238", pad + "\t\t") + [pad + "\t</Mixer>"]
    if clips:
        lines += [pad + "\t<MainSequencer>", pad + "\t\t<ClipTimeable>", pad + "\t\t\t<ArrangerAutomation>", pad + "\t\t\t\t<Events>"]
        for one in clips:
            lines += one
        lines += [pad + "\t\t\t\t</Events>", pad + "\t\t\t</ArrangerAutomation>", pad + "\t\t</ClipTimeable>", pad + "\t</MainSequencer>"]
    lines += [pad + "\t<DeviceChain>", pad + "\t\t<Devices>"]
    if device:
        lines += [pad + '\t\t\t<Reverb Id="0">', pad + '\t\t\t\t<UserName Value="%s" />' % device] + \
            parameter("On", first_target + 30, "true", pad=pad + "\t\t\t\t") + \
            parameter("DecayTime", first_target + 32, "1200", "200", "60000", pad + "\t\t\t\t") + [pad + "\t\t\t</Reverb>"]
    lines += [pad + "\t\t</Devices>", pad + "\t</DeviceChain>", pad + "</DeviceChain>",
              "\t\t\t</%s>" % tag if tag != "MainTrack" else "\t\t</MainTrack>"]
    return lines


TEMPO = ["\t\t\t\t\t<AutomationEnvelope Id=\"0\">", "\t\t\t\t\t\t<EnvelopeTarget>", "\t\t\t\t\t\t\t<PointeeId Value=\"8\" />",
         "\t\t\t\t\t\t</EnvelopeTarget>", "\t\t\t\t\t\t<Automation>", "\t\t\t\t\t\t\t<Events>",
         "\t\t\t\t\t\t\t\t<FloatEvent Id=\"0\" Time=\"-63072000\" Value=\"96\" />", "\t\t\t\t\t\t\t</Events>",
         "\t\t\t\t\t\t\t<AutomationTransformViewState>", "\t\t\t\t\t\t\t\t<IsTransformPending Value=\"false\" />",
         "\t\t\t\t\t\t\t\t<TimeAndValueTransforms />", "\t\t\t\t\t\t\t</AutomationTransformViewState>", "\t\t\t\t\t\t</Automation>",
         "\t\t\t\t\t</AutomationEnvelope>"]


def a_set(line_end="\r\n"):
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<Ableton MajorVersion="5" MinorVersion="12.0_12402" Creator="Ableton Live 12.4.1">',
             "\t<LiveSet>", '\t\t<NextPointeeId Value="9000" />', "\t\t<Tracks>"]
    lines += track("MidiTrack", 20, "Drone", 100, clips=[clip(0, 8, "Held", False)])
    lines += track("AudioTrack", 21, "Field", 200, clips=[clip(0, 0, "Rain", True), clip(1, 64, "Wind", True)])
    lines += track("ReturnTrack", 30, "A-Reverb", 300, device="Space")
    lines += track("ReturnTrack", 31, "B-Delay", 400)
    lines += ["\t\t</Tracks>"] + track("MainTrack", 0, "Main", 500, sends=0, device="Glue", envelopes=TEMPO)
    lines += ["\t\t<SendsPre>", '\t\t\t<SendPreBool Id="0" Value="false" />', '\t\t\t<SendPreBool Id="1" Value="false" />', "\t\t</SendsPre>",
              "\t</LiveSet>", "</Ableton>", ""]
    return line_end.join(lines)


# ── reading ──────────────────────────────────────────────────────────────────

def test_describe_lists_the_tracks_with_what_can_be_automated():
    found = set_file.describe(a_set())
    assert [(t["kind"], t["name"]) for t in found["tracks"]] == [
        ("midi", "Drone"), ("audio", "Field"), ("return", "A-Reverb"), ("return", "B-Delay"), ("master", "Main")]
    reverb = found["tracks"][2]
    assert reverb["devices"] == [{"name": "Space", "kind": "Reverb", "parameters": ["On", "DecayTime"]}]
    assert reverb["sends"] == ["A-Reverb", "B-Delay"] and reverb["automated"] == []
    assert found["tracks"][4]["automated"] == [{"target": 8, "points": 0}]          # the tempo lane Live keeps on the master
    assert found["sends_pre"] == [{"return": "A-Reverb", "pre": False}, {"return": "B-Delay", "pre": False}]
    assert found["tracks"][1]["clips"] == [{"name": "Rain", "kind": "audio", "start": 0.0}, {"name": "Wind", "kind": "audio", "start": 64.0}]


def test_a_plugin_is_listed_by_its_own_name():
    lines = a_set("\n").split("\n")
    at = lines.index('\t\t\t\t\t\t\t\t<UserName Value="Space" />')
    lines[at:at + 1] = ['\t\t\t\t\t\t\t\t<UserName Value="" />', "\t\t\t\t\t\t\t\t<PluginDesc>", '\t\t\t\t\t\t\t\t\t<Vst3PluginInfo Id="0">',
                        '\t\t\t\t\t\t\t\t\t\t<Name Value="" />', '\t\t\t\t\t\t\t\t\t\t<Name Value="ValhallaRoom" />',
                        "\t\t\t\t\t\t\t\t\t</Vst3PluginInfo>", "\t\t\t\t\t\t\t\t</PluginDesc>"]
    assert set_file.describe("\n".join(lines))["tracks"][2]["devices"][0]["name"] == "ValhallaRoom"


# ── automation ───────────────────────────────────────────────────────────────

def events(text, target):
    block = text.split('<PointeeId Value="%d" />' % target)[1].split("</Events>")[0]
    return [line.strip() for line in block.splitlines() if "Event Id" in line]


def test_a_returns_volume_is_automated_in_db():
    text, done = set_file.patch(a_set(), {"automation": [
        {"track": "A-Reverb", "parameter": "volume", "points": [{"time": 0, "value": -12}, {"time": 64, "value": 0}]}]})
    assert events(text, 300) == ['<FloatEvent Id="0" Time="-63072000" Value="0.251188643" />',
                                 '<FloatEvent Id="1" Time="0" Value="0.251188643" />', '<FloatEvent Id="2" Time="64" Value="1" />']
    assert done == ["automation on return 'A-Reverb' volume: 2 points, beats 0 to 64"]


def test_everything_else_in_the_file_is_kept_to_the_byte():
    before = a_set()
    text, _ = set_file.patch(before, {"automation": [{"track": "B-Delay", "parameter": "volume", "points": [{"time": 4, "value": -6}]}]})
    old, new = before.split("\r\n"), text.split("\r\n")
    first = next(number for number, (one, other) in enumerate(zip(old, new)) if one != other)
    assert old[first].strip() == "<Envelopes />" and new[first].strip() == "<Envelopes>"
    assert new[len(new) - (len(old) - first - 1):] == old[first + 1:]              # nothing after the new lane moved or changed
    assert "\r\n" in text and "\n\n" not in text.replace("\r\n", "\n")
    assert set_file.patch(a_set("\n"), {"sends": [{"return": "A-Reverb", "pre": True}]})[0].count("\r") == 0


def test_the_master_keeps_its_tempo_lane_and_gains_one_for_a_device():
    text, done = set_file.patch(a_set(), {"automation": [
        {"track": "master", "parameter": {"device": "Glue", "parameter": "DecayTime"}, "points": [{"time": 0, "value": 400}, {"time": 32, "value": 9000}]}]})
    assert events(text, 8) == ['<FloatEvent Id="0" Time="-63072000" Value="96" />']
    assert events(text, 532) == ['<FloatEvent Id="0" Time="-63072000" Value="400" />', '<FloatEvent Id="1" Time="0" Value="400" />',
                                 '<FloatEvent Id="2" Time="32" Value="9000" />']
    assert '<AutomationEnvelope Id="1">' in text and "master 'Main' device 'Glue' DecayTime" in done[0]


def test_a_send_a_pan_and_a_switch_can_be_automated():
    text, _ = set_file.patch(a_set(), {"automation": [
        {"track": "A-Reverb", "parameter": {"send": "B-Delay"}, "points": [{"time": 8, "value": "-inf"}, {"time": 16, "value": -20}]},
        {"track": "B-Delay", "parameter": "panning", "points": [{"time": 0, "value": -0.5}]},
        {"track": "A-Reverb", "parameter": {"device": "Space", "parameter": "On"}, "points": [{"time": 0, "value": False}, {"time": 96, "value": True}]}]})
    assert events(text, 312)[1:] == ['<FloatEvent Id="1" Time="8" Value="0.0003162277571" />', '<FloatEvent Id="2" Time="16" Value="0.1" />']
    assert events(text, 402)[1] == '<FloatEvent Id="1" Time="0" Value="-0.5" />'
    assert events(text, 330) == ['<BoolEvent Id="0" Time="-63072000" Value="false" />', '<BoolEvent Id="1" Time="0" Value="false" />',
                                 '<BoolEvent Id="2" Time="96" Value="true" />']


def test_a_lane_that_is_there_is_written_over_not_doubled():
    once, _ = set_file.patch(a_set(), {"automation": [{"track": "A-Reverb", "parameter": "volume", "points": [{"time": 0, "value": -12}]}]})
    twice, done = set_file.patch(once, {"automation": [{"track": "A-Reverb", "parameter": "volume", "points": [{"time": 4, "value": -3}]}]})
    assert twice.count('<PointeeId Value="300" />') == 1 and events(twice, 300)[1] == '<FloatEvent Id="1" Time="4" Value="0.707945784" />'
    assert "replaced" in done[0]


def test_a_regular_track_can_be_automated_this_way_too():
    text, _ = set_file.patch(a_set(), {"automation": [{"track": "Drone", "parameter": "volume", "points": [{"time": 0, "value": -70}, {"time": 8, "value": 6}]}]})
    assert events(text, 100)[1:] == ['<FloatEvent Id="1" Time="0" Value="0.0003162277571" />', '<FloatEvent Id="2" Time="8" Value="1.99526238" />']


@pytest.mark.parametrize("lane, said", [
    ({"track": "C-Nowhere", "parameter": "volume", "points": [{"time": 0, "value": 0}]}, "no track named 'C-Nowhere'.*A-Reverb"),
    ({"track": "A-Reverb", "parameter": "width", "points": [{"time": 0, "value": 0}]}, "parameter"),
    ({"track": "A-Reverb", "parameter": {"device": "Space", "parameter": "Size"}, "points": [{"time": 0, "value": 1}]}, "no parameter 'Size'.*DecayTime"),
    ({"track": "A-Reverb", "parameter": {"device": "Hall", "parameter": "On"}, "points": [{"time": 0, "value": True}]}, "no device 'Hall'.*Space"),
    ({"track": "A-Reverb", "parameter": {"send": "C"}, "points": [{"time": 0, "value": 0}]}, "no send to 'C'"),
    ({"track": "A-Reverb", "parameter": "volume", "points": []}, "at least one point"),
    ({"track": "A-Reverb", "parameter": "volume", "points": [{"time": 8, "value": 0}, {"time": 4, "value": 0}]}, "in order"),
    ({"track": "A-Reverb", "parameter": "volume", "points": [{"time": 0, "value": 9}]}, "6 dB"),
    ({"track": "A-Reverb", "parameter": {"device": "Space", "parameter": "DecayTime"}, "points": [{"time": 0, "value": 5}]}, "between 200 and 60000"),
    ({"track": "A-Reverb", "parameter": "volume", "points": [{"time": -1, "value": 0}]}, "time"),
])
def test_a_lane_that_cannot_be_written_is_refused_whole(lane, said):
    with pytest.raises(ValueError, match=said):
        set_file.patch(a_set(), {"automation": [lane]})


# ── sends before or after the fader ──────────────────────────────────────────

def test_a_return_is_fed_before_the_fader():
    text, done = set_file.patch(a_set(), {"sends": [{"return": "B-Delay", "pre": True}]})
    assert '<SendPreBool Id="0" Value="false" />' in text and '<SendPreBool Id="1" Value="true" />' in text
    assert done == ["sends to 'B-Delay': pre fader"]
    with pytest.raises(ValueError, match="no return named 'C'"):
        set_file.patch(a_set(), {"sends": [{"return": "C", "pre": True}]})


# ── follow actions ───────────────────────────────────────────────────────────

def test_a_clip_is_given_a_follow_action():
    text, done = set_file.patch(a_set(), {"follow_actions": [
        {"track": "Field", "clip": "Rain", "after": 16, "a": "other", "b": "again", "chance_a": 70, "chance_b": 30}]})
    block = text.split('<Name Value="Rain" />')[1].split("</FollowAction>")[0]
    for line in ('<FollowTime Value="16" />', '<IsLinked Value="false" />', '<FollowActionA Value="8" />', '<FollowActionB Value="2" />',
                 '<FollowChanceA Value="70" />', '<FollowChanceB Value="30" />', '<FollowActionEnabled Value="true" />'):
        assert line in block
    assert '<FollowActionEnabled Value="false" />' in text.split('<Name Value="Wind" />')[1]
    assert done == ["follow action on 'Rain' (track 'Field'): after 16 beats, other 70 / again 30"]


@pytest.mark.parametrize("action, said", [
    ({"track": "Field", "clip": "Thunder", "after": 4, "a": "next"}, "no clip named 'Thunder'.*Rain, Wind"),
    ({"track": "Field", "clip": "Rain", "after": 4, "a": "sideways"}, "stop, again, previous, next, first, last, any, other"),
    ({"track": "Field", "clip": "Rain", "after": 0, "a": "next"}, "after"),
    ({"track": "Field", "clip": "Rain", "after": 4, "a": "next", "chance_a": 101}, "chance"),
])
def test_a_bad_follow_action_is_refused(action, said):
    with pytest.raises(ValueError, match=said):
        set_file.patch(a_set(), {"follow_actions": [action]})


# ── fades ────────────────────────────────────────────────────────────────────

def test_an_audio_clip_is_given_its_fades():
    text, done = set_file.patch(a_set(), {"fades": [{"track": "Field", "clip": "Wind", "in": 2, "out": 8}]})
    block = text.split('<Name Value="Wind" />')[1].split("</Fades>")[0]
    assert '<IsDefaultFadeIn Value="false" />' in block and '<FadeInLength Value="2" />' in block and '<FadeOutLength Value="8" />' in block
    assert '<FadeInLength Value="0" />' in text.split('<Name Value="Rain" />')[1].split("</Fades>")[0]
    assert done == ["fades on 'Wind' (track 'Field'): in 2 beats, out 8 beats"]


@pytest.mark.parametrize("fade, said", [
    ({"track": "Drone", "clip": "Held", "in": 1}, "audio clip"),
    ({"track": "Field", "clip": "Wind", "in": 12, "out": 8}, "longer than the clip"),
    ({"track": "Field", "clip": "Wind"}, "in or out"),
])
def test_a_bad_fade_is_refused(fade, said):
    with pytest.raises(ValueError, match=said):
        set_file.patch(a_set(), {"fades": [fade]})


# ── files ────────────────────────────────────────────────────────────────────

def test_a_copy_is_written_and_the_source_is_never_changed(tmp_path):
    source, target = tmp_path / "Threshold.als", tmp_path / "Threshold patched.als"
    with gzip.open(str(source), "wb") as handle:
        handle.write(a_set().encode("utf-8"))
    before = source.read_bytes()
    result = set_file.patch_file(str(source), str(target), {"sends": [{"return": "A-Reverb", "pre": True}]})
    assert result == {"written": str(target), "changes": ["sends to 'A-Reverb': pre fader"]} and source.read_bytes() == before
    assert '<SendPreBool Id="0" Value="true" />' in gzip.open(str(target), "rb").read().decode("utf-8")
    with pytest.raises(ValueError, match="already there"):
        set_file.patch_file(str(source), str(target), {"sends": [{"return": "A-Reverb", "pre": True}]})
    with pytest.raises(ValueError, match="over its own source"):
        set_file.patch_file(str(source), str(source), {"sends": [{"return": "A-Reverb", "pre": True}]})


@pytest.mark.parametrize("changes, said", [({}, "nothing to change"), ({"tempo": 90}, "automation, sends, follow_actions, fades"), ([], "nothing")])
def test_a_patch_must_say_what_to_change(changes, said):
    with pytest.raises(ValueError, match=said):
        set_file.patch(a_set(), changes)


def test_a_file_that_is_not_a_live_set_is_refused(tmp_path):
    path = tmp_path / "x.als"
    path.write_bytes(b"not a set")
    with pytest.raises(ValueError, match="cannot be read as a Live set"):
        set_file.patch_file(str(path), str(tmp_path / "y.als"), {"sends": []})


# ── from a session spec, and as tools ────────────────────────────────────────

import asyncio  # noqa: E402
import json  # noqa: E402

from mcp.server.fastmcp.exceptions import ToolError  # noqa: E402

from MCP_Server import server, session_builder as sb  # noqa: E402

CHANGES = {"automation": [{"track": "A-Reverb", "parameter": "volume", "points": [{"time": 0, "value": -12}, {"time": 64, "value": 0}]}],
           "sends": [{"return": "B-Delay", "pre": True}]}


@pytest.fixture
def files(tmp_path):
    source = tmp_path / "Threshold.als"
    with gzip.open(str(source), "wb") as handle:
        handle.write(a_set().encode("utf-8"))
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"name": "Threshold", "tracks": [], "set_file": CHANGES}))
    return str(source), str(tmp_path / "Threshold v2.als"), str(spec)


def test_a_spec_carries_what_only_the_set_file_can_hold_and_the_patch_action_writes_the_copy(files, capsys):
    source, target, spec = files
    assert sb.main(["patch", spec, "--from", source, "--to", target]) == 0
    out = capsys.readouterr().out
    assert "automation on return 'A-Reverb' volume" in out and "sends to 'B-Delay': pre fader" in out and target in out
    assert '<SendPreBool Id="1" Value="true" />' in gzip.open(target, "rb").read().decode("utf-8")


def test_the_patch_action_says_what_it_lacks(files, capsys):
    source, target, spec = files
    assert sb.main(["patch", spec, "--from", source]) == 2 and "--from and --to" in capsys.readouterr().out
    assert sb.main(["patch", spec, "--from", source, "--to", source]) == 2 and "own source" in capsys.readouterr().out


@pytest.mark.parametrize("section, where", [([], "set_file"), ({"tempo": 1}, "set_file"), ({"sends": {}}, "set_file.sends")])
def test_a_bad_set_file_section_is_refused_when_the_spec_is_read(section, where):
    with pytest.raises(sb.SpecError) as error:
        sb.parse_spec({"name": "x", "tracks": [], "set_file": section})
    assert where in str(error.value)


def tool(name, **arguments):
    content = asyncio.run(server.mcp.call_tool(name, arguments))
    return json.loads((content[0] if isinstance(content, tuple) else content)[0].text)


def test_the_set_file_tool_reads_and_patches(files):
    source, target, spec = files
    assert [track["name"] for track in tool("set_file", action="read", source=source)["tracks"]][-1] == "Main"
    done = tool("set_file", action="patch", source=source, target=target, changes=CHANGES)
    assert done["written"] == target and len(done["changes"]) == 2
    with pytest.raises(ToolError, match="already there"):
        tool("set_file", action="patch", source=source, target=target, changes=CHANGES)
    with pytest.raises(ToolError, match="target and changes"):
        tool("set_file", action="patch", source=source)
