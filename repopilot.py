"""
RepoPilot – hält deine Git/GitHub-Repos automatisch aktuell.

Prinzip: Du baust für jedes Repo eine *Kachel* (Repo + wann es aktualisiert wird).
Schaltest du bei einer Kachel "In Windows eintragen" ein, erzeugt RepoPilot ein
.bat-Skript und trägt es in die Windows-Aufgabenplanung ein. Ab dann erledigt Windows
die Updates – RepoPilot muss dafür nicht laufen.

Zeitpläne pro Kachel
  * Intervall      – alle 5 Min … 12 Std
  * Täglich        – zu einer Uhrzeit an ausgewählten Wochentagen (verpasste Termine werden nachgeholt)
  * Bei Anmeldung  – einmal, sobald du dich bei Windows anmeldest
"""

import os
import sys
import json
import time
import queue
import socket
import threading
import subprocess
import datetime
import re
import shutil
from xml.sax.saxutils import escape as xml_escape
import uuid
import winreg
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from tkinter import filedialog, messagebox

import customtkinter as ctk
import pystray
from PIL import Image, ImageDraw

APP_NAME = "RepoPilot"
APP_VERSION = "3.0.0"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
LOG_PATH = os.path.join(CONFIG_DIR, "activity.log")
ICON_PATH = os.path.join(CONFIG_DIR, "icon.ico")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
INSTANCE_PORT = 47813
NO_WINDOW = 0x08000000

DAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
TILE_COLORS = ["#7c5cff", "#38bdf8", "#22c55e", "#f59e0b", "#ef4444", "#ec4899", "#14b8a6"]
MODES = {"interval": "Intervall", "daily": "Täglich", "startup": "Bei Anmeldung"}
INTERVALS = {"5 Min": 5, "15 Min": 15, "30 Min": 30, "1 Std": 60, "3 Std": 180, "6 Std": 360, "12 Std": 720}

ACCENT = "#7c5cff"
ACCENT_HOVER = "#6a48f5"
GRAY = "#7b8094"
STATUS_COLORS = {
    "idle": GRAY,
    "checking": "#c084fc",
    "ok": "#22c55e",
    "updated": "#38bdf8",
    "dirty": "#f59e0b",
    "diverged": "#f59e0b",
    "noupstream": GRAY,
    "detached": GRAY,
    "error": "#ef4444",
}

DEFAULT_CONFIG = {
    "tiles": [],
    "paused": False,
    "notify": True,
    "tray_on_close": False,
    "clone_dir": "",
    "stats": {"date": "", "count": 0},
}


# --------------------------------------------------------------------------- helpers

def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    for old in cfg.pop("repos", []):  # Migration aus v1
        cfg["tiles"].append(new_tile(old, autostart=old.get("enabled", True),
                                     interval=cfg.get("interval", 30)))
    for t in cfg["tiles"]:
        for k, v in new_tile({}).items():
            t.setdefault(k, v)
    return cfg


def save_config(cfg):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CONFIG_PATH)


def git(path, *args, timeout=180):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    try:
        r = subprocess.run(
            ["git", *args], cwd=path, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=NO_WINDOW, env=env,
        )
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except FileNotFoundError:
        return 127, "", "git wurde nicht gefunden – ist Git installiert?"
    except subprocess.TimeoutExpired:
        return 124, "", "Zeitüberschreitung"
    except OSError as e:
        return 1, "", str(e)


def last_line(text, fallback):
    lines = [l for l in (text or "").splitlines() if l.strip()]
    return lines[-1].strip() if lines else fallback


def web_url(remote):
    if not remote:
        return ""
    url = remote.strip()
    if url.startswith("git@"):
        host, _, path = url[4:].partition(":")
        url = f"https://{host}/{path}"
    if url.endswith(".git"):
        url = url[:-4]
    if "@" in url.split("//", 1)[-1].split("/", 1)[0]:  # Credentials aus der URL entfernen
        scheme, rest = url.split("//", 1)
        url = scheme + "//" + rest.split("@", 1)[1]
    return url if url.startswith("http") else ""


def inspect_repo(path):
    """Liefert Basisinfos zu einem Repo oder None, wenn es keins ist."""
    code, top, _ = git(path, "rev-parse", "--show-toplevel", timeout=20)
    if code != 0 or not top:
        return None
    top = os.path.normpath(top)
    _, remote, _ = git(top, "remote", "get-url", "origin", timeout=20)
    _, branch, _ = git(top, "rev-parse", "--abbrev-ref", "HEAD", timeout=20)
    return {"path": top, "name": os.path.basename(top), "remote": remote, "branch": branch}


def new_tile(base=None, **overrides):
    """Eine Kachel = ein Repo + wann es aktualisiert wird."""
    base = base or {}
    tile = {
        "id": uuid.uuid4().hex[:10],
        "name": base.get("name", ""),
        "path": base.get("path", ""),
        "remote": base.get("remote", ""),
        "branch": base.get("branch", ""),
        "color": TILE_COLORS[0],
        "mode": "interval",          # interval | daily | startup
        "interval": 30,              # Minuten
        "time": "08:00",             # für daily
        "days": [0, 1, 2, 3, 4, 5, 6],
        "autostart": True,
        "autostash": base.get("autostash", False),
        "post_cmd": base.get("post_cmd", ""),
        "last_status": "idle",
        "last_msg": "Noch nicht geprüft",
        "last_check": 0,
        "commit": base.get("commit", ""),
    }
    tile.update(overrides)
    return tile


TILE_EXPORT_KEYS = ("name", "path", "remote", "color", "mode", "interval", "time", "days",
                    "autostart", "autostash", "post_cmd")


def parse_time(text):
    m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*", text or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return int(m.group(1)), int(m.group(2))


def interval_label(minutes):
    for k, v in INTERVALS.items():
        if v == minutes:
            return k
    return f"{minutes} Min"


def days_label(days):
    days = sorted(set(days))
    if len(days) == 7 or not days:
        return "Täglich"
    if days == [0, 1, 2, 3, 4]:
        return "Mo–Fr"
    if days == [5, 6]:
        return "Sa + So"
    return ", ".join(DAYS[d] for d in days)


def schedule_text(t):
    if t["mode"] == "interval":
        return f"⏱  Alle {interval_label(t['interval'])}"
    if t["mode"] == "daily":
        return f"🕗  {days_label(t['days'])} um {t['time']}"
    return "⏻  Bei Windows-Anmeldung"


def compute_next(t, now, first=False):
    """Nächster geplanter Lauf (Unix-Zeit) oder None. first=True beim App-Start (holt Verpasstes nach)."""
    last = t.get("last_check") or 0
    mode = t.get("mode")
    if mode == "interval":
        if not last:
            return now + 5
        due = last + t.get("interval", 30) * 60
        return max(due, now + 5) if first else due
    if mode == "daily":
        hm = parse_time(t.get("time")) or (8, 0)
        days = set(t.get("days") or range(7))
        today = datetime.date.today()
        def slot(d):
            return datetime.datetime.combine(d, datetime.time(*hm)).timestamp()
        if first:  # verpassten Termin der letzten 24 h nachholen
            for i in range(8):
                d = today - datetime.timedelta(days=i)
                if d.weekday() in days and slot(d) <= now:
                    if last < slot(d) and now - slot(d) < 86400:
                        return now + 5
                    break
        for i in range(8):
            d = today + datetime.timedelta(days=i)
            if d.weekday() in days and slot(d) > now:
                return slot(d)
        return None
    if mode == "startup":
        return now + 5 if first else None
    return None


def update_repo(repo, log):
    path = repo["path"]
    res = {"status": "ok", "msg": "", "pulled": 0, "branch": "", "commit": ""}
    if not os.path.isdir(path):
        res.update(status="error", msg="Ordner existiert nicht mehr")
        return res

    code, branch, err = git(path, "rev-parse", "--abbrev-ref", "HEAD")
    if code != 0:
        res.update(status="error", msg=last_line(err, "Kein Git-Repository"))
        return res
    res["branch"] = branch
    if branch == "HEAD":
        res.update(status="detached", msg="Detached HEAD – übersprungen")
        return res

    code, _, err = git(path, "fetch", "--prune", "--quiet")
    if code != 0:
        res.update(status="error", msg="Fetch fehlgeschlagen: " + last_line(err, "unbekannter Fehler"))
        return res

    code, _, _ = git(path, "rev-parse", "--abbrev-ref", "@{u}")
    if code != 0:
        res.update(status="noupstream", msg="Kein Upstream-Branch gesetzt")
        return res

    _, counts, _ = git(path, "rev-list", "--left-right", "--count", "HEAD...@{u}")
    try:
        ahead, behind = (int(x) for x in counts.split())
    except ValueError:
        ahead, behind = 0, 0

    if behind == 0:
        res["msg"] = "Aktuell" + (f" · {ahead} lokale Commit(s) voraus" if ahead else "")
    elif ahead > 0:
        res.update(status="diverged", msg=f"Verzweigt: {behind} neu, {ahead} lokal – bitte manuell mergen")
    else:
        _, dirty, _ = git(path, "status", "--porcelain", "--untracked-files=no")
        if dirty and not repo.get("autostash"):
            res.update(status="dirty", msg=f"{behind} neue Commit(s), aber lokale Änderungen – übersprungen")
        else:
            args = ["pull", "--ff-only", "--quiet"] + (["--autostash"] if repo.get("autostash") else [])
            code, _, err = git(path, *args, timeout=600)
            if code != 0:
                res.update(status="error", msg="Pull fehlgeschlagen: " + last_line(err, "unbekannter Fehler"))
            else:
                res.update(status="updated", pulled=behind, msg=f"{behind} neue Commit(s) geholt")
                cmd = (repo.get("post_cmd") or "").strip()
                if cmd:
                    log(f"{repo['name']}: führe aus → {cmd}", "info")
                    try:
                        r = subprocess.run(cmd, cwd=path, shell=True, capture_output=True, text=True,
                                           encoding="utf-8", errors="replace", timeout=1800,
                                           creationflags=NO_WINDOW)
                        tag = "ok" if r.returncode == 0 else "err"
                        log(f"{repo['name']}: Befehl beendet (Code {r.returncode}) "
                            + last_line(r.stderr if r.returncode else r.stdout, ""), tag)
                    except Exception as e:  # noqa: BLE001
                        log(f"{repo['name']}: Befehl fehlgeschlagen – {e}", "err")

    _, commit, _ = git(path, "log", "-1", "--format=%h · %s · %an, %cr")
    res["commit"] = commit
    return res


def find_repos(root, max_depth=4):
    found = []
    skip = {"node_modules", "venv", "__pycache__", "dist", "build", "AppData"}
    root = os.path.normpath(root)
    base = root.count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root):
        if ".git" in dirnames or ".git" in filenames:
            found.append(dirpath)
            dirnames[:] = []
            continue
        if dirpath.count(os.sep) - base >= max_depth:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith(".")]
    return found


def ago(ts):
    if not ts:
        return "nie geprüft"
    s = int(time.time() - ts)
    if s < 60:
        return "gerade eben"
    if s < 3600:
        return f"vor {s // 60} Min"
    if s < 86400:
        return f"vor {s // 3600} Std"
    return f"vor {s // 86400} Tag(en)"


# --------------------------------------------------------------------------- autostart

def autostart_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    pyw = sys.executable.replace("python.exe", "pythonw.exe")
    return f'"{pyw}" "{os.path.abspath(__file__)}" --minimized'


def autostart_value():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, APP_NAME)[0]
    except OSError:
        return None


def set_autostart(enabled):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass


# --------------------------------------------------------------------------- Windows-Aufgaben (.bat + Aufgabenplanung)
#
# Jede Kachel im Autostart bekommt ein eigenes .bat-Skript und eine Windows-Aufgabe
# unter "\RepoPilot\" in der Aufgabenplanung. Windows führt das Skript nach Plan aus –
# RepoPilot selbst muss dafür NICHT laufen. Das Skript schreibt sein Ergebnis in
# %APPDATA%\RepoPilot\status\<id>.txt und ins activity.log, damit die App es anzeigen kann.

TASK_DIR = os.path.join(CONFIG_DIR, "tasks")
STATUS_DIR = os.path.join(CONFIG_DIR, "status")
TASK_FOLDER = "RepoPilot"
DAYS_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def task_name(t):
    safe = re.sub(r"[^A-Za-z0-9 _.-]", "_", t.get("name") or "Kachel").strip()[:40] or "Kachel"
    return f"{TASK_FOLDER}\\{safe}_{t['id']}"


def bat_path(t):
    return os.path.join(TASK_DIR, f"{t['id']}.bat")


def status_path(t):
    return os.path.join(STATUS_DIR, f"{t['id']}.txt")


def run_cmd(args, timeout=60):
    try:
        r = subprocess.run(args, capture_output=True, text=True, encoding="oem", errors="replace",
                           timeout=timeout, creationflags=NO_WINDOW)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)


def bat_text(t):
    git_exe = shutil.which("git")
    name = re.sub(r'[&|<>^%!"()]', "_", t.get("name") or "Kachel")
    repo = t["path"].replace("%", "%%")
    stash = " --autostash" if t.get("autostash") else ""
    post = (t.get("post_cmd") or "").strip()
    L = [
        "@echo off",
        f"rem RepoPilot – automatisch erzeugt fuer die Kachel \"{name}\".",
        f"rem Plan: {schedule_text(t)}",
        "rem Aenderungen bitte in RepoPilot machen, diese Datei wird beim Speichern ueberschrieben.",
        "chcp 65001 >nul",
        "setlocal",
        f'set "NAME={name}"',
        f'set "REPO={repo}"',
        f'set "RP={CONFIG_DIR.replace("%", "%%")}"',
        f'set "STATUS=%RP%\\status\\{t["id"]}.txt"',
        'set "LOG=%RP%\\activity.log"',
        'set "GIT_TERMINAL_PROMPT=0"',
        'set "GCM_INTERACTIVE=never"',
    ]
    if git_exe:
        L.append(f'set "PATH={os.path.dirname(git_exe)};%PATH%"')
    L += [
        'if not exist "%RP%\\status" mkdir "%RP%\\status"',
        "",
        'cd /d "%REPO%" 2>nul || (call :done error "Ordner existiert nicht mehr" & exit /b 1)',
        'git fetch --prune --quiet 2>nul || (call :done error "Fetch fehlgeschlagen - Netzwerk oder Zugang pruefen" & exit /b 1)',
        "",
        'set "AHEAD=" & set "BEHIND="',
        "for /f \"tokens=1,2\" %%a in ('git rev-list --left-right --count HEAD...@{u} 2^>nul') do (set \"AHEAD=%%a\" & set \"BEHIND=%%b\")",
        'if not defined BEHIND (call :done noupstream "Kein Upstream-Branch gesetzt" & exit /b 0)',
        'if "%BEHIND%"=="0" if "%AHEAD%"=="0" (call :done ok "Aktuell" & exit /b 0)',
        'if "%BEHIND%"=="0" (call :done ok "Aktuell · %AHEAD% lokale Commits voraus" & exit /b 0)',
        'if not "%AHEAD%"=="0" (call :done diverged "Verzweigt: %BEHIND% neu, %AHEAD% lokal - bitte manuell mergen" & exit /b 0)',
    ]
    if not t.get("autostash"):
        L += [
            'set "DIRTY="',
            "for /f %%a in ('git status --porcelain --untracked-files^=no') do set \"DIRTY=1\"",
            'if defined DIRTY (call :done dirty "%BEHIND% neue Commits, aber lokale Änderungen - übersprungen" & exit /b 0)',
        ]
    L += [
        f'git pull --ff-only --quiet{stash} 2>nul || (call :done error "Pull fehlgeschlagen" & exit /b 1)',
    ]
    if post:
        L += [
            "rem --- Nach-Update-Befehl ---",
            f"call {post}",
            'call :log info "Nach-Update-Befehl beendet, Code %ERRORLEVEL%"',
            'cd /d "%REPO%"',
        ]
    L += [
        'call :done updated "%BEHIND% neue Commits geholt"',
        "exit /b 0",
        "",
        ":done",
        '>"%STATUS%" echo %~1;%~2',
        'call :log %~1 "%~2"',
        "exit /b 0",
        "",
        ":log",
        '>>"%LOG%" echo %DATE% %TIME:~0,8%  [%~1]  %NAME%: %~2',
        "exit /b 0",
        "",
    ]
    return "\r\n".join(L)


def task_xml(t, enabled=True):
    esc = xml_escape
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}"
    now = datetime.datetime.now().replace(second=0, microsecond=0)

    def logon(delay):
        return (f"<LogonTrigger><Enabled>true</Enabled><UserId>{esc(user)}</UserId>"
                f"<Delay>{delay}</Delay></LogonTrigger>")

    if t["mode"] == "interval":
        start = (now + datetime.timedelta(minutes=1)).isoformat()
        triggers = (f"<TimeTrigger><Repetition><Interval>PT{int(t['interval'])}M</Interval>"
                    f"<StopAtDurationEnd>false</StopAtDurationEnd></Repetition>"
                    f"<StartBoundary>{start}</StartBoundary><Enabled>true</Enabled></TimeTrigger>"
                    + logon("PT1M"))
    elif t["mode"] == "daily":
        hh, mm = parse_time(t["time"]) or (8, 0)
        start = datetime.datetime.combine(datetime.date.today(), datetime.time(hh, mm)).isoformat()
        days = "".join(f"<{DAYS_EN[d]} />" for d in sorted(t["days"] or range(7)))
        triggers = (f"<CalendarTrigger><StartBoundary>{start}</StartBoundary><Enabled>true</Enabled>"
                    f"<ScheduleByWeek><DaysOfWeek>{days}</DaysOfWeek><WeeksInterval>1</WeeksInterval>"
                    f"</ScheduleByWeek></CalendarTrigger>")
    else:
        triggers = logon("PT30S")

    desc = f"RepoPilot-Kachel „{t['name']}“ – {schedule_text(t)}. Repo: {t['path']}"
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Author>RepoPilot</Author><Description>{esc(desc)}</Description></RegistrationInfo>
  <Triggers>{triggers}</Triggers>
  <Principals><Principal id="Author"><UserId>{esc(user)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>{"true" if enabled else "false"}</Enabled>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author"><Exec><Command>conhost.exe</Command><Arguments>--headless cmd.exe /c "{esc(bat_path(t))}"</Arguments></Exec></Actions>
</Task>
"""


def write_bat(t):
    os.makedirs(TASK_DIR, exist_ok=True)
    with open(bat_path(t), "w", encoding="utf-8", newline="") as f:
        f.write(bat_text(t))


def register_task(t, enabled=True):
    """Schreibt .bat + XML und trägt die Aufgabe ein. Gibt (taskname, fehler) zurück."""
    write_bat(t)
    xml_file = os.path.join(TASK_DIR, f"{t['id']}.xml")
    with open(xml_file, "w", encoding="utf-16") as f:
        f.write(task_xml(t, enabled))
    name = task_name(t)
    old = t.get("task")
    if old and old != name:
        run_cmd(["schtasks", "/Delete", "/TN", old, "/F"])
    code, out, err = run_cmd(["schtasks", "/Create", "/TN", name, "/XML", xml_file, "/F"])
    return (name, None) if code == 0 else (old or "", last_line(err or out, "schtasks-Fehler"))


def delete_task(t, remove_files=False):
    if t.get("task"):
        run_cmd(["schtasks", "/Delete", "/TN", t["task"], "/F"])
    if remove_files:
        for p in (bat_path(t), os.path.join(TASK_DIR, f"{t['id']}.xml"), status_path(t)):
            try:
                os.remove(p)
            except OSError:
                pass


def set_task_enabled(t, enabled):
    if t.get("task"):
        return run_cmd(["schtasks", "/Change", "/TN", t["task"], "/ENABLE" if enabled else "/DISABLE"])[0] == 0
    return False


def run_task_now(t):
    return run_cmd(["schtasks", "/Run", "/TN", t["task"]])[0] == 0 if t.get("task") else False


def query_tasks():
    """{kachel_id: {"state", "next" (datetime|None), "result"}} aller RepoPilot-Aufgaben."""
    ps = ("Get-ScheduledTask -TaskPath '\\" + TASK_FOLDER + "\\' -ErrorAction SilentlyContinue | ForEach-Object { "
          "$i = $_ | Get-ScheduledTaskInfo; $n = ''; if ($i.NextRunTime) { $n = $i.NextRunTime.ToString('s') }; "
          "'{0}|{1}|{2}|{3}' -f $_.TaskName, $_.State, $i.LastTaskResult, $n }")
    code, out, _ = run_cmd(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], timeout=60)
    if code != 0:
        return None
    info = {}
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) != 4 or "_" not in parts[0]:
            continue
        nxt = None
        try:
            nxt = datetime.datetime.fromisoformat(parts[3]) if parts[3] else None
        except ValueError:
            pass
        info[parts[0].rsplit("_", 1)[1]] = {"state": parts[1], "result": parts[2], "next": nxt}
    return info


def read_status(t):
    """Ergebnis des letzten Skript-Laufs: (status, msg, zeitpunkt) oder None."""
    p = status_path(t)
    try:
        mtime = os.path.getmtime(p)
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            raw = f.read().strip()
    except OSError:
        return None
    status, _, msg = raw.partition(";")
    return status.strip() or "ok", msg.strip(), mtime


# --------------------------------------------------------------------------- icon

def make_icon(size=256):
    grad = Image.new("RGBA", (size, size))
    gd = ImageDraw.Draw(grad)
    top, bottom = (124, 92, 255), (56, 189, 248)
    for y in range(size):
        t = y / (size - 1)
        gd.line([(0, y), (size, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=int(size * 0.23), fill=255)
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)

    import math
    d = ImageDraw.Draw(img)
    c = size / 2
    r = size * 0.27
    w = max(2, int(size * 0.085))
    d.arc([c - r, c - r, c + r, c + r], start=-45, end=215, fill="white", width=w)
    a = math.radians(215)
    px, py = c + r * math.cos(a), c + r * math.sin(a)
    tx, ty = -math.sin(a), math.cos(a)          # Tangente im Uhrzeigersinn
    nx, ny = math.cos(a), math.sin(a)           # Normale
    L = size * 0.14
    d.polygon([
        (px + tx * L * 1.1, py + ty * L * 1.1),
        (px + nx * L, py + ny * L),
        (px - nx * L, py - ny * L),
    ], fill="white")
    dot = size * 0.075
    d.ellipse([c - dot, c - dot, c + dot, c + dot], fill="white")
    return img


def ensure_icon_file():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    if not os.path.exists(ICON_PATH):
        make_icon().save(ICON_PATH, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return ICON_PATH


# --------------------------------------------------------------------------- single instance

def claim_single_instance():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    except (AttributeError, OSError):
        pass
    try:
        s.bind(("127.0.0.1", INSTANCE_PORT))
        s.listen(2)
        return s
    except OSError:
        s.close()
        try:
            with socket.create_connection(("127.0.0.1", INSTANCE_PORT), timeout=2) as c:
                c.sendall(b"show")
        except OSError:
            pass
        return None


# --------------------------------------------------------------------------- UI

def fmt_next(ts, now):
    left = int(ts - now)
    if left <= 0:
        return "gleich"
    if left < 3600:
        m, s = divmod(left, 60)
        return f"in {m:02d}:{s:02d}"
    dt = datetime.datetime.fromtimestamp(ts)
    if dt.date() == datetime.date.today():
        return f"heute {dt:%H:%M}"
    if dt.date() == datetime.date.today() + datetime.timedelta(days=1):
        return f"morgen {dt:%H:%M}"
    return f"{DAYS[dt.weekday()]} {dt:%H:%M}"


class TileCard(ctk.CTkFrame):
    def __init__(self, master, app, tile):
        super().__init__(master, corner_radius=16, fg_color=("#ffffff", "#1b1c24"),
                         border_width=1, border_color=("#e4e4ec", "#262833"))
        self.app, self.tile = app, tile
        self.grid_columnconfigure(0, weight=1)

        self.strip = ctk.CTkFrame(self, height=5, corner_radius=3)
        self.strip.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=1, column=0, sticky="ew", padx=16, pady=(10, 0))
        self.name = ctk.CTkLabel(head, text="", font=ctk.CTkFont(family="Segoe UI", size=17, weight="bold"))
        self.name.pack(side="left")
        self.dot = ctk.CTkLabel(head, text="●", font=ctk.CTkFont(size=18))
        self.dot.pack(side="right")

        self.repo = ctk.CTkLabel(self, text="", anchor="w", text_color=GRAY, font=ctk.CTkFont(size=12))
        self.repo.grid(row=2, column=0, sticky="ew", padx=16)

        self.sched = ctk.CTkLabel(self, text="", height=26, corner_radius=13,
                                  fg_color=("#f0f0f6", "#24252f"), font=ctk.CTkFont(family="Segoe UI", size=12))
        self.sched.grid(row=3, column=0, sticky="w", padx=14, pady=(10, 6))

        self.status = ctk.CTkLabel(self, text="", anchor="w", justify="left", wraplength=300,
                                   font=ctk.CTkFont(family="Segoe UI", size=13))
        self.status.grid(row=4, column=0, sticky="ew", padx=16)
        self.next = ctk.CTkLabel(self, text="", anchor="w", text_color=GRAY, font=ctk.CTkFont(size=12))
        self.next.grid(row=5, column=0, sticky="ew", padx=16, pady=(2, 8))

        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.grid(row=6, column=0, sticky="ew", padx=10, pady=(0, 12))
        self.auto = ctk.CTkSwitch(foot, text="In Windows", command=self.toggle, progress_color=ACCENT,
                                  font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"))
        self.auto.pack(side="left", padx=6)
        for txt, cmd in (("✕", self.remove), ("✎", self.edit), ("📄", self.show_bat), ("🌐", self.open_web),
                         ("📂", self.open_folder), ("⟳", self.run_now)):
            ctk.CTkButton(foot, text=txt, width=32, height=30, corner_radius=8, fg_color="transparent",
                          hover_color=("#ececf3", "#2a2c38"), text_color=("#333", "#ddd"),
                          font=ctk.CTkFont(size=14), command=cmd).pack(side="right", padx=1)
        self.refresh()

    def refresh(self):
        t = self.tile
        st = t.get("last_status", "idle")
        self.strip.configure(fg_color=t.get("color", ACCENT))
        self.name.configure(text=t.get("name") or "?")
        self.dot.configure(text_color=STATUS_COLORS.get(st, GRAY))
        self.repo.configure(text=f"{os.path.basename(t['path'])}  ·  ⑂ {t.get('branch') or '?'}  ·  {ago(t.get('last_check'))}")
        self.sched.configure(text=f"  {schedule_text(t)}  ")
        color = STATUS_COLORS.get(st) if st in ("updated", "dirty", "diverged", "error") else None
        self.status.configure(text=t.get("last_msg", ""), text_color=color or ("#222", "#e6e6ee"))
        (self.auto.select if t.get("autostart") else self.auto.deselect)()
        self.update_next()

    def update_next(self):
        t, app = self.tile, self.app
        warn = False
        if t["id"] in app.running:
            txt = "⟳  Wird gerade aktualisiert …"
        elif not t.get("autostart"):
            txt = "Nur manuell – nicht in Windows eingetragen"
        elif app.task_info is None:
            txt = "Windows-Aufgabe wird geprüft …"
        else:
            info = app.task_info.get(t["id"])
            if not info:
                txt, warn = "⚠  Windows-Aufgabe fehlt – wird neu angelegt …", True
            elif info["state"] == "Disabled":
                txt = "⏸  Windows-Aufgabe pausiert"
            elif info["next"]:
                txt = f"🪟  Windows-Aufgabe aktiv · nächster Lauf {fmt_next(info['next'].timestamp(), time.time())}"
            elif t["mode"] == "startup":
                txt = "🪟  Windows-Aufgabe aktiv · läuft bei der nächsten Anmeldung"
            else:
                txt = "🪟  Windows-Aufgabe aktiv"
        self.next.configure(text=txt, text_color=STATUS_COLORS["dirty"] if warn else GRAY)

    def set_checking(self):
        self.dot.configure(text_color=STATUS_COLORS["checking"])
        self.status.configure(text="Prüfe auf Updates …", text_color=STATUS_COLORS["checking"])
        self.update_next()

    def toggle(self):
        self.tile["autostart"] = bool(self.auto.get())
        self.app.tile_changed(self.tile)

    def run_now(self):
        self.app.run_tile(self.tile, manual=True)

    def show_bat(self):
        p = bat_path(self.tile)
        if not os.path.exists(p):
            write_bat(self.tile)
        subprocess.Popen(f'explorer /select,"{p}"')

    def edit(self):
        TileEditor(self.app, self.tile)

    def open_folder(self):
        if os.path.isdir(self.tile["path"]):
            os.startfile(self.tile["path"])

    def open_web(self):
        url = web_url(self.tile.get("remote", ""))
        if url:
            webbrowser.open(url)
        else:
            self.app.log(f"{self.tile['name']}: keine Web-URL für das Remote gefunden", "warn")

    def remove(self):
        if messagebox.askyesno(APP_NAME, f"Kachel „{self.tile['name']}“ löschen?\n\n"
                                         "Der Repo-Ordner auf der Festplatte bleibt unangetastet."):
            self.app.remove_tile(self.tile)


class TileEditor(ctk.CTkToplevel):
    """Kachel bauen / bearbeiten: Repo + wann es aktualisiert wird + Autostart."""

    def __init__(self, app, tile=None):
        super().__init__(app)
        self.app = app
        self.existing = tile
        self.t = dict(tile) if tile else new_tile()
        self.title("Kachel bearbeiten" if tile else "Neue Kachel bauen")
        self.geometry("600x720")
        self.minsize(560, 660)
        self.transient(app)
        self.configure(fg_color=("#f4f4f8", "#15161c"))
        self.after(250, lambda: self.iconbitmap(ICON_PATH))
        self.after(150, self._focus)

        body = ctk.CTkScrollableFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=8, pady=(8, 0))
        body.grid_columnconfigure(0, weight=1)
        r = 0

        def section(text):
            nonlocal r
            ctk.CTkLabel(body, text=text, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold")
                         ).grid(row=r, column=0, sticky="ew", padx=16, pady=(16, 4))
            r += 1

        ctk.CTkLabel(body, text="Kachel bearbeiten" if tile else "Neue Kachel bauen", anchor="w",
                     font=ctk.CTkFont(family="Segoe UI", size=22, weight="bold")
                     ).grid(row=r, column=0, sticky="ew", padx=16, pady=(8, 0))
        r += 1

        # 1. Repo
        section("1   Repo")
        rf = ctk.CTkFrame(body, fg_color="transparent")
        rf.grid(row=r, column=0, sticky="ew", padx=16)
        rf.grid_columnconfigure(0, weight=1)
        r += 1
        self.path = ctk.CTkEntry(rf, placeholder_text="Ordner eines Git-Repos …", height=36)
        if self.t["path"]:
            self.path.insert(0, self.t["path"])
        self.path.grid(row=0, column=0, sticky="ew")
        self.path.bind("<FocusOut>", lambda e: self._update_hint())
        btn_style = dict(height=36, fg_color=("#e4e4ee", "#2a2c38"), hover_color=("#d8d8e4", "#343645"),
                         text_color=("#222", "#e6e6ee"))
        ctk.CTkButton(rf, text="Ordner …", width=90, command=self._pick_folder, **btn_style
                      ).grid(row=0, column=1, padx=(6, 0))
        ctk.CTkButton(rf, text="Klonen …", width=90, command=self._clone, **btn_style
                      ).grid(row=0, column=2, padx=(6, 0))
        self.repo_hint = ctk.CTkLabel(body, text="", anchor="w", text_color=GRAY, font=ctk.CTkFont(size=11))
        self.repo_hint.grid(row=r, column=0, sticky="ew", padx=18)
        r += 1

        section("Name der Kachel")
        self.name = ctk.CTkEntry(body, placeholder_text="z. B. Mein Bot", height=36)
        if self.t["name"]:
            self.name.insert(0, self.t["name"])
        self.name.grid(row=r, column=0, sticky="ew", padx=16)
        r += 1

        # 2. Wann
        section("2   Wann soll aktualisiert werden?")
        self.mode = ctk.CTkSegmentedButton(body, values=list(MODES.values()), command=self._mode_changed,
                                           selected_color=ACCENT, selected_hover_color=ACCENT_HOVER, height=34)
        self.mode.set(MODES[self.t["mode"]])
        self.mode.grid(row=r, column=0, sticky="ew", padx=16)
        r += 1
        self.mode_box = ctk.CTkFrame(body, corner_radius=12, fg_color=("#ffffff", "#1b1c24"))
        self.mode_box.grid(row=r, column=0, sticky="ew", padx=16, pady=(8, 0))
        r += 1

        self.f_interval = ctk.CTkFrame(self.mode_box, fg_color="transparent")
        ctk.CTkLabel(self.f_interval, text="Alle").pack(side="left", padx=(14, 8), pady=14)
        self.interval = ctk.CTkOptionMenu(self.f_interval, values=list(INTERVALS), width=110,
                                          button_color=ACCENT, button_hover_color=ACCENT_HOVER)
        self.interval.set(interval_label(self.t["interval"]) if self.t["interval"] in INTERVALS.values() else "30 Min")
        self.interval.pack(side="left")
        ctk.CTkLabel(self.f_interval, text="nach neuen Commits schauen", text_color=GRAY).pack(side="left", padx=8)

        self.f_daily = ctk.CTkFrame(self.mode_box, fg_color="transparent")
        tr = ctk.CTkFrame(self.f_daily, fg_color="transparent")
        tr.pack(fill="x", padx=14, pady=(14, 8))
        ctk.CTkLabel(tr, text="Um").pack(side="left", padx=(0, 8))
        self.time = ctk.CTkEntry(tr, width=80, justify="center")
        self.time.insert(0, self.t["time"])
        self.time.pack(side="left")
        ctk.CTkLabel(tr, text="Uhr  (verpasste Termine werden beim Start nachgeholt)", text_color=GRAY,
                     font=ctk.CTkFont(size=11)).pack(side="left", padx=8)
        dr = ctk.CTkFrame(self.f_daily, fg_color="transparent")
        dr.pack(fill="x", padx=14, pady=(0, 14))
        self.days = set(self.t["days"])
        self.day_btns = []
        for i, d in enumerate(DAYS):
            b = ctk.CTkButton(dr, text=d, width=46, height=32, corner_radius=16,
                              command=lambda i=i: self._toggle_day(i))
            b.pack(side="left", padx=2)
            self.day_btns.append(b)
        self._paint_days()

        self.f_startup = ctk.CTkFrame(self.mode_box, fg_color="transparent")
        ctk.CTkLabel(self.f_startup, justify="left", anchor="w", text_color=GRAY,
                     text="Wird einmal aktualisiert, sobald du dich bei Windows anmeldest\n(ca. 30 Sekunden danach)."
                     ).pack(fill="x", padx=14, pady=14)
        self._mode_changed(MODES[self.t["mode"]])

        # 3. Extras
        section("3   Extras")
        self.post = ctk.CTkEntry(body, height=36, placeholder_text="Nach Update ausführen, z. B.  npm install")
        if self.t["post_cmd"]:
            self.post.insert(0, self.t["post_cmd"])
        self.post.grid(row=r, column=0, sticky="ew", padx=16)
        r += 1
        self.stash = ctk.CTkSwitch(body, text="Autostash – lokale Änderungen parken & wiederherstellen",
                                   progress_color=ACCENT)
        (self.stash.select if self.t["autostash"] else self.stash.deselect)()
        self.stash.grid(row=r, column=0, sticky="w", padx=16, pady=(10, 0))
        r += 1

        cf = ctk.CTkFrame(body, fg_color="transparent")
        cf.grid(row=r, column=0, sticky="w", padx=16, pady=(12, 0))
        r += 1
        ctk.CTkLabel(cf, text="Farbe").pack(side="left", padx=(0, 10))
        self.color = self.t["color"]
        self.color_btns = {}
        for c in TILE_COLORS:
            b = ctk.CTkButton(cf, text="", width=26, height=26, corner_radius=13, fg_color=c, hover_color=c,
                              border_width=0, command=lambda c=c: self._pick_color(c))
            b.pack(side="left", padx=3)
            self.color_btns[c] = b
        self._pick_color(self.color)

        # 4. Autostart
        auto_box = ctk.CTkFrame(body, corner_radius=12, fg_color=("#ecebff", "#221d3d"),
                                border_width=1, border_color=("#d6d0ff", "#3a3170"))
        auto_box.grid(row=r, column=0, sticky="ew", padx=16, pady=(20, 10))
        r += 1
        self.autostart = ctk.CTkSwitch(auto_box, text="In Windows eintragen (Aufgabenplanung)", progress_color=ACCENT,
                                       font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"))
        (self.autostart.select if self.t["autostart"] else self.autostart.deselect)()
        self.autostart.pack(anchor="w", padx=14, pady=(12, 2))
        ctk.CTkLabel(auto_box, justify="left", anchor="w", text_color=("#5b45e0", "#b9a8ff"),
                     font=ctk.CTkFont(size=11),
                     text="Erzeugt ein .bat-Skript und eine Windows-Aufgabe. Windows aktualisiert das Repo\n"
                          "dann selbst nach Plan – RepoPilot muss dafür nicht laufen. Aus = nur manuell per ⟳."
                     ).pack(anchor="w", padx=14, pady=(0, 12))

        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.pack(fill="x", padx=24, pady=16)
        ctk.CTkButton(foot, text="Speichern", width=140, height=38, fg_color=ACCENT, hover_color=ACCENT_HOVER,
                      font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"), command=self.save
                      ).pack(side="right")
        ctk.CTkButton(foot, text="Abbrechen", width=110, height=38, fg_color="transparent", border_width=1,
                      text_color=("#333", "#ddd"), command=self.destroy).pack(side="right", padx=8)
        self._update_hint()

    # -- helpers
    def _focus(self):
        self.lift()
        self.focus_force()
        try:
            self.grab_set()
        except Exception:  # noqa: BLE001
            pass

    def _mode_changed(self, label):
        for f in (self.f_interval, self.f_daily, self.f_startup):
            f.pack_forget()
        key = next(k for k, v in MODES.items() if v == label)
        {"interval": self.f_interval, "daily": self.f_daily, "startup": self.f_startup}[key].pack(fill="x")

    def _toggle_day(self, i):
        self.days ^= {i}
        self._paint_days()

    def _paint_days(self):
        for i, b in enumerate(self.day_btns):
            on = i in self.days
            b.configure(fg_color=ACCENT if on else ("#e4e4ee", "#2a2c38"),
                        hover_color=ACCENT_HOVER if on else ("#d8d8e4", "#343645"),
                        text_color="#ffffff" if on else ("#333", "#bbb"))

    def _pick_color(self, c):
        self.color = c
        for col, b in self.color_btns.items():
            b.configure(border_width=3 if col == c else 0, border_color=("#222", "#ffffff"))

    def _set_path(self, path):
        self.path.delete(0, "end")
        self.path.insert(0, path)
        if not self.name.get().strip():
            self.name.insert(0, os.path.basename(os.path.normpath(path)))
        self._update_hint()

    def _update_hint(self):
        p = self.path.get().strip()
        if not p:
            self.repo_hint.configure(text="Wähle einen vorhandenen Repo-Ordner oder klone eins per URL.",
                                     text_color=GRAY)
            return
        info = inspect_repo(p) if os.path.isdir(p) else None
        if info:
            self.repo_hint.configure(text=f"✓ Git-Repo · Branch {info['branch']} · {info['remote'] or 'kein Remote'}",
                                     text_color=STATUS_COLORS["ok"])
        else:
            self.repo_hint.configure(text="✗ Kein Git-Repository", text_color=STATUS_COLORS["error"])

    def _pick_folder(self):
        p = filedialog.askdirectory(parent=self, title="Git-Repository auswählen")
        if p:
            self._set_path(os.path.normpath(p))

    def _clone(self):
        dlg = ctk.CTkInputDialog(title="Repo klonen", text="GitHub-URL (https://github.com/user/repo):",
                                 button_fg_color=ACCENT, button_hover_color=ACCENT_HOVER)
        url = (dlg.get_input() or "").strip()
        if not url:
            return
        root = filedialog.askdirectory(parent=self, title="Wohin klonen?",
                                       initialdir=self.app.cfg.get("clone_dir") or None)
        if not root:
            return
        self.app.cfg["clone_dir"] = root
        name = url.rstrip("/").split("/")[-1].split(":")[-1]
        name = name[:-4] if name.endswith(".git") else name
        dest = os.path.normpath(os.path.join(root, name))
        if os.path.exists(dest):
            if inspect_repo(dest):
                self._set_path(dest)
            else:
                messagebox.showwarning(APP_NAME, f"„{dest}“ existiert bereits.", parent=self)
            return
        self.repo_hint.configure(text=f"Klone {url} …", text_color=STATUS_COLORS["checking"])
        self.app.log(f"Klone {url} → {dest} …", "info")

        def work():
            code, _, err = git(root, "clone", url, dest, timeout=1800)

            def done():
                if code == 0:
                    self.app.log(f"Geklont: {url}", "ok")
                    if self.winfo_exists():
                        self._set_path(dest)
                else:
                    msg = last_line(err, "unbekannter Fehler")
                    self.app.log(f"Klonen fehlgeschlagen: {msg}", "err")
                    if self.winfo_exists():
                        self.repo_hint.configure(text=f"✗ {msg}", text_color=STATUS_COLORS["error"])
            self.app.q.put(("call", done))
        threading.Thread(target=work, daemon=True).start()

    def save(self):
        p = self.path.get().strip()
        info = inspect_repo(p) if p and os.path.isdir(p) else None
        if not info:
            messagebox.showwarning(APP_NAME, "Bitte einen gültigen Git-Repo-Ordner wählen.", parent=self)
            return
        mode = next(k for k, v in MODES.items() if v == self.mode.get())
        if mode == "daily":
            hm = parse_time(self.time.get())
            if not hm:
                messagebox.showwarning(APP_NAME, "Uhrzeit bitte als HH:MM angeben, z. B. 08:00.", parent=self)
                return
            if not self.days:
                messagebox.showwarning(APP_NAME, "Bitte mindestens einen Wochentag wählen.", parent=self)
                return
            self.t["time"] = f"{hm[0]:02d}:{hm[1]:02d}"
            self.t["days"] = sorted(self.days)
        if mode == "interval":
            self.t["interval"] = INTERVALS[self.interval.get()]
        if not self.existing or os.path.normcase(self.existing["path"]) != os.path.normcase(info["path"]):
            self.t.update(last_status="idle", last_msg="Noch nicht geprüft", last_check=0, commit="")
        self.t.update(path=info["path"], remote=info["remote"], branch=info["branch"],
                      name=self.name.get().strip() or info["name"], mode=mode, color=self.color,
                      post_cmd=self.post.get().strip(), autostash=bool(self.stash.get()),
                      autostart=bool(self.autostart.get()))
        if self.existing:
            self.existing.update(self.t)
            self.app.tile_changed(self.existing, rerender=True)
        else:
            self.app.add_tiles([self.t])
        self.destroy()


class App(ctk.CTk):
    def __init__(self, server_socket, start_minimized=False):
        super().__init__()
        self.cfg = load_config()
        self.q = queue.Queue()
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.task_pool = ThreadPoolExecutor(max_workers=1)   # schtasks-Aufrufe nacheinander
        self.running = {}                                    # id -> Startzeit
        self.task_info = None                                # Antwort der Aufgabenplanung
        self.cards = {}
        self.cols = 0
        self.tray = None
        self.server = server_socket
        self._ticks = 0

        ctk.set_appearance_mode("dark")
        self.title(APP_NAME)
        self.geometry("1180x760")
        self.minsize(860, 600)
        self.configure(fg_color=("#f4f4f8", "#121318"))
        self.iconbitmap(ensure_icon_file())

        self._build()
        self.render_tiles()
        self._migrate_run_key()
        for t in self.cfg["tiles"]:
            if t["autostart"]:
                try:
                    write_bat(t)   # Skripte immer auf aktuellem Stand halten
                except OSError:
                    pass
        self.refresh_tasks(repair=True)
        self._start_tray()
        self._start_instance_listener()

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(150, self._poll)
        self.after(1000, self._tick)

        n_auto = sum(1 for t in self.cfg["tiles"] if t["autostart"])
        self.log(f"{APP_NAME} {APP_VERSION} gestartet – {len(self.cfg['tiles'])} Kachel(n), "
                 f"{n_auto} als Windows-Aufgabe", "info")
        if git(None, "--version", timeout=10)[0] != 0:
            self.log("Git wurde nicht gefunden! Bitte Git für Windows installieren: https://git-scm.com", "err")
        if start_minimized and self.tray:
            self.withdraw()

    # ------------------------------------------------------------------ layout
    def _build(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        side = ctk.CTkFrame(self, width=260, corner_radius=0, fg_color=("#ffffff", "#17181f"))
        side.grid(row=0, column=0, sticky="nsw")
        side.grid_propagate(False)
        side.grid_columnconfigure(0, weight=1)

        logo = ctk.CTkImage(light_image=make_icon(96), dark_image=make_icon(96), size=(40, 40))
        brand = ctk.CTkFrame(side, fg_color="transparent")
        brand.grid(row=0, column=0, padx=20, pady=(24, 4), sticky="w")
        ctk.CTkLabel(brand, image=logo, text="").pack(side="left")
        tb = ctk.CTkFrame(brand, fg_color="transparent")
        tb.pack(side="left", padx=12)
        ctk.CTkLabel(tb, text=APP_NAME, font=ctk.CTkFont(family="Segoe UI", size=22, weight="bold")).pack(anchor="w")
        ctk.CTkLabel(tb, text="Repos auf Autopilot", text_color=GRAY, font=ctk.CTkFont(size=12)).pack(anchor="w")

        self.stats = ctk.CTkLabel(side, text="", text_color=GRAY, font=ctk.CTkFont(size=12), anchor="w", justify="left")
        self.stats.grid(row=1, column=0, padx=22, pady=(10, 14), sticky="w")

        ctk.CTkButton(side, text="＋   Neue Kachel bauen", height=44, corner_radius=10,
                      fg_color=ACCENT, hover_color=ACCENT_HOVER,
                      font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
                      command=lambda: TileEditor(self)).grid(row=2, column=0, padx=18, pady=(0, 10), sticky="ew")

        def side_btn(row, text, cmd):
            b = ctk.CTkButton(side, text=text, height=36, corner_radius=10, anchor="w",
                              fg_color=("#f0f0f6", "#22232d"), hover_color=("#e4e4ee", "#2c2e3a"),
                              text_color=("#222", "#e6e6ee"), font=ctk.CTkFont(family="Segoe UI", size=13),
                              command=cmd)
            b.grid(row=row, column=0, padx=18, pady=3, sticky="ew")
            return b

        self.btn_all = side_btn(3, "⟳   Alle jetzt updaten", lambda: self.run_all(manual=True))
        side_btn(4, "⌕   Ordner scannen", self.scan_dialog)
        side_btn(5, "⇩   Kacheln exportieren", self.export_tiles)
        side_btn(6, "⇪   Kacheln importieren", self.import_tiles)
        side_btn(7, "🪟   Aufgabenplanung öffnen", lambda: subprocess.Popen(["mmc.exe", "taskschd.msc"]))

        ctk.CTkLabel(side, text="EINSTELLUNGEN", text_color=GRAY, font=ctk.CTkFont(size=11, weight="bold"),
                     anchor="w").grid(row=8, column=0, padx=22, pady=(26, 6), sticky="w")

        def switch(row, text, initial, cmd):
            s = ctk.CTkSwitch(side, text=text, command=cmd, progress_color=ACCENT,
                              font=ctk.CTkFont(family="Segoe UI", size=13))
            (s.select if initial else s.deselect)()
            s.grid(row=row, column=0, padx=22, pady=6, sticky="w")
            return s

        self.sw_pause = switch(9, "Alle Aufgaben pausieren", self.cfg["paused"], self._toggle_pause)
        self.sw_tray = switch(10, "Beim Schließen in Tray", self.cfg["tray_on_close"], self._toggle_tray)
        self.sw_notify = switch(11, "Benachrichtigungen", self.cfg["notify"], self._toggle_notify)

        side.grid_rowconfigure(12, weight=1)
        ctk.CTkLabel(side, text=f"v{APP_VERSION}  ·  Konfig: %APPDATA%\\{APP_NAME}", text_color=GRAY,
                     font=ctk.CTkFont(size=10)).grid(row=13, column=0, padx=22, pady=14, sticky="sw")

        # main
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=1, sticky="nsew", padx=22, pady=(20, 16))
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(main, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(header, text="Deine Kacheln", font=ctk.CTkFont(family="Segoe UI", size=24, weight="bold")
                     ).pack(side="left")
        self.pill = ctk.CTkLabel(header, text="", height=28, corner_radius=14,
                                 font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"))
        self.pill.pack(side="right")

        self.grid_area = ctk.CTkScrollableFrame(main, fg_color="transparent")
        self.grid_area.grid(row=1, column=0, sticky="nsew")
        main.bind("<Configure>", lambda e: self.after_idle(self._relayout))

        ctk.CTkLabel(main, text="Aktivität", anchor="w", text_color=GRAY,
                     font=ctk.CTkFont(size=11, weight="bold")).grid(row=2, column=0, sticky="w", pady=(12, 4))
        self.logbox = ctk.CTkTextbox(main, height=120, corner_radius=12, font=ctk.CTkFont(family="Consolas", size=12),
                                     fg_color=("#ffffff", "#17181f"), border_width=1, border_color=("#e4e4ec", "#262833"))
        self.logbox.grid(row=3, column=0, sticky="ew")
        for tag, col in (("ok", "#22c55e"), ("err", "#ef4444"), ("warn", "#f59e0b"),
                         ("info", "#a5b4fc"), ("time", GRAY), ("up", "#38bdf8")):
            self.logbox.tag_config(tag, foreground=col)
        self.logbox.configure(state="disabled")

    # ------------------------------------------------------------------ tiles
    def render_tiles(self):
        for w in self.grid_area.winfo_children():
            w.destroy()
        self.cards = {}
        self.cols = 0
        if not self.cfg["tiles"]:
            box = ctk.CTkFrame(self.grid_area, corner_radius=16, fg_color=("#ffffff", "#1b1c24"))
            box.pack(fill="x", pady=40, padx=4)
            ctk.CTkLabel(box, text="🧩", font=ctk.CTkFont(size=44)).pack(pady=(30, 4))
            ctk.CTkLabel(box, text="Bau deine erste Kachel",
                         font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold")).pack()
            ctk.CTkLabel(box, text="Eine Kachel = ein Repo + wann es aktualisiert wird.\n"
                                   "Trag sie in Windows ein – dann läuft das Update als .bat über die Aufgabenplanung,\n"
                                   "ganz ohne dass RepoPilot offen sein muss.",
                         text_color=GRAY, justify="center").pack(pady=(6, 14))
            ctk.CTkButton(box, text="＋  Neue Kachel bauen", fg_color=ACCENT, hover_color=ACCENT_HOVER, height=38,
                          command=lambda: TileEditor(self)).pack(pady=(0, 30))
        else:
            for t in sorted(self.cfg["tiles"], key=lambda t: t.get("name", "").lower()):
                self.cards[t["id"]] = TileCard(self.grid_area, self, t)
            self._relayout(force=True)
        self._update_stats()

    def _relayout(self, force=False):
        if not self.cards:
            return
        width = self.grid_area.winfo_width()
        if width < 50:
            width = 900
        cols = max(1, min(4, width // 340))
        if cols == self.cols and not force:
            return
        self.cols = cols
        for c in range(4):
            self.grid_area.grid_columnconfigure(c, weight=1 if c < cols else 0, uniform="tiles" if c < cols else "")
        for i, card in enumerate(self.cards.values()):
            card.grid(row=i // cols, column=i % cols, sticky="nsew", padx=6, pady=6)

    def _update_stats(self):
        st = self.cfg["stats"]
        n = st["count"] if st.get("date") == datetime.date.today().isoformat() else 0
        tiles = self.cfg["tiles"]
        auto = sum(1 for t in tiles if t["autostart"])
        self.stats.configure(text=f"{len(tiles)} Kacheln · {auto} in Windows\n{n} Updates heute (aus der App)")
        if self.cfg["paused"]:
            self.pill.configure(text="  ⏸  Pausiert  ", fg_color=("#fff4e0", "#3a2a10"), text_color="#f59e0b")
        elif auto:
            self.pill.configure(text=f"  🪟  {auto} Windows-Aufgabe(n) aktiv  ", fg_color=("#e7f8ee", "#12301f"),
                                text_color="#22c55e")
        else:
            self.pill.configure(text="  Keine Windows-Aufgabe aktiv  ", fg_color=("#f0f0f6", "#24252f"), text_color=GRAY)

    def add_tiles(self, tiles):
        def key(t):
            return (os.path.normcase(t["path"]), t["mode"], t["interval"], t["time"])
        known = {key(t) for t in self.cfg["tiles"]}
        added = 0
        for t in tiles:
            if key(t) in known:
                self.log(f"Kachel für {t['name']} mit diesem Plan gibt es schon", "warn")
                continue
            known.add(key(t))
            self.cfg["tiles"].append(t)
            added += 1
            self.log(f"Kachel angelegt: {t['name']}  ·  {schedule_text(t)}", "ok")
            if t["autostart"]:
                self.sync_task(t)
        if added:
            self.save()
            self.render_tiles()
        return added

    def tile_changed(self, tile, rerender=False):
        self.save()
        self.sync_task(tile)
        if rerender:
            self.render_tiles()
        elif tile["id"] in self.cards:
            self.cards[tile["id"]].refresh()

    def remove_tile(self, tile):
        self.cfg["tiles"] = [t for t in self.cfg["tiles"] if t is not tile]
        snap = dict(tile)
        self.task_pool.submit(lambda: (delete_task(snap, remove_files=True),
                                       self.q.put(("call", lambda: self.refresh_tasks()))))
        self.save()
        self.render_tiles()
        self.log(f"Kachel gelöscht: {tile['name']}" + (" – Windows-Aufgabe und .bat entfernt" if snap.get("task") else ""),
                 "warn")

    # ------------------------------------------------------------------ Windows-Aufgaben
    def sync_task(self, tile):
        """Trägt die Kachel als .bat + Windows-Aufgabe ein bzw. entfernt sie wieder."""
        snap = dict(tile)
        paused = self.cfg["paused"]

        def job():
            if snap["autostart"]:
                name, err = register_task(snap, enabled=not paused)
            else:
                delete_task(snap)
                name, err = "", None

            def done():
                live = next((t for t in self.cfg["tiles"] if t["id"] == snap["id"]), None)
                if live is None:
                    return
                if err:
                    self.log(f"{live['name']}: Windows-Aufgabe konnte nicht angelegt werden – {err}", "err")
                else:
                    had = bool(live.get("task"))
                    live["task"] = name
                    self.save()
                    if snap["autostart"]:
                        self.log(f"{live['name']}: als Windows-Aufgabe eingetragen ({schedule_text(live).strip()}) "
                                 f"→ läuft jetzt auch ohne RepoPilot", "ok")
                    elif had:
                        self.log(f"{live['name']}: Windows-Aufgabe entfernt – nur noch manuell", "info")
                self.refresh_tasks()
            self.q.put(("call", done))
        self.task_pool.submit(job)

    def refresh_tasks(self, repair=False):
        def job():
            info = query_tasks()

            def done():
                if info is None:
                    return
                self.task_info = info
                if repair:
                    for t in self.cfg["tiles"]:
                        if t["autostart"] and t["id"] not in info:
                            self.log(f"{t['name']}: Windows-Aufgabe fehlt – wird neu angelegt", "warn")
                            self.sync_task(t)
                for c in self.cards.values():
                    c.update_next()
            self.q.put(("call", done))
        self.task_pool.submit(job)

    def _migrate_run_key(self):
        if autostart_value():
            try:
                set_autostart(False)
                self.log("Alter Autostart-Eintrag entfernt – Updates laufen jetzt über Windows-Aufgaben", "info")
            except OSError:
                pass

    def _check_status_files(self):
        """Ergebnisse der .bat-Läufe (von Windows ausgeführt) einsammeln."""
        for t in self.cfg["tiles"]:
            st = read_status(t)
            if not st or st[2] <= (t.get("last_check") or 0) + 0.5:
                continue
            status, msg, mtime = st
            self.running.pop(t["id"], None)
            t.update(last_status=status, last_msg=msg or status, last_check=mtime)
            _, commit, _ = git(t["path"], "log", "-1", "--format=%h · %s · %an, %cr", timeout=15)
            if commit:
                t["commit"] = commit
            tag = {"updated": "up", "ok": "ok", "error": "err", "dirty": "warn", "diverged": "warn"}.get(status, "info")
            self.log(f"🪟 {t['name']}: {msg}", tag, to_file=False)
            if status == "updated" and self.cfg["notify"] and self.tray:
                try:
                    self.tray.notify(msg, f"{t['name']} aktualisiert")
                except Exception:  # noqa: BLE001
                    pass
            self.save()
            if t["id"] in self.cards:
                self.cards[t["id"]].refresh()

    # ------------------------------------------------------------------ actions
    def scan_dialog(self):
        root = filedialog.askdirectory(title="Ordner nach Git-Repos durchsuchen")
        if not root:
            return
        self.log(f"Scanne {root} …", "info")

        def work():
            paths = find_repos(root)
            with ThreadPoolExecutor(max_workers=8) as ex:
                infos = [i for i in ex.map(inspect_repo, paths) if i]
            self.q.put(("call", lambda: self._scan_done(infos)))
        threading.Thread(target=work, daemon=True).start()

    def _scan_done(self, infos):
        known = {os.path.normcase(t["path"]) for t in self.cfg["tiles"]}
        infos = [i for i in infos if os.path.normcase(i["path"]) not in known]
        if not infos:
            self.log("Scan fertig: keine neuen Repos gefunden", "info")
            return
        auto = messagebox.askyesnocancel(
            APP_NAME, f"{len(infos)} neue Repo(s) gefunden:\n\n"
                      + "\n".join("• " + i["name"] for i in infos[:15])
                      + ("\n…" if len(infos) > 15 else "")
                      + "\n\nAls Kacheln anlegen (alle 30 Min) und direkt als Windows-Aufgabe eintragen?\n\n"
                        "Ja = als Windows-Aufgabe   ·   Nein = nur anlegen")
        if auto is None:
            return
        tiles = [new_tile(i, autostart=bool(auto), color=TILE_COLORS[n % len(TILE_COLORS)])
                 for n, i in enumerate(infos)]
        self.add_tiles(tiles)

    def export_tiles(self):
        if not self.cfg["tiles"]:
            self.log("Keine Kacheln zum Exportieren", "warn")
            return
        p = filedialog.asksaveasfilename(title="Kacheln exportieren", defaultextension=".json",
                                         initialfile="repopilot-kacheln.json", filetypes=[("JSON", "*.json")])
        if not p:
            return
        data = {"repopilot": APP_VERSION,
                "tiles": [{k: t[k] for k in TILE_EXPORT_KEYS} for t in self.cfg["tiles"]]}
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        self.log(f"{len(data['tiles'])} Kachel(n) exportiert → {p}", "ok")

    def import_tiles(self):
        p = filedialog.askopenfilename(title="Kacheln importieren", filetypes=[("JSON", "*.json")])
        if not p:
            return
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            raw = data["tiles"] if isinstance(data, dict) else data
            tiles = [new_tile({}, **{k: r[k] for k in TILE_EXPORT_KEYS if k in r}) for r in raw]
        except (OSError, ValueError, KeyError, TypeError) as e:
            messagebox.showerror(APP_NAME, f"Datei konnte nicht gelesen werden:\n{e}")
            return
        missing = [t["name"] for t in tiles if not os.path.isdir(t["path"])]
        n = self.add_tiles(tiles)
        self.log(f"{n} Kachel(n) importiert", "ok")
        if missing:
            self.log("Ordner fehlen auf diesem PC: " + ", ".join(missing), "warn")

    def _toggle_pause(self):
        paused = self.cfg["paused"] = bool(self.sw_pause.get())
        self.save()
        tiles = [dict(t) for t in self.cfg["tiles"] if t["autostart"] and t.get("task")]

        def job():
            for t in tiles:
                set_task_enabled(t, not paused)
            self.q.put(("call", lambda: self.refresh_tasks()))
        self.task_pool.submit(job)
        self.log(f"{len(tiles)} Windows-Aufgabe(n) " + ("pausiert" if paused else "wieder aktiv"), "info")

    def _toggle_tray(self):
        self.cfg["tray_on_close"] = bool(self.sw_tray.get())
        self.save()

    def _toggle_notify(self):
        self.cfg["notify"] = bool(self.sw_notify.get())
        self.save()

    def save(self):
        try:
            save_config(self.cfg)
        except OSError as e:
            self.log(f"Konfig konnte nicht gespeichert werden: {e}", "err")
        self._update_stats()

    # ------------------------------------------------------------------ updating
    def run_all(self, manual=False):
        for t in self.cfg["tiles"]:
            if manual or t["autostart"]:
                self.run_tile(t, manual=manual)

    def run_tile(self, tile, manual=False):
        if tile["id"] in self.running:
            return
        self.running[tile["id"]] = time.time()
        card = self.cards.get(tile["id"])
        if card:
            card.set_checking()
        snapshot = dict(tile)
        if tile["autostart"] and tile.get("task"):
            # über die echte Windows-Aufgabe laufen lassen – testet gleich die .bat mit
            def run_task():
                if not run_task_now(snapshot):
                    self.q.put(("result", snapshot["id"], {"status": "error", "pulled": 0, "branch": "", "commit": "",
                                                           "msg": "Windows-Aufgabe konnte nicht gestartet werden"}))
            self.task_pool.submit(run_task)
            return

        def job():
            try:
                res = update_repo(snapshot, lambda m, t="info": self.q.put(("log", m, t)))
            except Exception as e:  # noqa: BLE001
                res = {"status": "error", "msg": str(e), "pulled": 0, "branch": "", "commit": ""}
            self.q.put(("result", snapshot["id"], res))
        self.pool.submit(job)

    def _on_result(self, tid, res):
        self.running.pop(tid, None)
        tile = next((t for t in self.cfg["tiles"] if t["id"] == tid), None)
        if not tile:
            return
        now = time.time()
        tile.update(last_status=res["status"], last_msg=res["msg"], last_check=now)
        if res.get("branch"):
            tile["branch"] = res["branch"]
        if res.get("commit"):
            tile["commit"] = res["commit"]
        tag = {"updated": "up", "ok": "ok", "error": "err", "dirty": "warn", "diverged": "warn"}.get(res["status"], "info")
        self.log(f"{tile['name']}: {res['msg']}", tag)
        if res["status"] == "updated":
            today = datetime.date.today().isoformat()
            st = self.cfg["stats"]
            if st.get("date") != today:
                st.update(date=today, count=0)
            st["count"] += 1
            if self.cfg["notify"] and self.tray:
                try:
                    self.tray.notify(res["msg"], f"{tile['name']} aktualisiert")
                except Exception:  # noqa: BLE001
                    pass
        self.save()
        card = self.cards.get(tid)
        if card:
            card.refresh()

    # ------------------------------------------------------------------ event loop
    def _poll(self):
        try:
            while True:
                ev = self.q.get_nowait()
                kind = ev[0]
                if kind == "log":
                    self.log(ev[1], ev[2])
                elif kind == "result":
                    self._on_result(ev[1], ev[2])
                elif kind == "call":
                    ev[1]()
                elif kind == "show":
                    self.show()
                elif kind == "run":
                    self.run_all(manual=True)
                elif kind == "quit":
                    self.quit_app()
                    return
        except queue.Empty:
            pass
        self.after(150, self._poll)

    def _tick(self):
        self._ticks += 1
        now = time.time()
        for tid, started in list(self.running.items()):
            if now - started > 900:          # Skript hat sich nie gemeldet
                self.running.pop(tid, None)
        if self._ticks % 2 == 0:
            self._check_status_files()
        if self._ticks % 60 == 0:
            self.refresh_tasks()
        self.btn_all.configure(text="⟳   Läuft …" if self.running else "⟳   Alle jetzt updaten")
        for card in self.cards.values():
            card.update_next()
        if self._ticks % 30 == 0:
            for card in self.cards.values():
                card.refresh()
        self.after(1000, self._tick)

    def log(self, msg, tag="info", to_file=True):
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.logbox.configure(state="normal")
        self.logbox.insert("end", stamp + "  ", "time")
        self.logbox.insert("end", msg + "\n", tag)
        lines = int(self.logbox.index("end-1c").split(".")[0])
        if lines > 500:
            self.logbox.delete("1.0", f"{lines - 500}.0")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")
        if not to_file:
            return
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 1_000_000:
                os.replace(LOG_PATH, LOG_PATH + ".old")
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  [{tag}]  {msg}\n")
        except OSError:
            pass

    # ------------------------------------------------------------------ tray / window
    def _start_tray(self):
        try:
            menu = pystray.Menu(
                pystray.MenuItem("RepoPilot öffnen", lambda: self.q.put(("show",)), default=True),
                pystray.MenuItem("Alle jetzt updaten", lambda: self.q.put(("run",))),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Beenden", lambda: self.q.put(("quit",))),
            )
            self.tray = pystray.Icon(APP_NAME, make_icon(64), APP_NAME, menu)
            self.tray.run_detached()
        except Exception as e:  # noqa: BLE001
            self.tray = None
            self.log(f"Tray-Icon nicht verfügbar: {e}", "warn")

    def _start_instance_listener(self):
        if not self.server:
            return

        def serve():
            while True:
                try:
                    conn, _ = self.server.accept()
                except OSError:
                    return
                with conn:
                    try:
                        if conn.recv(16) == b"show":
                            self.q.put(("show",))
                    except OSError:
                        pass
        threading.Thread(target=serve, daemon=True).start()

    def show(self):
        self.deiconify()
        self.state("normal")
        self.lift()
        self.attributes("-topmost", True)
        self.after(200, lambda: self.attributes("-topmost", False))
        self.focus_force()

    def on_close(self):
        if self.cfg["tray_on_close"] and self.tray:
            self.withdraw()
            if not self.cfg.get("_tray_hint_shown"):
                self.cfg["_tray_hint_shown"] = True
                self.save()
                try:
                    self.tray.notify("Ich laufe im Tray weiter und halte deine Repos aktuell.", APP_NAME)
                except Exception:  # noqa: BLE001
                    pass
        else:
            self.quit_app()

    def quit_app(self):
        self.save()
        if self.tray:
            try:
                self.tray.stop()
            except Exception:  # noqa: BLE001
                pass
        if self.server:
            try:
                self.server.close()
            except OSError:
                pass
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.task_pool.shutdown(wait=False, cancel_futures=True)
        self.destroy()


def main():
    if "--make-icon" in sys.argv:
        out = sys.argv[sys.argv.index("--make-icon") + 1]
        make_icon().save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
        return
    server = claim_single_instance()
    if server is None:
        return  # läuft schon – Fenster der bestehenden Instanz wurde nach vorne geholt
    app = App(server, start_minimized="--minimized" in sys.argv)
    app.mainloop()
    os._exit(0)


if __name__ == "__main__":
    main()
