"""The two drivers that address Live's windows: PowerShell on Windows, System
Events (osascript) on the Mac. Tested here for what they ask and how they read
the answer; what Live does with it is tried on the machines themselves."""
import base64
import json
import types

import pytest

from MCP_Server import live_keys


class PowerShell:
    def __init__(self, answer):
        self.answer, self.asked, self.scripts = answer, [], []

    def __call__(self, command, **options):
        script = base64.b64decode(command[command.index("-EncodedCommand") + 1]).decode("utf-16-le")
        self.scripts.append(script)
        packed = script.split('FromBase64String("', 1)[1].split('"', 1)[0]
        self.asked.append(json.loads(base64.b64decode(packed).decode("utf-8")))
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(self.answer) + "\n", stderr="")


MAIN = "Threshold* - Ableton Live 12 Suite"


def test_windows_asks_for_a_menu_command_by_its_labels():
    run = PowerShell({"windows": [MAIN]})
    state = live_keys.WindowsDesktop("powershell.exe", run).menu("Edit", "Freeze Track")
    assert run.asked == [{"menu": ["Edit", "Freeze Track"], "wait_ms": 700}] and state == {"windows": [MAIN]}


def test_windows_sends_no_keystrokes_at_all():
    script = live_keys._POWERSHELL
    assert "SendKeys" not in script and "keybd_event" not in script and "SendInput" not in script and "AppActivate" not in script


def test_windows_presses_enter_or_escape_by_message_to_the_named_window():
    run = PowerShell({"windows": [MAIN, "Save Audio File As:"]})
    live_keys.WindowsDesktop("powershell.exe", run).press("enter", "Export Audio/Video")
    assert run.asked == [{"press": 13, "expect": "Export Audio/Video", "wait_ms": 700}]
    with pytest.raises(live_keys.Refused, match="enter or escape"):
        live_keys.WindowsDesktop("powershell.exe", run).press("a", "Export Audio/Video")


def test_what_the_driver_could_not_do_is_refused_with_what_live_shows():
    run = PowerShell({"windows": [MAIN, live_keys.MESSAGE_BOX], "refused": "Live is showing a dialog, so its menus are off"})
    with pytest.raises(live_keys.Refused, match="menus are off.*a message from Live"):
        live_keys.WindowsDesktop("powershell.exe", run).menu("File", "Save Live Set")


def test_a_single_window_comes_back_as_a_list():
    assert live_keys.WindowsDesktop("powershell.exe", PowerShell({"windows": MAIN})).look() == {"windows": [MAIN]}


class Osascript:
    def __init__(self, out="", code=0, err=""):
        self.out, self.code, self.err, self.scripts = out, code, err, []

    def __call__(self, command, **options):
        assert command[0] == "osascript"
        self.scripts.append((command[2], command[3:]))
        return types.SimpleNamespace(returncode=self.code, stdout=self.out, stderr=self.err)


def test_the_mac_lists_lives_windows_front_last_and_names_an_untitled_one():
    run = Osascript("W:Export Audio/Video\nW:\nW:Threshold* - Ableton Live 12 Suite\n")
    state = live_keys.MacDesktop("osascript", run).look()
    assert state == {"windows": ["Threshold* - Ableton Live 12 Suite", live_keys.MESSAGE_BOX, "Export Audio/Video"]}


def test_the_mac_clicks_a_menu_item_through_system_events_with_the_labels_as_arguments():
    run = Osascript("W:" + MAIN + "\n")
    live_keys.MacDesktop("osascript", run).menu("File", "Save Live Set As...")
    script, arguments = run.scripts[0]
    assert arguments == ["File", "Save Live Set As...", "Save Live Set As\u2026"]        # the Mac may spell the dots as one character
    assert 'tell application "System Events"' in script and "click menu item" in script
    assert "Save Live Set" not in script and "keystroke" not in script                   # no text is built into the script or typed


def test_the_mac_presses_a_key_only_with_the_expected_window_in_front():
    run = Osascript("REFUSED the window in front is not the one expected\nW:Threshold* - Ableton Live 12 Suite\n")
    with pytest.raises(live_keys.Refused, match="not the one expected"):
        live_keys.MacDesktop("osascript", run).press("enter", "Export Audio/Video")
    script, arguments = run.scripts[0]
    assert arguments == ["36", "Export Audio/Video"] and "key code" in script and "keystroke" not in script


def test_the_mac_names_a_file_by_setting_fields_not_by_typing():
    run = Osascript("W:" + MAIN + "\n")
    live_keys.MacDesktop("osascript", run).save_as("/Users/me/Music/Out/T1.wav", "Save Audio File As")
    script, arguments = run.scripts[0]
    assert arguments == ["Save Audio File As", "/Users/me/Music/Out", "T1.wav"]
    assert "set value of" in script and "keystroke" not in script.replace('keystroke "g" using {command down, shift down}', "")


def test_a_mac_that_has_not_allowed_control_says_how_to_allow_it():
    run = Osascript("", 1, "execution error: System Events got an error: osascript is not allowed assistive access. (-1719)")
    with pytest.raises(live_keys.Refused, match="Accessibility"):
        live_keys.MacDesktop("osascript", run).look()


# ── a command to try the driver by hand on a machine ─────────────────────────

def test_look_prints_what_live_shows(monkeypatch, capsys):
    monkeypatch.setattr(live_keys, "desktop", lambda: types.SimpleNamespace(look=lambda: {"windows": [MAIN, "Preferences"]}))
    assert live_keys.main(["look"]) == 0
    assert capsys.readouterr().out.splitlines() == ["Live shows:", "  " + MAIN, "  Preferences   (in front)"]


def test_a_refusal_is_printed_and_exits_1(monkeypatch, capsys):
    def none():
        raise live_keys.Refused("driving Live's menus is built for Windows and the Mac")
    monkeypatch.setattr(live_keys, "desktop", none)
    assert live_keys.main(["save"]) == 1 and "Windows and the Mac" in capsys.readouterr().out


def test_the_mac_scripts_name_no_variable_after_a_property_of_the_process():
    """Seen on a Mac: inside `tell process`, `set title to ""` tries to set the process's own title and fails (-10006)."""
    import re
    from MCP_Server import live_keys
    words = "title|name|value|position|size|description|role|subrole|focused|enabled|selected|help|visible|class|id|index"
    for text in [live_keys._MAC_WINDOWS] + list(live_keys._MAC_SCRIPTS.values()):
        assert re.findall(r"\bset (%s) to\b" % words, text) == []


def test_the_mac_driver_reports_the_main_window_as_the_shared_code_reads_it():
    """Seen on a Mac: Live's title is the bare set name, and unsaved changes show only as the close button's AXEdited.
    The script turns that into the 'name* - Ableton Live' form the Windows title has."""
    from MCP_Server import live_keys
    assert 'attribute "AXEdited"' in live_keys._MAC_WINDOWS and '" - Ableton Live"' in live_keys._MAC_WINDOWS
    assert live_keys._set_name("rka-test* - Ableton Live") == ("rka-test", True)
    assert live_keys._set_name("rka-test - Ableton Live") == ("rka-test", False)


def test_the_mac_reports_a_file_panel_with_the_message_that_says_what_it_is_for():
    """Seen on a Mac: Save a Copy opens a window titled just 'Save'; what it is for stands in its message text
    ('Save a Copy:'). The script adds the message to the title, where the shared code looks for the dialog's name."""
    assert '"_messageTextField"' in live_keys._MAC_WINDOWS
    run = Osascript("W:Save (Save a Copy:)\nW:rka-test* - Ableton Live\n")
    assert "Save a Copy" in live_keys.MacDesktop("osascript", run).look()["windows"][-1]


def test_the_mac_finds_the_panels_name_field_and_default_button_where_the_panel_keeps_them():
    """Seen on a Mac: the panel is known by its identifier, not its title, and its name field and buttons are
    inside a split group, the default button under the identifier OKButton whatever it is labelled."""
    script = live_keys._MAC_SCRIPTS["save_as"]
    assert '"save-panel"' in script and '"open-panel"' in script
    assert "splitter groups of panel" in script and '"saveAsNameTextField"' in script and '"OKButton"' in script
    assert 'click button "Save" of panel' not in script
