"""Saving and exporting by the keys a person would press.

Live has no call for either. Keys go to whatever window is in front, so the
driver presses nothing unless the window in front is one of Live's and has
the title the step expects, and every step here looks at Live's windows
before the next one. Anything unexpected stops the sequence and is left for
the user, with the window named.

Built and tried on Windows (also from WSL, through powershell.exe). There is
no driver for the Mac yet.
"""
import base64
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
LOOK_EVERY_S = 0.5


class Refused(Exception):
    """The step was not carried out, or stopped part way; the message says where things stand."""


def _main_alone(state):
    """The title of Live's main window, when that is the only window Live shows."""
    windows = state["windows"]
    if not windows:
        raise Refused("Live is not running on this machine (no window of it was found)")
    if len(windows) > 1:
        raise Refused("Live is showing '%s'; close it first. Nothing was pressed" % windows[-1])
    return windows[0]


def _set_name(title):
    """(set name, has unsaved changes) from the main window's title."""
    found = re.match(r"^(.*?)(\*?)\s+-\s+Ableton Live", title)
    if not found:
        raise Refused("the window in front, '%s', is not Live's main window. Nothing was pressed" % title)
    return found.group(1), bool(found.group(2))


def save(desktop, sleep=time.sleep, tries=10):
    """Save the open set (Ctrl+S). Refuses a set that has never been saved, where the key would open a dialog."""
    title = _main_alone(desktop.look())
    name, unsaved = _set_name(title)
    if not unsaved:
        return {"saved": True, "set": name, "unchanged": True}
    if name.strip().lower() == "untitled":
        raise Refused("the set has never been saved: save it once by hand under a name (Ctrl+S would open a dialog)")
    state = desktop.keys("^s", name)
    for _ in range(tries):
        if len(state["windows"]) > 1:
            raise Refused("Live is showing '%s' after the save key; it is left for you" % state["windows"][-1])
        if state["windows"] and not _set_name(state["windows"][0])[1]:
            return {"saved": True, "set": name}
        sleep(LOOK_EVERY_S)
        state = desktop.look()
    raise Refused("the save key was pressed but Live still shows unsaved changes")


def _local(path):
    """A Windows path as this process can open it (under /mnt when it runs in WSL)."""
    drive = re.match(r"^([A-Za-z]):\\(.*)$", path)
    if drive and os.name == "posix":
        return "/mnt/%s/%s" % (drive.group(1).lower(), drive.group(2).replace("\\", "/"))
    return path


def _top(state):
    return state["windows"][-1] if state["windows"] else ""


def export(desktop, send, path, start, length, sleep=time.sleep, exists=None, size=None, folder_exists=None, timeout_s=None,
           clock=time.monotonic):
    """Export `length` beats from beat `start` of the Arrangement to the new file `path`.

    The stretch is marked with the loop brace (put back afterwards), selected
    (Select Loop) and exported with the settings the export dialog already
    has: Live remembers them, so set the rendered track, sample rate and bit
    depth there once by hand. `send(command, params)` talks to Live.

    Three short key chords are pressed (Select Loop, Export, Enter). The file
    name is not typed: it is put into the save dialog directly, so no text
    can land in another window if the user clicks elsewhere meanwhile."""
    exists = exists or (lambda found: os.path.exists(_local(found)))
    size = size or (lambda found: os.path.getsize(_local(found)))
    folder_exists = folder_exists or (lambda found: os.path.isdir(_local(found)))
    if not isinstance(path, str) or not re.match(r"^[A-Za-z]:\\[^\\]", path):
        raise Refused("the file must be given as a full path on the Live machine, such as C:\\Music\\Out\\T1.wav")
    if not path.lower().endswith(".wav"):
        raise Refused("the file name must end in .wav (the dialog's own File Type decides what is written; this route is for WAV)")
    for name, value, low in (("start", start, 0.0), ("length", length, 1e-3)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < low:
            raise Refused("%s must be a number of beats%s" % (name, ", above 0" if name == "length" else ", 0 or more"))
    if not folder_exists(path.rsplit("\\", 1)[0]):
        raise Refused("the folder %s does not exist" % path.rsplit("\\", 1)[0])
    if exists(path):
        raise Refused("%s is already there; an export never writes over a file" % path)
    main = _main_alone(desktop.look())
    name, _ = _set_name(main)
    transport = send("get_transport", {})
    if transport.get("is_playing"):
        raise Refused("Stop playback first: the export is driven from the stopped Arrangement")
    seconds = float(length) * 60.0 / float(transport.get("tempo") or 120.0)
    allowed = float(timeout_s if timeout_s is not None else 60.0 + 4.0 * seconds)

    def wait_for(title, state, tries=8):
        for _ in range(tries):
            if title in _top(state):
                return state
            sleep(LOOK_EVERY_S)
            state = desktop.look()
        return None

    was = send("set_arrangement_loop", {"start": float(start), "length": float(length)})["was"]
    try:
        send("switch_to_arrangement_view", {})          # Select Loop acts on the Arrangement
        desktop.keys("^+l", name)
        if wait_for(EXPORT_DIALOG, desktop.keys("^+r", name)) is None:
            raise Refused("the export dialog did not open (Ctrl+Shift+R); nothing more was pressed")
        if wait_for(SAVE_DIALOG, desktop.keys("{ENTER}", EXPORT_DIALOG)) is None:
            if _top(desktop.look()) == EXPORT_DIALOG:
                desktop.keys("{ESC}", EXPORT_DIALOG)
            raise Refused("the save dialog did not open after Export; the export dialog was closed again")
        state = desktop.save_as(path, SAVE_DIALOG)
        began = clock()
        while True:
            top = _top(state)
            if len(state["windows"]) == 1 and exists(path):
                return {"exported": True, "file": path, "bytes": size(path), "from_beat": float(start), "length_beats": float(length)}
            if len(state["windows"]) > 1 and not any(known in top for known in (PROGRESS, EXPORT_DIALOG, SAVE_DIALOG)):
                raise Refused("Live is showing '%s' instead of exporting; it is left for you to answer" % top)
            if clock() - began >= allowed:
                raise Refused("Live is still exporting after %d s, or the file did not appear at %s" % (allowed, path))
            sleep(LOOK_EVERY_S)
            state = desktop.look()
    finally:
        try:
            send("set_arrangement_loop", {"start": was["loop_start"], "length": was["loop_length"]})
        except Exception:
            pass


# ── the Windows driver ───────────────────────────────────────────────────────

_POWERSHELL = r'''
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
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr p, EnumProc f, IntPtr l);
  [DllImport("user32.dll")] public static extern IntPtr GetParent(IntPtr h);
  [DllImport("user32.dll")] public static extern int GetDlgCtrlID(IntPtr h);
  static string Class(IntPtr h) { var c = new StringBuilder(128); GetClassName(h, c, 128); return c.ToString(); }
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern IntPtr SendMessage(IntPtr h, uint m, IntPtr w, string l);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern IntPtr SendMessage(IntPtr h, uint m, IntPtr w, StringBuilder l);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
  // The standard file dialog of this process whose title holds `title`. Its file name box is the one visible
  // Edit with id 1001 inside a ComboBox (found on Windows 11 with Live 12.4).
  public static string SaveAs(uint pid, string title, string path) {
    IntPtr dialog = IntPtr.Zero;
    EnumWindows((h, l) => { uint p; GetWindowThreadProcessId(h, out p); var c = new StringBuilder(64); GetClassName(h, c, 64);
      if (p == pid && IsWindowVisible(h) && c.ToString() == "#32770" && Title(h).Contains(title)) { dialog = h; return false; } return true; }, IntPtr.Zero);
    if (dialog == IntPtr.Zero) return "the save dialog was not found";
    var boxes = new List<IntPtr>();
    EnumChildWindows(dialog, (k, m) => { if (Class(k) == "Edit" && GetDlgCtrlID(k) == 1001 && IsWindowVisible(k) && Class(GetParent(k)) == "ComboBox") { boxes.Add(k); } return true; }, IntPtr.Zero);
    if (boxes.Count != 1) return "the save dialog has no file name box where one is expected";
    IntPtr box = boxes[0];
    SendMessage(box, 0x000C, IntPtr.Zero, path);                       // WM_SETTEXT
    var now = new StringBuilder(1024); SendMessage(box, 0x000D, (IntPtr)1024, now);   // WM_GETTEXT
    if (now.ToString() != path) return "the file name did not take in the save dialog";
    PostMessage(dialog, 0x0111, (IntPtr)1, IntPtr.Zero);               // WM_COMMAND, IDOK: the Save button
    return ""; }
  static string Title(IntPtr h) { var t = new StringBuilder(512); GetWindowText(h, t, 512); return t.ToString(); }
  public static List<string> Titles(uint pid) {
    var found = new List<string>();
    EnumWindows((h, l) => { uint p; GetWindowThreadProcessId(h, out p);
      if (p == pid && IsWindowVisible(h) && Title(h).Length > 0) { found.Add(Title(h)); } return true; }, IntPtr.Zero);
    found.Reverse(); return found; }
  public static uint FrontPid() { uint p; GetWindowThreadProcessId(GetForegroundWindow(), out p); return p; }
  public static string FrontTitle() { return Title(GetForegroundWindow()); }
}
"@
function Answer($more) {
  $out = @{ windows = @(); front = $false }
  if ($live) { $out.windows = @([LiveWindows]::Titles($live.Id)); $out.front = ([LiveWindows]::FrontPid() -eq $live.Id) }
  foreach ($key in $more.Keys) { $out[$key] = $more[$key] }
  $out | ConvertTo-Json -Compress
}
$live = Get-Process | Where-Object { $_.ProcessName -like "Ableton Live*" -and $_.MainWindowTitle } | Select-Object -First 1
if ($live -and $ask.save_as) {
  $problem = [LiveWindows]::SaveAs($live.Id, $ask.expect, $ask.save_as)
  Start-Sleep -Milliseconds $ask.wait_ms
  if ($problem) { Answer @{ refused = $problem } } else { Answer @{} }
  exit 0
}
if (-not $live -or -not $ask.keys) { Answer @{}; exit 0 }
$shell = New-Object -ComObject WScript.Shell
if ([LiveWindows]::FrontPid() -ne $live.Id) { [void]$shell.AppActivate($live.Id); Start-Sleep -Milliseconds 500 }
if ([LiveWindows]::FrontPid() -ne $live.Id) { Answer @{ refused = "Live could not be brought to the front" }; exit 0 }
if (-not [LiveWindows]::FrontTitle().Contains($ask.expect)) { Answer @{ refused = "the window in front is not the one expected" }; exit 0 }
$shell.SendKeys($ask.keys)
Start-Sleep -Milliseconds $ask.wait_ms
Answer @{}
'''


class WindowsDesktop:
    """Live's windows on this Windows machine (or the Windows side of WSL), through PowerShell."""
    def __init__(self, powershell, run=subprocess.run):
        self.powershell, self.run = powershell, run

    def _ask(self, request):
        script = _POWERSHELL.replace("@ASK@", base64.b64encode(json.dumps(request).encode("utf-8")).decode("ascii"))
        done = self.run([self.powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand",
                         base64.b64encode(script.encode("utf-16-le")).decode("ascii")],
                        capture_output=True, text=True, timeout=30)
        lines = [line for line in (done.stdout or "").splitlines() if line.strip().startswith("{")]
        if done.returncode != 0 or not lines:
            raise Refused("the key driver could not run: %s" % ((done.stderr or done.stdout or "no output").strip()[:300]))
        answer = json.loads(lines[-1])
        windows = answer.get("windows") or []
        return {"front": bool(answer.get("front")), "windows": [windows] if isinstance(windows, str) else list(windows),
                "refused": answer.get("refused")}

    def look(self):
        state = self._ask({})
        return {"front": state["front"], "windows": state["windows"]}

    def keys(self, keys, expect, wait_ms=700):
        state = self._ask({"keys": keys, "expect": expect, "wait_ms": int(wait_ms)})
        if state["refused"]:
            raise Refused("%s; nothing was pressed (Live shows: %s)" % (state["refused"], ", ".join(state["windows"]) or "nothing"))
        return {"front": state["front"], "windows": state["windows"]}

    def save_as(self, path, expect, wait_ms=700):
        """Give the open save dialog its file name and press its Save button, by messages to the dialog: no keys."""
        state = self._ask({"save_as": path, "expect": expect, "wait_ms": int(wait_ms)})
        if state["refused"]:
            raise Refused("%s; it is left open (Live shows: %s)" % (state["refused"], ", ".join(state["windows"]) or "nothing"))
        return {"front": state["front"], "windows": state["windows"]}


def desktop(find=shutil.which):
    """The key driver for this machine. Raises Refused where there is none."""
    powershell = find("powershell.exe")
    if not powershell:
        raise Refused("saving and exporting by keys is built for Windows so far (powershell.exe was not found); "
                      "on this machine save and export by hand")
    return WindowsDesktop(powershell)
