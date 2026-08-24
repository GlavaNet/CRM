"""
env_loader.py
──────────────
Minimal, dependency-free .env file loader. Reads KEY=value pairs from a
.env file at the project root and applies them to os.environ — only for
keys not already set in the real environment, so real environment
variables (e.g. set by a process supervisor, Docker, or CI) always win
over the file.

Kept intentionally tiny rather than adding python-dotenv as a dependency:
this project's .env needs are simple (flat KEY=value, no nested config,
no multi-line values) and don't need a full parser.

Usage (call once, as early as possible, before reading any of the env
vars it might set):
    from env_loader import load_dotenv
    load_dotenv()

Format supported:
    KEY=value
    KEY="value with spaces"
    KEY='value with spaces'
    # comment lines and blank lines are ignored
    export KEY=value          (a leading "export " is stripped, so .env
                                files written for shell-sourcing also work)

Not supported (deliberately, to keep this small): variable interpolation
($OTHER_VAR), multi-line values, .env.local layering. If this project's
needs grow past that, switch to python-dotenv rather than extending this.
"""

from __future__ import annotations

import os
from pathlib import Path


def load_dotenv(path: Path | str | None = None) -> dict[str, str]:
    """
    Load a .env file into os.environ (without overwriting variables that
    are already set in the real environment). Returns the dict of values
    that were read from the file, for callers that want to inspect what
    was loaded without relying on os.environ globally.

    Safe to call when the file doesn't exist — this is expected for a
    fresh checkout that hasn't been configured yet, not an error.
    """
    if path is None:
        path = Path(__file__).parent / ".env"
    path = Path(path)

    loaded: dict[str, str] = {}
    if not path.exists():
        return loaded

    for raw_line in path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue

        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()

        # Strip a single matching pair of surrounding quotes, if present.
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]

        if not key:
            continue

        loaded[key] = value
        os.environ.setdefault(key, value)

    return loaded
