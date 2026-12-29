"""Live has no call that saves or exports. Both can be done by sending Live the
keys a person would press. Keys go to whatever window is in front, so every
step first checks that the window it expects, one of Live's, is in front, and
stops without pressing anything more when it is not."""
import pytest

from MCP_Server import live_keys


class Desktop:
    """Live's windows as the driver sees them, and what Live does with keys."""
    def __init__(self, title="Threshold* - Ableton Live 12 Suite"):
        self.windows = [title]              # the front one is last
        self.front = True                   # is a window of Live's in front after activating it
        self.sent, self.files, self.saved_as = [], {}, []
        self.opens_export, self.opens_save, self.asks_overwrite, self.render_looks = True, True, False, 2

    def look(self):
        if len(self.windows) > 1 and self.windows[-1] == "Export Audio...":
            self.render_looks -= 1
            if self.render_looks <= 0:
                self.windows = self.windows[:1]
        return {"front": self.front, "windows": list(self.windows)}

    def keys(self, keys, expect):
        """Press keys, but only while the window in front is Live's and its title begins with `expect`."""
        if not self.front:
            raise live_keys.Refused("Live could not be brought to the front; nothing was pressed")
        top = self.windows[-1]
        assert expect in top, "the keys %r were sent to %r, expecting %r" % (keys, top, expect)
        self.sent.append(keys)
        if keys == "^s" and len(self.windows) == 1:
            self.windows[0] = self.windows[0].replace("* - ", " - ")
        elif keys == "^+r" and len(self.windows) == 1 and self.opens_export:
            self.windows.append("Export Audio/Video")
        elif keys == "{ENTER}" and top == "Export Audio/Video" and self.opens_save:
            self.windows.append("Save Audio File As:")
        elif keys == "{ESC}" and len(self.windows) > 1:
            self.windows.pop()
        return self.look()

    def save_as(self, path, expect):
        """Put the file name into the save dialog and press its Save button, with no keys."""
        assert expect in self.windows[-1], "the file name was given to %r, expecting %r" % (self.windows[-1], expect)
        self.saved_as.append(path)
        if self.asks_overwrite:
            self.windows.append("Confirm Save As")
        else:
            self.files[path] = 1000
            self.windows = [self.windows[0], "Export Audio..."]
        return self.look()


class Live:
    def __init__(self, playing=False):
        self.loop = {"loop": False, "loop_start": 8.0, "loop_length": 16.0}
        self.playing, self.sent = playing, []

    def __call__(self, command, params=None):
        params = dict(params or {})
        self.sent.append((command, params))
        if command == "get_transport":
            return dict(self.loop, is_playing=self.playing, tempo=120.0)
        if command == "set_arrangement_loop":
            was = dict(self.loop)
            for key, name in (("start", "loop_start"), ("length", "loop_length"), ("on", "loop")):
                if key in params:
                    self.loop[name] = params[key]
            return dict(self.loop, was=was)
        if command == "switch_to_arrangement_view":
            return {"view": "Arranger"}
        raise AssertionError(command)


PATH = "C:\\Out\\T1_OUT.wav"


class Clock:
    """A clock on which every look at it takes a second."""
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 1.0
        return self.now


@pytest.fixture
def rig():
    return Desktop(), Live()


def export(desktop, live, path=PATH, start=24.0, length=96.0, **more):
    return live_keys.export(desktop, live, path, start, length, sleep=lambda seconds: None,
                            exists=lambda found: found in desktop.files, size=lambda found: desktop.files[found],
                            folder_exists=lambda folder: folder == "C:\\Out", clock=Clock(), **more)


# ── save ─────────────────────────────────────────────────────────────────────

def test_saving_presses_ctrl_s_and_sees_the_star_go():
    desktop = Desktop()
    result = live_keys.save(desktop, sleep=lambda seconds: None)
    assert desktop.sent == ["^s"] and result == {"saved": True, "set": "Threshold"}


def test_a_set_with_nothing_to_save_is_left_alone():
    desktop = Desktop("Threshold - Ableton Live 12 Suite")
    assert live_keys.save(desktop, sleep=lambda seconds: None) == {"saved": True, "set": "Threshold", "unchanged": True}
    assert desktop.sent == []


def test_a_set_that_was_never_saved_is_refused_because_ctrl_s_would_open_a_dialog():
    desktop = Desktop("Untitled* - Ableton Live 12 Suite")
    with pytest.raises(live_keys.Refused, match="never been saved"):
        live_keys.save(desktop, sleep=lambda seconds: None)
    assert desktop.sent == []


@pytest.mark.parametrize("windows, said", [
    (["Threshold* - Ableton Live 12 Suite", "Preferences"], "Preferences"),
    ([], "not running"),
])
def test_nothing_is_pressed_when_live_is_not_showing_its_main_window_alone(windows, said):
    desktop = Desktop()
    desktop.windows = windows
    with pytest.raises(live_keys.Refused, match=said):
        live_keys.save(desktop, sleep=lambda seconds: None)
    assert desktop.sent == []


def test_a_save_that_does_not_take_is_said():
    desktop = Desktop()
    desktop.keys = lambda keys, expect: desktop.sent.append(keys) or desktop.look()        # Live ignores the key
    with pytest.raises(live_keys.Refused, match="still shows unsaved"):
        live_keys.save(desktop, sleep=lambda seconds: None)


# ── export ───────────────────────────────────────────────────────────────────

def test_an_export_marks_the_stretch_with_the_loop_and_drives_the_dialogs(rig):
    desktop, live = rig
    result = export(desktop, live)
    assert desktop.sent == ["^+l", "^+r", "{ENTER}"] and desktop.saved_as == [PATH]      # the file name is never typed
    assert result == {"exported": True, "file": PATH, "bytes": 1000, "from_beat": 24.0, "length_beats": 96.0}
    assert ("set_arrangement_loop", {"start": 24.0, "length": 96.0}) in live.sent
    assert [command for command, _ in live.sent].index("switch_to_arrangement_view") < len(live.sent)


def test_the_loop_brace_is_put_back_afterwards(rig):
    desktop, live = rig
    export(desktop, live)
    assert live.loop == {"loop": False, "loop_start": 8.0, "loop_length": 16.0}


@pytest.mark.parametrize("path, said", [
    ("T1.wav", "full path"), ("C:\\Out\\T1.mp3", ".wav"), ("C:\\Nowhere\\T1.wav", "folder"),
])
def test_the_file_must_be_a_new_wav_in_a_folder_that_exists(rig, path, said):
    desktop, live = rig
    with pytest.raises(live_keys.Refused, match=said):
        export(desktop, live, path=path)
    assert desktop.sent == [] and live.sent == []


def test_a_file_that_is_already_there_is_not_written_over(rig):
    desktop, live = rig
    desktop.files[PATH] = 5
    with pytest.raises(live_keys.Refused, match="already"):
        export(desktop, live)
    assert desktop.sent == []


def test_it_refuses_while_live_plays(rig):
    desktop, live = rig
    live.playing = True
    with pytest.raises(live_keys.Refused, match="Stop playback"):
        export(desktop, live)
    assert desktop.sent == []


@pytest.mark.parametrize("length", [0, -4, float("nan")])
def test_a_bad_stretch_is_refused(rig, length):
    desktop, live = rig
    with pytest.raises(live_keys.Refused, match="length"):
        export(desktop, live, length=length)
    assert desktop.sent == [] and live.sent == []


def test_when_the_export_dialog_does_not_open_nothing_more_is_pressed_and_the_loop_goes_back(rig):
    desktop, live = rig
    desktop.opens_export = False
    with pytest.raises(live_keys.Refused, match="export dialog did not open"):
        export(desktop, live)
    assert desktop.sent == ["^+l", "^+r"] and live.loop["loop_start"] == 8.0


def test_when_the_save_dialog_does_not_open_the_export_dialog_is_closed_again(rig):
    desktop, live = rig
    desktop.opens_save = False
    with pytest.raises(live_keys.Refused, match="save dialog did not open"):
        export(desktop, live)
    assert desktop.sent == ["^+l", "^+r", "{ENTER}", "{ESC}"] and desktop.windows == ["Threshold* - Ableton Live 12 Suite"]


def test_a_dialog_nobody_expected_is_left_for_the_user_and_named(rig):
    desktop, live = rig
    desktop.asks_overwrite = True
    with pytest.raises(live_keys.Refused, match="Confirm Save As"):
        export(desktop, live)
    assert desktop.sent[-1] == "{ENTER}" and "Confirm Save As" in desktop.windows      # nothing pressed after it showed


def test_an_export_that_never_finishes_is_said(rig):
    desktop, live = rig
    desktop.render_looks = 10 ** 9
    with pytest.raises(live_keys.Refused, match="still exporting"):
        export(desktop, live, timeout_s=3)


def test_live_behind_another_window_means_nothing_is_pressed(rig):
    desktop, live = rig
    desktop.front = False
    with pytest.raises(live_keys.Refused, match="front"):
        export(desktop, live)
    assert desktop.sent == [] and live.loop["loop_start"] == 8.0


def test_the_wait_for_an_export_is_measured_on_the_clock_not_in_looks(rig):
    desktop, live = rig
    desktop.render_looks = 30                       # thirty looks, a second each on this clock
    with pytest.raises(live_keys.Refused, match="still exporting after 20 s"):
        export(desktop, live, timeout_s=20)
    desktop2, live2 = Desktop(), Live()
    desktop2.render_looks = 30
    assert export(desktop2, live2, timeout_s=60)["exported"]


def test_a_machine_without_a_key_driver_says_so():
    with pytest.raises(live_keys.Refused, match="Windows"):
        live_keys.desktop(find=lambda program: None)
