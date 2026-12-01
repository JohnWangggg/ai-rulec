"""Resolve bundled default configs, allowing a local override.

The package ships ``ai_rulec/data/{services,agents,sources}.yaml``. Those are the
canonical defaults. Override precedence, first hit wins:

1. an explicit path passed by the caller
2. the project-local path (``config/services.yaml`` etc. below the CWD) —
   the repository workflow
3. the per-user state dir (``<state>/config/services.yaml``), which works
   from any CWD, so a wheel install is customizable too
4. the bundled default
"""
from __future__ import annotations

from pathlib import Path

DATA_DIR = Path(__file__).with_name("data")

#: name -> (bundled file, local override path consulted first)
DEFAULTS: dict[str, tuple[str, str]] = {
    "services": ("services.yaml", "config/services.yaml"),
    "packs": ("packs.yaml", "config/packs.yaml"),
    "agents": ("agents.yaml", "config/agents.yaml"),
    "sources": ("sources.yaml", "sources.yaml"),
}


def bundled(name: str) -> Path:
    """Path to the packaged default for ``name``."""
    try:
        filename, _ = DEFAULTS[name]
    except KeyError:
        raise ValueError(f"unknown default config: {name!r}") from None
    return DATA_DIR / filename


def resolve(name: str, explicit: str | Path | None = None) -> str:
    """Return the config path to use.

    ``explicit`` wins when given. Otherwise a local override is used if it
    exists, and the bundled default is the fallback.
    """
    if explicit:
        return str(explicit)
    filename, local = DEFAULTS[name]
    if Path(local).is_file():
        return local
    from . import paths

    user = paths.state_dir() / "config" / filename
    if user.is_file():
        return str(user)
    return str(bundled(name))
