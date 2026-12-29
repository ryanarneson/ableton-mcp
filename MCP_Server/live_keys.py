"""Live's own commands that have no call in its scripting interface: save,
Save As, export, freeze, bounce in place.

The driver chooses a command from Live's menu bar, answers one of Live's
dialogs and names a file by addressing Live's own windows. It types no text.
On Windows nothing goes through the keyboard at all (window messages only),
so Live need not be in front and nothing can land in another program. On the
Mac the menus and file names go through System Events' accessibility calls,
and Enter or Escape is pressed only with the expected window of Live's in
front.

Every step looks at what Live shows before the next one. Anything unexpected
stops the sequence and is left for the user, with the window named.

Tried on Windows with Live 12.4.1 (also from WSL, through powershell.exe).
The Mac driver was tried on macOS 26 with Live 12 Suite (docs/mac-test.md has
the results).
"""
import base64
import glob
import json
import math
import os
import re
import shutil
import subprocess
import time

EXPORT_DIALOG = "Export Audio/Video"
SAVE_DIALOG = "Save Audio File As"
PROGRESS = "Export Audio..."
MESSAGE_BOX = "a message from Live"          # how a driver lists a window of Live's that has no title
RENDERING = ("Freeze", "Bounce")             # how the titles of Live's progress windows for these begin
LOOK_EVERY_S = 0.5


class Refused(Exception):
    """The step was not carried out, or stopped part way; the message says where things stand."""


def _main_alone(state):
    """The title of Live's main window, when that is the only window Live shows."""
    windows = state["windows"]
    if not windows:
        raise Refused("Live is not running on this machine (no window of it was found)")
    if len(windows) > 1:
        raise Refused("Live is showing %s; close it first. Nothing was done" % _named(windows[-1]))
    return windows[0]


def _named(window):
    return window if window == MESSAGE_BOX else "'%s'" % window


def _set_name(title):
    """(set name, has unsaved changes) from the main window's title."""
    found = re.match(r"^(.*?)(\*?)\s+-\s+Ableton Live", title)
    if not found:
        raise Refused("'%s' is not Live's main window. Nothing was done" % title)
    return found.group(1), bool(found.group(2))


def _top(state):
    return state["windows"][-1] if state["windows"] else ""


def _wait_for(desktop, title, state, sleep, tries=8):
    for _ in range(tries):
        if title in _top(state):
            return state
        sleep(LOOK_EVERY_S)
        state = desktop.look()
    return None


def save(desktop, sleep=time.sleep, tries=10):
    """Save the open set (File > Save Live Set). Refuses a set that has never been saved, where that opens a dialog."""
    title = _main_alone(desktop.look())
    name, unsaved = _set_name(title)
    if not unsaved:
        return {"saved": True, "set": name, "unchanged": True}
    if name.strip().lower() == "untitled":
        raise Refused("the set has never been saved: give a path to save it under (Save would open a dialog)")
    state = desktop.menu("File", "Save Live Set")
    for _ in range(tries):
        if len(state["windows"]) > 1:
            raise Refused("Live is showing %s after Save; it is left for you" % _named(state["windows"][-1]))
        if state["windows"] and not _set_name(state["windows"][0])[1]:
            return {"saved": True, "set": name}
        sleep(LOOK_EVERY_S)
        state = desktop.look()
    raise Refused("Save was chosen but Live still shows unsaved changes")


def _split(path):
    """(folder, file name, separator) of a full path on the Live machine, Windows or Mac; None when it is not one."""
    if isinstance(path, str) and re.match(r"^[A-Za-z]:\\[^\\]", path):
        return path.rsplit("\\", 1) + ["\\"]
    if isinstance(path, str) and re.match(r"^/[^/]", path) and not path.endswith("/"):
        folder, name = path.rsplit("/", 1)
        return [folder or "/", name, "/"]
    return None


def save_as(desktop, path, copy=False, sleep=time.sleep, exists=None, folder_exists=None, is_project=None, tries=40):
    """Save the open set under a new name (File > Save Live Set As), or a copy of it leaving the open set as it
    is (File > Save a Copy). `path` is the full path of the new .als on the Live machine. Live puts a set saved
    outside a project folder into a new "<name> Project" folder there; the result's `file` says where it went."""
    exists = exists or (lambda found: os.path.exists(_local(found)))
    folder_exists = folder_exists or (lambda found: os.path.isdir(_local(found)))
    parts = _split(path)
    if parts is None:
        raise Refused("the set must be given as a full path on the Live machine, such as C:\\Music\\Threshold\\Threshold v2.als")
    folder, file_name, separator = parts
    is_project = is_project or (lambda found: os.path.isdir(_local(found + separator + "Ableton Project Info")))
    if not file_name.lower().endswith(".als") or not file_name[:-4].strip():
        raise Refused("the file name must end in .als")
    if not folder_exists(folder):
        raise Refused("the folder %s does not exist" % folder)
    name = file_name[:-4]
    landing = path if is_project(folder) else separator.join([folder, name + " Project", file_name])
    for place in dict.fromkeys((path, landing)):
        if exists(place):
            raise Refused("%s is already there; a set is never written over" % place)
    main = _main_alone(desktop.look())
    open_name, _ = _set_name(main)
    label, dialog = ("Save a Copy...", "Save a Copy") if copy else ("Save Live Set As...", "Save Live Set As")
    if _wait_for(desktop, dialog, desktop.menu("File", label), sleep) is None:
        raise Refused("the %s dialog did not open; nothing more was done" % dialog)
    state = desktop.save_as(path, dialog)
    for _ in range(tries):
        top = _top(state)
        if len(state["windows"]) == 1 and exists(landing) and (copy or _set_name(top) == (name, False)):
            return {"saved": True, "set": open_name if copy else name, "file": landing, "copy": bool(copy)}
        if len(state["windows"]) > 1 and dialog not in top:
            raise Refused("Live is showing %s instead of saving; it is left for you to answer" % _named(top))
        sleep(LOOK_EVERY_S)
        state = desktop.look()
    raise Refused("the set did not appear at %s" % landing)


def open_set(desktop, path, sleep=time.sleep, exists=None, tries=240):
    """Open the set at `path` (File > Open Live Set). Refused while the open set has unsaved changes, because
    Live would ask what to do with them: save first. A set full of plugins can take a minute or two to open."""
    exists = exists or (lambda found: os.path.exists(_local(found)))
    parts = _split(path)
    if parts is None or not parts[1].lower().endswith(".als"):
        raise Refused("the set must be given as a full path on the Live machine ending in .als")
    if not exists(path):
        raise Refused("there is no such set: %s" % path)
    was, unsaved = _set_name(_main_alone(desktop.look()))
    if unsaved:
        raise Refused("the open set, '%s', has unsaved changes; save it first (Live would ask what to do with them)" % was)
    dialog, name = "Open Document", parts[1][:-4]
    if _wait_for(desktop, dialog, desktop.menu("File", "Open Live Set..."), sleep) is None:
        raise Refused("the open dialog did not show; nothing more was done")
    state = desktop.save_as(path, dialog)               # the same standard dialog: a file name and its default button
    for _ in range(tries):
        top = _top(state)
        if len(state["windows"]) == 1 and _set_name(top)[0] == name:
            return {"opened": True, "set": name, "file": path, "was": was}
        if len(state["windows"]) > 1 and dialog not in top and top != MESSAGE_BOX and not top.startswith(name):
            raise Refused("Live is showing %s instead of the set; it is left for you to answer" % _named(top))
        sleep(LOOK_EVERY_S)
        state = desktop.look()
    raise Refused("Live did not show '%s' as the open set in time (it shows: %s)" % (name, ", ".join(state["windows"]) or "nothing"))


FREEZE_ACTIONS = ("freeze", "unfreeze", "flatten")


def freeze(desktop, send, track, action="freeze", sleep=time.sleep, timeout_s=900.0, clock=time.monotonic):
    """Freeze or unfreeze a track (Edit > Freeze Track), or flatten it (Edit > Bounce Track in Place, which
    renders the track to audio and removes its devices; Live 12.2 and later). `track` addresses it as the
    script's commands do: {track_index, target_id}. `send(command, params)` talks to Live.

    The track is selected in the Session view first: in the Arrangement these commands act on the time
    selection, which can span every track. Selection and view are put back afterwards."""
    if action not in FREEZE_ACTIONS:
        raise Refused("action must be freeze, unfreeze or flatten")
    _main_alone(desktop.look())
    if send("get_transport", {}).get("is_playing"):
        raise Refused("Stop playback first: a track is not frozen or bounced while Live plays")
    selected = send("select_track", dict(track, view="session"))
    name, index = selected["name"], selected["track_index"]
    place = {"track_index": index, "track_type": selected.get("track_type", "track")}
    answer = {"track": name, "track_index": index, "action": action}

    def put_back():
        was = selected.get("was")
        back = {"view": selected.get("view_was", "arrangement")}
        if was:
            back.update(track_index=was["track_index"], track_type=was["track_type"])
        try:
            send("select_track", back)
        except Exception:
            pass

    leave = False                       # true when Live is left as it stands, for the user to answer or to finish
    try:
        if not selected.get("can_be_frozen"):
            raise Refused("Live cannot freeze '%s' (Live freezes no group, return or master, and no track that monitors its input)" % name)
        frozen = bool(selected.get("is_frozen"))
        devices = []
        if action == "flatten":
            devices = [device.get("name") for device in send("get_device_chain", place).get("devices", [])]
            if not devices and not frozen:
                raise Refused("'%s' has no devices: there is nothing to bounce" % name)
        elif frozen == (action == "freeze"):
            return dict(answer, is_frozen=frozen, target_id=selected.get("target_id"), unchanged=True)
        # The item reads Unfreeze Track on a frozen track where the menu is kept up to date (it is not on Windows).
        labels = {"flatten": ("Bounce Track in Place",), "freeze": ("Freeze Track",), "unfreeze": ("Unfreeze Track", "Freeze Track")}
        state = desktop.menu("Edit", *labels[action])
        began = clock()
        while True:
            top = _top(state)
            if len(state["windows"]) > 1 and not top.startswith(RENDERING):
                leave = True
                raise Refused("Live answered with %s; answer it in Live. '%s' is still selected, in the Session view"
                              % (_named(top), name))
            if len(state["windows"]) == 1:
                now = send("select_track", {})
                if action == "flatten":
                    left = send("get_device_chain", place).get("devices", [])
                    if now.get("name") == name and not left and not now.get("is_frozen"):
                        return dict(answer, is_frozen=False, target_id=now.get("target_id"), devices_removed=devices)
                elif now.get("name") == name and bool(now.get("is_frozen")) == (action == "freeze"):
                    return dict(answer, is_frozen=bool(now.get("is_frozen")), target_id=now.get("target_id"))
            if clock() - began >= timeout_s:
                if len(state["windows"]) > 1:
                    leave = True
                    raise Refused("Live is still at it after %d s (%s); it is left to finish" % (timeout_s, _named(top)))
                raise Refused("Live did not %s '%s': the command was chosen and nothing changed"
                              % ("bounce" if action == "flatten" else action, name))
            sleep(LOOK_EVERY_S)
            state = desktop.look()
    finally:
        if not leave:
            put_back()


def _local(path):
    """A Windows path as this process can open it (under /mnt when it runs in WSL)."""
    drive = re.match(r"^([A-Za-z]):\\(.*)$", path)
    if drive and os.name == "posix":
        return "/mnt/%s/%s" % (drive.group(1).lower(), drive.group(2).replace("\\", "/"))
    return path


def _top(state):
    return state["windows"][-1] if state["windows"] else ""


def export(desktop, send, path, start, length, sleep=time.sleep, exists=None, size=None, folder_exists=None, timeout_s=None,
           clock=time.monotonic, written=None):
    """Export `length` beats from beat `start` of the Arrangement to the new file `path`.

    The stretch is marked with the loop brace (put back afterwards), selected
    (Edit > Select Loop) and exported (File > Export Audio/Video) with the
    settings the export dialog already has: Live remembers them, so set the
    rendered track, sample rate and bit depth there once by hand.
    `send(command, params)` talks to Live. The file name is put into the save
    dialog directly, never typed."""
    exists = exists or (lambda found: os.path.exists(_local(found)))
    size = size or (lambda found: os.path.getsize(_local(found)))
    folder_exists = folder_exists or (lambda found: os.path.isdir(_local(found)))
    # What Live wrote when the dialog's File Type is not WAV: the name with that type's ending after it.
    written = written or (lambda found: [found + other[len(_local(found)):] for other in sorted(glob.glob(glob.escape(_local(found)) + ".*"))
                                         if not other.lower().endswith(".asd")])
    parts = _split(path)
    if parts is None:
        raise Refused("the file must be given as a full path on the Live machine, such as C:\\Music\\Out\\T1.wav")
    if not path.lower().endswith(".wav"):
        raise Refused("the file name must end in .wav (the dialog's own File Type decides what is written; this route is for WAV)")
    for name, value, low in (("start", start, 0.0), ("length", length, 1e-3)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < low:
            raise Refused("%s must be a number of beats%s" % (name, ", above 0" if name == "length" else ", 0 or more"))
    if not folder_exists(parts[0]):
        raise Refused("the folder %s does not exist" % parts[0])
    if exists(path):
        raise Refused("%s is already there; an export never writes over a file" % path)
    _main_alone(desktop.look())
    transport = send("get_transport", {})
    if transport.get("is_playing"):
        raise Refused("Stop playback first: the export is driven from the stopped Arrangement")
    seconds = float(length) * 60.0 / float(transport.get("tempo") or 120.0)
    allowed = float(timeout_s if timeout_s is not None else 60.0 + 4.0 * seconds)

    was = selected = None
    try:
        try:
            selected = send("select_track", {})          # Select Loop moves the selection; it is put back
        except Exception:
            pass
        was = send("set_arrangement_loop", {"start": float(start), "length": float(length)})["was"]
        send("switch_to_arrangement_view", {})          # Select Loop acts on the Arrangement
        desktop.menu("Edit", "Select Loop")
        if _wait_for(desktop, EXPORT_DIALOG, desktop.menu("File", "Export Audio/Video..."), sleep) is None:
            raise Refused("the export dialog did not open; nothing more was done")
        if _wait_for(desktop, SAVE_DIALOG, desktop.press("enter", EXPORT_DIALOG), sleep) is None:
            if _top(desktop.look()) == EXPORT_DIALOG:
                desktop.press("escape", EXPORT_DIALOG)
            raise Refused("the save dialog did not open after Export; the export dialog was closed again")
        state = desktop.save_as(path, SAVE_DIALOG)
        began = clock()
        while True:
            top = _top(state)
            if len(state["windows"]) == 1 and exists(path):
                return {"exported": True, "file": path, "bytes": size(path), "from_beat": float(start), "length_beats": float(length)}
            if len(state["windows"]) == 1 and written(path):
                raise Refused("Live wrote %s, not a WAV: the export dialog's File Type is set to something else. Choose WAV there "
                              "once by hand (Live remembers it); the file is left where it is" % written(path)[0])
            if len(state["windows"]) > 1 and not any(known in top for known in (PROGRESS, EXPORT_DIALOG, SAVE_DIALOG)):
                raise Refused("Live is showing %s instead of exporting; it is left for you to answer" % _named(top))
            if clock() - began >= allowed:
                raise Refused("Live is still exporting after %d s, or the file did not appear at %s" % (allowed, path))
            sleep(LOOK_EVERY_S)
            state = desktop.look()
    finally:
        if was is not None:
            try:
                send("set_arrangement_loop", {"start": was["loop_start"], "length": was["loop_length"]})
            except Exception:
                pass
        if was is not None and selected and "track_index" in selected:
            try:
                send("select_track", {"track_index": selected["track_index"], "track_type": selected.get("track_type", "track")})
            except Exception:
                pass


# ── the Windows driver ───────────────────────────────────────────────────────
# Window messages only. Found on Windows 11 with Live 12.4.1: Live's menu bar is a standard menu, so a command is
# chosen by posting its id to the main window; Live's own dialogs take Enter and Escape as posted key messages; a
# file dialog is the standard one. A box Live puts up to say something has no title, and while one is up the
# main window is disabled and the Remote Script answers nothing.

_POWERSHELL = r"""
$ErrorActionPreference = "Stop"
$ask = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String("@ASK@")) | ConvertFrom-Json
Add-Type @"
using System; using System.Text; using System.Collections.Generic; using System.Runtime.InteropServices;
public class LiveWindows {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc f, IntPtr l);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsWindowEnabled(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr h, uint what);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr p, EnumProc f, IntPtr l);
  [DllImport("user32.dll")] public static extern IntPtr GetParent(IntPtr h);
  [DllImport("user32.dll")] public static extern int GetDlgCtrlID(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetMenu(IntPtr h);
  [DllImport("user32.dll")] public static extern int GetMenuItemCount(IntPtr m);
  [DllImport("user32.dll")] public static extern IntPtr GetSubMenu(IntPtr m, int pos);
  [DllImport("user32.dll")] public static extern uint GetMenuItemID(IntPtr m, int pos);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetMenuString(IntPtr m, uint item, StringBuilder s, int n, uint flags);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern IntPtr SendMessage(IntPtr h, uint m, IntPtr w, string l);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern IntPtr SendMessage(IntPtr h, uint m, IntPtr w, StringBuilder l);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
  static string Class(IntPtr h) { var c = new StringBuilder(128); GetClassName(h, c, 128); return c.ToString(); }
  static string Title(IntPtr h) { var t = new StringBuilder(512); GetWindowText(h, t, 512); return t.ToString(); }
  static string Label(IntPtr m, int i) { var s = new StringBuilder(256); GetMenuString(m, (uint)i, s, 256, 0x400); return s.ToString(); }
  // Live's visible windows, the front one last. One without a title that another window owns is a box of Live's.
  static List<IntPtr> Windows(uint pid) {
    var found = new List<IntPtr>();
    EnumWindows((h, l) => { uint p; GetWindowThreadProcessId(h, out p);
      if (p == pid && IsWindowVisible(h) && (Title(h).Length > 0 || GetWindow(h, 4) != IntPtr.Zero)) { found.Add(h); } return true; }, IntPtr.Zero);
    found.Reverse(); return found; }
  public static List<string> Titles(uint pid, string untitled) {
    var found = new List<string>();
    foreach (var h in Windows(pid)) { found.Add(Title(h).Length > 0 ? Title(h) : untitled); }
    return found; }
  // Choose the command of the main window's menu bar under `top` whose label (before its shortcut) is one of `labels`.
  public static string Menu(IntPtr main, string top, string[] labels) {
    if (!IsWindowEnabled(main)) return "Live is showing a dialog, so its menus are off";
    IntPtr bar = GetMenu(main);
    for (int t = 0; t < GetMenuItemCount(bar); t++) {
      if (Label(bar, t).Replace("&", "") != top) continue;
      IntPtr sub = GetSubMenu(bar, t);
      foreach (var wanted in labels) {
        for (int i = 0; i < GetMenuItemCount(sub); i++) {
          if (Label(sub, i).Split('\t')[0] == wanted) { PostMessage(main, 0x0111, (IntPtr)GetMenuItemID(sub, i), IntPtr.Zero); return ""; } } }
      return "Live's " + top + " menu has no '" + labels[0] + "' (another version of Live?)"; }
    return "Live has no " + top + " menu"; }
  // Enter (13) or Escape (27) as key messages to the front window of Live's, if its title holds `expect`.
  public static string Press(uint pid, int key, string expect) {
    var all = Windows(pid);
    if (all.Count == 0 || !Title(all[all.Count - 1]).Contains(expect)) return "the window in front of Live's is not the one expected";
    IntPtr w = all[all.Count - 1];
    PostMessage(w, 0x0100, (IntPtr)key, (IntPtr)1); PostMessage(w, 0x0101, (IntPtr)key, unchecked((IntPtr)(long)0xC0000001));
    return ""; }
  // The standard file dialog of this process whose title holds `title`. Its file name box is the one visible
  // Edit inside a ComboBox with id 1001 (a save dialog) or 1148 (an open dialog).
  public static string SaveAs(uint pid, string title, string path) {
    IntPtr dialog = IntPtr.Zero;
    EnumWindows((h, l) => { uint p; GetWindowThreadProcessId(h, out p);
      if (p == pid && IsWindowVisible(h) && Class(h) == "#32770" && Title(h).Contains(title)) { dialog = h; return false; } return true; }, IntPtr.Zero);
    if (dialog == IntPtr.Zero) return "the save dialog was not found";
    var boxes = new List<IntPtr>();
    EnumChildWindows(dialog, (k, m) => { if (Class(k) == "Edit" && (GetDlgCtrlID(k) == 1001 || GetDlgCtrlID(k) == 1148) && IsWindowVisible(k) && Class(GetParent(k)) == "ComboBox") { boxes.Add(k); } return true; }, IntPtr.Zero);
    if (boxes.Count != 1) return "the save dialog has no file name box where one is expected";
    IntPtr box = boxes[0];
    SendMessage(box, 0x000C, IntPtr.Zero, path);                       // WM_SETTEXT
    var now = new StringBuilder(1024); SendMessage(box, 0x000D, (IntPtr)1024, now);   // WM_GETTEXT
    if (now.ToString() != path) return "the file name did not take in the save dialog";
    PostMessage(dialog, 0x0111, (IntPtr)1, IntPtr.Zero);               // WM_COMMAND, IDOK: the Save button
    return ""; }
}
"@
$live = Get-Process | Where-Object { $_.ProcessName -like "Ableton Live*" -and $_.MainWindowTitle } | Select-Object -First 1
$problem = ""
if ($live -and $ask.menu) { $problem = [LiveWindows]::Menu($live.MainWindowHandle, $ask.menu[0], [string[]]@($ask.menu | Select-Object -Skip 1)) }
elseif ($live -and $ask.press) { $problem = [LiveWindows]::Press($live.Id, $ask.press, $ask.expect) }
elseif ($live -and $ask.save_as) { $problem = [LiveWindows]::SaveAs($live.Id, $ask.expect, $ask.save_as) }
if ($ask.wait_ms) { Start-Sleep -Milliseconds $ask.wait_ms }
$out = @{ windows = @() }
if ($live) { $out.windows = @([LiveWindows]::Titles($live.Id, "@UNTITLED@")) }
if ($problem) { $out.refused = $problem }
$out | ConvertTo-Json -Compress
""".replace("@UNTITLED@", MESSAGE_BOX)

_KEYS = {"enter": (13, 36), "escape": (27, 53)}          # key: (Windows virtual key, Mac key code)


def _key(key):
    if key not in _KEYS:
        raise Refused("only enter or escape is ever pressed, not %r" % (key,))
    return _KEYS[key]


def _state(answer, left):
    """The driver's answer as {windows}, or Refused with what Live shows when it could not do the step."""
    windows = answer.get("windows") or []
    windows = [windows] if isinstance(windows, str) else list(windows)
    if answer.get("refused"):
        raise Refused("%s; %s (Live shows: %s)" % (answer["refused"], left, ", ".join(windows) or "nothing"))
    return {"windows": windows}


class WindowsDesktop:
    """Live's windows on this Windows machine (or the Windows side of WSL), through PowerShell. No keystrokes."""
    def __init__(self, powershell, run=subprocess.run):
        self.powershell, self.run = powershell, run

    def _ask(self, request, left="nothing was done"):
        script = _POWERSHELL.replace("@ASK@", base64.b64encode(json.dumps(request).encode("utf-8")).decode("ascii"))
        done = self.run([self.powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand",
                         base64.b64encode(script.encode("utf-16-le")).decode("ascii")],
                        capture_output=True, text=True, timeout=30)
        lines = [line for line in (done.stdout or "").splitlines() if line.strip().startswith("{")]
        if done.returncode != 0 or not lines:
            raise Refused("the driver for Live's windows could not run: %s" % ((done.stderr or done.stdout or "no output").strip()[:300]))
        return _state(json.loads(lines[-1]), left)

    def look(self):
        return self._ask({})

    def menu(self, top, *labels, wait_ms=700):
        """Choose the command under `top` in Live's menu bar that carries the first of `labels` the menu has."""
        return self._ask({"menu": [top] + list(labels), "wait_ms": int(wait_ms)})

    def press(self, key, expect, wait_ms=700):
        """Enter or Escape to the front window of Live's, whose title must hold `expect`."""
        return self._ask({"press": _key(key)[0], "expect": expect, "wait_ms": int(wait_ms)})

    def save_as(self, path, expect, wait_ms=700):
        """Give the open save dialog its file name and press its Save button."""
        return self._ask({"save_as": path, "expect": expect, "wait_ms": int(wait_ms)}, "it is left open")


# ── the Mac driver ───────────────────────────────────────────────────────────
# System Events' accessibility calls, through osascript. Every text (menu labels, folder, file name) reaches the
# script as an argument, never as part of it, and is set into a field, never typed. Needs the program that runs
# this (Terminal, or Claude) to be allowed under System Settings > Privacy & Security > Accessibility.
# Tried against Live 12 Suite on macOS 26: a file panel there is a window titled "Save" or "Open", known by its
# identifier (save-panel, open-panel), with its fields inside a split group.

_MAC_WINDOWS = """
on liveWindows()
  set out to ""
  tell application "System Events"
    if exists process "Live" then
      tell process "Live"
        repeat with w in windows
          set shown to ""
          try
            set shown to (name of w) as text
          end try
          if shown is "missing value" then set shown to ""
          -- The main window: its close button says whether the set has unsaved changes. Its title is the bare
          -- set name, so it is given the form Live's title has on Windows.
          try
            set dirty to value of attribute "AXEdited" of (first button of w whose subrole is "AXCloseButton")
            if dirty is true then set shown to shown & "*"
            set shown to shown & " - Ableton Live"
          end try
          -- A file panel is titled just "Save" or "Open"; what it is for stands in its message text.
          try
            repeat with place in ({w} & (splitter groups of w))
              try
                set said to value of (first static text of place whose value of attribute "AXIdentifier" is "_messageTextField")
                set shown to shown & " (" & said & ")"
              end try
            end repeat
          end try
          set out to out & "W:" & shown & linefeed
        end repeat
      end tell
    end if
  end tell
  return out
end liveWindows
"""

_MAC_SCRIPTS = {
    "look": """
on run argv
  return my liveWindows()
end run
""",
    "probe": """
on run argv
  set out to ""
  tell application "System Events"
    if not (exists process "Live") then return "P:Live is not running"
    tell process "Live"
      set w to window 1
      repeat with a in (attributes of w)
        set n to (name of a) as text
        if n contains "dit" or n contains "ocument" or n contains "odif" then
          set v to "?"
          try
            set v to (value of a) as text
          end try
          set out to out & "P:window " & n & " = " & v & linefeed
        end if
      end repeat
      repeat with b in (buttons of w)
        repeat with a in (attributes of b)
          set n to (name of a) as text
          if n contains "dit" or n contains "odif" then
            set v to "?"
            try
              set v to (value of a) as text
            end try
            set out to out & "P:button " & n & " = " & v & linefeed
          end if
        end repeat
      end repeat
    end tell
  end tell
  if out is "" then return "P:nothing found"
  return out
end run
""",
    "menu": """
on run argv
  set problem to ""
  set top to item 1 of argv
  tell application "System Events"
    if not (exists process "Live") then return ""
    tell process "Live"
      set found to false
      repeat with n from 2 to (count of argv)
        if not found then
          set wanted to item n of argv
          if exists menu item wanted of menu top of menu bar item top of menu bar 1 then
            set found to true
            if enabled of menu item wanted of menu top of menu bar item top of menu bar 1 then
              click menu item wanted of menu top of menu bar item top of menu bar 1
            else
              set problem to "REFUSED Live has '" & wanted & "' switched off just now" & linefeed
            end if
          end if
        end if
      end repeat
      if not found then set problem to "REFUSED Live's " & top & " menu has no '" & (item 2 of argv) & "'" & linefeed
    end tell
  end tell
  delay 0.7
  return problem & my liveWindows()
end run
""",
    "press": """
on run argv
  set problem to ""
  tell application "System Events"
    if not (exists process "Live") then return ""
    tell process "Live"
      set frontmost to true
      delay 0.3
      if not frontmost then
        set problem to "REFUSED Live could not be brought to the front" & linefeed
      else if (count of windows) is 0 then
        set problem to "REFUSED the window in front is not the one expected" & linefeed
      else if ((name of window 1) as text) does not contain (item 2 of argv) then
        set problem to "REFUSED the window in front is not the one expected" & linefeed
      else
        key code ((item 1 of argv) as integer)
      end if
    end tell
  end tell
  delay 0.7
  return problem & my liveWindows()
end run
""",
    "save_as": """
on run argv
  set problem to ""
  tell application "System Events"
    if not (exists process "Live") then return ""
    tell process "Live"
      set frontmost to true
      delay 0.3
      try
        if not frontmost then error "Live could not be brought to the front"
        set panelId to ""
        try
          set panelId to (value of attribute "AXIdentifier" of window 1) as text
        end try
        if panelId is "save-panel" or panelId is "open-panel" or ((name of window 1) as text) contains (item 1 of argv) then
          set panel to window 1
        else if exists sheet 1 of window 1 then
          set panel to sheet 1 of window 1
        else
          error "the save dialog was not found"
        end if
        -- The name field (a save panel has one, an open panel has none) and the default button, which
        -- the panel keeps inside a split group.
        set nameField to missing value
        set okButton to missing value
        repeat with place in ({panel} & (splitter groups of panel))
          try
            set nameField to (first text field of place whose value of attribute "AXIdentifier" is "saveAsNameTextField")
          end try
          try
            set okButton to (first button of place whose value of attribute "AXIdentifier" is "OKButton")
          end try
        end repeat
        if okButton is missing value then error "the dialog's default button was not found"
        set goal to (item 2 of argv)
        if nameField is missing value then
          if goal ends with "/" then
            set goal to goal & (item 3 of argv)
          else
            set goal to goal & "/" & (item 3 of argv)
          end if
        end if
        keystroke "g" using {command down, shift down}
        delay 0.8
        if exists sheet 1 of panel then
          set goto to sheet 1 of panel
        else
          error "the dialog's Go to Folder field did not open"
        end if
        if exists text field 1 of goto then
          set value of text field 1 of goto to goal
        else
          set value of combo box 1 of goto to goal
        end if
        delay 0.5
        key code 36
        delay 1
        if exists sheet 1 of panel then error "the dialog did not go to " & goal
        if nameField is not missing value then
          set value of nameField to (item 3 of argv)
          delay 0.3
        end if
        if not (enabled of okButton) then error "the dialog's default button is switched off for " & goal
        click okButton
      on error what
        set problem to "REFUSED " & what & linefeed
      end try
    end tell
  end tell
  delay 0.7
  return problem & my liveWindows()
end run
""",
}


class MacDesktop:
    """Live's windows on this Mac, through System Events."""
    def __init__(self, osascript, run=subprocess.run):
        self.osascript, self.run = osascript, run

    def _ask(self, script, arguments=(), left="nothing was done"):
        done = self.run([self.osascript, "-e", _MAC_WINDOWS + _MAC_SCRIPTS[script]] + [str(argument) for argument in arguments],
                        capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            said = (done.stderr or "").strip()
            if "-1719" in said or "-25211" in said or "assistive" in said or "not allowed" in said:
                raise Refused("this program may not control Live yet: allow it under System Settings > Privacy & Security > "
                              "Accessibility (and Automation > System Events), then try again")
            raise Refused("the driver for Live's windows could not run: %s" % (said[:300] or "no output"))
        lines = (done.stdout or "").split("\n")
        refused = next((line[len("REFUSED "):] for line in lines if line.startswith("REFUSED ")), None)
        windows = [line[2:] or MESSAGE_BOX for line in lines if line.startswith("W:")]
        return _state({"windows": windows[::-1], "refused": refused}, left)       # System Events lists the front window first

    def look(self):
        return self._ask("look")

    def probe(self):
        """What Live's front window says about its file and unsaved changes (to find out how this Live reports them)."""
        done = self.run([self.osascript, "-e", _MAC_SCRIPTS["probe"]], capture_output=True, text=True, timeout=60)
        return [line[2:] for line in (done.stdout or "").split("\n") if line.startswith("P:")] or [(done.stderr or "no output").strip()[:300]]

    def menu(self, top, *labels):
        """Click the command under `top` in Live's menu bar that carries the first of `labels` the menu has."""
        spelled = []
        for label in labels:
            spelled += [label] + ([label[:-3] + "\u2026"] if label.endswith("...") else [])
        return self._ask("menu", [top] + spelled)

    def press(self, key, expect):
        """Enter or Escape, pressed only while the front window of Live's holds `expect` in its title."""
        return self._ask("press", [_key(key)[1], expect])

    def save_as(self, path, expect):
        """Give the open save panel its folder and file name by setting its fields, and press Save."""
        folder, name = path.rsplit("/", 1)
        return self._ask("save_as", [expect, folder or "/", name], "it is left open")


def desktop(find=shutil.which):
    """The driver for this machine. Raises Refused where there is none."""
    powershell = find("powershell.exe")
    if powershell:
        return WindowsDesktop(powershell)
    osascript = find("osascript")
    if osascript:
        return MacDesktop(osascript)
    raise Refused("driving Live's menus is built for Windows and the Mac (neither powershell.exe nor osascript was found); "
                  "on this machine do it by hand")


def main(argv=None):
    """Try the driver by hand: python -m MCP_Server.live_keys look | save | freeze N | unfreeze N | flatten N
    (N is the track's number in Live, counted from 1)."""
    import argparse
    parser = argparse.ArgumentParser(prog="python -m MCP_Server.live_keys", description="Drive Live's own menus on this machine.")
    parser.add_argument("action", choices=("look", "save", "probe", "copy") + FREEZE_ACTIONS)
    parser.add_argument("track", nargs="?", help="for freeze, unfreeze and flatten: the track's number, from 1; "
                                                 "for copy: the full path of the new .als (File > Save a Copy)")
    args = parser.parse_args(argv)
    try:
        driver = desktop()
        if args.action == "look":
            windows = driver.look()["windows"]
            print("Live shows:" if windows else "Live is not running here (no window of it was found)")
            for number, window in enumerate(windows):
                print("  " + window + ("   (in front)" if number == len(windows) - 1 and len(windows) > 1 else ""))
        elif args.action == "probe":
            if not hasattr(driver, "probe"):
                raise Refused("probe is for the Mac driver only")
            for line in driver.probe():
                print(line)
        elif args.action == "save":
            print(json.dumps(save(driver)))
        elif args.action == "copy":
            if not args.track:
                raise Refused("give the full path of the new .als")
            print(json.dumps(save_as(driver, args.track, copy=True)))
        else:
            if not (args.track or "").isdigit() or int(args.track) < 1:
                raise Refused("give the track's number, counted from 1")
            args.track = int(args.track)
            from .server import get_ableton_connection
            connection = get_ableton_connection()
            print(json.dumps(freeze(driver, lambda command, params=None: connection.send_command(command, params or {}),
                                    {"track_index": args.track - 1}, args.action)))
    except Refused as refused:
        print("refused: %s" % refused)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
