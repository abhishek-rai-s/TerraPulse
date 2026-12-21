"""Durable SQLite-backed worker for analysis and export jobs.

Run separately from the API: ``python -m terrapulse.worker``.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
import uuid

from . import _projenv  # noqa: F401
from .analysis import AnalysisService
from .cli import setup_logging
from .db import DB
from .runtime import analysis_runtime
from .settings import load


def _wait_for_exit(pid: int) -> None:
    """Block until process `pid` has ended (returns at once if it already has)."""
    if sys.platform == "win32":
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if handle:
            kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)  # INFINITE
        return
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(1)


def stop_with_parent(pid: int) -> None:
    """End this worker when process `pid` (the backend window) ends, even in the middle of a job.

    Closing a console window kills its script without running cleanup, and the worker has no window of its own.
    An interrupted job stays recorded as running and is queued again when the next worker starts."""
    def watch():
        _wait_for_exit(pid)
        logging.getLogger("terrapulse.worker").info("backend window closed; worker stopping")
        os._exit(0)
    threading.Thread(target=watch, name="parent-watch", daemon=True).start()


def main():
    parser = argparse.ArgumentParser(description="Process TerraPulse's durable SQLite job queue")
    parser.add_argument("--once", action="store_true", help="process at most one queued job and exit")
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    parser.add_argument("--parent-pid", type=int, help="stop when this process ends (set by the start scripts)")
    args = parser.parse_args()
    if args.poll_seconds <= 0:
        parser.error("--poll-seconds must be greater than zero")
    if args.parent_pid:
        stop_with_parent(args.parent_pid)

    settings = load().ensure_dirs()
    setup_logging(settings)
    db = DB(settings.db_path)
    db.recover_abandoned_jobs()
    grid, store, _ = analysis_runtime(settings, db)
    service = AnalysisService(settings, db, grid, store)
    worker_id = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    log = logging.getLogger("terrapulse.worker")
    log.info("worker %s ready; SQLite queue; concurrency=1", worker_id)
    try:
        while True:
            did_work = service.run_one(worker_id)
            if args.once or not did_work:
                if args.once:
                    service.run_logger.wait_for_usage()
                    return
                time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        log.info("worker %s stopping", worker_id)


if __name__ == "__main__":
    main()
