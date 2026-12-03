"""Run the real-browser tests (files named test_browser_*.py: Chromium, seconds each) in a child pytest process that starts
as soon as collection ends, alongside the rest of the suite, instead of before or after it.

- Only when the selection holds both browser and other tests (selecting only browser tests runs them inline, as usual).
- The child's result is printed in the terminal summary and makes the run fail if it failed. With `-x`, a failure in the
  main run stops the child too, so a failing fast test still ends the run quickly.
- REVIEW_DESK_TEST_SERIAL=1 turns it off (everything in one process), and the child itself never spawns another.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile

_CHILD_ENV = "REVIEW_DESK_BROWSER_CHILD"
_state: dict = {}


def _is_browser(item) -> bool:
    return os.path.basename(str(item.fspath)).startswith("test_browser_")


def pytest_collection_modifyitems(config, items):
    if os.environ.get(_CHILD_ENV) or os.environ.get("REVIEW_DESK_TEST_SERIAL") or config.option.collectonly:
        return
    browser = [i for i in items if _is_browser(i)]
    if not browser or len(browser) == len(items):
        return
    out = tempfile.NamedTemporaryFile("w+", prefix="browser-tests-", suffix=".log", delete=False)
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(config.rootpath),
           *[i.nodeid for i in browser]]
    child = subprocess.Popen(cmd, cwd=str(config.rootpath), stdout=out, stderr=subprocess.STDOUT, text=True,
                             env={**os.environ, _CHILD_ENV: "1"}, start_new_session=True)
    _state.update(child=child, log=out.name, count=len(browser))
    config.hook.pytest_deselected(items=browser)
    items[:] = [i for i in items if not _is_browser(i)]


def _stop(child) -> None:
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def pytest_sessionfinish(session, exitstatus):
    child = _state.get("child")
    if not child:
        return
    stopped_early = session.testsfailed and session.config.option.maxfail and session.testsfailed >= session.config.option.maxfail
    if stopped_early or session.shouldstop or session.shouldfail:
        _stop(child)
        _state["stopped"] = True
        return
    _state["code"] = child.wait()
    if _state["code"] not in (0, 5) and session.exitstatus == 0:
        session.exitstatus = 1


def pytest_terminal_summary(terminalreporter):
    child = _state.get("child")
    if not child:
        return
    if _state.get("stopped"):
        terminalreporter.write_line("browser tests: stopped with the main run (a test failed first)")
        return
    try:
        text = open(_state["log"]).read()
    except OSError:
        text = ""
    code = _state.get("code")
    terminalreporter.section(f"browser tests (ran in parallel in a child process): {_state['count']} selected")
    terminalreporter.write(text if code not in (0, 5) else "\n".join(text.strip().splitlines()[-2:]) + "\n")
    try:
        os.unlink(_state["log"])
    except OSError:
        pass
