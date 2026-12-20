"""`.env` loading, shared by the server, the command-line tools and migrations."""

import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]


def load_env(path: str | os.PathLike[str] | None = None) -> None:
    """Read KEY=VALUE lines from backend/.env, or the repository root's .env.

    Variables that are already set always win.
    """
    if path is None:
        candidates = (BACKEND_DIR / ".env", BACKEND_DIR.parent / ".env")
        path = next((p for p in candidates if p.exists()), None)
    if path is None or not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.removeprefix("export ").split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
