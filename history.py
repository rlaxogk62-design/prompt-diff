"""예전 대화 불러오기 — Claude Code가 이 PC에 남긴 대화 기록과 파일 백업에서 질문과 그 질문이 고친 파일을 되살린다.

읽는 곳 (이 PC 안, 읽기만 한다)
- 대화 기록: ~/.claude/projects/<폴더>/<세션>.jsonl  (CLAUDE_CONFIG_DIR가 있으면 그 아래)
- 파일 백업: ~/.claude/file-history/<세션>/<백업 이름>  — Claude Code가 되돌리기(rewind)용으로
  질문을 보낼 때마다, 그리고 파일 도구로 처음 고치기 직전에 남겨 두는 그 파일의 내용.

되살리는 법
- 질문: 사람이 보낸 글만 (도구 결과·요약·시스템 알림·명령 출력·멈춤 표시는 뺀다).
- 질문 k가 파일 도구(Edit·Write·MultiEdit·NotebookEdit)로 고친 파일마다
    바뀌기 전 = 질문 k를 보낼 때의 백업(그때 처음 고쳤으면 고치기 직전 백업)
    바뀐 뒤  = 다음 질문을 보낼 때의 백업. 다음 질문이 없으면 질문 k의 Edit·Write를 바뀌기 전 내용에 다시 해 본다.
  명령어·파이썬으로만 바뀐 파일은 백업이 없어 되살리지 못한다 (화면에 그렇게 적는다).
- 지키는 것: 내려받기·OneDrive·사용자 폴더 전체 같은 곳에서 연 세션은 읽지 않고, 세션 폴더 밖 파일·건너뛰는
  폴더(.git 등)·이 프로그램의 기록 폴더는 빼며, 비밀 파일(.env 등)·너무 큰 파일은 바뀐 사실만 남긴다.
- 실시간 기록(훅)이 있는 세션은 그 기록이 시작되기 전 질문만 불러온다 (같은 질문을 두 번 넣지 않게 prompt_id로 가린다).
"""

import bisect
import hashlib
import json
import os
import re
import time
import zlib
from pathlib import Path

from config import blocked_reason, data_dir, inside, key
from diffview import count_lines, decode
from scan import in_skipped_dir, kind_of
from transcript import STOP_MARK, iso_ts

FILE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def _needles(k, v):
    """한 줄 JSON에서 찾을 조각 — Claude Code는 빈칸 없이 쓰지만 빈칸 있는 모양도 받는다."""
    return (b'"%s":"%s' % (k, v), b'"%s": "%s' % (k, v))


_TOOL_NEEDLES = tuple(n for t in FILE_TOOLS for n in _needles(b"name", t.encode() + b'"'))
_SNAP = _needles(b"type", b"file-history-")
_TITLE = _needles(b"type", b'custom-title"')
_USER = _needles(b"type", b'user"')
_ASSISTANT = _needles(b"type", b'assistant"')


def _has(raw, needles):
    return any(n in raw for n in needles)

REMINDER = re.compile(r"\A\s*<system-reminder>.*?</system-reminder>\s*", re.S)
CMD_NAME = re.compile(r"<command-name>(.*?)</command-name>", re.S)
CMD_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)
TOOL_ID = re.compile(rb'"tool_use_id":\s*"([^"]+)"')
NOT_QUESTION = ("<local-command-stdout>", "<local-command-stderr>", "<local-command-caveat>", "<bash-input>",
                "<bash-stdout>", "<bash-stderr>", STOP_MARK)
MISSING = object()
RECHECK = 300          # 실시간 기록이 없는 세션의 대화 기록이 계속 바뀌면 이 초마다 한 번만 다시 읽는다


def claude_dir() -> Path:
    d = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(d) if d else Path.home() / ".claude"


def transcripts() -> list:
    """대화 기록 파일들, 최근에 바뀐 것부터. 하위 에이전트 기록(세션 폴더 안)은 넣지 않는다."""
    out = []
    try:
        for p in (claude_dir() / "projects").glob("*/*.jsonl"):
            try:
                st = p.stat()
            except OSError:
                continue
            out.append((st.st_mtime, st.st_size, p))
    except OSError:
        return []
    out.sort(key=lambda x: -x[0])
    return out


def prompt_text(d):
    """사람이 보낸 질문이면 그 글, 아니면 None."""
    if (d.get("type") != "user" or d.get("isSidechain") or d.get("isMeta") or d.get("isCompactSummary")
            or d.get("isVisibleInTranscriptOnly")):
        return None
    origin = d.get("origin")
    if isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
        return None
    c = (d.get("message") or {}).get("content") if isinstance(d.get("message"), dict) else None
    pics = 0
    if isinstance(c, str):
        text = c
    elif isinstance(c, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            return None
        text = "\n".join(str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text")
        pics = sum(1 for b in c if isinstance(b, dict) and b.get("type") == "image")
    else:
        return None
    while True:                                   # 앞에 붙은 시스템 알림은 떼어 낸다
        m = REMINDER.match(text)
        if not m:
            break
        text = text[m.end():]
    if "<command-name>" in text:                  # 빗금 명령(/이름 …)은 그 이름과 덧붙인 글만
        name, args = CMD_NAME.search(text), CMD_ARGS.search(text)
        text = ((name.group(1).strip() if name else "") + " " + (args.group(1).strip() if args else "")).strip()
    elif text.lstrip().startswith(NOT_QUESTION):
        return None
    text = text.strip()
    if not text and pics:
        text = f"(그림 {pics}장)"
    return text or None


def _norm(p, cwd):
    if not p:
        return None
    full = p if os.path.isabs(p) else os.path.join(cwd or "", p)
    return os.path.abspath(full)


def read_session(path: Path) -> dict:
    """대화 기록 한 파일 → 질문·백업·파일 도구 기록. 글 내용은 질문 문장만 꺼낸다."""
    s = {"sid": path.stem, "cwd": None, "title": None, "prompts": [], "snaps": {}, "first": {},
         "uses": {}, "results": {}, "last": None, "blocked": None}
    cur_pid = None
    with open(path, "rb") as fh:
        for no, raw in enumerate(fh):
            if _has(raw, _SNAP):
                _snapshot(s, raw, no)
                continue
            if _has(raw, _TITLE):
                try:
                    d = json.loads(raw)
                    if d.get("customTitle") and d.get("sessionId", s["sid"]) == s["sid"]:
                        s["title"] = str(d["customTitle"])
                except ValueError:
                    pass
                continue
            if _has(raw, _USER) and b'"tool_result"' not in raw:
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                if d.get("type") != "user" or d.get("isSidechain"):
                    continue
                if s["cwd"] is None and d.get("cwd"):
                    s["cwd"] = str(d["cwd"])
                    why = blocked_reason(s["cwd"])
                    if why:                        # 지켜보지 않는 곳에서 연 세션: 더 읽지 않는다
                        s["blocked"] = why
                        return s
                ts = iso_ts(d.get("timestamp"))
                if ts:
                    s["last"] = ts
                if not d.get("isMeta"):
                    cur_pid = d.get("promptId") or cur_pid
                text = prompt_text(d)
                if text is not None:
                    pid = d.get("promptId") or d.get("uuid")
                    cur_pid = pid
                    s["prompts"].append({"pid": pid, "uuid": d.get("uuid"), "text": text, "ts": ts, "line": no})
                continue
            if b'"tool_use"' in raw and _has(raw, _ASSISTANT) and _has(raw, _TOOL_NEEDLES):
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                if d.get("type") != "assistant" or d.get("isSidechain"):
                    continue
                ts = iso_ts(d.get("timestamp"))
                if ts:
                    s["last"] = ts
                for b in (d.get("message") or {}).get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in FILE_TOOLS:
                        inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                        s["uses"][b.get("id")] = {"name": b["name"], "input": inp, "line": no, "pid": cur_pid}
                continue
            if b'"tool_result"' in raw:
                ids = [i.decode("utf-8", "replace") for i in TOOL_ID.findall(raw)]
                if not any(i in s["uses"] for i in ids):
                    continue
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                if d.get("isSidechain"):
                    continue
                for b in (d.get("message") or {}).get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in s["uses"]:
                        s["results"][b["tool_use_id"]] = {"ok": not b.get("is_error"), "pid": d.get("promptId")}
    return s


def _snapshot(s, raw, no):
    try:
        d = json.loads(raw)
    except ValueError:
        return
    if d.get("type") == "file-history-snapshot":
        mid = d.get("messageId") or (d.get("snapshot") or {}).get("messageId")
        tb = (d.get("snapshot") or {}).get("trackedFileBackups") or {}
        cur = s["snaps"].setdefault(mid, {})
        s["first"].setdefault(mid, no)
        for p, ent in tb.items():
            full = _norm(p, s["cwd"])
            if full:
                cur[key(full)] = (ent or {}).get("backupFileName")
    elif d.get("type") == "file-history-delta":
        mid = d.get("snapshotMessageId")
        full = _norm(d.get("trackingPath"), s["cwd"])
        if mid and full:
            s["snaps"].setdefault(mid, {}).setdefault(key(full), (d.get("backup") or {}).get("backupFileName"))
            s["first"].setdefault(mid, no)


# ── 파일 내용 되살리기 ──
def _backup(sid, name):
    """백업 이름 → 내용(bytes). None이면 그때 파일이 없었음, MISSING이면 백업을 찾지 못함."""
    if name is None:
        return None
    f = claude_dir() / "file-history" / sid / name
    try:
        return f.read_bytes()
    except OSError:
        return MISSING


def _replay(data, ops):
    """바뀌기 전 내용에 Edit·Write를 차례로 다시 해 본다. 못 하면 MISSING."""
    if data is MISSING:
        return MISSING
    if data is None:
        text, crlf, bom = "", False, False
    else:
        bom = data.startswith(b"\xef\xbb\xbf")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return MISSING
        crlf = "\r\n" in text
        text = text.replace("\r\n", "\n")
    for name, inp in ops:
        if name == "Write":
            text = str(inp.get("content") or "").replace("\r\n", "\n")
            continue
        edits = inp.get("edits") if name == "MultiEdit" else [inp] if name == "Edit" else None
        if not isinstance(edits, list):
            return MISSING
        for e in edits:
            if not isinstance(e, dict):
                return MISSING
            old = str(e.get("old_string") or "").replace("\r\n", "\n")
            new = str(e.get("new_string") or "").replace("\r\n", "\n")
            if not old:
                if text:
                    return MISSING
                text = new
                continue
            if old not in text:
                return MISSING
            text = text.replace(old, new) if e.get("replace_all") else text.replace(old, new, 1)
    if crlf:
        text = text.replace("\n", "\r\n")
    return (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")


def _entry(data, name, max_bytes, blobs):
    """내용 → (지문, 종류). 글자 파일 내용만 보관한다 (비밀·큰 파일·글자 아닌 파일은 바뀐 사실만)."""
    if data is None:
        return None, None
    if data is MISSING:
        return None, "lost"
    kind = kind_of(name, len(data), max_bytes)
    if kind == "big":
        return None, "big"
    h = hashlib.sha1(data).hexdigest()
    if kind == "text":
        if b"\x00" in data[:8192]:
            return h, "binary"
        blobs[h] = data
    return h, kind


def build_turns(s, cfg, skip_pids=frozenset(), before=None) -> tuple:
    """읽은 세션 → 넣을 질문 목록과 보관할 내용. before(초)가 있으면 그보다 앞 질문만."""
    max_bytes = int(cfg.get("max_text_kb", 1024)) * 1024
    skip = {x.lower() for x in cfg.get("skip_dirs", [])}
    cwd = s["cwd"]
    root = {"path": os.path.abspath(cwd), "name": os.path.basename(os.path.abspath(cwd).rstrip("\\/")) or cwd} \
        if cwd else None
    order = sorted(s["first"].items(), key=lambda kv: kv[1])          # 백업 묶음이 처음 나온 줄 순서
    lines = [no for _mid, no in order]
    prompts = s["prompts"]
    by_pid = {}
    for tid, u in s["uses"].items():
        r = s["results"].get(tid)
        if not r or not r["ok"]:
            continue
        by_pid.setdefault(r["pid"] or u["pid"], []).append(u)
    turns, blobs = [], {}
    for k, p in enumerate(prompts):
        if p["pid"] in skip_pids or (before is not None and (p["ts"] or 0) >= before):
            continue
        ended = prompts[k + 1]["ts"] if k + 1 < len(prompts) else s["last"]
        t = {"pid": p["pid"], "prompt": p["text"], "started": p["ts"] or ended or 0,
             "ended": ended or p["ts"] or 0, "changes": []}
        turns.append(t)
        if not root:
            continue
        now_state = s["snaps"].get(p["uuid"], {})
        i = bisect.bisect_right(lines, p["line"])
        nxt = next((mid for mid, _no in order[i:] if mid != p["uuid"]), None)
        next_state = s["snaps"].get(nxt) if nxt else None
        files = {}
        for u in sorted(by_pid.get(p["pid"], []), key=lambda u: u["line"]):
            fp = u["input"].get("file_path") or u["input"].get("notebook_path")
            full = _norm(fp, cwd)
            if not full:
                continue
            files.setdefault(key(full), (full, []))[1].append((u["name"], u["input"]))
        for pk, (full, ops) in files.items():
            if (not inside(full, root["path"]) or blocked_reason(full, cfg) or inside(full, data_dir())
                    or in_skipped_dir(full, root, cfg) or os.path.basename(full).lower() in skip):
                continue
            bname = now_state.get(pk, MISSING)
            bdata = MISSING if bname is MISSING else _backup(s["sid"], bname)
            aname = next_state.get(pk, MISSING) if next_state is not None else MISSING
            adata = _backup(s["sid"], aname) if aname is not MISSING else MISSING
            if adata is MISSING and not any(n == "NotebookEdit" for n, _i in ops):
                adata = _replay(bdata, ops)
            name = os.path.basename(full)
            bh, bk = _entry(bdata, name, max_bytes, blobs)
            ah, ak = _entry(adata, name, max_bytes, blobs)
            if bk == ak == "lost":
                continue
            if bdata is not MISSING and adata is not MISSING and bh == ah and bk == ak:
                continue                                              # 질문을 지나고도 그대로
            kinds = {x for x in (bk, ak) if x}
            content = "lost" if "lost" in kinds else next((x for x in ("secret", "big", "binary") if x in kinds), "text")
            kind = "added" if bdata is None else "deleted" if adata is None else "modified"
            adds = dels = 0
            if content == "text":
                adds, dels = count_lines(decode(bdata) if bdata else "", decode(adata) if adata else "")
            rel = os.path.relpath(full, root["path"]).replace(os.sep, "/")
            t["changes"].append({"pkey": pk, "path": f"{root['name']}/{rel}", "kind": kind, "content": content,
                                 "before_hash": bh, "after_hash": ah, "adds": adds, "dels": dels})
    return turns, blobs, ([root] if root else [])


def import_one(store, cfg, path: Path, size, mtime) -> bool:
    """대화 기록 한 파일을 불러온다. 바뀐 게 있으면 True."""
    sid = path.stem
    s = read_session(path)
    if s["blocked"] or not s["prompts"]:            # 지켜보지 않는 곳은 다시 읽지 않고, 질문이 없으면 늘어날 때 다시
        store.note_import(sid, str(path), s["cwd"], s["title"], size, mtime, settled=1 if s["blocked"] else 0,
                          skip=s["blocked"] or "질문 없음")
        return False
    live = store.live_turns(sid)
    first_live = min((t["started"] for t in live), default=None)
    turns, blobs, roots = build_turns(s, cfg, frozenset(t["prompt_id"] for t in live if t["prompt_id"]), first_live)
    store.replace_imported(sid, s["cwd"], str(path), turns, blobs, roots)
    store.note_import(sid, str(path), s["cwd"], s["title"], size, mtime, settled=1 if live else 0, skip=None)
    return True


def import_all(store, cfg, log=None) -> int:
    """바뀐 대화 기록만 다시 읽는다. 불러온 세션 수를 돌려준다."""
    if not cfg.get("history", True):
        return 0
    marks = store.import_marks()
    done = 0
    for mtime, size, path in transcripts():
        m = marks.get(path.stem)
        if m and m["tsize"] == size and m["tmtime"] == mtime:
            continue
        if m and m["settled"] and m["tpath"] and key(m["tpath"]) == key(path):
            if not m["skip"] and m["tsize"] and size > m["tsize"]:      # 다 불러온 세션: 늘어난 끝에서 이름만 새로
                title = tail_title(path, m["tsize"])
                store.note_title(path.stem, title, size, mtime)
                if title:
                    store.bump()
            continue
        if m and m["imported"] and not m["settled"] and time.time() - m["imported"] < RECHECK:
            continue
        try:
            if import_one(store, cfg, path, size, mtime):
                done += 1
                store.bump()
        except Exception as e:                       # 한 세션을 못 읽어도 나머지는 계속
            if log:
                log(f"예전 대화 불러오기: {path.name}: {type(e).__name__}: {e}")
    return done


def tail_title(path: Path, start: int):
    """대화 기록의 start 뒤에 새로 붙은 줄에서 세션 이름(마지막 것)만 찾는다."""
    title = None
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            fh.seek(max(start, size - (32 << 20)))
            for raw in fh:
                if _has(raw, _TITLE):
                    try:
                        d = json.loads(raw)
                    except ValueError:
                        continue
                    if d.get("customTitle") and d.get("sessionId", path.stem) == path.stem:
                        title = str(d["customTitle"])
    except OSError:
        return None
    return title


def empty_manifest() -> bytes:
    return zlib.compress(json.dumps({}).encode("utf-8"), 6)
