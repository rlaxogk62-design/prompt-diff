"""Claude Code 대화 기록(transcript, 한 줄에 JSON 하나)에서 이 프로그램이 쓰는 것만 읽는다.

- turn_log: 질문 하나가 진행된 부분(질문을 보낸 때의 파일 크기부터 끝까지)에서
  · 명령어·파이썬 등 파일을 바꿀 수 있는 도구가 돌던 시간대(windows) — 그 시간대에 바뀐 파일만 그 질문 몫으로 본다.
    다른 세션·프로그램이 같은 폴더를 고친 것이 이 질문에 잘못 붙지 않게 한다.
  · 사람이 멈췄는지(interrupted) — '[Request interrupted by user'로 시작하는 줄이 있으면 멈춘 것.
- 글 내용은 읽어 들이지 않는다. 도구 이름·시각·멈춤 표시만 본다.
"""

import json
import os
from datetime import datetime

SLACK = 2.0             # 도구 시간대 앞뒤로 이만큼(초)은 같은 시간대로 본다 (기록 시각과 파일 시각의 어긋남)
MAX_TAIL = 64 << 20     # 한 질문 몫으로 읽을 최대 크기 (넘으면 판단하지 않고 예전처럼 다 붙인다)

# 파일을 바꾸지 않는 도구 — 이 도구가 도는 동안 바뀐 파일은 이 질문 몫이 아니다.
# 파일 도구(Edit·Write 등)는 고칠 때마다 따로 기록하므로 여기서도 뺀다.
QUIET = {
    "Read", "Grep", "Glob", "LS", "WebFetch", "WebSearch", "ToolSearch", "TodoWrite", "TodoRead",
    "AskUserQuestion", "Skill", "NotebookRead", "TaskGet", "TaskList", "TaskOutput", "ExitPlanMode",
    "EnterPlanMode", "ListMcpResourcesTool", "ReadMcpResourceTool",
    "Edit", "Write", "MultiEdit", "NotebookEdit",
}
QUIET_PREFIX = ("mcp__ccd_", "mcp__visualize__")
STOP_MARK = "[Request interrupted by user"


def iso_ts(s):
    """'2026-01-02T03:04:05.678Z' → 초(유닉스 시각). 읽지 못하면 None."""
    if not isinstance(s, str) or not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def quiet(name: str) -> bool:
    return name in QUIET or name.startswith(QUIET_PREFIX)


def _texts(content):
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text":
                yield str(b.get("text") or "")


def size_of(path):
    try:
        return os.path.getsize(path) if path else None
    except OSError:
        return None


def turn_log(path, pos, end):
    """질문 하나의 진행 기록. 읽지 못하면 None (그때는 예전처럼 그 사이에 바뀐 파일을 다 이 질문 몫으로 본다).
    돌려주는 것: {"windows": [(시작, 끝)], "interrupted": bool}"""
    if not path or pos is None:
        return None
    try:
        size = os.path.getsize(path)
        if size < pos or size - pos > MAX_TAIL:
            return None
        with open(path, "rb") as fh:
            fh.seek(pos)
            data = fh.read()
    except OSError:
        return None
    starts, windows, interrupted = {}, [], False
    for raw in data.split(b"\n"):
        if b'"tool_use"' not in raw and b'"tool_result"' not in raw and b"Request interrupted" not in raw \
                and b"interruptedByShutdown" not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get("isSidechain"):
            continue
        if d.get("interruptedByShutdown"):
            interrupted = True
        ts = iso_ts(d.get("timestamp"))
        content = (d.get("message") or {}).get("content") if isinstance(d.get("message"), dict) else None
        if d.get("type") == "assistant" and isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use" and not quiet(str(b.get("name") or "")):
                    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                    starts[b.get("id")] = (ts, bool(inp.get("run_in_background")))
        elif d.get("type") == "user":
            if isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        st = starts.pop(b.get("tool_use_id"), None)
                        if st and st[0] is not None:          # 뒤에서 도는 명령은 질문이 끝날 때까지
                            windows.append((st[0], end if st[1] else (ts or end)))
            if any(t.startswith(STOP_MARK) for t in _texts(content)):
                interrupted = True
    for st, _bg in starts.values():                            # 결과를 받지 못한 도구(멈춤 등): 끝까지
        if st is not None:
            windows.append((st, end))
    return {"windows": windows, "interrupted": interrupted}


def covers(log, entry) -> bool:
    """이 질문의 도구 시간대 안에서 바뀐 파일인가 (log가 None이면 예전처럼 늘 그렇다고 본다).
    지운 파일은 고친 시각이 없으므로, 파일을 바꿀 수 있는 도구가 한 번이라도 돌았으면 이 질문 몫으로 본다."""
    if log is None:
        return True
    if not log["windows"]:
        return False
    if not entry:
        return True
    try:
        mtime = int(str(entry.get("s", "")).split(":")[1]) / 1e9
    except (IndexError, ValueError):
        return True
    return any(a - SLACK <= mtime <= b + SLACK for a, b in log["windows"])
