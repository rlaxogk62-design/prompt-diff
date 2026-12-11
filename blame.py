"""질문별 형광펜 — 파일의 글자마다 '마지막으로 바꾼 질문'을 기록에서 차례로 이어 계산한다.

한 세션에서 한 파일이 바뀐 기록(질문마다 바뀌기 전·뒤 내용)을 질문 순서대로 따라간다.
그대로 남은 글자는 앞의 칠을 물려받고, 새로 들어오거나 바뀐 글자는 그 질문의 칠을 받는다
(git blame과 같은 원리를 질문 단위로).

- 질문과 질문 사이에 질문 밖에서 바뀐 곳(사람이 직접 고침 등)은 GAP(-1)으로 칠한다.
- 보기 창에서 직접 고쳐 저장한 곳은 USER(-2)로 칠한다 (색은 GAP과 같은 회색, 이름표만 다르다).
- 지운 곳은 남은 글자가 없으므로 지운 글을 묶음(group)에 적어 두고, 그 자리를 가리킨다.
  · 줄 안에서 지운 글(kind del) → 그 글자 자리(marks). 창에서는 그 자리에 흐린 글 + 질문 색 취소선.
  · 통째로 지운 줄(kind dl) → 다음 줄 앞(pre)이나, 파일 끝이면 마지막 줄 뒤(post). 창에서는 '−' 유령 줄.
  · 한 낱말 안에서 바뀐 곳(AAA → AAB)은 지운 글자만 그 자리에 둔다: AA + 지운 A + 새 B.
- 묶음 하나 = 한 질문이 한 번에 바꾼 덩어리. 마우스를 올리면 보여 줄 '바뀌기 전 글'을 함께 둔다.
- 줄 맞추기와 낱말 쪼개기는 diffview와 같다. 바뀐 낱말끼리 닮았으면 글자 단위로 다시 견줘서
  AAA → AAB는 B만, '규칙을 → 규칙이'는 '이'만 칠한다.
"""

import re
from difflib import SequenceMatcher

from diffview import MAX_LINE, MAX_PAIR_CELLS, PAIR_MIN, TOKEN, WORD_MIN, split_lines

BASE, GAP, USER = 0, -1, -2
WORD = re.compile(r"\w+")
WAS_MAX = 30000        # 묶음에 적어 둘 '바뀌기 전 글'의 최대 글자 수
WAS_LINES = 300        # 지운 줄은 이만큼만 적고 나머지는 '… N줄 더'로 줄인다
KEEP_MIN = 0.6         # 닮음 정도가 PAIR_MIN에 못 미쳐도, 짧은 쪽 줄의 이만큼이 그대로 남아 있으면 같은 줄로 본다
KEEP_CHARS = 4         # 그 기준을 쓰려면 짧은 쪽 줄에 빈칸 아닌 글자가 이만큼은 있어야 한다
KEEP_MAX_CELLS = 400   # 그 기준으로 견줄 줄 짝의 최대 수 (큰 덩어리는 건너뛴다)


def _kept_share(a: str, b: str) -> float:
    """짧은 쪽 줄의 글자(빈칸 빼고) 가운데 다른 줄에 그대로 남은 비율 — 낱말 단위로 견준다.
    예: '목록의 합계를 냅니다.' → '목록의 합계에서 … 뺀 값을 냅니다. …'는 닮음 정도는 낮아도 대부분 남아 있다."""
    ta, tb = TOKEN.findall(a), TOKEN.findall(b)
    na = sum(len(t) for t in ta if not t.isspace())
    nb = sum(len(t) for t in tb if not t.isspace())
    short = min(na, nb)
    if short < KEEP_CHARS:
        return 0.0
    kept = sum(sum(len(t) for t in ta[i:i + n] if not t.isspace())
               for i, _j, n in SequenceMatcher(None, ta, tb, autojunk=False).get_matching_blocks())
    return kept / short


def _clip(was: str) -> str:
    if "\n" in was:
        rows = was.split("\n")
        if len(rows) > WAS_LINES:
            was = "\n".join(rows[:WAS_LINES]) + f"\n… {len(rows) - WAS_LINES}줄 더"
    if len(was) > WAS_MAX:
        was = was[:WAS_MAX] + "…"
    return was


class Line:
    """한 줄: 글, 글자마다 질문 번호(attr)·묶음 번호(gid), 줄 안에서 지운 자리(marks: 글자 자리 → 묶음 번호 목록),
    이 줄 앞에서 통째로 지운 줄 묶음(pre), 파일 끝에서 통째로 지운 줄 묶음(post — 마지막 줄에만)."""

    __slots__ = ("text", "attr", "gid", "marks", "pre", "post")

    def __init__(self, text, attr, gid, marks=None, pre=None, post=None):
        self.text, self.attr, self.gid = text, attr, gid
        self.marks = marks or {}
        self.pre = pre or []
        self.post = post or []


def _base_line(text) -> Line:
    return Line(text, [BASE] * len(text), [0] * len(text))


def _offsets(tokens) -> list:
    out, n = [0], 0
    for t in tokens:
        n += len(t)
        out.append(n)
    return out


def _small_gap(tokens, i1, i2) -> bool:
    """바뀐 곳 사이에 낀 '같은' 자리가 빈칸 하나·기호 한 글자뿐이면 한 덩어리로 칠한다."""
    if i2 - i1 != 1:
        return False
    t = tokens[i1]
    return t.isspace() or len(t) == 1


def _merge_gaps(ops, tokens) -> list:
    out = []
    k = 0
    while k < len(ops):
        op = ops[k]
        if (op[0] == "equal" and out and out[-1][0] != "equal" and k + 1 < len(ops)
                and ops[k + 1][0] != "equal" and _small_gap(tokens, op[1], op[2])):
            prev, nxt = out[-1], ops[k + 1]
            out[-1] = ("replace", prev[1], nxt[2], prev[3], nxt[4])
            k += 2
            continue
        out.append(tuple(op))
        k += 1
    return out


class Blame:
    def __init__(self):
        self.lines = []
        self.groups = {}      # 묶음 번호 → {"q": 질문, "k": add·chg·del·dl·new, "was": 바뀌기 전 글}
        self.orphan = []      # 파일을 다 비웠을 때 붙일 줄이 없는 유령 줄 묶음 (다음에 들어오는 줄 앞에 붙인다)
        self.swapped = set()  # 새 글로 바꾸면서 지운 글(del) 묶음 — 그 새 글이 다시 바뀌면 함께 사라진다
        self._next = 1

    # ── 묶음 ──
    def group(self, q, kind, was="") -> int:
        g = self._next
        self._next += 1
        self.groups[g] = {"q": q, "k": kind, "was": _clip(was)}
        return g

    @staticmethod
    def _emit(out, line, pend):
        """줄을 내보낸다. 바로 앞에서 통째로 지운 줄(pend)은 이 줄 앞 유령 줄로 붙이고,
        이 줄 뒤에 달려 있던 유령 줄(파일 끝)은 다음에 나오는 줄 앞으로 넘긴다."""
        post = line.post
        if pend or post:
            line = Line(line.text, line.attr, line.gid, line.marks, pend + line.pre)
            pend[:] = post
        out.append(line)

    def _drop(self, lines, q, pend):
        """통째로 지운 줄들 → 질문 q의 유령 줄 묶음(dl). 그 줄들에 달려 있던 옛 유령 줄은 제자리 순서대로 둔다."""
        run = []

        def flush():
            if run:
                pend.append(self.group(q, "dl", "\n".join(run)))
                run.clear()

        for ln in lines:
            if ln.pre:
                flush()
                pend.extend(ln.pre)
            run.append(ln.text)
            if ln.post:
                flush()
                pend.extend(ln.post)
        flush()

    def _carry(self, ol, a1, a2, b1, marks, inside):
        """옛 줄의 지운 자리 표시를 새 줄로 옮긴다. inside면 a1 <= 자리 < a2 전부(그대로 남은 부분).
        아니면(그 자리부터 다시 바뀜) a1 자리의 표시만 — 그중 '바꾸면서 지운 글'은 그 새 글이 또 바뀌므로 뺀다
        (1 → 2 → 3으로 두 번 고치면 마지막 질문이 지운 2만 남는다)."""
        for off, gs in ol.marks.items():
            if inside and a1 <= off < a2:
                marks.setdefault(off - a1 + b1, []).extend(gs)
            elif not inside and off == a1:
                keep = [g for g in gs if g not in self.swapped]
                if keep:
                    marks.setdefault(b1, []).extend(keep)

    def _swap_del(self, q, text) -> int:
        g = self.group(q, "del", text)
        self.swapped.add(g)
        return g

    # ── 한 걸음: 지금 줄들 → new_text, 바뀐 글자는 질문 q의 칠 ──
    def start(self, text):
        self.lines = [_base_line(t) for t in split_lines(text or "")]

    def step(self, new_text, q, new_file=False):
        old, new = self.lines, split_lines(new_text or "")
        A = [ln.text for ln in old]
        out, pend = [], self.orphan
        self.orphan = []
        for op, i1, i2, j1, j2 in SequenceMatcher(None, A, new, autojunk=False).get_opcodes():
            if op == "equal":
                for k in range(i1, i2):
                    self._emit(out, old[k], pend)
            elif op == "delete":
                self._drop(old[i1:i2], q, pend)
            elif op == "insert":
                self._insert(new[j1:j2], q, "new" if new_file else "add", "", out, pend)
            else:
                self._pair(old, i1, i2, new, j1, j2, q, out, pend)
        if pend:                                    # 맨 끝을 지웠으면 마지막 줄 뒤 유령 줄로
            if out:
                last = out[-1]
                out[-1] = Line(last.text, last.attr, last.gid, last.marks, last.pre, last.post + pend)
            else:
                self.orphan = pend
        self.lines = out

    def shown_lines(self) -> list:
        """보여 줄 줄. 다 비운 파일이면 유령 줄을 달 빈 줄 하나."""
        if not self.lines and self.orphan:
            return [Line("", [], [], None, list(self.orphan))]
        return self.lines

    def _insert(self, texts, q, kind, was, out, pend):
        g = self.group(q, kind, was)
        for t in texts:
            self._emit(out, Line(t, [q] * len(t), [g] * len(t)), pend)

    def _unpaired(self, old, alo, ahi, new, blo, bhi, q, out, pend):
        """짝 없는 덩어리: 옛 줄은 유령 줄로 먼저, 새 줄은 그 아래에 (바뀌기 전 글은 유령 줄이 보여 준다)."""
        if ahi > alo:
            self._drop(old[alo:ahi], q, pend)
        if bhi > blo:
            self._insert(new[blo:bhi], q, "chg" if ahi > alo else "add", "", out, pend)

    def _pair(self, old, alo, ahi, new, blo, bhi, q, out, pend):
        """바뀐 덩어리 안에서 가장 닮은 줄끼리 짝짓고, 짝은 글자 단위로 칠을 물려준다."""
        if alo >= ahi or blo >= bhi or (ahi - alo) * (bhi - blo) > MAX_PAIR_CELLS:
            self._unpaired(old, alo, ahi, new, blo, bhi, q, out, pend)
            return
        best, bi, bj = PAIR_MIN - 1e-9, None, None
        sm = SequenceMatcher(None, autojunk=False)
        for j in range(blo, bhi):
            sm.set_seq2(new[j])
            for i in range(alo, ahi):
                sm.set_seq1(old[i].text)
                if sm.real_quick_ratio() > best and sm.quick_ratio() > best:
                    r = sm.ratio()
                    if r > best:
                        best, bi, bj = r, i, j
        if bi is None and (ahi - alo) * (bhi - blo) <= KEEP_MAX_CELLS:
            share = KEEP_MIN - 1e-9                  # 문장을 길게 늘이거나 줄인 줄: 남은 부분이 많으면 짝
            for j in range(blo, bhi):
                for i in range(alo, ahi):
                    s = _kept_share(old[i].text, new[j])
                    if s > share:
                        share, bi, bj = s, i, j
        if bi is None:
            self._unpaired(old, alo, ahi, new, blo, bhi, q, out, pend)
            return
        self._pair(old, alo, bi, new, blo, bj, q, out, pend)
        self._emit(out, self._line_step(old[bi], new[bj], q), pend)
        self._pair(old, bi + 1, ahi, new, bj + 1, bhi, q, out, pend)

    def _line_step(self, ol: Line, nt: str, q) -> Line:
        ot = ol.text
        if ot == nt:
            return ol
        n = len(nt)
        attr, gid, marks = [q] * n, [0] * n, {}
        if len(ot) + n > MAX_LINE:                  # 아주 긴 줄: 옛 줄은 유령 줄로, 새 줄은 통째로 칠
            return Line(nt, attr, [self.group(q, "chg")] * n, None, ol.pre + [self.group(q, "dl", ot)], ol.post)
        ta, tb = TOKEN.findall(ot), TOKEN.findall(nt)
        oa, ob = _offsets(ta), _offsets(tb)
        ops = _merge_gaps(SequenceMatcher(None, ta, tb, autojunk=False).get_opcodes(), ta)
        for op, i1, i2, j1, j2 in ops:
            a1, a2, b1, b2 = oa[i1], oa[i2], ob[j1], ob[j2]
            if op == "equal":
                attr[b1:b2] = ol.attr[a1:a2]
                gid[b1:b2] = ol.gid[a1:a2]
                self._carry(ol, a1, a2, b1, marks, True)
            elif op == "delete":                    # 지운 글은 그 자리에 (옛 지운 자리 표시가 앞이면 그 뒤에)
                self._carry(ol, a1, a2, b1, marks, False)
                marks.setdefault(b1, []).append(self.group(q, "del", ot[a1:a2]))
            elif op == "insert":
                gid[b1:b2] = [self.group(q, "add")] * (b2 - b1)
            else:
                x, y = ot[a1:a2], nt[b1:b2]
                g = self.group(q, "chg", x)
                gid[b1:b2] = [g] * (b2 - b1)
                if (i2 - i1 == 1 and j2 - j1 == 1 and WORD.fullmatch(x) and WORD.fullmatch(y)
                        and (x in y or y in x or SequenceMatcher(None, x, y, autojunk=False).ratio() >= WORD_MIN)):
                    for cop, x1, x2, y1, y2 in SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
                        if cop == "equal":
                            attr[b1 + y1:b1 + y2] = ol.attr[a1 + x1:a1 + x2]
                            gid[b1 + y1:b1 + y2] = ol.gid[a1 + x1:a1 + x2]
                            self._carry(ol, a1 + x1, a1 + x2, b1 + y1, marks, True)
                        elif x2 > x1:               # 낱말 안에서 지운 글자만 그 자리에 (AAA → AA[A]B)
                            self._carry(ol, a1 + x1, a1 + x2, b1 + y1, marks, False)
                            d = self._swap_del(q, x[x1:x2]) if y2 > y1 else self.group(q, "del", x[x1:x2])
                            marks.setdefault(b1 + y1, []).append(d)
                else:                               # 지운 글 다음에 새 글
                    self._carry(ol, a1, a2, b1, marks, False)
                    marks.setdefault(b1, []).append(self._swap_del(q, x))
        self._carry(ol, len(ot), len(ot) + 1, n, marks, True)      # 줄 끝에 있던 지운 자리
        return Line(nt, attr, gid, marks, ol.pre, ol.post)


def blame_file(changes, get_text) -> dict:
    """한 파일의 바뀐 기록(질문 순서) → 칠한 결과.

    changes: [{"q": 질문 번호(turn id), "content": text·secret·big·binary, "before_hash", "after_hash"}, …]
    get_text(지문) → 글 또는 None
    돌려주는 것: {"lines": [Line], "groups", "state": live·deleted, "created_by", "deleted_by", "readable"}
    """
    b = Blame()
    started, prev_after = False, None
    created_by = deleted_by = None
    gone_lines = None
    readable = True
    for c in changes:
        if c.get("content") != "text":
            readable, started = False, False
            continue
        bh, ah = c.get("before_hash"), c.get("after_hash")
        before = get_text(bh) if bh else None
        after = get_text(ah) if ah else None
        if (bh and before is None) or (ah and after is None):     # 내용이 없으면 이어 갈 수 없다
            readable, started = False, False
            continue
        readable = True
        if not started:
            b.start(before)
            started = True
        elif bh != prev_after:                       # 질문 밖에서 바뀐 곳
            b.step(before, GAP, new_file=prev_after is None)
        if ah is None:
            gone_lines, deleted_by = b.lines, c["q"]
            b.lines = []
        else:
            if bh is None:
                created_by, deleted_by, gone_lines = c["q"], None, None
            b.step(after, c["q"], new_file=bh is None)
        prev_after = ah
    state = "deleted" if deleted_by is not None else "live"
    return {"lines": gone_lines if state == "deleted" else b.shown_lines(), "groups": b.groups, "state": state,
            "created_by": created_by, "deleted_by": deleted_by, "readable": readable}


def encode_line(line: Line, groups: dict, used: set) -> list:
    """줄 → 조각 목록. 글 조각 [글, 질문, 묶음], 줄 안에서 지운 자리 [None, 질문, 묶음],
    통째로 지운 줄 [None, 질문, 묶음, "pre"(이 줄 앞) 또는 "post"(이 줄 뒤)] — 지운 글은 묶음의 was에 있다."""
    segs, text, n = [], line.text, len(line.text)

    def ghosts(gs, where):
        for g in gs:
            if g in groups:
                segs.append([None, groups[g]["q"], g, where])
                used.add(g)

    ghosts(line.pre, "pre")

    def marks_at(off):
        for g in line.marks.get(off, ()):
            if g in groups:
                segs.append([None, groups[g]["q"], g])
                used.add(g)

    i = 0
    while i < n:
        marks_at(i)
        j = i + 1
        while j < n and line.attr[j] == line.attr[i] and line.gid[j] == line.gid[i] and j not in line.marks:
            j += 1
        q = line.attr[i]
        g = line.gid[i] if q != BASE else 0
        if g:
            used.add(g)
        segs.append([text[i:j], q, g])
        i = j
    marks_at(n)
    ghosts(line.post, "post")
    return segs


def hot(segs) -> bool:
    return any(s[1] != BASE for s in segs)


def excerpt(enc_lines, ctx=1, cap=14):
    """작은 그림에 넣을 줄: 칠한 줄과 그 앞뒤 ctx줄. 넘치면 cap줄에서 자른다.
    돌려주는 것: ([{"at": 첫 줄 번호(0부터), "lines": [...]}], 잘렸는지)"""
    total = len(enc_lines)
    marked = [i for i, s in enumerate(enc_lines) if hot(s)]
    if not marked:
        return ([{"at": 0, "lines": enc_lines[:min(total, 6)]}] if total else []), total > 6
    want = sorted({k for i in marked for k in range(max(0, i - ctx), min(total, i + ctx + 1))})
    runs = []
    for k in want:
        if runs and k - runs[-1][-1] <= 2:          # 한 줄만 건너뛰면 이어 붙인다
            runs[-1].extend(range(runs[-1][-1] + 1, k + 1))
        else:
            runs.append([k])
    blocks, used, cut = [], 0, False
    for run in runs:
        room = cap - used
        if room <= 0:
            cut = True
            break
        take = run[:room]
        blocks.append({"at": take[0], "lines": [enc_lines[k] for k in take]})
        used += len(take)
        if len(take) < len(run):
            cut = True
            break
    return blocks, cut
