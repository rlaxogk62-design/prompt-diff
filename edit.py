"""창에서 직접 고치기와 VS Code로 열기 — 보기 창에서 누른 파일을 그 자리에서 고쳐 저장하거나 VS Code로 연다.

지키는 것
- 그 세션이 지켜보는 폴더 안의 글자 파일만 고친다. 비밀 파일(.env 등)·글자가 아닌 파일·1MB가 넘는 파일·
  지운 파일·기록 폴더·건너뛰는 폴더(.git 등)·바로가기(링크)는 읽기만.
- 창에서 연 뒤에 파일이 바뀌었으면 저장하지 않는다 (연 때의 지문과 견준다).
- 질문에 답을 쓰는 중이면(그 폴더를 지켜보는 질문이 running) 저장하지 않는다. 답을 중간에 멈추면 Stop 훅이
  오지 않아 그 질문이 다음 질문 때까지 running으로 남는다. 그래서 사람이 '그래도 저장'을 누르면(force) 그 질문을
  지금 파일 상태로 '중간에 멈춤' 마감한 뒤 쓴다 — 다음 질문을 보낼 때 기록기(hook.py)가 하는 것과 같은 마감이라,
  창에서 고친 글이 그 질문의 변경에 섞이지 않는다.
- 줄바꿈(CRLF·LF)과 BOM은 원래 파일 그대로 쓴다. 줄바꿈이 섞인 파일과 UTF-8이 아닌 파일(cp949 등)은 읽기만.
- 저장한 것은 기록(user_edits)에 남겨 '창에서 직접 고침'(회색)으로 칠한다.

VS Code로 열기: 파일을 실행하지 않고 VS Code에 '열 파일'로만 넘긴다(처음 칠한 줄로). 비밀 파일·글자가 아닌 파일·
지운 파일·지켜보는 폴더 밖은 열지 않는다. 1MB가 넘는 글자 파일은 열기만 된다(고치기는 안 됨).
VS Code에는 Claude 세션 전용 환경값을 넘기지 않고, 시작 메뉴로 켤 때와 같은 이 사용자의 기본 환경을 준다.

경로는 창이 보낸 것을 쓰지 않는다. 기록에 있는 파일(pkey)만 받고, 실제 경로는 그 질문이 지켜보던 폴더와
기록된 상대 경로로 다시 만든 뒤 pkey와 같은지 확인한다.
"""

import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import board
import hook
from blame import GAP, blame_file, encode_line
from config import blocked_reason, inside, key
from diffview import count_lines, decode
from scan import in_skipped_dir, kind_of, scan

BOM = b"\xef\xbb\xbf"
_LOCK = threading.Lock()          # 저장은 한 번에 하나씩
CHANGED = "창에서 연 뒤에 파일이 바뀌어 저장하지 않았습니다. '그만두기'를 누르고 다시 열어 고쳐 주세요."
RUNNING = ("질문에 답을 쓰는 중이라 저장하지 않았습니다. 답이 끝난 뒤 다시 저장하세요. "
           "답을 중간에 멈췄다면 '그래도 저장'을 누르세요 — 그 질문은 지금까지 바뀐 것으로 마감합니다.")


class Refuse(Exception):
    """고치거나 저장하지 못하는 까닭. code는 창이 다르게 다룰 때 쓴다 (running·changed 등)."""

    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def _max_bytes(cfg) -> int:
    return int(cfg.get("max_text_kb", 1024)) * 1024


def _real_path(store, row, pkey):
    """기록 한 줄 → (실제 경로, 그 질문이 지켜보던 폴더). 못 찾으면 (None, None)."""
    t = store.turn(row["turn_id"])
    if not t:
        return None, None
    disp = row["path"] or ""
    for r in json.loads(t["roots"] or "[]"):
        pre = r["name"] + "/"
        if disp.startswith(pre):
            real = os.path.join(r["path"], *disp[len(pre):].split("/"))
            if key(real) == pkey:
                return real, r
    return None, None


KINDS = {"secret": "비밀 파일", "big": "1MB가 넘는 파일"}


def _target(store, sid, pkey, cfg, data_dir, allow_big=False):
    """고쳐도 되는 파일인지 경로·종류로 본다 (내용은 읽지 않는다) → (실제 경로, 지켜보던 폴더, 기록 줄들).
    allow_big이면 VS Code로 열기용: 1MB가 넘는 글자 파일도 받는다."""
    ok = ("text", "big") if allow_big else ("text",)
    rows = store.session_changes(sid, pkey)
    if not rows:
        raise Refuse("gone", "이 세션 기록에 없는 파일")
    last = rows[-1]
    ref = next((r for r in reversed(rows) if r["source"] != "user"), last)   # 질문이 남긴 기록에서 경로를 찾는다
    if last["kind"] == "deleted":
        raise Refuse("ro", "지운 파일")
    if last["content"] not in ok:
        raise Refuse("ro", KINDS.get(last["content"], "글자 파일이 아님"))
    real, root = _real_path(store, ref, pkey)
    if not real or not inside(real, root["path"]):
        raise Refuse("ro", "지켜보는 폴더 밖")
    if inside(real, data_dir):
        raise Refuse("ro", "기록 폴더 안의 파일")
    if blocked_reason(real, cfg) or in_skipped_dir(real, root, cfg):
        raise Refuse("ro", "지켜보지 않는 곳")
    if os.path.islink(real) or not inside(os.path.realpath(real), os.path.realpath(root["path"])):
        raise Refuse("ro", "바로가기(링크) 파일")
    try:
        st = os.stat(real)
    except OSError:
        raise Refuse("ro", "지금 없는 파일")
    kind = kind_of(os.path.basename(real), st.st_size, _max_bytes(cfg))
    if kind not in ok:
        raise Refuse("ro", KINDS.get(kind, "글자 파일이 아님"))
    return real, root, rows


def _shape(data: bytes, cfg):
    """파일 내용 → (줄바꿈을 \\n으로 맞춘 글, 'crlf'·'lf', BOM 여부). 고칠 수 없는 내용이면 Refuse."""
    if len(data) > _max_bytes(cfg):
        raise Refuse("ro", "1MB가 넘는 파일")
    if b"\x00" in data[:8192]:
        raise Refuse("ro", "글자 파일이 아님")
    bom = data.startswith(BOM)
    try:
        text = data[len(BOM) if bom else 0:].decode("utf-8")
    except UnicodeDecodeError:
        raise Refuse("ro", "UTF-8이 아닌 글자 파일(cp949 등)")
    crlf = text.count("\r\n")
    if "\r" in text.replace("\r\n", ""):
        raise Refuse("ro", "줄바꿈이 섞인 파일")
    if crlf and text.count("\n") != crlf:
        raise Refuse("ro", "줄바꿈(CRLF·LF)이 섞인 파일")
    return text.replace("\r\n", "\n"), ("crlf" if crlf else "lf"), bom


def why_not(store, sid, pkey, cfg, data_dir):
    """파일 카드용: 고칠 수 있으면 None, 아니면 짧은 까닭 (내용은 읽지 않는다)."""
    try:
        _target(store, sid, pkey, cfg, data_dir)
        return None
    except Refuse as e:
        return e.msg


def access(store, sid, pkey, cfg, data_dir):
    """파일 카드용: (고치기, VS Code로 열기) 각각 되면 None, 아니면 짧은 까닭 (내용은 읽지 않는다)."""
    try:
        real, _root, rows = _target(store, sid, pkey, cfg, data_dir, allow_big=True)
        big = rows[-1]["content"] == "big" or os.path.getsize(real) > _max_bytes(cfg)
    except Refuse as e:
        return e.msg, e.msg
    except OSError:
        return "지금 없는 파일", "지금 없는 파일"
    return (KINDS["big"] if big else None), None        # 큰 글자 파일은 VS Code로 열기만


def _highlight(store, rows, disk_text, plain, disk_hash):
    """지금 파일 내용에 질문별 칠을 입힌다. 기록 뒤에 질문 밖에서 바뀐 곳이 있으면 회색(GAP)으로 이어 칠한다.
    칠을 이어 갈 수 없으면(기록에 내용이 없는 등) 칠 없는 줄로 돌려준다 (plain: 줄바꿈을 \\n으로 맞춘 글)."""
    texts = {"disk": disk_text}

    def get_text(h):
        if h not in texts:
            raw = store.get_blob(h)
            texts[h] = None if raw is None else decode(raw)
        return texts[h]

    changes = board.blame_input(rows)
    if rows[-1]["after_hash"] != disk_hash:
        changes.append({"q": GAP, "content": "text", "before_hash": rows[-1]["after_hash"], "after_hash": "disk"})
    res = blame_file(changes, get_text)
    if not res["readable"] or res["state"] != "live":
        return [[[ln, 0, 0]] if ln else [] for ln in plain.split("\n")], {}
    enc = [encode_line(ln, res["groups"], set()) for ln in res["lines"]]
    return enc, board._groups(res, enc)


def doc(store, sid, pkey, cfg, data_dir) -> dict:
    """고치기 시작할 때: 지금 디스크에 있는 내용과 그 칠, 저장할 때 견줄 지문."""
    try:
        real, _root, rows = _target(store, sid, pkey, cfg, data_dir)
        data = Path(real).read_bytes()
        text, nl, bom = _shape(data, cfg)
    except OSError:
        return {"ok": False, "code": "io", "msg": "파일을 읽지 못했습니다"}
    except Refuse as e:
        return {"ok": False, "code": e.code, "msg": f"고칠 수 없는 파일입니다 — {e.msg}"}
    h = _sha1(data)
    lines, groups = _highlight(store, rows, decode(data), text, h)
    return {"ok": True, "text": text, "base": h, "nl": nl, "bom": bom, "lines": lines, "groups": groups}


def _running_for(store, real):
    """이 파일을 지켜보는 질문 가운데 답을 쓰는 중인 것들 (모든 세션)."""
    return [t for t in store.running_all()
            if any(inside(real, r["path"]) for r in json.loads(t["roots"] or "[]"))]


def _cut(store, turns, cfg):
    """'그래도 저장': running으로 남은 질문을 지금 파일 상태로 '중간에 멈춤' 마감한다 (파일에 쓰기 전에)."""
    for t in turns:
        after, _notes = scan(json.loads(t["roots"] or "[]"), cfg, store)
        with store.tx():
            cur = store.turn(t["id"])
            if cur and cur["status"] == "running":
                hook.finalize(store, cur, after, "cut")
                store.bump()


def save(store, sid, pkey, base, text, force, cfg, data_dir) -> dict:
    """창에서 고친 글을 실제 파일에 쓰고 기록에 남긴다."""
    if not isinstance(text, str) or not isinstance(base, str):
        return {"ok": False, "code": "bad", "msg": "저장할 내용이 없습니다"}
    with _LOCK:
        try:
            real, _root, rows = _target(store, sid, pkey, cfg, data_dir)
            running = _running_for(store, real)
            if running and not force:
                raise Refuse("running", RUNNING)
            old = Path(real).read_bytes()
            if _sha1(old) != base:
                raise Refuse("changed", CHANGED)
            _text, nl, bom = _shape(old, cfg)
            body = text.replace("\r\n", "\n").replace("\r", "\n")
            try:
                new = (BOM if bom else b"") + (body.replace("\n", "\r\n") if nl == "crlf" else body).encode("utf-8")
            except UnicodeEncodeError:
                raise Refuse("bad", "파일에 쓸 수 없는 글자가 들어 있어 저장하지 않았습니다")
            if len(new) > _max_bytes(cfg):
                raise Refuse("big", "1MB가 넘어 저장하지 않았습니다")
            if new == old:
                return {"ok": True, "same": True}
            if running:
                try:
                    _cut(store, running, cfg)
                except Exception:
                    raise Refuse("io", "답을 쓰는 중인 질문을 마감하지 못해 저장하지 않았습니다. 잠시 뒤 다시 저장하세요.")
            with open(real, "r+b") as fh:                  # 제자리에 쓴다 (파일 이름·속성은 그대로)
                if fh.read() != old:                       # 그사이 바뀌었으면 쓰지 않는다
                    raise Refuse("changed", CHANGED)
                fh.seek(0)
                fh.write(new)
                fh.truncate()
                fh.flush()
                os.fsync(fh.fileno())
        except Refuse as e:
            return {"ok": False, "code": e.code, "msg": e.msg}
        except OSError:
            return {"ok": False, "code": "io", "msg": "파일에 쓰지 못했습니다 (다른 프로그램이 쓰고 있을 수 있습니다)"}

        try:
            adds, dels = count_lines(decode(old), decode(new))
            with store.tx():
                store.put_blob(_sha1(old), old)
                store.put_blob(_sha1(new), new)
                store.add_user_edit(sid, store.last_done_turn_id(sid), pkey, rows[-1]["path"],
                                    _sha1(old), _sha1(new), adds, dels)
                store.bump()
        except Exception:
            return {"ok": True, "note": "파일은 저장했지만 기록에 남기지 못했습니다 (다음 질문 때 회색으로 보입니다)"}
        return {"ok": True}


# ── VS Code로 열기 ──
def vscode_exe():
    """이 PC의 VS Code 실행 파일 (없으면 None)."""
    cands = []
    for base, sub in ((os.environ.get("LOCALAPPDATA"), ("Programs", "Microsoft VS Code")),
                      (os.environ.get("ProgramFiles"), ("Microsoft VS Code",)),
                      (os.environ.get("ProgramFiles(x86)"), ("Microsoft VS Code",))):
        if base:
            cands.append(os.path.join(base, *sub, "Code.exe"))
    w = shutil.which("code")                       # ...\Microsoft VS Code\bin\code.cmd → 그 위 폴더의 Code.exe
    if w:
        cands.append(os.path.join(os.path.dirname(os.path.dirname(w)), "Code.exe"))
    return next((c for c in cands if os.path.isfile(c)), None)


def _user_env() -> dict:
    """새로 켜는 VS Code에 줄 환경: 시작 메뉴로 켤 때와 같은 이 사용자의 기본 환경.
    보기 서버는 Claude Code가 켠 것이라 세션 전용 값(CLAUDE_*·ANTHROPIC_* 등, 열쇠 포함)을 물려받는다 — 넘기지 않는다."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            adv = ctypes.WinDLL("advapi32", use_last_error=True)
            uenv = ctypes.WinDLL("userenv", use_last_error=True)
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
            uenv.CreateEnvironmentBlock.argtypes = [ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.BOOL]
            uenv.DestroyEnvironmentBlock.argtypes = [ctypes.c_void_p]
            tok = wintypes.HANDLE()
            if adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008 | 0x0002 | 0x0004, ctypes.byref(tok)):
                blk = ctypes.c_void_p()
                try:
                    made = uenv.CreateEnvironmentBlock(ctypes.byref(blk), tok, False)
                finally:
                    k32.CloseHandle(tok)
                if made:
                    try:
                        env, p = {}, blk.value
                        while True:
                            s = ctypes.wstring_at(p)
                            if not s:
                                break
                            k, sep, v = s.partition("=")
                            if sep and k:                  # '=C:=C:\\' 같은 숨은 줄은 건너뛴다
                                env[k] = v
                            p += (len(s.encode("utf-16-le")) // 2 + 1) * ctypes.sizeof(ctypes.c_wchar)
                    finally:
                        uenv.DestroyEnvironmentBlock(blk)
                    if env:
                        return env
        except Exception:
            pass
    drop = ("CLAUDE", "ANTHROPIC", "PDIFF_", "VSCODE_", "ELECTRON_RUN_AS_NODE")
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(drop)}


def _raise_window(name, timeout=20.0):
    """VS Code 창(제목에 파일 이름이 든 것)이 뜨면 맨 앞으로 올린다.
    이 서버는 화면 앞 프로그램이 아니라서 그냥 켜면 윈도가 VS Code를 뒤에 띄운다(2026-12-10 시험에서 확인).
    그래서 지금 앞에 있는 창(보통 보기 창)의 입력 줄에 잠깐 붙어서 올린다."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        for fn in ("IsWindowVisible", "IsIconic", "BringWindowToTop", "SetForegroundWindow", "GetWindowTextLengthW"):
            getattr(u32, fn).argtypes = [wintypes.HWND]
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
                                     wintypes.UINT]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                   ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]

        def is_code(h):
            pid = wintypes.DWORD()
            u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            ph = k32.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
            if not ph:
                return False
            buf, n = ctypes.create_unicode_buffer(520), wintypes.DWORD(520)
            try:
                return bool(k32.QueryFullProcessImageNameW(ph, 0, buf, ctypes.byref(n))) \
                    and os.path.basename(buf.value).lower() == "code.exe"
            finally:
                k32.CloseHandle(ph)

        def find():
            hit = []

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def each(h, _):
                n = u32.GetWindowTextLengthW(h)
                if n and u32.IsWindowVisible(h):
                    b = ctypes.create_unicode_buffer(n + 1)
                    u32.GetWindowTextW(h, b, n + 1)
                    if name in b.value and is_code(h):
                        hit.append(h)
                        return False
                return True

            u32.EnumWindows(each, 0)
            return hit[0] if hit else None

        end = time.time() + timeout
        while time.time() < end:
            h = find()
            if h:
                time.sleep(0.3)
                u32.PeekMessageW(ctypes.byref(wintypes.MSG()), None, 0, 0, 0)    # 이 스레드에 입력 줄을 만든다
                fg = u32.GetForegroundWindow()
                fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
                me = k32.GetCurrentThreadId()
                att = bool(fg_tid and fg_tid != me and u32.AttachThreadInput(me, fg_tid, True))
                try:
                    if u32.IsIconic(h):
                        u32.ShowWindow(h, 9)                                     # SW_RESTORE
                    u32.BringWindowToTop(h)
                    u32.SetForegroundWindow(h)
                finally:
                    if att:
                        u32.AttachThreadInput(me, fg_tid, False)
                return
            time.sleep(0.25)
    except Exception:
        return


def _launch(exe, real, line):
    """VS Code에 파일을 넘긴다 (-g 파일:줄). 셸을 거치지 않으므로 파일 이름의 특수문자가 명령으로 읽히지 않는다.
    보기 서버는 Claude 앱이 켠 프로세스 묶음(job) 안에 있을 수 있다 — 그 묶음이 닫혀도 VS Code는 남도록
    묶음에서 빼서 켠다(윈도가 허락하지 않으면 그냥 켠다)."""
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    env = _user_env()
    for extra in ((breakaway, 0) if breakaway else (0,)):
        try:
            subprocess.Popen([exe, "-g", f"{real}:{line}"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags | extra)
            break
        except OSError:
            if not extra:
                raise
    threading.Thread(target=_raise_window, args=(os.path.basename(real),), daemon=True).start()


def _first_line(store, rows, real, cfg) -> int:
    """지금 파일에서 처음 칠한 줄 (못 찾으면 1)."""
    try:
        if os.path.getsize(real) > _max_bytes(cfg):
            return 1
        data = Path(real).read_bytes()
        text = decode(data)
        lines, _groups = _highlight(store, rows, text, text.replace("\r\n", "\n").replace("\r", "\n"), _sha1(data))
    except Exception:
        return 1
    return next((i + 1 for i, segs in enumerate(lines) if any(q for _t, q, _g in segs)), 1)


def open_file(store, sid, pkey, cfg, data_dir) -> dict:
    """VS Code로 실제 파일을 연다 (처음 칠한 줄로)."""
    try:
        real, _root, rows = _target(store, sid, pkey, cfg, data_dir, allow_big=True)
    except Refuse as e:
        return {"ok": False, "code": e.code, "msg": f"VS Code로 열 수 없는 파일입니다 — {e.msg}"}
    exe = vscode_exe()
    if not exe:
        return {"ok": False, "code": "novscode", "msg": "이 PC에서 VS Code를 찾지 못했습니다. '창에서 보기'로 보세요."}
    line = _first_line(store, rows, real, cfg)
    try:
        _launch(exe, real, line)
    except OSError:
        return {"ok": False, "code": "io", "msg": "VS Code를 켜지 못했습니다"}
    return {"ok": True, "line": line}
