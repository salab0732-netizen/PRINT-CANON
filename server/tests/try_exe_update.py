"""على ويندوز: يشغّل البرنامج المبني من مجلد عربي، ويحدّثه وهو يعمل، ويتأكد أن النسخة الجديدة حلّت محله دون نوافذ."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

import win32gui
import win32process

os.environ["WIFIPRINT_PORT"] = "8798"
os.environ["APPDATA"] = tempfile.mkdtemp()
sys.stdout.reconfigure(encoding="utf-8")
folder = os.path.join(tempfile.mkdtemp(), "كانون للطباعة")
os.mkdir(folder)
exe = os.path.join(folder, "WiFiPrint.exe")
new_exe = os.path.abspath(sys.argv[1])
shutil.copy(new_exe, exe)


def alive():
    try:
        return urllib.request.urlopen("http://127.0.0.1:8798/ping", timeout=2).read() == b"ok"
    except OSError:
        return False


def wait(what, seconds=90):
    end = time.time() + seconds
    while not what():
        if time.time() > end:
            titles = []
            win32gui.EnumWindows(lambda h, _: titles.append((win32gui.GetClassName(h), win32gui.GetWindowText(h))) if win32gui.IsWindowVisible(h) else None, None)
            for h in [x for x in [win32gui.FindWindow("#32770", None)] if x]:
                win32gui.EnumChildWindows(h, lambda c, _: titles.append(win32gui.GetWindowText(c)), None)
            subprocess.run(["tasklist", "/FI", "IMAGENAME eq WiFiPrint.exe"])
            raise SystemExit(f"timeout: {titles} {os.listdir(folder)}")
        time.sleep(0.3)


def consoles():
    found = []

    def each(h, _):
        if win32gui.IsWindowVisible(h) and win32gui.GetClassName(h) in ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"):
            found.append((h, win32process.GetWindowThreadProcessId(h)[1]))
    win32gui.EnumWindows(each, None)
    return set(found)


before = consoles()
first = subprocess.Popen([exe])
wait(alive)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as srv  # noqa: E402

time.sleep(3)
shutil.copy(new_exe, exe + ".new")
sys.frozen, sys.executable = True, exe
srv._update.update(tag="v9.0.0")
srv.install_update(exe + ".new")
time.sleep(5)
assert first.poll() is None and os.path.exists(exe + ".old")
subprocess.run(["taskkill", "/T", "/F", "/PID", str(first.pid)], check=True)
wait(lambda: not os.path.exists(exe + ".old"))  # تحذفها النسخة الجديدة
wait(alive)
assert os.listdir(folder) == ["WiFiPrint.exe"], os.listdir(folder)
assert consoles() == before, consoles()
print("UPDATE OK", folder)
subprocess.run(["taskkill", "/F", "/T", "/IM", "WiFiPrint.exe"], check=False)
