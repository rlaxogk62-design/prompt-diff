"""질문하면 보기 창이 저절로 뜨게 — 보기 서버를 뒤에서 켜고, 엣지 '앱 창'(주소창·탭 없는 따로 된 창)을
화면 오른쪽에 띄운다.

    py -3.13 -X utf8 window.py          지금 바로 창 열기 (실행.bat)

hook.py가 질문을 받을 때마다 ensure_viewer()를 부른다.
- 서버가 꺼져 있으면 pythonw로 뒤에서 켠다. 창도 요청도 30분 없으면 서버는 스스로 꺼진다.
- 창이 닫혀 있으면 다시 띄우고, 떠 있으면 건드리지 않는다(창은 서버에 연결을 열어 두므로 서버가 안다).
- 떠 있는 서버가 이 프로그램보다 옛 판이면(플러그인을 업데이트한 뒤) 그 서버를 끄고 그 창도 닫은 뒤 새로 켠다 —
  그러지 않으면 창이 떠 있는 동안 옛 화면이 계속 쓰인다.
- 창용 엣지 설정은 기록 폴더 안 window 폴더에 따로 둔다 — 평소 쓰는 엣지 프로필과 섞이지 않고,
  동기화도 끈다(--disable-sync).
"""

import ctypes
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from config import VERSION, data_dir, db_file, key, load_config  # noqa: E402

BROWSERS = [
    r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    r"%LocalAppData%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
]
DETACHED = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP: 훅이 끝나도 살아 있게
BREAKAWAY = 0x01000000                   # CREATE_BREAKAWAY_FROM_JOB: 부모가 작업 묶음에 있어도 빠져나오게
IDLE_EXIT = 1800                         # 창도 요청도 없으면 30분 뒤 서버가 스스로 꺼짐
OPENING_GRACE = 15                       # 창을 띄우고 이 초 안에는 다시 띄우지 않는다(창이 뜨는 중)
NO_WINDOW = 0x08000000                   # CREATE_NO_WINDOW: 도우미 명령의 검은 창을 띄우지 않게

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 회사 프록시를 거치지 않게


def ping(port, timeout=0.5):
    try:
        with _OPENER.open(f"http://127.0.0.1:{port}/api/ping", timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
            return d if isinstance(d, dict) else None
    except Exception:
        return None


def _spawn(args, cwd, log=None) -> bool:
    out = open(log, "ab") if log else subprocess.DEVNULL
    try:
        for extra in (BREAKAWAY, 0):
            try:
                subprocess.Popen(args, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                 creationflags=DETACHED | extra, close_fds=True)
                return True
            except OSError:
                continue
        return False
    finally:
        if log:
            out.close()


def start_server(db, port) -> bool:
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    log = Path(db).parent / "server.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists() and log.stat().st_size > 1_000_000:
        log.unlink()
    args = [str(pyw if pyw.exists() else exe), "-X", "utf8", str(HERE / "server.py"), "--db", str(db),
            "--port", str(port), "--no-browser", "--idle-exit", str(IDLE_EXIT)]
    if not _spawn(args, HERE, log):
        return False
    for _ in range(50):
        time.sleep(0.1)
        if ping(port, 0.3):
            return True
    return False


def work_area():
    """주 모니터에서 작업 표시줄을 뺀 영역 (왼, 위, 오른, 아래)."""
    class RECT(ctypes.Structure):
        _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]
    rc = RECT()
    try:
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rc), 0):   # SPI_GETWORKAREA
            return rc.l, rc.t, rc.r, rc.b
    except Exception:
        pass
    return None


def geometry(area, ratio=0.42, min_w=720, max_w=1000):
    """화면 오른쪽에 세로로 긴 창: (x, y, 너비, 높이)."""
    left, top, right, bottom = area
    width = right - left
    w = min(width, int(max(min_w, min(max_w, width * ratio))))
    return right - w, top, w, bottom - top


def browser():
    for p in BROWSERS:
        exe = os.path.expandvars(p)
        if os.path.isfile(exe):
            return exe
    return None


def window_args(exe, port, profile, geom=None) -> list:
    args = [exe, f"--app=http://127.0.0.1:{port}/?w=app", f"--user-data-dir={profile}",
            "--no-first-run", "--no-default-browser-check", "--disable-sync"]
    if geom:
        x, y, w, h = geom
        args += [f"--window-position={x},{y}", f"--window-size={w},{h}"]
    return args


def open_window(port, profile, ratio=0.42) -> bool:
    exe = browser()
    if not exe:
        return False
    profile = Path(profile)
    profile.mkdir(parents=True, exist_ok=True)
    area = work_area()
    ok = _spawn(window_args(exe, port, profile, geometry(area, ratio) if area else None), HERE)
    if ok:
        (profile.parent / "window.opening").write_text(str(time.time()), encoding="utf-8")
    return ok


def _recently_opened(profile) -> bool:
    f = Path(profile).parent / "window.opening"
    try:
        return time.time() - float(f.read_text(encoding="utf-8")) < OPENING_GRACE
    except (OSError, ValueError):
        return False


def _vtuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return None


def stale(info) -> bool:
    """떠 있는 보기 서버가 이 프로그램보다 옛 판인가. 0.1.0은 판을 알려 주지 않았다. 더 새 판이면 그대로 둔다."""
    theirs = info.get("version")
    if theirs == VERSION:
        return False
    if theirs is None:
        return True
    a, b = _vtuple(theirs), _vtuple(VERSION)
    return a is None or b is None or a < b


def _alive(pid) -> bool:
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, int(pid))            # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259   # STILL_ACTIVE
    finally:
        k.CloseHandle(h)


def window_pids(profile) -> list:
    """이 창용 설정 폴더(profile)로 뜬 엣지·크롬 창의 맨 위 프로세스 번호. 평소 쓰는 엣지는 잡지 않는다."""
    ps = ("$p = $env:PDIFF_PROFILE.ToLower(); Get-CimInstance Win32_Process -Filter \"Name='msedge.exe' or Name='chrome.exe'\" | "
          "Where-Object { $_.CommandLine -and $_.CommandLine.ToLower().Contains('--user-data-dir=') -and "
          "$_.CommandLine.ToLower().Contains($p) -and $_.CommandLine -notmatch '--type=' } | "
          "ForEach-Object { $_.ProcessId }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                           text=True, timeout=20, env=dict(os.environ, PDIFF_PROFILE=str(profile)),
                           creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return []
    return [int(x) for x in r.stdout.split() if x.isdigit()]


def close_windows(profile) -> int:
    """그 창들만 닫는다(닫기 신호, 5초 안에 안 닫히면 끝냄). 닫은 수를 돌려준다."""
    pids = window_pids(profile)
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, timeout=10, creationflags=NO_WINDOW)
    for pid in pids:
        for _ in range(50):
            if not _alive(pid):
                break
            time.sleep(0.1)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=10,
                           creationflags=NO_WINDOW)
    return len(pids)


def retire(info, port, profile):
    """옛 판 보기 서버를 끄고 그 창도 닫는다 (창을 먼저 닫아야 옛 화면이 새 서버에 다시 붙지 않는다)."""
    close_windows(profile)
    pid = info.get("pid")
    if isinstance(pid, int) and pid > 0 and pid != os.getpid():
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    for _ in range(50):
        if ping(port, 0.2) is None:
            return
        time.sleep(0.1)


def ensure_viewer(cfg=None, force=False) -> str:
    """서버와 창이 떠 있게 한다. 무엇을 했는지 한 줄로 돌려준다(기록용)."""
    cfg = cfg or load_config()
    port = int(cfg.get("port", 8796))
    db = db_file()
    profile = data_dir() / "window"
    info = ping(port)
    if info and info.get("app") == "prompt-diff" and key(info.get("db") or "") == key(db) and stale(info):
        retire(info, port, profile)                      # 업데이트한 뒤: 옛 판 서버와 창을 새것으로
        info, force = None, True
    if info is None:
        if not start_server(db, port):
            return "보기 서버를 켜지 못했습니다"
        info = ping(port, 1.0)
    if not info or info.get("app") != "prompt-diff":
        return f"{port}번 포트를 다른 프로그램이 쓰고 있습니다"
    if key(info.get("db") or "") != key(db):
        return "다른 기록 파일을 보는 서버가 이미 떠 있습니다"
    if not force and (info.get("windows") or _recently_opened(profile)):
        return "창이 이미 떠 있습니다"
    if not open_window(port, profile, float(cfg.get("window_ratio", 0.42))):
        return "엣지·크롬을 찾지 못했습니다"
    return "창을 띄웠습니다"


if __name__ == "__main__":
    msg = ensure_viewer(force=True)
    print(msg)
    raise SystemExit(0 if msg == "창을 띄웠습니다" else 1)
