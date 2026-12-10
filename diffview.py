"""바뀌기 전·뒤 글을 나란히 놓고, 바뀐 줄과 그 안에서 바뀐 글자만 칠한다.

줄 맞추기: difflib로 같은 줄부터 맞추고, 바뀐 덩어리 안에서는 가장 닮은 줄끼리 짝을 짓는다.
글자 칠하기: 줄을 낱말(한글 낱말·영문 이름·숫자)·빈칸·기호로 쪼개 비교하고, 바뀐 낱말끼리 닮았으면
그 안을 다시 글자 단위로 비교한다. 그래서 AAA → AAB는 B만, '규칙을 → 규칙이'는 조사만 칠해진다.
"""

import html
import re
from difflib import SequenceMatcher
from itertools import zip_longest

TOKEN = re.compile(r"\w+|\s+|[^\w\s]")
PAIR_MIN = 0.45        # 두 줄을 '고친 줄'로 짝지을 최소 닮음
WORD_MIN = 0.5         # 바뀐 낱말 안을 글자 단위로 볼 최소 닮음
MAX_PAIR_CELLS = 4000  # 바뀐 덩어리가 이보다 크면 짝짓지 않고 지운 줄·새 줄로만 보여 준다
MAX_LINE = 3000        # 이보다 긴 줄은 글자 칠하기를 하지 않는다


def decode(raw) -> str:
    if not raw:
        return ""
    for enc in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def split_lines(text: str) -> list:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text:
        return []
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def count_lines(a_text: str, b_text: str):
    """(더한 줄, 뺀 줄). 고친 줄은 양쪽에 하나씩 센다."""
    A, B = split_lines(a_text), split_lines(b_text)
    adds = dels = 0
    for op, i1, i2, j1, j2 in SequenceMatcher(None, A, B, autojunk=False).get_opcodes():
        if op in ("replace", "delete"):
            dels += i2 - i1
        if op in ("replace", "insert"):
            adds += j2 - j1
    return adds, dels


def _esc(s: str) -> str:
    return html.escape(s, quote=False)


def _html(segs) -> str:
    out, buf, flag = [], [], None
    for text, changed in segs:
        if not text:
            continue
        if buf and changed != flag:
            joined = _esc("".join(buf))
            out.append(f"<mark>{joined}</mark>" if flag else joined)
            buf = []
        flag = changed
        buf.append(text)
    if buf:
        joined = _esc("".join(buf))
        out.append(f"<mark>{joined}</mark>" if flag else joined)
    return "".join(out)


def _char_segs(x: str, y: str):
    ops = SequenceMatcher(None, x, y, autojunk=False).get_opcodes()
    la, lb = [], []
    for k, (op, i1, i2, j1, j2) in enumerate(ops):
        # 바뀐 곳 사이에 한 글자만 같은 자리는 바뀐 것으로 합쳐 얼룩덜룩하지 않게
        changed = op != "equal" or ((i2 - i1) < 2 and 0 < k < len(ops) - 1)
        if i2 > i1:
            la.append((x[i1:i2], changed))
        if j2 > j1:
            lb.append((y[j1:j2], changed))
    return la, lb


def intraline(a: str, b: str):
    """짝지은 두 줄 → (전 줄 HTML, 뒤 줄 HTML). 바뀐 글자는 <mark>."""
    if len(a) + len(b) > MAX_LINE:
        return _esc(a), _esc(b)
    ta, tb = TOKEN.findall(a), TOKEN.findall(b)
    la, lb = [], []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, ta, tb, autojunk=False).get_opcodes():
        x, y = "".join(ta[i1:i2]), "".join(tb[j1:j2])
        if op == "equal":
            la.append((x, False))
            lb.append((y, False))
        elif x and y and (x in y or y in x or SequenceMatcher(None, x, y, autojunk=False).ratio() >= WORD_MIN):
            ca, cb = _char_segs(x, y)
            la += ca
            lb += cb
        else:
            if x:
                la.append((x, True))
            if y:
                lb.append((y, True))
    return _html(la), _html(lb)


def _unpaired(A, ia, B, jb, rows):
    for i, j in zip_longest(ia, jb):
        rows.append({"l": [i + 1, _esc(A[i]), "del"] if i is not None else None,
                     "r": [j + 1, _esc(B[j]), "add"] if j is not None else None})


def _pair(A, alo, ahi, B, blo, bhi, rows):
    if alo >= ahi or blo >= bhi or (ahi - alo) * (bhi - blo) > MAX_PAIR_CELLS:
        _unpaired(A, range(alo, ahi), B, range(blo, bhi), rows)
        return
    best, bi, bj = PAIR_MIN - 1e-9, None, None
    sm = SequenceMatcher(None, autojunk=False)
    for j in range(blo, bhi):
        sm.set_seq2(B[j])
        for i in range(alo, ahi):
            sm.set_seq1(A[i])
            if sm.real_quick_ratio() > best and sm.quick_ratio() > best:
                r = sm.ratio()
                if r > best:
                    best, bi, bj = r, i, j
    if bi is None:
        _unpaired(A, range(alo, ahi), B, range(blo, bhi), rows)
        return
    _pair(A, alo, bi, B, blo, bj, rows)
    if A[bi] == B[bj]:
        t = _esc(A[bi])
        rows.append({"l": [bi + 1, t, "eq"], "r": [bj + 1, t, "eq"]})
    else:
        la, lb = intraline(A[bi], B[bj])
        rows.append({"l": [bi + 1, la, "chg"], "r": [bj + 1, lb, "chg"]})
    _pair(A, bi + 1, ahi, B, bj + 1, bhi, rows)


def side_by_side(a_text: str, b_text: str) -> list:
    """줄 목록: {"l": [줄번호, HTML, 종류] 또는 None, "r": ...}. 종류: eq·del·add·chg."""
    A, B = split_lines(a_text), split_lines(b_text)
    rows = []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, A, B, autojunk=False).get_opcodes():
        if op == "equal":
            for k in range(i2 - i1):
                t = _esc(A[i1 + k])
                rows.append({"l": [i1 + k + 1, t, "eq"], "r": [j1 + k + 1, t, "eq"]})
        elif op == "delete":
            _unpaired(A, range(i1, i2), B, range(0), rows)
        elif op == "insert":
            _unpaired(A, range(0), B, range(j1, j2), rows)
        else:
            _pair(A, i1, i2, B, j1, j2, rows)
    return rows


def render(before: bytes, after: bytes) -> dict:
    """보기 화면이 받을 비교 결과."""
    a, b = decode(before), decode(after)
    rows = side_by_side(a, b)
    note = ""
    if before and after and before != after and not any(
            (r["l"] or [0, 0, "eq"])[2] != "eq" or (r["r"] or [0, 0, "eq"])[2] != "eq" for r in rows):
        note = "줄 내용은 같고 줄바꿈 방식이나 글자 인코딩만 바뀌었습니다."
    return {"rows": rows, "note": note}
