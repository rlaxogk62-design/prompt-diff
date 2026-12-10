"""지켜보는 폴더를 훑어 파일마다 지문을 남긴다.

- 글자 파일(.py·.md 등)은 내용을 보관소에 넣는다 (같은 내용은 한 번만).
- 비밀 파일(.env 등)·글자가 아닌 파일(엑셀·그림)·너무 큰 파일은 내용을 넣지 않고 지문·크기·고친 시각만.
- 크기와 고친 시각이 지난번과 같으면 다시 읽지 않는다 (filecache).

지문 한 줄(manifest 항목): {"p": 보여 줄 경로, "s": "크기:고친시각", "h": 내용 지문 또는 None, "k": 종류}
종류(k): text · secret · big · binary
"""

import fnmatch
import hashlib
import os
import stat

from config import blocked_reason, data_dir, inside, key

TEXT_EXT = {
    ".py", ".pyw", ".pyi", ".md", ".markdown", ".txt", ".rst", ".json", ".jsonc", ".jsonl", ".toml",
    ".yaml", ".yml", ".ini", ".cfg", ".conf", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue",
    ".svelte", ".css", ".scss", ".less", ".html", ".htm", ".xml", ".svg", ".csv", ".tsv", ".sql",
    ".sh", ".bash", ".zsh", ".ps1", ".psm1", ".bat", ".cmd", ".r", ".java", ".kt", ".kts", ".scala",
    ".go", ".rs", ".rb", ".php", ".cs", ".c", ".h", ".cc", ".cpp", ".hpp", ".swift", ".lua", ".pl",
    ".dart", ".ipynb", ".gradle", ".properties", ".tex", ".log",
}
TEXT_NAMES = {"makefile", "dockerfile", "license", "readme", "procfile", ".gitignore", ".gitattributes",
              ".editorconfig", ".dockerignore", ".prettierrc", ".eslintrc", ".npmignore"}
# 내용을 보관하지 않는 파일 (바뀐 사실만 남김)
SECRET_PATTERNS = [".env", ".env.*", "*.env", "*.pem", "*.key", "*.pfx", "*.p12", "*.kdbx", "id_rsa*",
                   "id_ed25519*", "*credential*", "secrets.*", "*secrets*.json", "client_secret*",
                   "token.json", "*.token", ".netrc", ".npmrc", ".pypirc"]


def kind_of(name: str, size: int, max_bytes: int) -> str:
    low = name.lower()
    if any(fnmatch.fnmatch(low, pat) for pat in SECRET_PATTERNS):
        return "secret"
    if os.path.splitext(low)[1] in TEXT_EXT or low in TEXT_NAMES:
        return "text" if size <= max_bytes else "big"
    return "binary"


def _fingerprint(full: str, size: int, kind: str, max_bytes: int, store):
    """(지문, 종류). 글자 파일이면 내용도 보관소에 넣는다."""
    if size > max_bytes:
        return None, ("big" if kind == "text" else kind)
    try:
        with open(full, "rb") as fh:
            data = fh.read()
    except OSError:
        return None, kind
    h = hashlib.sha1(data).hexdigest()
    if kind == "text":
        if b"\x00" in data[:8192]:
            return h, "binary"
        store.put_blob(h, data)
    return h, kind


def _skipped(full: str, cfg: dict, skip: set) -> bool:
    if os.path.basename(full).lower() in skip or os.path.islink(full):
        return True
    return inside(full, data_dir()) or blocked_reason(full, cfg) is not None


def scan(roots, cfg, store):
    """지켜보는 폴더 전체 → (manifest, 안내 문장 목록)."""
    max_bytes = int(cfg.get("max_text_kb", 1024)) * 1024
    max_files = int(cfg.get("max_files", 20000))
    skip = {s.lower() for s in cfg.get("skip_dirs", [])}
    cache = store.load_cache()
    fresh, man, notes, count = [], {}, [], 0
    with store.tx():
        for root in roots:
            rpath, rname = root["path"], root["name"]
            for dirpath, dirnames, filenames in os.walk(rpath):
                dirnames[:] = [d for d in dirnames if not _skipped(os.path.join(dirpath, d), cfg, skip)]
                for fn in filenames:
                    full = os.path.join(dirpath, fn)
                    try:
                        st = os.stat(full, follow_symlinks=False)
                    except OSError:
                        continue
                    if not stat.S_ISREG(st.st_mode):
                        continue
                    count += 1
                    if count > max_files:
                        notes.append(f"파일이 {max_files}개를 넘어 나머지는 보지 않았습니다")
                        store.save_cache(fresh)
                        return man, notes
                    pk = key(full)
                    sig = f"{st.st_size}:{st.st_mtime_ns}"
                    hit = cache.get(pk)
                    if hit and hit[0] == sig:
                        h, kind = hit[1], hit[2]
                    else:
                        kind = kind_of(fn, st.st_size, max_bytes)
                        h, kind = _fingerprint(full, st.st_size, kind, max_bytes, store)
                        fresh.append((pk, sig, h, kind))
                    rel = os.path.relpath(full, rpath).replace(os.sep, "/")
                    man[pk] = {"p": f"{rname}/{rel}", "s": sig, "h": h, "k": kind}
        store.save_cache(fresh)
    return man, notes


def scan_one(full: str, root: dict, cfg: dict, store):
    """파일 하나만 다시 읽는다 (Claude가 파일 도구로 고친 직후). 지워졌으면 None."""
    max_bytes = int(cfg.get("max_text_kb", 1024)) * 1024
    try:
        st = os.stat(full)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    sig = f"{st.st_size}:{st.st_mtime_ns}"
    with store.tx():
        kind = kind_of(os.path.basename(full), st.st_size, max_bytes)
        h, kind = _fingerprint(full, st.st_size, kind, max_bytes, store)
        store.save_cache([(key(full), sig, h, kind)])
    rel = os.path.relpath(full, root["path"]).replace(os.sep, "/")
    return {"p": f"{root['name']}/{rel}", "s": sig, "h": h, "k": kind}


def in_skipped_dir(full: str, root: dict, cfg: dict) -> bool:
    """root 아래 경로 중간에 건너뛰는 폴더(.git 등)가 끼어 있나."""
    skip = {s.lower() for s in cfg.get("skip_dirs", [])}
    rel = os.path.relpath(full, root["path"])
    parts = rel.split(os.sep)[:-1]
    return any(p.lower() in skip for p in parts)


def same(a, b) -> bool:
    """두 지문이 같은 내용인가 (둘 다 없으면 같음)."""
    if a is None or b is None:
        return a is None and b is None
    if a.get("h") and b.get("h"):
        return a["h"] == b["h"]
    return a.get("s") == b.get("s") and a.get("h") == b.get("h")
