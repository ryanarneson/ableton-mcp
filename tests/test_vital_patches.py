"""A Vital patch is written from a description in the units a person reads
(Hz, seconds, dB, cents, per cent), onto a preset saved from Vital. Vital's
file keeps its own scales; these tests hold the conversions to them."""
import json
import math
import os

import pytest

from MCP_Server import vital_patch


def base_settings():
    settings = {"volume": 5473.0405, "polyphony": 8.0, "portamento_time": -10.0, "portamento_force": 0.0, "legato": 0.0,
                "voice_transpose": 0.0, "voice_tune": 0.0, "pitch_bend_range": 2.0,
                "chorus_on": 0.0, "reverb_on": 1.0, "delay_on": 0.0}
    for n in (1, 2, 3):
        settings.update({"osc_%d_on" % n: 1.0 if n == 1 else 0.0, "osc_%d_level" % n: 0.70710678, "osc_%d_transpose" % n: 0.0,
                         "osc_%d_tune" % n: 0.0, "osc_%d_pan" % n: 0.0, "osc_%d_unison_voices" % n: 1.0,
                         "osc_%d_unison_detune" % n: 4.472136, "osc_%d_stereo_spread" % n: 1.0, "osc_%d_phase" % n: 0.5,
                         "osc_%d_random_phase" % n: 1.0, "osc_%d_wave_frame" % n: 0.0, "osc_%d_destination" % n: 0.0})
    for n in (1, 2):
        settings.update({"filter_%d_on" % n: 0.0, "filter_%d_cutoff" % n: 60.0, "filter_%d_resonance" % n: 0.5, "filter_%d_model" % n: 0.0,
                         "filter_%d_style" % n: 0.0, "filter_%d_blend" % n: 0.0, "filter_%d_drive" % n: 0.0, "filter_%d_mix" % n: 1.0,
                         "filter_%d_keytrack" % n: 0.0})
    for n in range(1, 7):
        settings.update({"env_%d_attack" % n: 0.1495, "env_%d_decay" % n: 1.0, "env_%d_sustain" % n: 1.0, "env_%d_release" % n: 0.5476,
                         "env_%d_delay" % n: 0.0, "env_%d_hold" % n: 0.0})
    for n in range(1, 9):
        settings.update({"lfo_%d_frequency" % n: 1.0, "lfo_%d_sync" % n: 1.0, "lfo_%d_sync_type" % n: 0.0, "lfo_%d_tempo" % n: 7.0})
    for n in range(1, 65):
        settings.update({"modulation_%d_amount" % n: 0.0, "modulation_%d_bipolar" % n: 0.0, "modulation_%d_bypass" % n: 0.0,
                         "modulation_%d_power" % n: 0.0, "modulation_%d_stereo" % n: 0.0})
    settings["modulations"] = [{"source": "", "destination": ""} for _ in range(64)]
    settings["modulations"][0] = {"source": "macro_control_1", "destination": "osc_1_wave_frame"}
    settings["modulation_1_amount"] = 0.5
    settings["lfos"] = [{"name": "Triangle", "num_points": 3, "points": [0.0, 1.0, 0.5, 0.0, 1.0, 1.0], "powers": [0.0, 0.0, 0.0], "smooth": False}
                        for _ in range(8)]
    settings["wavetables"] = [{"name": "Basic Shapes", "groups": [], "version": "1.5.5"} for _ in range(3)]
    return settings


@pytest.fixture
def base(tmp_path):
    path = tmp_path / "Init.vital"
    path.write_text(json.dumps({"author": "me", "comments": "", "macro1": "MACRO 1", "macro2": "MACRO 2", "macro3": "MACRO 3",
                                "macro4": "MACRO 4", "preset_name": "Init", "preset_style": "", "settings": base_settings(),
                                "synth_version": "1.5.5"}), encoding="utf-8")
    return str(path)


def written(tmp_path, base, patch, name="New.vital", **options):
    report = vital_patch.write(base, str(tmp_path / name), patch, **options)
    return report, json.loads(open(report["path"], encoding="utf-8").read())


def test_the_guides_first_drone_is_written_in_vitals_own_scales(tmp_path, base):
    patch = {"osc_1": {"level": "100%", "random_phase": "0%", "unison_voices": 1},
             "osc_2": {"on": True, "level": "30%", "tune_cents": 5, "unison_voices": 4, "unison_detune": 8, "stereo_spread": "70%"},
             "filter_1": {"on": True, "model": "analog", "style": "24dB", "blend": "lowpass", "cutoff": "65%", "resonance": "10%"},
             "env_1": {"attack_s": 0.6, "decay_s": 2, "sustain": "80%", "release_s": 10},
             "voice": {"polyphony": 1, "glide_s": 0.8, "legato": True, "volume_db": -6}}
    report, file = written(tmp_path, base, patch, name="DRN_CoreA.vital")
    s = file["settings"]
    assert s["osc_1_level"] == pytest.approx(1.0) and s["osc_1_random_phase"] == 0.0
    assert s["osc_2_on"] == 1.0 and s["osc_2_level"] == pytest.approx(math.sqrt(0.3)) and s["osc_2_tune"] == pytest.approx(0.05)
    assert s["osc_2_unison_voices"] == 4.0 and s["osc_2_unison_detune"] == pytest.approx(math.sqrt(8)) and s["osc_2_stereo_spread"] == pytest.approx(0.7)
    assert (s["filter_1_on"], s["filter_1_model"], s["filter_1_style"], s["filter_1_blend"]) == (1.0, 0.0, 1.0, 0.0)
    assert s["filter_1_cutoff"] == pytest.approx(8 + 0.65 * 128) and s["filter_1_resonance"] == pytest.approx(0.1)
    assert s["env_1_attack"] == pytest.approx(0.6 ** 0.25) and s["env_1_decay"] == pytest.approx(2 ** 0.25)
    assert s["env_1_sustain"] == pytest.approx(0.8) and s["env_1_release"] == pytest.approx(10 ** 0.25)
    assert s["polyphony"] == 1.0 and s["portamento_time"] == pytest.approx(math.log2(0.8)) and s["legato"] == 1.0
    assert s["volume"] == pytest.approx(74.0 ** 2)
    assert file["preset_name"] == "DRN_CoreA" and report["changed"] == 20 and report["file_name"] == "DRN_CoreA.vital"


def test_what_is_not_named_stays_as_the_base_has_it(tmp_path, base):
    before = json.loads(open(base, encoding="utf-8").read())
    report, file = written(tmp_path, base, {"osc_1": {"transpose": -12}})
    changed = {key for key, value in file["settings"].items() if value != before["settings"][key]}
    assert changed == {"osc_1_transpose"} and file["settings"]["osc_1_transpose"] == -12.0
    assert file["author"] == "me" and file["synth_version"] == "1.5.5"
    assert json.loads(open(base, encoding="utf-8").read()) == before


def test_frequencies_and_levels_are_given_as_a_person_reads_them(tmp_path, base):
    patch = {"filter_1": {"cutoff_hz": 440.0, "blend": "highpass", "drive_db": 6, "keytrack": "50%"},
             "filter_2": {"cutoff_hz": 100.0}, "osc_3": {"level_db": -12, "pan": -1, "phase_deg": 90, "wave_frame": 128},
             "voice": {"transpose": -12, "tune_cents": -4, "glide_s": 0}}
    _, file = written(tmp_path, base, patch)
    s = file["settings"]
    assert s["filter_1_cutoff"] == pytest.approx(69.0) and s["filter_1_blend"] == 2.0 and s["filter_1_drive"] == 6.0 and s["filter_1_keytrack"] == 0.5
    assert s["filter_2_cutoff"] == pytest.approx(69 + 12 * math.log2(100 / 440.0))
    assert s["osc_3_level"] == pytest.approx(math.sqrt(10 ** (-12 / 20.0))) and s["osc_3_pan"] == -1.0 and s["osc_3_phase"] == 0.25
    assert s["osc_3_wave_frame"] == 128.0
    assert s["voice_transpose"] == -12.0 and s["voice_tune"] == pytest.approx(-0.04) and s["portamento_time"] == -10.0


def test_an_lfo_runs_free_at_a_rate_in_hz_and_is_sent_somewhere(tmp_path, base):
    patch = {"lfo_1": {"rate_hz": 0.01, "shape": "sine"}, "lfo_2": {"rate_hz": 2.0, "shape": "triangle"},
             "modulations": [{"source": "lfo_1", "destination": "filter_1_cutoff", "amount": 0.15, "bipolar": True},
                             {"source": "env_2", "destination": "osc_1_tune", "amount": -1.0}]}
    report, file = written(tmp_path, base, patch)
    s = file["settings"]
    assert s["lfo_1_frequency"] == pytest.approx(math.log2(0.01)) and s["lfo_1_sync"] == 0.0 and s["lfo_2_frequency"] == pytest.approx(1.0)
    assert s["lfos"][0]["smooth"] is True and s["lfos"][0]["name"] == "Sin" and s["lfos"][1]["smooth"] is False
    assert s["modulations"][0] == {"source": "macro_control_1", "destination": "osc_1_wave_frame"}       # what was there is kept
    assert s["modulations"][1] == {"source": "lfo_1", "destination": "filter_1_cutoff"}
    assert (s["modulation_2_amount"], s["modulation_2_bipolar"]) == (0.15, 1.0)
    assert s["modulations"][2] == {"source": "env_2", "destination": "osc_1_tune"} and s["modulation_3_amount"] == -1.0
    assert report["modulations"] == [{"slot": 2, "source": "lfo_1", "destination": "filter_1_cutoff"}, {"slot": 3, "source": "env_2", "destination": "osc_1_tune"}]


def test_the_same_modulation_written_again_changes_its_amount_and_adds_nothing(tmp_path, base):
    patch = {"modulations": [{"source": "macro_control_1", "destination": "osc_1_wave_frame", "amount": 0.25}]}
    _, file = written(tmp_path, base, patch)
    assert file["settings"]["modulation_1_amount"] == 0.25 and file["settings"]["modulations"][1] == {"source": "", "destination": ""}


def test_an_lfo_slower_than_vital_goes_is_refused_with_the_way_round_it(tmp_path, base):
    with pytest.raises(ValueError, match=r"0\.0078.*automation"):
        vital_patch.write(base, str(tmp_path / "x.vital"), {"lfo_1": {"rate_hz": 0.005}})
    assert not os.path.exists(tmp_path / "x.vital")


@pytest.mark.parametrize("patch,said", [
    ({"osc_4": {"level": 1}}, "osc_4"), ({"osc_1": {"loudness": 1}}, "loudness"), ({"osc_1": {"level": 1.5}}, "level"),
    ({"osc_1": {"level": "30%", "level_db": -6}}, "level"), ({"osc_1": {"unison_voices": 17}}, "unison_voices"),
    ({"osc_1": {"unison_voices": 2.5}}, "unison_voices"), ({"filter_1": {"cutoff_hz": 5}}, "cutoff_hz"),
    ({"filter_1": {"model": "moog"}}, "model"), ({"filter_1": {"style": "36dB"}}, "style"), ({"env_1": {"attack_s": 40}}, "attack_s"),
    ({"env_1": {"sustain": "120%"}}, "sustain"), ({"voice": {"volume_db": 12}}, "volume_db"), ({"voice": {"polyphony": 0}}, "polyphony"),
    ({"lfo_1": {"shape": "saw"}}, "shape"), ({"osc_1": {"on": "yes"}}, "on"), ({"osc_1": {"tune_cents": float("nan")}}, "tune_cents"),
    ({"modulations": [{"source": "lfo_9", "destination": "osc_1_level", "amount": 1}]}, "lfo_9"),
    ({"modulations": [{"source": "lfo_1", "destination": "osc_9_level", "amount": 1}]}, "osc_9_level"),
    ({"modulations": [{"source": "lfo_1", "destination": "osc_1_level", "amount": 2}]}, "amount"),
    ({"modulations": [{"source": "lfo_1", "destination": "osc_1_level"}]}, "amount"),
    ({"settings": {"no_such_setting": 1}}, "no_such_setting"), ({"settings": {"lfos": []}}, "lfos"), ({}, "nothing"), ([], "patch")])
def test_a_patch_that_makes_no_sense_is_refused_and_nothing_is_written(tmp_path, base, patch, said):
    with pytest.raises(ValueError, match=said):
        vital_patch.write(base, str(tmp_path / "x.vital"), patch)
    assert not os.path.exists(tmp_path / "x.vital")


def test_a_setting_can_be_written_raw_for_what_has_no_name_here(tmp_path, base):
    _, file = written(tmp_path, base, {"settings": {"chorus_on": 1, "reverb_on": 0}})
    assert file["settings"]["chorus_on"] == 1.0 and file["settings"]["reverb_on"] == 0.0


def test_a_wavetable_is_taken_from_a_file_vital_saved(tmp_path, base):
    table = tmp_path / "Glass.vitaltable"
    table.write_text(json.dumps({"name": "Glass", "groups": [{"components": []}], "version": "1.5.5"}), encoding="utf-8")
    _, file = written(tmp_path, base, {"osc_2": {"wavetable": str(table)}})
    assert file["settings"]["wavetables"][1]["name"] == "Glass" and file["settings"]["wavetables"][0]["name"] == "Basic Shapes"
    with pytest.raises(ValueError, match="wavetable"):
        vital_patch.write(base, str(tmp_path / "y.vital"), {"osc_1": {"wavetable": str(tmp_path / "none.vitaltable")}})


def test_files_are_guarded(tmp_path, base):
    patch = {"osc_1": {"transpose": 12}}
    vital_patch.write(base, str(tmp_path / "a.vital"), patch)
    with pytest.raises(ValueError, match="already exists"):
        vital_patch.write(base, str(tmp_path / "a.vital"), patch)
    vital_patch.write(base, str(tmp_path / "a.vital"), patch, replace=True)
    for target, said in ((base, "base"), (str(tmp_path / "a.json"), r"\.vital"), ("a.vital", "absolute"), (str(tmp_path / "no" / "a.vital"), "folder")):
        with pytest.raises(ValueError, match=said):
            vital_patch.write(base, target, patch, replace=True)
    notes = tmp_path / "notes.vital"
    notes.write_text("not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not a Vital preset"):
        vital_patch.write(str(notes), str(tmp_path / "b.vital"), patch)


def test_a_preset_is_read_back_in_the_units_it_was_written_in(tmp_path, base):
    patch = {"osc_2": {"on": True, "level": "30%", "tune_cents": 5, "unison_voices": 4, "unison_detune": 8},
             "filter_1": {"on": True, "style": "24dB", "cutoff_hz": 440.0, "resonance": "10%"},
             "env_1": {"attack_s": 0.6, "release_s": 10}, "lfo_1": {"rate_hz": 0.01, "shape": "sine"},
             "voice": {"polyphony": 1, "glide_s": 0.8, "volume_db": -6},
             "modulations": [{"source": "lfo_1", "destination": "filter_1_cutoff", "amount": 0.15, "bipolar": True}]}
    report, _ = written(tmp_path, base, patch, name="DRN.vital")
    seen = vital_patch.read(report["path"])
    assert seen["name"] == "DRN" and seen["synth_version"] == "1.5.5"
    assert seen["osc_2"]["on"] is True and seen["osc_2"]["level"] == pytest.approx(0.3, abs=1e-3) and seen["osc_2"]["level_db"] == pytest.approx(-10.46, abs=0.01)
    assert seen["osc_2"]["tune_cents"] == pytest.approx(5.0) and seen["osc_2"]["unison_voices"] == 4 and seen["osc_2"]["unison_detune"] == pytest.approx(8.0)
    assert seen["osc_2"]["wavetable"] == "Basic Shapes"
    assert seen["filter_1"]["cutoff_hz"] == pytest.approx(440.0) and seen["filter_1"]["style"] == "24dB" and seen["filter_1"]["model"] == "analog"
    assert seen["env_1"]["attack_s"] == pytest.approx(0.6) and seen["env_1"]["release_s"] == pytest.approx(10.0)
    assert seen["lfo_1"] == {"rate_hz": pytest.approx(0.01), "sync": "seconds", "shape": "sine"}
    assert seen["voice"]["glide_s"] == pytest.approx(0.8) and seen["voice"]["volume_db"] == pytest.approx(-6.0) and seen["voice"]["polyphony"] == 1
    assert {"slot": 2, "source": "lfo_1", "destination": "filter_1_cutoff", "amount": 0.15, "bipolar": True} in seen["modulations"]
    assert seen["osc_3"]["on"] is False


# ── the command and the tool ─────────────────────────────────────────────────

def test_the_command_writes_a_patch_and_shows_a_preset(tmp_path, base, capsys):
    patch = tmp_path / "patch.json"
    patch.write_text(json.dumps({"osc_1": {"transpose": -12}, "voice": {"polyphony": 1}}), encoding="utf-8")
    target = str(tmp_path / "Sub.vital")
    assert vital_patch.main(["write", str(patch), target, "--base", base]) == 0
    assert "2 settings changed" in capsys.readouterr().out
    assert vital_patch.main(["write", str(patch), target, "--base", base]) == 2 and "already exists" in capsys.readouterr().err
    assert vital_patch.main(["show", target]) == 0
    said = capsys.readouterr().out
    assert "Sub" in said and "transpose -12" in said and "polyphony 1" in said
    assert vital_patch.main(["show", target, "--json"]) == 0 and json.loads(capsys.readouterr().out)["osc_1"]["transpose"] == -12
    patch.write_text("{nope", encoding="utf-8")
    assert vital_patch.main(["write", str(patch), str(tmp_path / "x.vital"), "--base", base]) == 2


def test_the_tool_writes_and_reads_without_live(tmp_path, base, monkeypatch):
    from mcp.server.fastmcp.exceptions import ToolError
    from MCP_Server import server
    from tests.fake_live_set import call
    def refuse():
        raise AssertionError("a file tool must not talk to Live")
    monkeypatch.setattr(server, "get_ableton_connection", refuse)
    target = str(tmp_path / "Core.vital")
    report = json.loads(call("vital_patch", action="write", base=base, path=target, patch={"filter_1": {"on": True, "cutoff_hz": 440}}))
    assert report["changed"] == 2 and report["path"] == target
    assert json.loads(call("vital_patch", action="read", path=target))["filter_1"]["cutoff_hz"] == pytest.approx(440.0)
    for arguments, said in (({"action": "write", "path": target, "patch": {"osc_1": {"on": True}}}, "write needs base"),
                            ({"action": "write", "path": target, "base": base}, "write needs patch"),
                            ({"action": "read", "path": target, "base": base}, "does not go with read"),
                            ({"action": "write", "path": target, "base": base, "patch": {"osc_1": {"transpose": 3}}}, "already exists"),
                            ({"action": "read", "path": "Core.vital"}, "absolute")):
        with pytest.raises(ToolError, match=said):
            call("vital_patch", **arguments)
