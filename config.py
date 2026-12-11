"""설정과 지켜볼 폴더.

- 기록 폴더: 환경변수 PDIFF_HOME → CLAUDE_PLUGIN_DATA(플러그인으로 깔렸을 때 Claude Code가 hooks에 알려 주는
  이 플러그인의 데이터 폴더 — 플러그인을 업데이트해도 남는다) → 이 폴더의 data.
- 설정 파일: 환경변수 PDIFF_CONFIG → 기록 폴더의 config.json(있을 때 — 업데이트해도 남는 자리)
  → 이 폴더의 config.json → 기본값.
- "watch" 목록의 "${project}"는 Claude Code 세션을 연 폴더로 바뀐다.
- 내려받기 폴더·OneDrive 폴더(고객·공용 자료가 있을 수 있는 곳)와 너무 넓은 곳(드라이브 맨 위,
  사용자 폴더 전체)은 설정에 적혀 있어도 지켜보지 않는다.
"""

import functools
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent

DEFAULTS = {
    "watch": ["${project}"],
    "block": [],
    "skip_dirs": [".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
                  ".mypy_cache", ".pytest_cache", ".ruff_cache"],
    "max_text_kb": 1024,
    "max_files": 20000,
    "port": 8796,
    "history": True,
}


def program_version() -> str:
    """이 프로그램의 판: 플러그인으로 깔렸으면 .claude-plugin/plugin.json의 version, 개발 폴더면 'dev'."""
    try:
        v = json.loads((HERE / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")).get("version")
        return str(v) if v else "dev"
    except (OSError, ValueError, AttributeError):
        return "dev"


VERSION = program_version()


def data_dir() -> Path:
    return Path(os.environ.get("PDIFF_HOME") or os.environ.get("CLAUDE_PLUGIN_DATA") or HERE / "data")


def db_file() -> Path:
    return Path(os.environ.get("PDIFF_DB") or data_dir() / "pdiff.db")


def config_file() -> Path:
    if os.environ.get("PDIFF_CONFIG"):
        return Path(os.environ["PDIFF_CONFIG"])
    mine = data_dir() / "config.json"
    return mine if mine.is_file() else HERE / "config.json"


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    f = config_file()
    if f.exists():
        user = json.loads(f.read_text(encoding="utf-8-sig"))
        cfg.update({k: v for k, v in user.items() if not k.startswith("_")})
    return cfg


def key(p) -> str:
    """비교용 경로: 절대 경로, 대소문자·구분자 통일."""
    return os.path.normcase(os.path.abspath(os.fspath(p)))


def inside(child, parent) -> bool:
    c, p = key(child), key(parent)
    if c == p:
        return True
    return c.startswith(p.rstrip("\\/") + os.sep)


@functools.lru_cache(maxsize=1)
def _onedrive_dirs() -> tuple:
    found = []
    for name in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        v = os.environ.get(name)
        if v:
            found.append(v)
    try:
        for d in Path.home().iterdir():
            if d.is_dir() and d.name.lower().startswith("onedrive"):
                found.append(str(d))
    except OSError:
        pass
    return tuple(found)


def blocked_reason(path, cfg=None):
    """지켜보면 안 되는 곳이면 그 까닭, 괜찮으면 None."""
    p = Path(os.path.abspath(os.fspath(path)))
    if p.parent == p:
        return "드라이브 맨 위는 너무 넓습니다"
    if inside(Path.home(), p):
        return "사용자 폴더 전체(또는 그 위)는 너무 넓습니다"
    if inside(p, Path.home() / "Downloads"):
        return "내려받기 폴더는 고객자료가 있을 수 있어 지켜보지 않습니다"
    for d in _onedrive_dirs():
        if inside(p, d):
            return "OneDrive 폴더는 공용·고객 자료가 있을 수 있어 지켜보지 않습니다"
    for b in (cfg or {}).get("block", []):
        if inside(p, os.path.expandvars(os.path.expanduser(str(b)))):
            return "config.json의 block 목록에 있습니다"
    return None


def resolve_roots(cfg: dict, project):
    """설정의 watch 목록 → [{"path", "name"}], 안내 문장 목록."""
    roots, notes = [], []
    for raw in cfg.get("watch", []):
        s = str(raw).replace("${project}", str(project or ""))
        s = os.path.expandvars(os.path.expanduser(s)).strip()
        if not s:
            continue
        p = os.path.abspath(s)
        why = blocked_reason(p, cfg)
        if why:
            notes.append(f"지켜보지 않음: {p} — {why}")
            continue
        if inside(p, data_dir()):
            notes.append(f"지켜보지 않음: {p} — 이 프로그램의 기록 폴더입니다")
            continue
        if not os.path.isdir(p):
            notes.append(f"폴더가 없음: {p}")
            continue
        roots.append(p)

    # 겹치면 바깥 폴더 하나만 남긴다
    kept = []
    for r in sorted({key(r): r for r in roots}.values(), key=lambda r: len(key(r))):
        if not any(inside(r, k) for k in kept):
            kept.append(r)

    out, used = [], set()
    for r in kept:
        name = os.path.basename(r.rstrip("\\/")) or r
        if name in used:
            name = os.path.basename(os.path.dirname(r.rstrip("\\/"))) + "/" + name
        used.add(name)
        out.append({"path": r, "name": name})
    return out, notes
