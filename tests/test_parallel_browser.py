"""parallel_browser.py: browser tests run in a child process alongside the rest, and still count (tests/parallel_browser.py)."""
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

PLUGIN = Path(__file__).with_name("parallel_browser.py")


def run(tmp_path, files, *args, env=None):
    shutil.copy(PLUGIN, tmp_path / "parallel_browser.py")
    for name, body in files.items():
        (tmp_path / name).write_text(body)
    import os
    e = {**os.environ, "PYTHONPATH": str(tmp_path), **(env or {})}
    e.pop("REVIEW_DESK_BROWSER_CHILD", None)
    t = time.time()
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "parallel_browser", *args],
                       cwd=tmp_path, capture_output=True, text=True, env=e, timeout=60)
    return r, time.time() - t


FAST = {"test_fast.py": "def test_fast():\n    assert True\n"}


def test_browser_tests_run_in_a_child_alongside_the_rest(tmp_path):
    files = {**FAST, "test_browser_a.py": "import time\ndef test_slow():\n    time.sleep(1.5)\n",
             "test_other.py": "import time\ndef test_other():\n    time.sleep(1.5)\n"}
    r, took = run(tmp_path, files)
    assert r.returncode == 0, r.stdout
    assert "browser tests (ran in parallel in a child process): 1 selected" in r.stdout and "1 deselected" in r.stdout
    assert took < 3.0, f"ran one after the other: {took:.1f}s"  # two 1.5 s tests overlapped


def test_a_failing_browser_test_fails_the_run_and_shows_why(tmp_path):
    files = {**FAST, "test_browser_a.py": "def test_boom():\n    assert 1 == 2, 'browser said no'\n"}
    r, _ = run(tmp_path, files)
    assert r.returncode == 1
    assert "FAILED test_browser_a.py::test_boom" in r.stdout and "browser said no" in r.stdout


def test_a_failure_in_the_main_run_with_x_stops_the_child(tmp_path):
    files = {"test_a_fails.py": "def test_a():\n    assert False\n",
             "test_browser_a.py": "import time\ndef test_slow():\n    time.sleep(20)\n"}
    r, took = run(tmp_path, files, "-x")
    assert r.returncode == 1 and took < 10, (took, r.stdout)
    assert "stopped with the main run" in r.stdout


def test_only_browser_tests_selected_run_inline(tmp_path):
    r, _ = run(tmp_path, {"test_browser_a.py": "def test_x():\n    assert True\n"})
    assert r.returncode == 0 and "child process" not in r.stdout and "1 passed" in r.stdout


def test_serial_switch_and_collect_only(tmp_path):
    files = {**FAST, "test_browser_a.py": "def test_x():\n    assert True\n"}
    r, _ = run(tmp_path, files, env={"REVIEW_DESK_TEST_SERIAL": "1"})
    assert r.returncode == 0 and "child process" not in r.stdout and "2 passed" in r.stdout
    r, _ = run(tmp_path, files, "--collect-only", "-q")
    assert "test_browser_a.py: 1" in r.stdout and "test_fast.py: 1" in r.stdout and "child process" not in r.stdout  # both collected
