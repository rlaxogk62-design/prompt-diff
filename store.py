"""기록 보관소 (SQLite 파일 하나, 이 PC 안에만).

표
- turns      질문 하나 = 한 줄. 질문 문장, 상태(running·done·cut·merged), 질문 직전 폴더 지문(before_manifest),
             대화 기록 파일과 질문을 보낸 때의 그 크기(tpath·tpos — 질문 하나의 진행 기록을 거기서부터 읽는다),
             src(비어 있으면 훅이 실시간으로 남긴 것, 'import'면 예전 대화에서 불러온 것)
- changes    질문 하나에서 바뀐 파일 = 한 줄. 바뀌기 전·뒤 내용의 지문, 누가 바꿨는지(source)
- blobs      글자 파일 내용 (지문 → 압축한 내용, 같은 내용은 한 번만)
- filecache  파일 크기·고친 시각이 그대로면 다시 읽지 않으려고 둔 지문 캐시
- tool_edits Claude 파일 도구(Edit·Write 등)가 고친 파일
- user_edits 보기 창에서 사람이 직접 고쳐 저장한 것 (어느 질문 뒤였는지 after_turn)
- sessions   세션 하나 = 한 줄. 세션 이름(title), 연 폴더, 대화 기록 파일, 세션을 연 때(opened — 질문 전에도 목록에
             나오게), 예전 대화 불러오기 상태(그 파일의 크기·고친 시각, 불러온 때, 더 읽을 필요 없음, 건너뛴 까닭)
- meta       rev: 기록이 바뀔 때마다 1씩 올라감 (보기 화면이 2초마다 이것만 보고 새로 읽을지 정함)
"""

import json
import sqlite3
import time
import zlib
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS blobs(hash TEXT PRIMARY KEY, size INTEGER, data BLOB);
CREATE TABLE IF NOT EXISTS filecache(pkey TEXT PRIMARY KEY, sig TEXT, hash TEXT, kind TEXT);
CREATE TABLE IF NOT EXISTS turns(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT, prompt_id TEXT, project TEXT, n INTEGER, prompt TEXT,
  started REAL, ended REAL, status TEXT,
  roots TEXT, notes TEXT, before_manifest BLOB, tpath TEXT, tpos INTEGER, src TEXT);
CREATE INDEX IF NOT EXISTS turns_session ON turns(session_id, status);
CREATE INDEX IF NOT EXISTS turns_prompt ON turns(prompt_id);
CREATE TABLE IF NOT EXISTS changes(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  turn_id INTEGER, pkey TEXT, path TEXT, kind TEXT, content TEXT,
  before_hash TEXT, after_hash TEXT, before_sig TEXT, after_sig TEXT,
  source TEXT, adds INTEGER, dels INTEGER, live INTEGER, updated REAL,
  UNIQUE(turn_id, pkey));
CREATE TABLE IF NOT EXISTS tool_edits(turn_id INTEGER, pkey TEXT, tool TEXT, agent TEXT, at REAL);
CREATE INDEX IF NOT EXISTS tool_edits_turn ON tool_edits(turn_id);
CREATE TABLE IF NOT EXISTS user_edits(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT, after_turn INTEGER, pkey TEXT, path TEXT,
  before_hash TEXT, after_hash TEXT, adds INTEGER, dels INTEGER, at REAL);
CREATE INDEX IF NOT EXISTS user_edits_session ON user_edits(session_id, pkey);
CREATE TABLE IF NOT EXISTS sessions(
  session_id TEXT PRIMARY KEY, project TEXT, title TEXT, tpath TEXT, opened REAL,
  tsize INTEGER, tmtime REAL, imported REAL, settled INTEGER, skip TEXT);
"""


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=20, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        have = {r[1] for r in self.conn.execute("PRAGMA table_info(turns)")}
        for col, typ in (("tpath", "TEXT"), ("tpos", "INTEGER"), ("src", "TEXT")):   # 0.1.0 기록 파일에 칸 더하기
            if col not in have:
                try:
                    self.conn.execute(f"ALTER TABLE turns ADD COLUMN {col} {typ}")
                except sqlite3.OperationalError:
                    pass                                    # 다른 훅이 같은 때 먼저 더했다

    def close(self):
        self.conn.close()

    @contextmanager
    def tx(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    # ── 기록 번호 ──
    def bump(self):
        self.conn.execute("INSERT INTO meta(k, v) VALUES('rev', '1') "
                          "ON CONFLICT(k) DO UPDATE SET v = CAST(v AS INTEGER) + 1")

    def rev(self) -> int:
        r = self.conn.execute("SELECT v FROM meta WHERE k = 'rev'").fetchone()
        return int(r[0]) if r else 0

    # ── 내용 ──
    def has_blob(self, h) -> bool:
        return self.conn.execute("SELECT 1 FROM blobs WHERE hash = ?", (h,)).fetchone() is not None

    def put_blob(self, h, data: bytes):
        if not self.has_blob(h):
            self.conn.execute("INSERT OR IGNORE INTO blobs(hash, size, data) VALUES(?, ?, ?)",
                              (h, len(data), zlib.compress(data, 6)))

    def get_blob(self, h):
        if not h:
            return None
        r = self.conn.execute("SELECT data FROM blobs WHERE hash = ?", (h,)).fetchone()
        return zlib.decompress(r[0]) if r else None

    # ── 지문 캐시 ──
    def load_cache(self) -> dict:
        return {r[0]: (r[1], r[2], r[3])
                for r in self.conn.execute("SELECT pkey, sig, hash, kind FROM filecache")}

    def save_cache(self, rows):
        if rows:
            self.conn.executemany(
                "INSERT INTO filecache(pkey, sig, hash, kind) VALUES(?, ?, ?, ?) "
                "ON CONFLICT(pkey) DO UPDATE SET sig = excluded.sig, hash = excluded.hash, kind = excluded.kind",
                rows)

    # ── 질문 ──
    def new_turn(self, sid, prompt_id, project, prompt, roots, manifest, notes, tpath=None, tpos=None) -> int:
        n = self.conn.execute("SELECT COUNT(*) FROM turns WHERE session_id = ?", (sid,)).fetchone()[0] + 1
        packed = zlib.compress(json.dumps(manifest, ensure_ascii=False).encode("utf-8"), 6)
        cur = self.conn.execute(
            "INSERT INTO turns(session_id, prompt_id, project, n, prompt, started, status, roots, notes, before_manifest, "
            "tpath, tpos) VALUES(?, ?, ?, ?, ?, ?, 'running', ?, ?, ?, ?, ?)",
            (sid, prompt_id, str(project), n, prompt, time.time(),
             json.dumps(roots, ensure_ascii=False), json.dumps(notes, ensure_ascii=False), packed, tpath, tpos))
        return cur.lastrowid

    def turn(self, tid):
        return self.conn.execute("SELECT * FROM turns WHERE id = ?", (tid,)).fetchone()

    def turn_for(self, sid, prompt_id):
        """이 훅이 속한 질문: prompt_id가 있으면 그것으로, 없으면 그 세션에서 진행 중인 마지막 질문."""
        if prompt_id:
            r = self.conn.execute("SELECT * FROM turns WHERE prompt_id = ? ORDER BY id DESC LIMIT 1",
                                  (prompt_id,)).fetchone()
            if r:
                return r
        return self.conn.execute("SELECT * FROM turns WHERE session_id = ? AND status = 'running' "
                                 "ORDER BY id DESC LIMIT 1", (sid,)).fetchone()

    def running(self, sid):
        return self.conn.execute("SELECT * FROM turns WHERE session_id = ? AND status = 'running' ORDER BY id",
                                 (sid,)).fetchall()

    def running_all(self):
        """모든 세션에서 답을 쓰는 중인 질문."""
        return self.conn.execute("SELECT * FROM turns WHERE status = 'running' ORDER BY id").fetchall()

    def last_done_turn_id(self, sid) -> int:
        """답이 끝난 마지막 질문 (없으면 0). 창에서 고친 것은 이 질문의 기록 바로 뒤에 끼운다 —
        답을 쓰는 중인 질문이 있으면 그 질문보다 앞에 와야, 그 질문이 끝난 뒤의 내용이 마지막으로 남는다."""
        r = self.conn.execute("SELECT id FROM turns WHERE session_id = ? AND status != 'running' "
                              "ORDER BY started DESC, id DESC LIMIT 1", (sid,)).fetchone()
        return r[0] if r else 0

    @staticmethod
    def manifest(turn) -> dict:
        return json.loads(zlib.decompress(turn["before_manifest"]).decode("utf-8"))

    def finish(self, tid, status):
        self.conn.execute("UPDATE turns SET status = ?, ended = ? WHERE id = ? AND status = 'running'",
                          (status, time.time(), tid))

    # ── 바뀐 파일 ──
    def upsert_change(self, tid, pkey, path, kind, content, before, after, source, adds, dels, live):
        self.conn.execute(
            "INSERT INTO changes(turn_id, pkey, path, kind, content, before_hash, after_hash, before_sig, after_sig, "
            "source, adds, dels, live, updated) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(turn_id, pkey) DO UPDATE SET path = excluded.path, kind = excluded.kind, "
            "content = excluded.content, before_hash = excluded.before_hash, after_hash = excluded.after_hash, "
            "before_sig = excluded.before_sig, after_sig = excluded.after_sig, source = excluded.source, "
            "adds = excluded.adds, dels = excluded.dels, live = excluded.live, updated = excluded.updated",
            (tid, pkey, path, kind, content,
             (before or {}).get("h"), (after or {}).get("h"), (before or {}).get("s"), (after or {}).get("s"),
             source, adds, dels, live, time.time()))

    def delete_change(self, tid, pkey):
        self.conn.execute("DELETE FROM changes WHERE turn_id = ? AND pkey = ?", (tid, pkey))

    def change_keys(self, tid) -> set:
        return {r[0] for r in self.conn.execute("SELECT pkey FROM changes WHERE turn_id = ?", (tid,))}

    def mark_tool(self, tid, pkey):
        self.conn.execute("UPDATE changes SET source = 'tool' WHERE turn_id = ? AND pkey = ?", (tid, pkey))

    # ── Claude 파일 도구 기록 ──
    def add_tool_edit(self, tid, pkey, tool, agent):
        self.conn.execute("INSERT INTO tool_edits(turn_id, pkey, tool, agent, at) VALUES(?, ?, ?, ?, ?)",
                          (tid, pkey, tool, agent, time.time()))

    def tool_keys(self, tid) -> set:
        return {r[0] for r in self.conn.execute("SELECT DISTINCT pkey FROM tool_edits WHERE turn_id = ?", (tid,))}

    # ── 보기 창에서 직접 고친 것 ──
    def add_user_edit(self, sid, after_turn, pkey, path, before_hash, after_hash, adds, dels):
        self.conn.execute(
            "INSERT INTO user_edits(session_id, after_turn, pkey, path, before_hash, after_hash, adds, dels, at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (sid, after_turn, pkey, path, before_hash, after_hash, adds, dels, time.time()))

    # ── 세션 (이름·연 때·예전 대화 불러오기 상태) ──
    def session_info(self, sid):
        return self.conn.execute("SELECT * FROM sessions WHERE session_id = ?", (sid,)).fetchone()

    def note_session(self, sid, project=None, title=None, tpath=None, opened=None):
        """세션을 열었을 때 (SessionStart) — 질문 전에도 목록에 나오게."""
        self.conn.execute(
            "INSERT INTO sessions(session_id, project, title, tpath, opened) VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET project = COALESCE(excluded.project, project), "
            "title = COALESCE(excluded.title, title), tpath = COALESCE(excluded.tpath, tpath), "
            "opened = COALESCE(excluded.opened, opened)",
            (sid, project, title, tpath, opened))

    def note_import(self, sid, tpath, project, title, tsize, tmtime, settled, skip):
        self.conn.execute(
            "INSERT INTO sessions(session_id, project, title, tpath, tsize, tmtime, imported, settled, skip) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(session_id) DO UPDATE SET "
            "project = COALESCE(excluded.project, project), title = COALESCE(excluded.title, title), "
            "tpath = excluded.tpath, tsize = excluded.tsize, tmtime = excluded.tmtime, imported = excluded.imported, "
            "settled = excluded.settled, skip = excluded.skip",
            (sid, project, title, tpath, tsize, tmtime, time.time(), settled, skip))

    def note_title(self, sid, title, tsize, tmtime):
        self.conn.execute("UPDATE sessions SET title = COALESCE(?, title), tsize = ?, tmtime = ? WHERE session_id = ?",
                          (title, tsize, tmtime, sid))

    def import_marks(self) -> dict:
        return {r["session_id"]: r for r in self.conn.execute(
            "SELECT session_id, tpath, tsize, tmtime, imported, settled, skip FROM sessions")}

    def live_turns(self, sid):
        """훅이 실시간으로 남긴 질문 (예전 대화에서 불러온 것 빼고)."""
        return self.conn.execute("SELECT id, prompt_id, started FROM turns WHERE session_id = ? AND src IS NULL",
                                 (sid,)).fetchall()

    def replace_imported(self, sid, project, tpath, turns, blobs, roots):
        """이 세션에서 예전 대화로 불러온 질문을 새로 읽은 것으로 바꾼다."""
        empty = zlib.compress(b"{}", 6)
        with self.tx():
            old = [r[0] for r in self.conn.execute(
                "SELECT id FROM turns WHERE session_id = ? AND src = 'import'", (sid,))]
            if old:
                marks = ",".join("?" * len(old))
                self.conn.execute(f"DELETE FROM changes WHERE turn_id IN ({marks})", old)
                self.conn.execute(f"DELETE FROM turns WHERE id IN ({marks})", old)
            for h, data in blobs.items():
                self.put_blob(h, data)
            for k, t in enumerate(turns):
                cur = self.conn.execute(
                    "INSERT INTO turns(session_id, prompt_id, project, n, prompt, started, ended, status, roots, notes, "
                    "before_manifest, tpath, src) VALUES(?, ?, ?, ?, ?, ?, ?, 'done', ?, '[]', ?, ?, 'import')",
                    (sid, t["pid"], project, k + 1, t["prompt"], t["started"], t["ended"],
                     json.dumps(roots, ensure_ascii=False), empty, tpath))
                for c in t["changes"]:
                    self.conn.execute(
                        "INSERT INTO changes(turn_id, pkey, path, kind, content, before_hash, after_hash, source, "
                        "adds, dels, live, updated) VALUES(?, ?, ?, ?, ?, ?, ?, 'tool', ?, ?, 0, ?)",
                        (cur.lastrowid, c["pkey"], c["path"], c["kind"], c["content"], c["before_hash"],
                         c["after_hash"], c["adds"], c["dels"], t["ended"]))

    # ── 보기 창: 세션 → 질문 → 바뀐 파일 ──
    def sessions(self, limit=200):
        """세션 카드 목록: 질문이 있는 세션과, 질문 전이라도 연 세션. 최근에 움직인 세션부터."""
        return self.conn.execute(
            "SELECT s.sid AS session_id, MIN(t.started) AS started, "
            "MAX(COALESCE(MAX(COALESCE(t.ended, t.started)), 0), COALESCE(x.opened, 0)) AS last, COUNT(t.id) AS count, "
            "COALESCE(SUM(CASE WHEN t.status = 'running' THEN 1 ELSE 0 END), 0) AS running, "
            "COALESCE(x.project, MAX(t.project)) AS project, x.title AS title, x.opened AS opened, "
            "COALESCE(SUM(CASE WHEN t.src = 'import' THEN 1 ELSE 0 END), 0) AS imported, "
            "(SELECT COUNT(DISTINCT c.pkey) FROM changes c JOIN turns u ON u.id = c.turn_id "
            " WHERE u.session_id = s.sid) AS files, "
            "(SELECT COALESCE(SUM(c.adds), 0) FROM changes c JOIN turns u ON u.id = c.turn_id "
            " WHERE u.session_id = s.sid) AS adds, "
            "(SELECT COALESCE(SUM(c.dels), 0) FROM changes c JOIN turns u ON u.id = c.turn_id "
            " WHERE u.session_id = s.sid) AS dels, "
            "(SELECT u.prompt FROM turns u WHERE u.session_id = s.sid ORDER BY u.started, u.id LIMIT 1) AS first "
            "FROM (SELECT session_id AS sid FROM turns UNION SELECT session_id FROM sessions WHERE opened IS NOT NULL) s "
            "LEFT JOIN turns t ON t.session_id = s.sid LEFT JOIN sessions x ON x.session_id = s.sid "
            "GROUP BY s.sid ORDER BY last DESC LIMIT ?",
            (limit,)).fetchall()

    def session_project(self, sid):
        r = self.conn.execute("SELECT project FROM turns WHERE session_id = ? ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
        return r[0] if r else None

    def session_turns(self, sid):
        return self.conn.execute(
            "SELECT t.id, t.n, t.prompt, t.status, t.started, t.ended, t.src, "
            "COUNT(c.id) AS files, COALESCE(SUM(c.adds), 0) AS adds, COALESCE(SUM(c.dels), 0) AS dels "
            "FROM turns t LEFT JOIN changes c ON c.turn_id = t.id WHERE t.session_id = ? "
            "GROUP BY t.id ORDER BY t.started, t.id", (sid,)).fetchall()

    def session_changes(self, sid, pkey=None):
        """한 세션에서 바뀐 파일 기록, 질문 순서대로 (pkey를 주면 그 파일만).
        창에서 직접 고친 것(user_edits)은 source='user', 번호는 음수로, 그 앞 질문의 기록 바로 뒤에 끼운다."""
        one = " AND c.pkey = ?" if pkey is not None else ""
        two = " AND u.pkey = ?" if pkey is not None else ""
        sql = ("SELECT id, turn_id, pkey, path, kind, content, before_hash, after_hash, source, live, updated FROM ("
               "SELECT c.id AS id, c.turn_id AS turn_id, c.pkey AS pkey, c.path AS path, c.kind AS kind, "
               "c.content AS content, c.before_hash AS before_hash, c.after_hash AS after_hash, c.source AS source, "
               "c.live AS live, c.updated AS updated, t.started AS o0, c.turn_id AS o1, 0 AS o2, c.id AS o3 "
               f"FROM changes c JOIN turns t ON t.id = c.turn_id WHERE t.session_id = ?{one} "
               "UNION ALL "
               "SELECT -u.id, u.after_turn, u.pkey, u.path, 'modified', 'text', u.before_hash, u.after_hash, 'user', "
               "0, u.at, COALESCE((SELECT a.started FROM turns a WHERE a.id = u.after_turn), 0), u.after_turn, 1, u.id "
               f"FROM user_edits u WHERE u.session_id = ?{two}"
               ") ORDER BY o0, o1, o2, o3")
        args = [sid] + ([pkey] if pkey is not None else []) + [sid] + ([pkey] if pkey is not None else [])
        return self.conn.execute(sql, args).fetchall()
