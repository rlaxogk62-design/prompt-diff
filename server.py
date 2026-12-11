"""보기 서버 — http://127.0.0.1:8796 (이 PC 안에서만 열린다).

보통은 hook.py가 질문을 받을 때 window.py로 이 서버를 뒤에서 켜고 창을 띄운다. 손으로 켤 때:
    py -3.13 -X utf8 server.py                      기록 파일 data/pdiff.db, 창도 띄움
    py -3.13 -X utf8 server.py --db data/sim/pdiff.db --port 8797 --no-browser

기록은 hook.py가 쓴다. 이 서버가 파일에 손대는 것은 둘뿐이다(edit.py): 창에서 직접 고쳐 저장하기, VS Code로 열기.
켜지면 뒤에서 예전 대화를 불러온다(history.py — 이 PC의 대화 기록·파일 백업을 읽기만 하고, 바뀐 기록만 다시 읽는다).
설정 "history": false면 불러오지 않는다.
- /api/events  창이 붙어 있는 동안 열어 두는 연결. 기록이 바뀌면 바로 알린다(창이 떠 있는지도 이것으로 안다).
- /api/state   세션 목록,  /api/board  한 세션의 질문과 파일,  /api/file  파일 하나 전체,  /api/ping  살아 있는지
- /api/doc     고치기 시작할 때 지금 파일 내용,  POST /api/save  고친 글 저장,  POST /api/open  VS Code로 열기
  저장·열기는 이 서버가 띄운 창에서 온 요청만 받는다: 주소(Host)·출처(Origin)가 이 PC의 이 포트이고,
  /api/state로만 받을 수 있는 열쇠(X-PDiff-Token)를 함께 보내야 한다 (다른 웹페이지는 열쇠를 읽지 못한다).
"""

import argparse
import hmac
import json
import mimetypes
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import board  # noqa: E402
import edit  # noqa: E402
from config import VERSION, db_file, load_config  # noqa: E402
from store import Store  # noqa: E402

STATIC = HERE / "static"
MAX_BODY = 8 * 1024 * 1024        # 저장 요청 최대 크기 (파일은 1MB까지, 따옴표 처리로 늘어나는 몫까지)
HISTORY_EVERY = 90                # 예전 대화(바뀐 대화 기록)를 다시 살펴보는 간격(초)


def history_loop(db: Path, app):
    """뒤에서 예전 대화를 불러온다. 처음 한 번은 전부, 그 뒤로는 바뀐 대화 기록만."""
    import traceback

    import history

    def log(msg):
        try:
            f = db.parent / "history.log"
            if f.exists() and f.stat().st_size > 500_000:
                f.unlink()
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg.rstrip() + "\n")
        except Exception:
            pass

    while True:
        try:
            st = Store(db)
            try:
                app.importing = True
                history.import_all(st, load_config(), log)
            finally:
                app.importing = False
                st.close()
        except Exception:
            log(traceback.format_exc())
        time.sleep(HISTORY_EVERY)


class App:
    def __init__(self, db: Path, port: int):
        self.db, self.port = db, port
        Store(db).close()          # 기록 파일이 없으면 빈 표를 만들어 둔다
        self.lock = threading.Lock()
        self.windows = 0           # 지금 붙어 있는 보기 창 수 (?w=app)
        self.last_hit = time.time()
        self.token = secrets.token_urlsafe(24)     # 저장 요청 열쇠 (켤 때마다 새로)
        self.importing = False                      # 예전 대화를 불러오는 중

    def store(self):
        return Store(self.db)

    def _windows(self, d):
        with self.lock:
            self.windows += d

    def ping(self):
        return {"app": "prompt-diff", "version": VERSION, "db": str(self.db), "pid": os.getpid(), "windows": self.windows}

    def state(self, since):
        st = self.store()
        try:
            rev = st.rev()
            if since is not None and since == str(rev):
                return {"rev": rev, "same": True}
            ss = board.sessions(st)
            # 따라갈 세션: 답을 쓰는 중인 세션 → 실시간으로 기록된 가장 최근 세션 → 가장 최근 세션
            live = next((s for s in ss if s["running"]), None) or next(
                (s for s in ss if s["count"] > s["imported"] or s["opened"]), None) or (ss[0] if ss else None)
            return {"rev": rev, "version": VERSION, "sessions": ss, "latest": live["sid"] if live else None,
                    "importing": self.importing,
                    "errors": self.errors(), "db": str(self.db), "demo": str(HERE / "demo") if (HERE / "demo").is_dir() else None, "token": self.token}
        finally:
            st.close()

    def errors(self):
        f = self.db.parent / "hook-errors.log"
        if not f.exists():
            return []
        lines = [ln for ln in f.read_text(encoding="utf-8", errors="replace").splitlines()
                 if ln[:4].isdigit()]
        return lines[-3:]

    def board(self, sid):
        st = self.store()
        try:
            b = board.build_board(st, sid)
            cfg = load_config()
            for f in b["files"]:      # ro: 고치기가 안 되는 까닭, open: VS Code로 열 수 없는 까닭 (None이면 됨)
                if f["state"] == "deleted":
                    f["ro"] = f["open"] = "지운 파일"
                    continue
                ro, op = edit.access(st, sid, f["pkey"], cfg, self.db.parent)
                f["ro"] = ro if f["readable"] else "내용을 따라갈 수 없는 파일"
                f["open"] = op
            return b
        finally:
            st.close()

    def doc(self, sid, pkey):
        st = self.store()
        try:
            return edit.doc(st, sid, pkey, load_config(), self.db.parent)
        finally:
            st.close()

    def save(self, d):
        st = self.store()
        try:
            return edit.save(st, str(d.get("sid") or ""), str(d.get("pkey") or ""), d.get("base"), d.get("text"),
                             bool(d.get("force")), load_config(), self.db.parent)
        finally:
            st.close()

    def open_file(self, d):
        st = self.store()
        try:
            return edit.open_file(st, str(d.get("sid") or ""), str(d.get("pkey") or ""), load_config(), self.db.parent)
        finally:
            st.close()

    def file(self, sid, pkey):
        st = self.store()
        try:
            return board.build_file(st, sid, pkey)
        finally:
            st.close()

    def events(self, h, win):
        """기록 번호(rev)가 바뀔 때마다 한 줄씩 보낸다. 2초마다 빈 줄을 보내 창이 닫혔는지 알아챈다."""
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream; charset=utf-8")
        h.send_header("Cache-Control", "no-store")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.end_headers()
        st = self.store()
        if win:
            self._windows(+1)
        try:
            last, beat = None, 0.0
            while True:
                rev, now = st.rev(), time.time()
                if rev != last:
                    h.wfile.write(f"data: {rev}\n\n".encode())
                    last, beat = rev, now
                elif now - beat > 2:
                    h.wfile.write(b": .\n\n")
                    beat = now
                h.wfile.flush()
                self.last_hit = now
                time.sleep(0.3)
        except OSError:
            pass                                   # 창이 닫힘
        finally:
            if win:
                self._windows(-1)
            st.close()


def make_handler(app: App):
    allowed_hosts = {f"127.0.0.1:{app.port}", f"localhost:{app.port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self):
            if self.headers.get("Host", "") not in allowed_hosts:      # 다른 사이트가 이 주소를 빌려 읽지 못하게
                return self._send(403, b"forbidden", "text/plain")
            app.last_hit = time.time()
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/api/ping":
                return self._json(app.ping())
            if u.path == "/api/events":
                return app.events(self, q.get("w") == "app")
            if u.path == "/api/state":
                return self._json(app.state(q.get("since")))
            if u.path == "/api/board":
                if not q.get("sid"):
                    return self._json({"error": "세션이 없습니다"}, 400)
                return self._json(app.board(q["sid"]))
            if u.path == "/api/file":
                f = app.file(q.get("sid", ""), q.get("pkey", ""))
                return self._json(f) if f else self._json({"error": "없는 파일"}, 404)
            if u.path == "/api/doc":
                return self._json(app.doc(q.get("sid", ""), q.get("pkey", "")))
            name = "index.html" if u.path in ("/", "/index.html") else u.path.lstrip("/")
            f = (STATIC / name).resolve()
            if STATIC.resolve() not in f.parents or not f.is_file():
                return self._send(404, b"not found", "text/plain")
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript",):
                ctype += "; charset=utf-8"
            return self._send(200, f.read_bytes(), ctype)

        def do_POST(self):
            """창에서 고친 글 저장(/api/save)·VS Code로 열기(/api/open). 이 서버가 띄운 창에서 온 요청만 받는다."""
            try:
                n = int(self.headers.get("Content-Length", ""))
            except ValueError:
                n = -1
            raw = self.rfile.read(n) if 0 < n <= MAX_BODY else None   # 거절할 때도 먼저 읽는다 (안 읽고 닫으면 윈도에서 연결이 끊긴다)
            if self.headers.get("Host", "") not in allowed_hosts:
                return self._send(403, b"forbidden", "text/plain")
            if self.headers.get("Origin", "") not in allowed_origins:     # 다른 사이트가 보낸 요청
                return self._send(403, b"forbidden", "text/plain")
            token = self.headers.get("X-PDiff-Token", "").encode("utf-8", "replace")
            if not hmac.compare_digest(token, app.token.encode("ascii")):
                return self._send(403, b"forbidden", "text/plain")
            app.last_hit = time.time()
            route = urlparse(self.path).path
            if route not in ("/api/save", "/api/open"):
                return self._send(404, b"not found", "text/plain")
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._send(415, b"json only", "text/plain")
            if raw is None:
                return self._json({"ok": False, "code": "big", "msg": "저장할 글이 너무 큽니다"}, 413)
            try:
                d = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                d = None
            if not isinstance(d, dict):
                return self._json({"ok": False, "code": "bad", "msg": "저장 요청을 읽지 못했습니다"}, 400)
            res = app.save(d) if route == "/api/save" else app.open_file(d)
            code = 200 if res.get("ok") else 409 if res.get("code") in ("running", "changed") else 422
            return self._json(res, code)

    return Handler


def main():
    cfg = load_config()
    ap = argparse.ArgumentParser(description="질문별 변경 기록 — 보기 서버")
    ap.add_argument("--db", default=str(db_file()))
    ap.add_argument("--port", type=int, default=int(cfg.get("port", 8796)))
    ap.add_argument("--no-browser", action="store_true", help="창을 띄우지 않는다")
    ap.add_argument("--idle-exit", type=int, default=0, help="이 초 동안 창도 요청도 없으면 스스로 끈다 (0 = 끄지 않음)")
    ap.add_argument("--no-history", action="store_true", help="예전 대화를 불러오지 않는다")
    a = ap.parse_args()

    mimetypes.add_type("application/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    app = App(Path(a.db).resolve(), a.port)
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(app))
    except OSError:
        print(f"{a.port}번 포트를 이미 쓰고 있습니다. 이미 켜져 있으면 http://127.0.0.1:{a.port} 를 여세요.")
        raise SystemExit(1)
    print(f"질문별 변경 기록: http://127.0.0.1:{a.port}  (기록 파일 {app.db})  — 끄려면 Ctrl+C")

    if a.idle_exit > 0:
        def watch():
            while True:
                time.sleep(10)
                if app.windows == 0 and time.time() - app.last_hit > a.idle_exit:
                    httpd.shutdown()
                    return
        threading.Thread(target=watch, daemon=True).start()

    if not a.no_history and cfg.get("history", True):
        threading.Thread(target=history_loop, args=(app.db, app), daemon=True).start()

    if not a.no_browser:
        import window
        threading.Timer(0.3, lambda: window.open_window(a.port, app.db.parent / "window")).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
