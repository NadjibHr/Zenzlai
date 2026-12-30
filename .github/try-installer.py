"""Tries the installer the way a person with a new PC does. For a throw-away computer at GitHub only: it changes Windows.

    python try-installer.py Zenzlai-Setup.exe folder-for-the-results
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
import winreg
from pathlib import Path

SETUP, RESULTS = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
SYSTEM = Path(os.environ["SystemRoot"]) / "System32"
LOCAL = Path(os.environ["LOCALAPPDATA"])
HOME, STATE, DATA = LOCAL / "Zenzlai", LOCAL / "app.zenzlai.desktop", Path.home() / "Zenzlai-data"
LINKS = [Path.home() / "Desktop" / "Zenzlai.lnk", Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Zenzlai.lnk"]
ENTRY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Zenzlai"
CPP_FILES = ("msvcp140", "msvcp140_1", "msvcp140_2", "vcruntime140", "vcruntime140_1")
MODEL = {"model_id": "qwen35-2b", "variant_id": "q3_k_xl"}
PLAIN = dict(os.environ, PATH=f"{SYSTEM};{SYSTEM.parent};{SYSTEM}\\WindowsPowerShell\\v1.0")
failed = []


def say(text):
    print(text, flush=True)
    with open(RESULTS / "try-log.txt", "a", encoding="utf-8") as f:
        f.write(text + "\n")


def check(what, ok, more=""):
    say(("ok    " if ok else "FAIL  ") + what + (f"  ({more})" if more != "" else ""))
    if not ok:
        failed.append(what)
    return ok


def ask(path, body=None, timeout=30):
    data = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8791" + path, data), timeout=timeout) as r:
        return r.read().decode("utf-8")


def until(test, seconds):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if value := test():
                return value
        except (OSError, ValueError):
            pass
        time.sleep(.5)
    return None


def ps(command):
    return subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True).stdout.strip()


def ours():
    """Every running program of Zenzlai: window, Python, engine."""
    return ps(f"(Get-CimInstance Win32_Process | Where-Object {{ $_.ExecutablePath -like '{HOME}\\*' -or $_.ExecutablePath -like '{DATA}\\*' }}).Name")


def picture(name):
    ps("Add-Type -AssemblyName System.Windows.Forms, System.Drawing; $s = [Windows.Forms.Screen]::PrimaryScreen.Bounds; "
       "$b = New-Object Drawing.Bitmap $s.Width, $s.Height; [Drawing.Graphics]::FromImage($b).CopyFromScreen(0, 0, 0, 0, $b.Size); "
       f"$b.Save('{RESULTS / name}')")


def entry():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, ENTRY) as k:
            return {n: winreg.QueryValueEx(k, n)[0] for n in ("DisplayVersion", "Publisher", "UninstallString")}
    except OSError:
        return None


def install():
    begin = time.time()
    code = subprocess.run([str(SETUP), "/S"], env=PLAIN, timeout=600).returncode
    return check("the installer runs to its end", code == 0, f"code {code}, {time.time() - begin:.0f} s")


def start():
    begin = time.time()
    app = subprocess.Popen([str(HOME / "Zenzlai.exe")], env=PLAIN, cwd=str(HOME))
    state = until(lambda: json.loads(ask("/api/state", timeout=5)), 90)
    check("Zenzlai starts in its own window", bool(state) and state["desktop"] is True, f"{time.time() - begin:.1f} s")
    title = until(lambda: ps(f"(Get-Process -Id {app.pid}).MainWindowTitle"), 20)
    check("the window is open", title == "Zenzlai", title)
    return app, state or {}


def close(app):
    subprocess.run(["taskkill", "/PID", str(app.pid)], capture_output=True)
    check("closing the window ends everything", bool(until(lambda: app.poll() is not None and not ours(), 20)), ours())


def first_talk():
    ask("/api/setup/root", {})
    begin = time.time()
    ask("/api/install", {"models": [MODEL]})
    jobs = until(lambda: (j := json.loads(ask("/api/jobs"))["jobs"]) and all(x["state"] not in ("running", "queued") for x in j) and j, 900) or []
    if not check("the engine and a small model are downloaded", bool(jobs) and all(j["state"] == "done" for j in jobs),
                 f"{[(j['kind'], j['state'], j.get('error')) for j in jobs]}, {time.time() - begin:.0f} s"):
        return
    ask("/api/load", {"model_id": MODEL["model_id"]}, timeout=600)
    lines = ask("/api/chat", {"model_id": MODEL["model_id"], "thinking": "off",
                              "messages": [{"role": "user", "content": "What is the capital of France? Answer with one word."}]}, timeout=600).splitlines()
    parts = [json.loads(x[6:]) for x in lines if x.startswith("data: {")]
    answer = "".join(c["delta"].get("content") or "" for p in parts for c in p.get("choices") or [])
    check("the model answers", "paris" in answer.lower(), answer.strip()[:80])


def main():
    RESULTS.mkdir(parents=True, exist_ok=True)
    say(f"{SETUP.name}: {SETUP.stat().st_size / 2 ** 20:.0f} MB")
    for name in CPP_FILES:
        if (SYSTEM / f"{name}.dll").exists():
            os.rename(SYSTEM / f"{name}.dll", SYSTEM / f"{name}.hidden")
    check("this PC has no C++ files of its own", not any((SYSTEM / f"{n}.dll").exists() for n in CPP_FILES))

    if not install() or not check("the program is there", (HOME / "Zenzlai.exe").is_file()):
        return
    size = sum(p.stat().st_size for p in HOME.rglob("*") if p.is_file())
    check("icons on the desktop and in the start menu", all(p.is_file() for p in LINKS))
    check("listed under the installed apps", bool(entry()), f"{entry()}, {size / 2 ** 20:.0f} MB")
    parts = subprocess.run([str(HOME / "python/python.exe"), "-B", "-c", "import av, ctranslate2, onnxruntime, faster_whisper"], env=PLAIN, capture_output=True, text=True)
    check("the parts for dictating load", parts.returncode == 0, parts.stderr.strip()[-300:])
    before = {p for p in HOME.rglob("*")}

    app, state = start()
    time.sleep(8)
    picture("first-start.png")
    check("a new person gets the setup", state.get("data_root") is None)
    try:
        first_talk()
    except (OSError, ValueError) as e:
        check("the first talk works", False, f"{type(e).__name__}: {e}")
    picture("after-the-first-talk.png")
    close(app)
    check("nothing is written into the program folder", {p for p in HOME.rglob("*")} == before, str(sorted({p.name for p in HOME.rglob("*")} - {p.name for p in before})[:5]))
    check("the settings lie outside it", (STATE / "config.json").is_file())

    install()
    app, state = start()
    check("after installing again the model is still there", [m["model_id"] for m in state.get("installed") or []] == [MODEL["model_id"]])
    close(app)

    subprocess.run([str(HOME / "uninstall.exe"), "/S"], env=PLAIN, timeout=120)
    check("uninstalling removes the program", bool(until(lambda: not HOME.exists(), 90)), str([str(p.relative_to(HOME)) for p in HOME.rglob("*")][:8]) if HOME.exists() else "")
    check("and its icons and its entry", bool(until(lambda: not any(p.exists() for p in LINKS) and entry() is None, 10)))
    check("the models stay", any((DATA / "models").rglob("*.gguf")))


try:
    main()
except Exception as e:
    check("the try runs to its end", False, f"{type(e).__name__}: {e}")
if (STATE / "desktop.log").is_file() and failed:
    say("--- desktop.log\n" + (STATE / "desktop.log").read_text(encoding="utf-8", errors="replace")[-3000:])
say("FAILED: " + "; ".join(failed) if failed else "all good")
sys.exit(bool(failed))
