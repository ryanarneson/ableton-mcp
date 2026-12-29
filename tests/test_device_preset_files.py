"""A Max for Live device keeps the audio file it plays (an impulse response, a
grain source) in its preset, in a named slot. A preset the user saved once is
copied with other files in its slots. The reference is written the way Live
12.4.1 writes it when it saves such a preset itself: the file sits in the User
Library and is named relative to it, with its size and a checksum of its
first 16 KiB."""
import gzip
import os

import pytest

from tests.fake_live_set import policy  # noqa: F401  (fixture)
from tests.test_remote_script_bridge import _load_script_module, make_instance

FULL = """\t\t\t\t<MxDFullFileDrop Id="%d">
\t\t\t\t\t<Name Value="%s" />
\t\t\t\t\t<FileRef>
\t\t\t\t\t\t<FileRef>
\t\t\t\t\t\t\t<RelativePathType Value="6" />
\t\t\t\t\t\t\t<RelativePath Value="Samples/Imported/old.wav" />
\t\t\t\t\t\t\t<Path Value="C:/Lib/Samples/Imported/old.wav" />
\t\t\t\t\t\t\t<Type Value="1" />
\t\t\t\t\t\t\t<LivePackName Value="" />
\t\t\t\t\t\t\t<LivePackId Value="" />
\t\t\t\t\t\t\t<OriginalFileSize Value="262396" />
\t\t\t\t\t\t\t<OriginalCrc Value="4755" />
\t\t\t\t\t\t\t<SourceHint Value="" />
\t\t\t\t\t\t</FileRef>
\t\t\t\t\t\t<LastModDate Value="0" />
\t\t\t\t\t\t<SourceContext />
\t\t\t\t\t\t<SampleUsageHint Value="0" />
\t\t\t\t\t</FileRef>
\t\t\t\t</MxDFullFileDrop>"""
EMPTY = """\t\t\t\t<MxDEmptyFileDrop Id="%d">
\t\t\t\t\t<Name Value="%s" />
\t\t\t\t</MxDEmptyFileDrop>"""


def preset(kind="MxDeviceAudioEffect", device="Convolution Reverb Pro", line_end="\n"):
    drops = [EMPTY % (10, "PersistenceA"), EMPTY % (11, "Drop B"), FULL % (15, "Drop A")]
    text = "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>', '<Ableton MajorVersion="5" MinorVersion="12.0_12402" Creator="Ableton Live 12.4.1">',
        "\t<%s>" % kind, '\t\t<LomId Value="0" />', "\t\t<PatchSlot>", "\t\t\t<Value>", '\t\t\t\t<MxPatchRef Id="0">', "\t\t\t\t\t<FileRef>",
        '\t\t\t\t\t\t<RelativePath Value="%s/Ableton Folder Info/%s.amxd" />' % (device, device),
        "\t\t\t\t\t</FileRef>", "\t\t\t\t</MxPatchRef>", "\t\t\t</Value>", "\t\t</PatchSlot>",
        "\t\t<FileDropList>", "\t\t\t<FileDropList>"] + drops + ["\t\t\t</FileDropList>", "\t\t</FileDropList>",
        "\t</%s>" % kind, "</Ableton>", ""])
    return text.replace("\n", line_end)


@pytest.fixture
def rs():
    return _load_script_module()


@pytest.fixture
def library(tmp_path, policy, rs):
    inst = make_instance(rs)
    root = tmp_path / "User Library"
    folder = root / "Presets" / "Audio Effects" / "Max Audio Effect"
    folder.mkdir(parents=True)
    (root / "Samples" / "IRs").mkdir(parents=True)
    with gzip.open(str(folder / "ConvPro_Source.adv"), "wb") as handle:
        handle.write(preset().encode("utf-8"))
    (root / "Samples" / "IRs" / "IR_T1.wav").write_bytes(b"RIFF" + bytes(range(256)) * 100)
    inst._user_library = lambda: str(root)
    return inst, root, folder


SOURCE = "Presets/Audio Effects/Max Audio Effect/ConvPro_Source.adv"


def written(folder, name):
    with gzip.open(str(folder / name), "rb") as handle:
        return handle.read().decode("utf-8")


def test_the_checksum_is_the_one_live_writes(rs):
    # CRC-16 with polynomial 0x8005, no reflection, from zero ("BUYPASS"): its standard check value.
    assert rs.file_reference_crc(b"123456789") == 0xFEE8
    assert rs.file_reference_crc(b"123456789" + b"\x00" * 16384) == rs.file_reference_crc((b"123456789" + b"\x00" * 16384)[:16384])


def test_read_names_the_device_and_what_each_slot_holds(library):
    inst, root, folder = library
    assert inst._cmd_device_preset({"action": "read", "source": SOURCE}) == {
        "kind": "audio_effect", "device": "Convolution Reverb Pro",
        "files": [{"slot": "Drop B", "file": None}, {"slot": "Drop A", "file": "Samples/Imported/old.wav"}]}


def test_write_makes_a_copy_with_the_file_in_its_slot(library, rs):
    inst, root, folder = library
    result = inst._cmd_device_preset({"action": "write", "source": SOURCE, "name": "IR T1", "files": {"Drop A": "Samples/IRs/IR_T1.wav"}})
    assert result == {"path": "Presets/Audio Effects/Max Audio Effect/IR T1.adv", "file_name": "IR T1.adv",
                      "browser_path": "user_library/Presets/Audio Effects/Max Audio Effect", "kind": "audio_effect",
                      "device": "Convolution Reverb Pro",
                      "files": [{"slot": "Drop B", "file": None}, {"slot": "Drop A", "file": "Samples/IRs/IR_T1.wav"}]}
    text = written(folder, "IR T1.adv")
    data = (root / "Samples" / "IRs" / "IR_T1.wav").read_bytes()
    assert '<RelativePathType Value="6" />' in text and '<RelativePath Value="Samples/IRs/IR_T1.wav" />' in text
    assert '<Path Value="%s" />' % str(root / "Samples" / "IRs" / "IR_T1.wav").replace("\\", "/") in text
    assert '<OriginalFileSize Value="%d" />' % len(data) in text and '<OriginalCrc Value="%d" />' % rs.file_reference_crc(data) in text
    assert "old.wav" not in text and written(folder, "ConvPro_Source.adv") == preset()        # the source is untouched


def test_an_empty_slot_is_filled_keeping_its_place_and_number(library):
    inst, root, folder = library
    inst._cmd_device_preset({"action": "write", "source": SOURCE, "name": "Two", "files": {"Drop B": "Samples/IRs/IR_T1.wav"}})
    text = written(folder, "Two.adv")
    assert '<MxDFullFileDrop Id="11">\n\t\t\t\t\t<Name Value="Drop B" />' in text and "old.wav" in text
    assert text.index('Id="10"') < text.index('Id="11"') < text.index('Id="15"') and text.count("MxDEmptyFileDrop Id") == 1


def test_the_rest_of_the_preset_is_kept_to_the_byte(rs):
    text, _ = rs.set_preset_files(preset(line_end="\r\n"), {"Drop A": {"relative": "Samples/IRs/a&b.wav", "path": "C:/L/Samples/IRs/a&b.wav",
                                                                     "size": 5, "crc": 7}})
    assert "\r\n" in text and "\n\t\t\t\t\t\t\t<Path Value=\"C:/L/Samples/IRs/a&amp;b.wav\" />\r\n" in text
    before, after = preset(line_end="\r\n").split("<MxDFullFileDrop")[0], text.split("<MxDFullFileDrop")[0]
    assert before == after and text.endswith(preset(line_end="\r\n").split("</MxDFullFileDrop>")[1])


def test_a_file_outside_the_library_is_copied_in_as_live_does_when_it_saves(library, tmp_path):
    inst, root, folder = library
    outside = tmp_path / "prep" / "IR_T2.wav"
    outside.parent.mkdir()
    outside.write_bytes(b"RIFFabc" * 50)
    result = inst._cmd_device_preset({"action": "write", "source": SOURCE, "name": "T2", "files": {"Drop A": str(outside)}})
    assert result["files"][1] == {"slot": "Drop A", "file": "Samples/Imported/IR_T2.wav"}
    assert (root / "Samples" / "Imported" / "IR_T2.wav").read_bytes() == outside.read_bytes() and outside.exists()
    # the same file again is taken as it is; another file of that name is not written over
    inst._cmd_device_preset({"action": "write", "source": SOURCE, "name": "T2b", "files": {"Drop A": str(outside)}})
    outside.write_bytes(b"RIFFxyz" * 50)
    with pytest.raises(ValueError, match="another file named IR_T2.wav"):
        inst._cmd_device_preset({"action": "write", "source": SOURCE, "name": "T2c", "files": {"Drop A": str(outside)}})


@pytest.mark.parametrize("files, said", [
    ({"Drop C": "Samples/IRs/IR_T1.wav"}, "no slot named 'Drop C'.*Drop B, Drop A"),
    ({"Drop A": "Samples/IRs/missing.wav"}, "No such file"),
    ({"Drop A": "Samples/../../x.wav"}, "inside the User Library"),
    ({"Drop A": "Presets/Audio Effects/Max Audio Effect/ConvPro_Source.adv"}, "audio file"),
    ({"Drop A": 3}, "path"), ({}, "at least one"), ("x", "at least one"),
])
def test_a_bad_file_writes_nothing(library, files, said):
    inst, root, folder = library
    with pytest.raises(ValueError, match=said):
        inst._cmd_device_preset({"action": "write", "source": SOURCE, "name": "Bad", "files": files})
    assert sorted(os.listdir(str(folder))) == ["ConvPro_Source.adv"]


def test_an_empty_file_is_refused(library):
    inst, root, folder = library
    (root / "Samples" / "IRs" / "empty.wav").write_bytes(b"")
    with pytest.raises(ValueError, match="empty"):
        inst._cmd_device_preset({"action": "write", "source": SOURCE, "name": "Bad", "files": {"Drop A": "Samples/IRs/empty.wav"}})


def test_it_does_not_write_over_a_preset_unless_told_to_and_never_over_its_source(library):
    inst, root, folder = library
    files = {"Drop A": "Samples/IRs/IR_T1.wav"}
    inst._cmd_device_preset({"action": "write", "source": SOURCE, "name": "IR T1", "files": files})
    with pytest.raises(ValueError, match="already exists"):
        inst._cmd_device_preset({"action": "write", "source": SOURCE, "name": "IR T1", "files": files})
    inst._cmd_device_preset({"action": "write", "source": SOURCE, "name": "IR T1", "files": files, "replace": True})
    with pytest.raises(ValueError, match="own source"):
        inst._cmd_device_preset({"action": "write", "source": SOURCE, "name": "ConvPro_Source", "files": files, "replace": True})


@pytest.mark.parametrize("params, said", [
    ({"action": "write", "source": SOURCE, "name": "a/b", "files": {"Drop A": "Samples/IRs/IR_T1.wav"}}, "name"),
    ({"action": "read", "source": "Presets/x.adg"}, ".adv"),
    ({"action": "read", "source": "C:/x.adv"}, "inside the User Library"),
    ({"action": "read", "source": SOURCE, "files": {}}, "Unknown"),
    ({"action": "erase", "source": SOURCE}, "action"),
])
def test_bad_requests_are_refused(library, params, said):
    inst, root, folder = library
    with pytest.raises(ValueError, match=said):
        inst._cmd_device_preset(params)


def test_a_preset_that_is_not_a_max_device_is_refused(library, rs):
    with pytest.raises(ValueError, match="Max for Live"):
        rs.describe_device_preset('<?xml version="1.0"?>\n<Ableton>\n\t<Reverb>\n\t</Reverb>\n</Ableton>\n')


def test_writing_is_a_structure_change_under_the_safety_policy(library, policy):
    inst, root, folder = library
    policy({"read_only": True})
    with pytest.raises(Exception, match="[Ss]afety|read.only"):
        inst._cmd_device_preset({"action": "write", "source": SOURCE, "name": "IR T1", "files": {"Drop A": "Samples/IRs/IR_T1.wav"}})
    assert sorted(os.listdir(str(folder))) == ["ConvPro_Source.adv"]


def test_it_is_a_command_clients_can_send(rs):
    assert rs.INTEGRATION_COMMANDS["device_preset"] == ("_cmd_device_preset", False)
    assert "device_preset" in rs.SAFETY_COMMANDS["structure"]
