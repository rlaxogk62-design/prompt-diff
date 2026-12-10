"""Claude Code hooks 입구 — 질문마다 무엇이 바뀌었는지 기록한다.

Claude Code가 이 파일을 세 번 부른다 (.claude/settings.json의 hooks):
  UserPromptSubmit  질문을 보낼 때 — 지켜보는 폴더를 훑어 '질문 전' 지문을 남기고, 보기 창이 닫혀 있으면 띄운다
  PostToolUse       Claude가 파일 도구(Edit·Write 등)로 고칠 때마다 — 그 파일을 바로 기록한다(실시간)
  Stop              답이 끝날 때 — 다시 훑어 질문 전과 비교한다 (파이썬·명령어로 바뀐 파일까지)

꼭 지키는 것
- 표준출력에는 아무것도 쓰지 않는다. UserPromptSubmit에서 쓰면 그 글이 Claude 문맥에 들어간다.
- 종료 코드는 언제나 0. 2를 내면 질문이 막히거나(UserPromptSubmit) Claude가 멈추지 못한다(Stop).
- 오류는 기록 폴더의 hook-errors.log에만 남긴다.
"""

import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from config import blocked_reason, data_dir, db_file, inside, key, load_config, resolve_roots  # noqa: E402
from diffview import count_lines, decode  # noqa: E402
from scan import in_skipped_dir, same, scan, scan_one  # noqa: E402
from store import Store  # noqa: E402


def _log(msg: str):
    try:
        f = db_file().parent / "hook-errors.log"
        f.parent.mkdir(parents=True, exist_ok=True)
        if f.exists() and f.stat().st_size > 1_000_000:
            f.unlink()
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg.rstrip() + "\n")
    except Exception:
        pass


def write_change(store, tid, pk, b, a, source, live):
    kind = "added" if not b else "deleted" if not a else "modified"
    ent = a or b
    content = "text"
    for e in (b, a):
        if e and e["k"] != "text":
            content = e["k"]
    adds = dels = 0
    if content == "text":
        bt = decode(store.get_blob(b["h"])) if b else ""
        at = decode(store.get_blob(a["h"])) if a else ""
        adds, dels = count_lines(bt, at)
    store.upsert_change(tid, pk, ent["p"], kind, content, b, a, source, adds, dels, live)


def finalize(store, turn, after, status):
    """질문 전 지문과 지금 지문을 견줘 바뀐 파일을 확정한다."""
    before = store.manifest(turn)
    tool = store.tool_keys(turn["id"])
    have = store.change_keys(turn["id"])
    for pk in set(before) | set(after):
        b, a = before.get(pk), after.get(pk)
        if same(b, a):
            if pk in have:
                store.delete_change(turn["id"], pk)
            continue
        write_change(store, turn["id"], pk, b, a, "tool" if pk in tool else "other", 0)
    store.finish(turn["id"], status)


def _sid(d) -> str:
    return str(d.get("session_id") or "no-session")


def on_prompt(d):
    cfg = load_config()
    store = Store(db_file())
    sid = _sid(d)
    project = os.environ.get("CLAUDE_PROJECT_DIR") or d.get("cwd") or os.getcwd()
    roots, notes = resolve_roots(cfg, project)
    man, scan_notes = scan(roots, cfg, store)
    notes += scan_notes

    # 앞 질문이 Stop 없이 끝났으면(중간에 멈춤 등) 지금 상태로 마감한다
    pending = []
    for t in store.running(sid):
        troots = json.loads(t["roots"])
        after = man if [r["path"] for r in troots] == [r["path"] for r in roots] else scan(troots, cfg, store)[0]
        pending.append((t, after))

    with store.tx():
        for t, after in pending:
            finalize(store, t, after, "cut")
        store.new_turn(sid, d.get("prompt_id"), project, str(d.get("prompt") or ""), roots, man, notes)
        store.bump()
    store.close()

    if cfg.get("window", True):            # 보기 창이 닫혀 있으면 띄운다 (실패해도 질문은 막지 않음)
        try:
            import window
            msg = window.ensure_viewer(cfg)
            if msg not in ("창을 띄웠습니다", "창이 이미 떠 있습니다"):
                _log("보기 창: " + msg)
        except Exception:
            _log(traceback.format_exc())


def on_tool(d):
    ti = d.get("tool_input") if isinstance(d.get("tool_input"), dict) else {}
    tr = d.get("tool_response") if isinstance(d.get("tool_response"), dict) else {}
    fp = ti.get("file_path") or ti.get("notebook_path") or tr.get("filePath")
    if not fp:
        return
    if not os.path.isabs(fp):
        fp = os.path.join(d.get("cwd") or os.getcwd(), fp)
    fp = os.path.abspath(fp)

    store = Store(db_file())
    turn = store.turn_for(_sid(d), d.get("prompt_id"))
    if not turn:
        return
    cfg = load_config()
    roots = json.loads(turn["roots"])
    root = next((r for r in roots if inside(fp, r["path"])), None)
    if (not root or blocked_reason(fp, cfg) or inside(fp, data_dir())
            or in_skipped_dir(fp, root, cfg)):
        return

    pk = key(fp)
    entry = scan_one(fp, root, cfg, store)
    with store.tx():
        store.add_tool_edit(turn["id"], pk, str(d.get("tool_name") or ""), d.get("agent_id"))
        if store.turn(turn["id"])["status"] != "running":
            store.mark_tool(turn["id"], pk)       # 답이 이미 끝났으면 누가 고쳤는지만 바로잡는다
        else:
            before = store.manifest(turn).get(pk)
            if same(before, entry):
                store.delete_change(turn["id"], pk)
            else:
                write_change(store, turn["id"], pk, before, entry, "tool", 1)
        store.bump()


def on_stop(d):
    store = Store(db_file())
    turn = store.turn_for(_sid(d), d.get("prompt_id"))
    if not turn or turn["status"] != "running":
        return
    cfg = load_config()
    after, _ = scan(json.loads(turn["roots"]), cfg, store)
    with store.tx():
        turn = store.turn(turn["id"])
        if turn["status"] == "running":
            finalize(store, turn, after, "done")
            store.bump()


def handle(d: dict):
    ev = d.get("hook_event_name")
    if ev == "UserPromptSubmit":
        on_prompt(d)
    elif ev == "PostToolUse":
        on_tool(d)
    elif ev == "Stop":
        on_stop(d)


def main():
    sys.stdout = open(os.devnull, "w", encoding="utf-8")   # Claude 문맥에 글이 들어가지 않게
    try:
        raw = sys.stdin.buffer.read()
        d = json.loads(raw.decode("utf-8-sig")) if raw.strip() else {}
        if isinstance(d, dict):
            handle(d)
    except BaseException:
        _log(traceback.format_exc())
    raise SystemExit(0)


if __name__ == "__main__":
    main()
