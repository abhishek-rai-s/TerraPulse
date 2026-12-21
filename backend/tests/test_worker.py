"""The worker must not outlive the backend window that started it."""
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
WATCH = "import sys, time; from terrapulse.worker import stop_with_parent; stop_with_parent(int(sys.argv[1])); print('ready', flush=True); time.sleep(60)"


def start(code, *args):
    return subprocess.Popen([sys.executable, "-c", code, *args], stdout=subprocess.PIPE, text=True,
                            env={**os.environ, "PYTHONPATH": str(BACKEND)})


def test_worker_stops_when_its_parent_is_killed():
    parent = start("import os, time; print(os.getpid(), flush=True); time.sleep(120)")
    worker = None
    try:
        parent_pid = int(parent.stdout.readline())   # the real interpreter, not the venv launcher
        worker = start(WATCH, str(parent_pid))
        assert worker.stdout.readline().strip() == "ready"
        assert worker.poll() is None
        parent.kill()
        assert worker.wait(timeout=20) == 0
    finally:
        for process in (parent, worker):
            if process and process.poll() is None:
                process.kill()


def test_worker_stops_when_its_parent_is_already_gone():
    parent = start("import os; print(os.getpid())")
    parent_pid = int(parent.stdout.readline())
    parent.wait(timeout=20)
    assert start(WATCH, str(parent_pid)).wait(timeout=20) == 0
