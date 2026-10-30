"""Shared start-up for the command-line tools."""
from __future__ import annotations
import logging, sys
from logging.handlers import RotatingFileHandler
from . import _projenv  # noqa
from .settings import load, SettingsError
from .db import DB
from .grid import build_grid
from .store import RegionStore
from .fetch import Fetcher, current_label, last_complete_label

def setup_logging(S):
    S.ensure_dirs(); root = logging.getLogger("terrapulse")
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        fh = RotatingFileHandler(S.logs_dir / "terrapulse.log", maxBytes=5_000_000, backupCount=3, encoding="utf8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")); root.addHandler(fh); root.setLevel(logging.INFO)

def context(S=None, create=True, emit=None, **fkw):
    S = S or load(); S.ensure_dirs(); setup_logging(S)
    db = DB(S.db_path); db.interrupt_stale_runs()
    grid = build_grid(S); through = current_label()
    store = RegionStore(S, grid).open(through, create=create)
    return S, db, grid, store, Fetcher(S, db, store, grid, emit=emit, **fkw)

def fail(msg, code=2):
    print(f"ERROR: {msg}", file=sys.stderr); raise SystemExit(code)
