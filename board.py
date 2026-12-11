"""보기 창이 받을 판 — 한 세션의 질문 목록과, 바뀐 파일마다 질문별 형광펜을 칠한 글.

파일 카드에는 칠한 줄과 그 앞뒤만 담고(작은 그림), 카드를 누르면 build_file로 전체를 보낸다.
같은 파일을 다시 계산하지 않도록 (세션, 파일, 기록 판본)으로 칠한 결과를 기억해 둔다.
"""

import re

from blame import USER, blame_file, encode_line, excerpt
from diffview import count_lines, decode

_CACHE = {}            # (세션, 파일) → (판본, 칠한 결과)
_CACHE_MAX = 400

# 다른 Claude 세션이 열어 준 세션의 첫 질문은 이런 모양으로 들어온다:
#   Background (from the session that started this one):\n…\nTask:\n<할 일>\nShared notes folder …
_STARTED_BY = "Background (from the session that started this one):"
_TASK = re.compile(r"^Task:[ \t]*\n?", re.M)
_AFTER_TASK = re.compile(r"^Shared notes folder\b", re.M)


def question_text(prompt) -> str:
    """질문 목록에 보일 글 — 다른 세션이 붙인 배경 설명은 빼고 'Task:' 다음 글만. 기록은 그대로 둔다."""
    p = prompt or ""
    if not p.lstrip().startswith(_STARTED_BY):
        return p
    m = _TASK.search(p)
    if not m:
        return p
    task = p[m.end():]
    cut = _AFTER_TASK.search(task)
    if cut:
        task = task[:cut.start()]
    return task.strip() or p


def sessions(store, limit=200) -> list:
    """세션 카드 목록. imported: 예전 대화에서 불러온 질문 수 (count와 같으면 다 불러온 세션)."""
    return [{"sid": r["session_id"], "short": (r["session_id"] or "")[:8], "started": r["started"] or r["opened"],
             "last": r["last"], "count": r["count"], "running": bool(r["running"]), "project": r["project"],
             "title": r["title"], "imported": r["imported"], "files": r["files"], "adds": r["adds"],
             "dels": r["dels"], "first": question_text(r["first"] or "")[:400], "opened": r["opened"]}
            for r in store.sessions(limit)]


def who(r) -> int:
    """기록 한 줄을 칠할 주인: 질문 번호(turn id), 창에서 직접 고친 것은 USER."""
    return USER if r["source"] == "user" else r["turn_id"]


def blame_input(rows) -> list:
    return [{"q": who(r), "content": r["content"], "before_hash": r["before_hash"], "after_hash": r["after_hash"]}
            for r in rows]


def _touch(rows) -> list:
    """파일 카드의 이름표: 질문마다 하나, 창에서 직접 고친 것은 몇 번이든 하나로 (마지막으로 고친 자리에)."""
    out = []
    for r in rows:
        t = {"q": who(r), "k": r["kind"], "src": r["source"], "live": bool(r["live"])}
        if t["src"] == "user":
            out = [o for o in out if o["src"] != "user"]
        out.append(t)
    return out


def _version(rows) -> str:
    return f"{len(rows)}:{rows[-1]['id']}:{max(r['updated'] or 0 for r in rows):.6f}"


def _blamed(store, sid, pkey, rows):
    v = _version(rows)
    hit = _CACHE.get((sid, pkey))
    if hit and hit[0] == v:
        return v, hit[1]
    texts = {}

    def get_text(h):
        if h not in texts:
            raw = store.get_blob(h)
            texts[h] = None if raw is None else decode(raw)
        return texts[h]

    res = blame_file(blame_input(rows), get_text)
    res["enc"] = [encode_line(ln, res["groups"], set()) for ln in res["lines"]]
    res["net"] = _net(rows, get_text)
    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.clear()
    _CACHE[(sid, pkey)] = (v, res)
    return v, res


def _net(rows, get_text):
    """(더한 줄, 지운 줄): 이 세션에서 처음 기록된 모습 → 지금 모습의 순수 차이 (Claude Code 바뀐 파일 목록처럼).
    글이 아닌 기록이 섞였거나 그 판의 내용이 남아 있지 않으면 None — 셀 수 없으면 보이지 않는다."""
    if any(r["content"] != "text" for r in rows):
        return None
    b, a = rows[0]["before_hash"], rows[-1]["after_hash"]
    bt = get_text(b) if b else ""
    at = get_text(a) if a else ""
    if bt is None or at is None:
        return None
    return count_lines(bt, at)


def _groups(res, lines) -> dict:
    """줄에 나오는 묶음만: 묶음 번호 → [질문, 종류, 바뀌기 전 글]."""
    out = {}
    for segs in lines:
        for seg in segs:
            g = seg[2]
            if g and g not in out and g in res["groups"]:
                d = res["groups"][g]
                out[g] = [d["q"], d["k"], d["was"]]
    return out


def build_board(store, sid) -> dict:
    turns = store.session_turns(sid)
    rank = {t["id"]: i for i, t in enumerate(turns)}          # 질문 차례 = 보낸 때 순서 (불러온 질문이 앞에 끼어도)
    questions = [{"id": t["id"], "n": i + 1, "prompt": question_text(t["prompt"]), "status": t["status"],
                  "started": t["started"], "ended": t["ended"], "files": t["files"],
                  "adds": t["adds"], "dels": t["dels"], "imported": t["src"] == "import"}
                 for i, t in enumerate(turns)]
    by_file = {}
    for r in store.session_changes(sid):
        by_file.setdefault(r["pkey"], []).append(r)

    files = []
    for pkey, rows in by_file.items():
        v, res = _blamed(store, sid, pkey, rows)
        last = rows[-1]
        f = {"pkey": pkey, "path": last["path"], "content": last["content"], "v": v,
             "state": "deleted" if last["kind"] == "deleted" else "live",
             "touch": _touch(rows),
             "readable": res["readable"], "nlines": len(res["enc"]),
             "last": last["turn_id"], "rank": rank.get(last["turn_id"], -1), "order": last["id"]}
        net = res.get("net")
        if net:
            f["adds"], f["dels"] = net
        if res["readable"]:
            blocks, cut = excerpt(res["enc"])
            f["blocks"], f["more"] = blocks, cut
            f["groups"] = _groups(res, [ln for b in blocks for ln in b["lines"]])
        files.append(f)
    # 가장 최근 질문이 고친 파일이 위로, 같은 질문 안에서는 고친 차례대로
    files.sort(key=lambda f: (-f["rank"], f["order"]))
    info = store.session_info(sid)
    imported = sum(1 for q in questions if q["imported"])
    return {"sid": sid, "questions": questions, "files": files, "title": info["title"] if info else None,
            "project": (info["project"] if info else None) or (store.session_project(sid)),
            "imported": imported}


def build_file(store, sid, pkey):
    rows = store.session_changes(sid, pkey)
    if not rows:
        return None
    v, res = _blamed(store, sid, pkey, rows)
    if not res["readable"]:
        return {"v": v, "lines": [], "groups": {}}
    return {"v": v, "lines": res["enc"], "groups": _groups(res, res["enc"])}
