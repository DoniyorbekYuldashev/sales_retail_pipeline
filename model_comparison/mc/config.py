from __future__ import annotations

from pathlib import Path

import yaml

PACKAGE_DIR = Path(__file__).resolve().parent          # .../model_comparison/mc
PROJECT_DIR = PACKAGE_DIR.parent                       # .../model_comparison
REPO_DIR = PROJECT_DIR.parent                          # repository root (holds .env)


def load_config(path: str | Path) -> tuple[dict, Path]:
    """Return (config dict, directory the config lives in). Relative paths resolve against that directory."""
    path = Path(path).resolve()
    with path.open(encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    return cfg, path.parent
