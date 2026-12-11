"""Chess Ease installer for Windows.

Double-click the .exe (or run this file). It checks what is on the computer, installs whatever is
missing (Python, the Python libraries, Stockfish), adds the `chessease` and `chessebots` commands, tests
that they work and, when something cannot be fixed, says in plain words what the problem is and what to do.

Options:  --yes (do not ask)  --check (only look for problems)  --uninstall  --dir PATH  --no-path  --dry-run
"""
import argparse
import ctypes
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

PY_FALLBACK_URL = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
PY_FALLBACK_SHA256 = "67b5635e80ea51072b87941312d00ec8927c4db9ba18938f7ad2d27b328b95fb"
APP_FILES = ["chess_ease.py", "bot_vs_bot.py", "bot_vs_bot_screen.py", "bot_vs_bot_worst.py", "requirements.txt"]
HOSTS = {   # what each address is needed for
    "github.com": "downloading Stockfish",
    "api.github.com": "finding the right Stockfish download",
    "pypi.org": "downloading the Python libraries",
    "files.pythonhosted.org": "downloading the Python libraries",
}

LOG = None
DRY = False


# ------------------------------------------------------------------ output
def say(text="", log_only=False):
    if LOG:
        LOG.write(text + "\n")
        LOG.flush()
    if not log_only:
        print(text, flush=True)


def step(text):
    say(f"\n== {text}")


def ok(text):
    say(f"   [OK]   {text}")


def fixing(text):
    say(f"   [FIX]  {text}")


def warn(text):
    say(f"   [!]    {text}")


class Problem(Exception):
    """Something that stops the install, with an explanation a beginner can follow."""

    def __init__(self, title, why, todo):
        super().__init__(title)
        self.title, self.why, self.todo = title, why, todo


def run(cmd, timeout=None, **kw):
    say("$ " + " ".join(str(c) for c in cmd), log_only=True)
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, errors="replace", timeout=timeout, **kw)
    say((r.stdout or "") + (r.stderr or ""), log_only=True)
    return r


# ------------------------------------------------------------------ paths
def source_files():
    base = Path(sys._MEIPASS) / "app" if hasattr(sys, "_MEIPASS") else Path(__file__).resolve().parent.parent
    return base


class Where:
    def __init__(self, root):
        self.root = Path(root)
        self.app, self.venv, self.bin = self.root / "app", self.root / "venv", self.root / "bin"
        self.data, self.stockfish = self.root / "data", self.root / "stockfish"
        self.python = self.venv / "Scripts" / "python.exe"


# ------------------------------------------------------------------ network
def can_reach(host):
    """(True, '') or (False, why) for an https connection to host."""
    try:
        socket.getaddrinfo(host, 443)
    except OSError:
        return False, "dns"
    try:
        req = urllib.request.Request(f"https://{host}/", headers={"User-Agent": "chessease-installer"}, method="HEAD")
        urllib.request.urlopen(req, timeout=15)
        return True, ""
    except ssl.SSLError:
        return False, "ssl"
    except urllib.error.HTTPError:
        return True, ""   # the server answered: it is reachable
    except Exception as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            return False, "ssl"
        return False, "blocked"


def download(url, dest, expect_sha256=None, label="file"):
    say(f"   Downloading {label} ...")
    last_err = None
    for attempt in range(1, 4):
        try:
            h = hashlib.sha256()
            req = urllib.request.Request(url, headers={"User-Agent": "chessease-installer"})
            with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                got = shown = 0
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
                    if got - shown >= 10 << 20:
                        shown = got
                        print(f"\r   {got >> 20} / {total >> 20} MB   ", end="", flush=True)
            print("\r" + " " * 40 + "\r", end="")
            if expect_sha256 and h.hexdigest() != expect_sha256:
                os.remove(dest)
                raise Problem(
                    f"The downloaded {label} was not the real one",
                    "The file that arrived does not match the official checksum, so it was thrown away. "
                    "That can happen on networks that change downloads (some public Wi-Fi, school or work networks).",
                    ["Try again on a different network (for example your phone's hotspot)."])
            return
        except Problem:
            raise
        except Exception as e:
            last_err = e
            say(f"   (attempt {attempt}/3 failed: {e})")
            time.sleep(2 * attempt)
    raise network_problem(f"download {label}", last_err)


def network_problem(what, err):
    text = str(err)
    if "CERTIFICATE_VERIFY_FAILED" in text or isinstance(err, ssl.SSLError):
        return Problem(
            f"Could not {what}: security certificate error",
            "Something between this computer and the internet (an antivirus 'web shield', a work or school "
            "network, or a wrong date and time on the computer) is replacing the websites' security certificates.",
            ["Check the date and time on the computer are right.",
             "Turn off 'HTTPS scanning' / 'web shield' in your antivirus for a few minutes, or try another network.",
             "Then run this installer again."])
    return Problem(
        f"Could not {what}: no connection",
        "The computer could not reach the download site. Either the internet is off or slow, or a firewall, "
        "antivirus, VPN, school or work network is blocking it.",
        ["Make sure you are online (open a website).",
         "Turn off any VPN or proxy and try again, or try a different network (your phone's hotspot works).",
         "If this is a school or work computer, the network may block downloads: use your own computer.",
         "Then run this installer again."])


# ------------------------------------------------------------------ Python
def python_candidates():
    names = [["py", "-3.12"], ["py", "-3.13"], ["py", "-3.11"], ["py", "-3.10"], ["py", "-3"], ["python"], ["python3"]]
    found = []
    for base in (os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles", "")):
        root = Path(base) / "Programs" / "Python" if base == os.environ.get("LOCALAPPDATA") else Path(base)
        try:
            for d in sorted(root.glob("Python3*"), reverse=True):
                if (d / "python.exe").exists():
                    found.append([str(d / "python.exe")])
        except OSError:
            pass
    return names + found


def probe_python(cmd):
    """(version tuple, exe path) when cmd is a usable Python 3.9+ with venv support, else None."""
    code = "import sys, venv, ensurepip; print(sys.version_info[0], sys.version_info[1], sys.version_info[2]); print(sys.executable)"
    try:
        r = subprocess.run(cmd + ["-c", code], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    lines = r.stdout.strip().splitlines()
    if len(lines) < 2:
        return None
    ver = tuple(int(x) for x in lines[0].split())
    exe = lines[1].strip()
    return (ver, exe) if ver >= (3, 9) and "WindowsApps" not in exe else None


def find_pythons():
    seen, out = set(), []
    for cmd in python_candidates():
        info = probe_python(cmd)
        if info and info[1].lower() not in seen:
            seen.add(info[1].lower())
            out.append(info)
    # prefer 3.10-3.13 (every library has ready-made files for them), then anything newer
    out.sort(key=lambda i: (0 if (3, 10) <= i[0][:2] <= (3, 13) else 1, -i[0][1]))
    return out


def install_python():
    """Installs Python 3.12 for this user: with winget, else with python.org's own installer."""
    have_winget = shutil.which("winget") is not None
    if DRY:
        say("   [dry run] would install Python 3.12")
        return
    if have_winget:
        fixing("Installing Python 3.12 with winget (a few minutes, a window may flash) ...")
        r = run(["winget", "install", "-e", "--id", "Python.Python.3.12", "--scope", "user",
                 "--accept-package-agreements", "--accept-source-agreements", "--silent"])
        if find_pythons():
            ok("Python installed")
            return
        warn("winget did not manage it, trying Python's own installer instead")
    else:
        warn("winget (the Windows app installer) is not on this computer, using Python's own installer")
    if platform.machine().lower() not in ("amd64", "x86_64"):
        raise Problem("Python is missing and cannot be installed automatically",
                      "This computer has an ARM processor and the automatic route only supports normal (x64) PCs.",
                      ["Install Python 3.12 from https://www.python.org/downloads/ (tick 'Add python.exe to PATH').",
                       "Then run this installer again."])
    tmp = Path(tempfile.mkdtemp(prefix="chessease-"))
    try:
        exe = tmp / "python-installer.exe"
        download(PY_FALLBACK_URL, exe, PY_FALLBACK_SHA256, "Python 3.12 (about 27 MB)")
        fixing("Running Python's installer (a few minutes) ...")
        try:
            r = run([exe, "/quiet", "InstallAllUsers=0", "PrependPath=1", "Include_launcher=0", "Include_test=0"])
        except OSError as e:
            raise blocked_program("Python's installer", e)
        if not find_pythons():
            raise Problem("Python would not install",
                          "Python's installer ran but no working Python appeared. Usually an antivirus or a work/school "
                          "computer policy blocks installing programs.",
                          ["Install Python yourself from https://www.python.org/downloads/ (tick 'Add python.exe to PATH').",
                           "If this is a school or work computer, ask whoever manages it to allow Python.",
                           "Then run this installer again."])
        ok("Python installed")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def blocked_program(name, err):
    code = getattr(err, "winerror", None)
    return Problem(
        f"Windows or your antivirus stopped {name} from running",
        f"Windows refused to start it (error {code or err}). Antivirus programs and some Windows security "
        "settings do this to programs they do not know, even safe ones.",
        ["Open Windows Security > Virus & threat protection > Protection history and look for a blocked item "
         "from the last few minutes. If you see one, choose 'Allow'.",
         "Or temporarily turn off real-time protection, run this installer again, then turn it back on.",
         "If this is a school or work computer, a policy may block it: use your own computer."])


# ------------------------------------------------------------------ libraries
def classify_pip(text):
    t = text.lower()
    if "certificate_verify_failed" in t or "ssl" in t and "error" in t:
        return "ssl"
    if any(k in t for k in ("connectionerror", "max retries", "timed out", "name or service", "getaddrinfo", "proxyerror",
                            "connection broken", "read timed out")):
        return "network"
    if any(k in t for k in ("no matching distribution", "could not find a version", "no versions")):
        return "version"
    if any(k in t for k in ("access is denied", "permissionerror", "winerror 5")):
        return "permission"
    if any(k in t for k in ("no space left", "errno 28")):
        return "disk"
    return "other"


def make_venv_and_libs(where, pythons):
    last = None
    for ver, exe in pythons:
        label = ".".join(map(str, ver))
        if where.venv.exists():
            shutil.rmtree(where.venv, ignore_errors=True)
        fixing(f"Setting up a private Python environment (Python {label}) ...")
        if DRY:
            say("   [dry run] would create the environment and install the libraries")
            return
        r = run([exe, "-m", "venv", where.venv])
        if r.returncode != 0 or not where.python.exists():
            last = ("other", r.stdout + r.stderr)
            warn(f"Python {label} could not make an environment, trying another")
            continue
        run([where.python, "-m", "pip", "install", "--upgrade", "pip", "--disable-pip-version-check"], timeout=300)
        req = where.app / "requirements.txt"
        fixing("Installing the Python libraries (a few minutes, about 150 MB) ...")
        for attempt in range(1, 4):
            r = run([where.python, "-m", "pip", "install", "-r", req, "--disable-pip-version-check"], timeout=1800)
            if r.returncode == 0:
                ok("Python libraries installed")
                return
            kind = classify_pip(r.stdout + r.stderr)
            last = (kind, r.stdout + r.stderr)
            if kind != "network":
                break
            warn(f"network hiccup, retrying ({attempt}/3)")
            time.sleep(3 * attempt)
        if last[0] == "version":
            warn(f"Python {label} is too new or old for one of the libraries, trying another Python")
            continue
        break
    kind, text = last or ("other", "")
    if kind == "ssl":
        raise network_problem("download the Python libraries", ssl.SSLError("CERTIFICATE_VERIFY_FAILED"))
    if kind == "network":
        raise network_problem("download the Python libraries", "connection")
    if kind == "permission":
        raise Problem("Windows would not let the installer write files",
                      "A folder the installer needs is protected, usually by an antivirus 'ransomware protection' or "
                      "Controlled folder access.",
                      ["Allow this installer in Windows Security > Ransomware protection, or turn that feature off for now.",
                       "Or install somewhere else: run this installer from a command prompt with  --dir C:\\ChessEase",
                       "Then run it again."])
    if kind == "disk":
        raise Problem("The disk is full", "There is not enough free space to install.",
                      ["Free up about 1 GB (empty the Recycle Bin, delete old downloads) and run this again."])
    tail = "\n".join(text.strip().splitlines()[-6:])
    raise Problem("The Python libraries would not install",
                  "pip (Python's installer for libraries) failed and this is not a problem the installer recognises. "
                  "The last lines it printed were:\n" + tail,
                  ["Send the log file (its location is printed at the end) to whoever gave you this installer."])


# ------------------------------------------------------------------ Stockfish
def stockfish_asset():
    return ("stockfish-windows-arm64-universal.zip" if platform.machine().lower() == "arm64"
            else "stockfish-windows-x86-64-universal.zip")


def stockfish_works(exe):
    try:
        r = subprocess.run([str(exe)], input="uci\nquit\n", capture_output=True, text=True, timeout=30)
        return "uciok" in r.stdout
    except OSError as e:
        raise blocked_program("Stockfish (the chess engine)", e)
    except subprocess.TimeoutExpired:
        return False


def install_stockfish(where):
    found = next(iter(sorted(where.stockfish.rglob("stockfish*.exe"))), None) if where.stockfish.exists() else None
    if found and stockfish_works(found):
        ok("Stockfish already installed")
        return found
    fixing("Downloading Stockfish, the chess engine (about 80 MB) ...")
    if DRY:
        say("   [dry run] would download Stockfish")
        return None
    name = stockfish_asset()
    try:
        req = urllib.request.Request("https://api.github.com/repos/official-stockfish/Stockfish/releases/latest",
                                     headers={"User-Agent": "chessease-installer"})
        rel = json.load(urllib.request.urlopen(req, timeout=30))
        asset = next(a for a in rel["assets"] if a["name"] == name)
        digest = asset["digest"].split(":", 1)[1]
    except Exception as e:
        warn(f"could not get the official download info ({e}), trying winget for Stockfish")
        return stockfish_via_winget(where)
    tmp = Path(tempfile.mkdtemp(prefix="chessease-"))
    try:
        archive = tmp / name
        try:
            download(asset["browser_download_url"], archive, digest, "Stockfish")
        except Problem as p:
            warn(p.title + ", trying winget for Stockfish")
            return stockfish_via_winget(where, p)
        shutil.rmtree(where.stockfish, ignore_errors=True)
        where.stockfish.mkdir(parents=True)
        with zipfile.ZipFile(archive) as z:
            z.extractall(where.stockfish)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    exe = next((p for p in where.stockfish.rglob("stockfish*.exe") if p.stat().st_size > 1_000_000), None)
    if exe is None:
        raise Problem("Stockfish disappeared after unpacking",
                      "The file was there for a moment and then gone. An antivirus removed it as 'suspicious' "
                      "(chess engines are sometimes flagged by mistake).",
                      ["Open Windows Security > Virus & threat protection > Protection history, find Stockfish and choose 'Allow'.",
                       "Or add the folder " + str(where.stockfish) + " to the antivirus exclusions.",
                       "Then run this installer again."])
    if not stockfish_works(exe):
        raise Problem("Stockfish does not start on this computer",
                      "It downloaded fine but would not run. An antivirus may be blocking it, or the computer is very old.",
                      ["Check Windows Security > Protection history for a blocked item and allow it.",
                       "Then run this installer again."])
    ok(f"Stockfish installed and working")
    return exe


def stockfish_via_winget(where, earlier=None):
    if shutil.which("winget"):
        r = run(["winget", "install", "-e", "--id", "Stockfish.Stockfish", "--accept-package-agreements",
                 "--accept-source-agreements", "--silent"])
        for cmd in (["where", "stockfish"],):
            w = run(cmd)
            if w.returncode == 0 and w.stdout.strip():
                exe = Path(w.stdout.splitlines()[0].strip())
                if stockfish_works(exe):
                    ok("Stockfish installed with winget")
                    return exe
        for base in (Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet",):
            for exe in base.rglob("stockfish*.exe") if base.exists() else []:
                if stockfish_works(exe):
                    ok("Stockfish installed with winget")
                    return exe
    if earlier:
        raise earlier
    raise network_problem("download Stockfish", "connection")


# ------------------------------------------------------------------ commands on the PATH
LAUNCHER = """@echo off
rem Chess Ease command (made by the installer)
set "CHESSEASE_HOME={data}"
set "CHESSEASE_STOCKFISH={engine}"
{body}
"""


def write_launchers(where, engine):
    where.bin.mkdir(parents=True, exist_ok=True)
    py = f'"{where.python}"'
    play = (f'set "ARG1=%~1"\r\nif "%ARG1%"=="" goto play\r\nif "%ARG1:~0,1%"=="-" goto play\r\n'
            f'{py} "{where.app / "chess_ease.py"}" %*\r\nexit /b %errorlevel%\r\n:play\r\n'
            f'{py} "{where.app / "chess_ease.py"}" play %*\r\nexit /b %errorlevel%')
    bots = f'{py} "{where.app / "bot_vs_bot_screen.py"}" %*\r\nexit /b %errorlevel%'
    for name, body in (("chessease.cmd", play), ("chessebots.cmd", bots)):
        text = LAUNCHER.format(data=where.data, engine=engine or "", body=body).replace("\r\n", "\n").replace("\n", "\r\n")
        (where.bin / name).write_text(text, encoding="ascii", errors="replace")


def add_to_path(folder):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            current, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            current, kind = "", winreg.REG_EXPAND_SZ
        parts = [p for p in current.split(";") if p]
        if str(folder).lower() not in [p.lower() for p in parts]:
            parts.append(str(folder))
            winreg.SetValueEx(key, "Path", 0, kind, ";".join(parts))
    try:   # tell open programs the environment changed
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 5000, ctypes.byref(ctypes.c_ulong()))
    except Exception:
        pass
    os.environ["PATH"] += ";" + str(folder)


def remove_from_path(folder):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            current, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            return
        parts = [p for p in current.split(";") if p and p.lower() != str(folder).lower()]
        winreg.SetValueEx(key, "Path", 0, kind, ";".join(parts))


# ------------------------------------------------------------------ the steps
def preflight(where):
    """Looks for everything that could go wrong, and says so before anything is changed."""
    step("Checking this computer")
    problems = []
    if platform.system() != "Windows":
        problems.append(Problem("This installer is for Windows", f"You are on {platform.system()}.",
                                ["On Mac or Linux install Node.js, then:  npm install -g https://github.com/kalakaritzu/chessease/archive/refs/heads/main.tar.gz"]))
        return problems
    ok(f"Windows {platform.release()} ({platform.machine()})")
    free = shutil.disk_usage(Path(where.root.anchor or "C:\\")).free
    if free < 1_000_000_000:
        problems.append(Problem("Not enough free disk space", f"Only {free >> 20} MB are free, about 1 GB is needed.",
                                ["Free up some space (empty the Recycle Bin, delete old downloads) and run this again."]))
    else:
        ok(f"Disk space: {free >> 30} GB free")
    try:
        where.root.mkdir(parents=True, exist_ok=True)
        probe = where.root / ".write-test"
        probe.write_text("x")
        probe.unlink()
        ok(f"Can write to {where.root}")
    except OSError as e:
        problems.append(Problem("Cannot write to the install folder", f"{where.root} is protected ({e}).",
                                ["Turn off 'Controlled folder access' (Windows Security > Ransomware protection) for now, or run this "
                                 "installer with  --dir C:\\ChessEase  from a command prompt."]))
    blocked = []
    for host, purpose in HOSTS.items():
        reachable, why = can_reach(host)
        if reachable:
            ok(f"Can reach {host}")
        else:
            blocked.append((host, purpose, why))
            warn(f"Cannot reach {host} (needed for {purpose})")
    if blocked:
        kinds = {w for _, _, w in blocked}
        if kinds == {"dns"} or len(blocked) == len(HOSTS):
            problems.append(network_problem("reach the internet", "connection"))
        elif "ssl" in kinds:
            problems.append(network_problem("reach the download sites", ssl.SSLError("CERTIFICATE_VERIFY_FAILED")))
        else:
            names = ", ".join(h for h, _, _ in blocked)
            problems.append(Problem(f"Some download sites are blocked: {names}",
                                    "The internet works but these particular sites do not, so a firewall, antivirus, VPN or a "
                                    "school/work network is blocking them.",
                                    ["Turn off any VPN, or try a different network (your phone's hotspot works).",
                                     "If it is a school or work computer, use your own."]))
    if shutil.which("winget"):
        ok("winget (Windows app installer) is available")
    else:
        warn("winget is not available (fine: Python's own installer will be used if Python is missing)")
    pythons = find_pythons()
    if pythons:
        ok("Python found: " + ", ".join(".".join(map(str, v)) for v, _ in pythons))
    else:
        warn("Python is not installed yet (it will be installed for you)")
    return problems


def copy_app(where):
    src = source_files()
    where.app.mkdir(parents=True, exist_ok=True)
    for f in APP_FILES:
        s = src / f
        if not s.exists():
            raise Problem("The installer is missing a file", f"{f} was not found inside the installer.",
                          ["Download the installer again from where you got it."])
        shutil.copy2(s, where.app / f)
    where.data.mkdir(parents=True, exist_ok=True)


def self_test(where, engine):
    step("Testing that it works")
    env = dict(os.environ, CHESSEASE_HOME=str(where.data), CHESSEASE_STOCKFISH=str(engine or ""))
    try:
        r = subprocess.run(["cmd", "/c", str(where.bin / "chessease.cmd"), "--help"], capture_output=True, text=True,
                           timeout=120, env=env)
    except OSError as e:
        raise blocked_program("the chessease command", e)
    say(r.stdout + r.stderr, log_only=True)
    if "usage" not in (r.stdout + r.stderr).lower():
        raise Problem("The program installed but does not start",
                      "Running  chessease --help  did not print the normal help text:\n" + (r.stdout + r.stderr)[-400:],
                      ["Send the log file (its location is printed at the end) to whoever gave you this installer."])
    ok("The chessease command starts")
    if engine and stockfish_works(engine):
        ok("The chess engine answers")


def explain(p):
    say("")
    say("=" * 66)
    say(f"  PROBLEM: {p.title}")
    say("=" * 66)
    say("")
    say("What this means:")
    say("  " + p.why.replace("\n", "\n  "))
    say("")
    say("What to do:")
    for i, t in enumerate(p.todo, 1):
        say(f"  {i}. {t}")


def uninstall(where, no_path):
    step("Removing Chess Ease")
    global LOG
    if LOG:   # the log lives inside the folder being deleted
        LOG.close()
        LOG = None
    if not no_path:
        remove_from_path(where.bin)
        ok("Removed the chessease commands from the PATH")
    if where.root.exists():
        shutil.rmtree(where.root, ignore_errors=True)
        ok(f"Deleted {where.root}")
    say("\nDone. Python itself was left alone (other programs may use it).")


def pause(args):
    if not args.yes and sys.stdin and sys.stdin.isatty():
        try:
            input("\nPress Enter to close this window ")
        except EOFError:
            pass


def main():
    global LOG, DRY
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--no-path", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--dir")
    args = ap.parse_args()
    DRY = args.dry_run
    os.system("")   # colour/ANSI in old consoles
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    where = Where(args.dir or Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ChessEase")
    try:
        where.root.mkdir(parents=True, exist_ok=True)
        LOG = open(where.root / "install-log.txt", "a", encoding="utf-8")
    except OSError:
        LOG = open(Path(tempfile.gettempdir()) / "chessease-install-log.txt", "a", encoding="utf-8")
    say(f"\nChess Ease installer   ({time.strftime('%Y-%m-%d %H:%M')})", log_only=False)
    say("Log file: " + LOG.name)
    if args.uninstall:
        uninstall(where, args.no_path)
        pause(args)
        return 0
    if not args.yes and not args.check and sys.stdin and sys.stdin.isatty():
        say("\nThis will check your computer and install what is missing (Python, its libraries and the Stockfish")
        say("chess engine) into " + str(where.root) + ", then add the commands  chessease  and  chessebots.")
        try:
            input("Press Enter to start, or close this window to cancel ")
        except EOFError:
            pass
    code = 0
    try:
        problems = preflight(where)
        if args.check:
            for p in problems:
                explain(p)
            say("\nNothing was installed (check only)." if not problems else "")
            pause(args)
            return 1 if problems else 0
        fatal = [p for p in problems if p.title.startswith(("This installer", "Not enough", "Cannot write"))]
        if fatal:
            raise fatal[0]
        step("Installing")
        copy_app(where)
        pythons = find_pythons()
        if not pythons:
            install_python()
            pythons = find_pythons()
            if not pythons and not DRY:
                raise Problem("Python is installed but cannot be found yet",
                              "This sometimes happens right after Python installs.",
                              ["Close this window and run the installer again."])
        make_venv_and_libs(where, pythons)
        engine = install_stockfish(where)
        if not DRY:
            write_launchers(where, engine)
            ok("Created the chessease and chessebots commands")
            if not args.no_path:
                add_to_path(where.bin)
                ok("Added them to your PATH")
            self_test(where, engine)
        step("All done!")
        say("   Close this window and open a NEW terminal (or Command Prompt), then:")
        say("     1. Open a chess game so the pieces are in the starting position")
        say("     2. type:  chessease learn      (only needed once)")
        say("     3. type:  chessease            (suggests moves)   or   chessease --auto   (plays them)")
    except Problem as p:
        explain(p)
        say("")
        say("Nothing is broken by this: you can fix the problem above and just run the installer again.")
        say("If you are stuck, send this log file to whoever gave you the installer:\n  " + LOG.name)
        code = 1
    except Exception as e:
        import traceback
        say(traceback.format_exc(), log_only=True)
        explain(Problem("Something unexpected went wrong", f"{type(e).__name__}: {e}",
                        ["Run the installer once more (it picks up where it stopped).",
                         "If it happens again, send this log file to whoever gave you the installer:\n     " + LOG.name]))
        code = 1
    pause(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
