"""Load API keys from a local .env file (KEY=value lines). Real environment variables win."""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def load_dotenv(paths: list[Path] | None = None) -> list[Path]:
    """Read .env from the current folder and the repo root. Returns the files that were loaded."""
    candidates = paths if paths is not None else [Path.cwd() / ".env", REPO_ROOT / ".env"]
    loaded: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        path = path.resolve()
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        for raw in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.removeprefix("export ").partition("=")
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if key and key not in os.environ:
                os.environ[key] = value
        loaded.append(path)
    return loaded
