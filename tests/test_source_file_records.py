"""The files of a production are held to its naming convention, and every
recording that is someone else's has its author and licence on record."""
import os

import pytest

from MCP_Server import source_files


def folder_with(tmp_path, *names):
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    return str(tmp_path)


# ── names ────────────────────────────────────────────────────────────────────

def test_files_named_as_agreed_pass(tmp_path):
    folder = folder_with(tmp_path, "TXR_Cold.wav", "IR_T1.wav", "IR_shed_near.wav", "T1_OUT_4min.wav")
    report = source_files.check_names(folder, allow=["TXR_*", "IR_T?", "IR_*_near", "IR_*_far", "T?_OUT_4min"])
    assert report["passed"] and report["files"] == 4 and report["unexpected"] == [] and report["missing"] == []


def test_a_file_named_otherwise_is_listed(tmp_path):
    folder = folder_with(tmp_path, "TXR_Cold.wav", "cold final v2.wav", "txr_cold.wav")
    report = source_files.check_names(folder, allow=["TXR_*"])
    assert not report["passed"] and report["unexpected"] == ["cold final v2.wav", "txr_cold.wav"]      # capitals count


def test_a_file_that_should_be_there_and_is_not_is_listed(tmp_path):
    folder = folder_with(tmp_path, "IR_T1.wav", "IR_T2.wav")
    report = source_files.check_names(folder, allow=["IR_T?"], require=["IR_T1", "IR_T2", "IR_T3", "IR_T?"])
    assert not report["passed"] and report["missing"] == ["IR_T3"]


def test_only_audio_files_are_looked_at_and_folders_below_only_when_asked(tmp_path):
    folder = folder_with(tmp_path, "TXR_Cold.wav", "TXR_Cold.wav.asd", "notes.txt", ".hidden.wav", "old/bad name.aif")
    assert source_files.check_names(folder, allow=["TXR_*"])["passed"]
    report = source_files.check_names(folder, allow=["TXR_*"], recursive=True)
    assert report["unexpected"] == [os.path.join("old", "bad name.aif")]


def test_a_pattern_with_an_extension_is_held_against_the_whole_name(tmp_path):
    folder = folder_with(tmp_path, "TXR_Cold.wav", "TXR_Dim.flac")
    assert source_files.check_names(folder, allow=["TXR_*.wav"])["unexpected"] == ["TXR_Dim.flac"]


def test_name_checks_need_a_folder_and_patterns(tmp_path):
    with pytest.raises(ValueError, match="folder"):
        source_files.check_names(str(tmp_path / "none"), allow=["*"])
    for allow in ([], "TXR_*", [""], [3]):
        with pytest.raises(ValueError, match="allow"):
            source_files.check_names(str(tmp_path), allow=allow)


# ── licences ─────────────────────────────────────────────────────────────────

def log_of(tmp_path):
    return str(tmp_path / "licence-log.csv")


def test_an_entry_is_added_and_read_back(tmp_path):
    log = log_of(tmp_path)
    source_files.add_licence(log, "SRC_Whale.wav", author="NOAA", licence="Public domain", source="https://example.org/whale")
    result = source_files.add_licence(log, "SRC_Geiger.wav", author="someone", licence="CC BY 4.0")
    assert result["entries"] == 2 and result["replaced"] is False
    assert source_files.read_licences(log) == [
        {"file": "SRC_Whale.wav", "author": "NOAA", "licence": "Public domain", "source": "https://example.org/whale", "note": ""},
        {"file": "SRC_Geiger.wav", "author": "someone", "licence": "CC BY 4.0", "source": "", "note": ""}]
    assert open(log, encoding="utf-8").readline().strip() == "file,author,licence,source,note"      # opens in a spreadsheet


def test_adding_a_file_again_replaces_its_entry(tmp_path):
    log = log_of(tmp_path)
    source_files.add_licence(log, "a.wav", author="x", licence="CC BY 4.0")
    assert source_files.add_licence(log, "a.wav", author="x", licence="CC0")["replaced"] is True
    assert [row["licence"] for row in source_files.read_licences(log)] == ["CC0"]


def test_an_entry_needs_a_file_an_author_and_a_licence(tmp_path):
    for fields in ({"author": "", "licence": "CC0"}, {"author": "x", "licence": " "}):
        with pytest.raises(ValueError, match="author|licence"):
            source_files.add_licence(log_of(tmp_path), "a.wav", **fields)
    with pytest.raises(ValueError, match="file"):
        source_files.add_licence(log_of(tmp_path), "", author="x", licence="CC0")
    with pytest.raises(ValueError, match=r"\.csv"):
        source_files.add_licence(str(tmp_path / "log.txt"), "a.wav", author="x", licence="CC0")


@pytest.mark.parametrize("licence,terms", [
    ("own recording", "own"), ("Own", "own"), ("CC0", "free"), ("Public Domain", "free"), ("CC0 1.0", "free"),
    ("CC BY 4.0", "attribution"), ("cc-by-3.0", "attribution"), ("Attribution 4.0", "attribution"),
    ("CC BY-SA 4.0", "attribution"), ("CC BY-NC 4.0", "non_commercial"), ("Attribution-NonCommercial 3.0", "non_commercial"),
    ("CC BY-ND 4.0", "no_derivatives"), ("CC BY-NC-ND 4.0", "non_commercial"), ("Library: Pro Sound Effects", "library"),
    ("Sampling+", "unrecognised"), ("asked nicely", "unrecognised")])
def test_a_licence_is_sorted_by_what_it_asks(licence, terms):
    assert source_files.licence_terms(licence) == terms


def test_a_folder_passes_when_every_recording_is_logged_and_free_to_release(tmp_path):
    folder = folder_with(tmp_path, "SRC_Whale.wav", "SRC_Geiger.wav", "SRC_Wind.wav", "raw/SRC_Ice.wav")
    log = log_of(tmp_path)
    source_files.add_licence(log, "SRC_Whale.wav", author="NOAA", licence="Public domain")
    source_files.add_licence(log, "SRC_Geiger.wav", author="someone", licence="CC BY 4.0", source="https://example.org/1")
    source_files.add_licence(log, "SRC_Wind.wav", author="me", licence="own recording")
    source_files.add_licence(log, "SRC_Ice.wav", author="me", licence="own recording")
    report = source_files.check_licences(folder)
    assert report["passed"] and report["files"] == 4 and report["unlogged"] == []
    assert report["credits"] == ["SRC_Geiger.wav: someone, CC BY 4.0, https://example.org/1"]


def test_what_stands_in_the_way_of_a_release_is_listed(tmp_path):
    folder = folder_with(tmp_path, "a.wav", "b.wav", "c.wav", "d.wav", "e.wav")
    log = log_of(tmp_path)
    source_files.add_licence(log, "a.wav", author="x", licence="CC BY-NC 4.0")
    source_files.add_licence(log, "b.wav", author="y", licence="CC BY-ND 4.0")
    source_files.add_licence(log, "c.wav", author="z", licence="asked nicely")
    source_files.add_licence(log, "gone.wav", author="w", licence="CC0")
    source_files.add_licence(log, "e.wav", author="v", licence="Library: Odyssey")
    report = source_files.check_licences(folder)
    assert not report["passed"]
    assert report["unlogged"] == ["d.wav"] and report["non_commercial"] == ["a.wav"] and report["no_derivatives"] == ["b.wav"]
    assert report["unrecognised"] == ["c.wav"] and report["library_terms"] == ["e.wav"] and report["logged_but_not_found"] == ["gone.wav"]
    assert sorted(report["credits"]) == ["a.wav: x, CC BY-NC 4.0", "b.wav: y, CC BY-ND 4.0"]


def test_a_folder_with_no_log_yet_lists_every_file(tmp_path):
    report = source_files.check_licences(folder_with(tmp_path, "a.wav"))
    assert not report["passed"] and report["unlogged"] == ["a.wav"] and report["log"].endswith("licence-log.csv")
