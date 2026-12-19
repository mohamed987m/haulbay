"""Sandboxed XDG environment for tests."""

import os
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager


@contextmanager
def sandboxed_xdg():
    """Set all XDG_* and HAULBAY_* env vars to fresh temp dirs."""
    tmp = tempfile.mkdtemp(prefix="sg-sandbox-")
    env = {
        "HOME": os.path.join(tmp, "home"),
        "XDG_CONFIG_HOME": os.path.join(tmp, "config"),
        "XDG_STATE_HOME": os.path.join(tmp, "state"),
        "XDG_CACHE_HOME": os.path.join(tmp, "cache"),
        "XDG_RUNTIME_DIR": os.path.join(tmp, "runtime"),
        "HAULBAY_STATE_DIR": os.path.join(tmp, "state", "haulbay"),
    }
    for d in env.values():
        os.makedirs(d, exist_ok=True)
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        yield tmp, env
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def sandbox_paths(owner, root=None, **overrides):
    """Route every app path into `root` (a fresh temp dir by
    default) for one test (owner = the TestCase) or one class (owner = the
    TestCase class), restored by addCleanup / addClassCleanup even when the
    test fails. Keyword overrides pin single paths (cache=, db=, settings=,
    config=, state=, runtime=, videos=). Returns app.platform.paths.current_paths()."""
    import shutil

    from app.platform import paths as app_paths

    made = root is None
    root = root or tempfile.mkdtemp(prefix="sg-paths-")
    ctx = app_paths.use_paths(root, **overrides)
    paths = ctx.__enter__()
    add = (owner.addClassCleanup if isinstance(owner, type)
           else owner.addCleanup)
    if made:
        add(shutil.rmtree, root, True)
    add(ctx.__exit__, None, None, None)
    return paths


def make_engine(test, workdir, settings=None, on_event=None):
    """An engine on `workdir` (cache and history) for one test; the paths are
    restored when the test ends."""
    from app.store import settings as cfg
    from app.core.engine import JobEngine
    from app.store.history import History
    from app.platform import paths as app_paths

    sandbox_paths(test, cache=workdir, db=os.path.join(workdir, "test.db"))
    s = settings or cfg.Settings(output_dir=os.path.join(workdir, "out"))
    os.makedirs(s.output_dir, exist_ok=True)
    history = History(app_paths.db_path())
    engine = JobEngine(s, history, on_event or (lambda job: None))
    # registered after the sandbox, so it runs BEFORE the paths are restored:
    # a runner alive after that would write into the real home
    add = test.addClassCleanup if isinstance(test, type) else test.addCleanup
    add(stop_runners, engine)
    return engine, s


CPU_ENCODER = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]


def cpu_encoder(test) -> str:
    """Tests have no graphics chip. The tests of the exact cut
    itself use the CPU's libx264 through the encoder table, for this test
    only; the app never does (no CPU encoder is in `encoders.ORDER`).
    Returns the encoder name to pass to `assemble`."""
    from unittest import mock

    from app.media import encoders

    for p in (mock.patch.dict(encoders.OUTPUT, {"libx264": CPU_ENCODER}),
              mock.patch.object(encoders, "known", return_value="libx264")):
        p.start()
        test.addCleanup(p.stop)
    return "libx264"


def stop_runners(engine, timeout: float = 5.0) -> None:
    """Cancel every job of `engine` and wait for its runner threads. Needs
    no history (a test may have closed it already); never raises."""
    import time

    try:
        engine.refuse_new_work()
        for job in engine.jobs():
            job.pending_restart = False
            job.cancel_flag.set()
            job.pause_flag.set()       # a paused runner must wake to see it
        engine.join_all(time.monotonic() + timeout)
    except Exception:
        pass


class DialogPatcher:
    """Record message boxes of UI modules instead of showing
    them (they would block offscreen). Replaces the per-file
    `_capture_boxes` helpers. Several modules share one record
    (the main window's code lives in main_window and its mixin modules).

        with DialogPatcher(main_window, window_flow) as shown:
            ...
        shown == [(title, text), ...]

    `kinds` names the QMessageBox functions to record; any other attribute
    of the patched QMessageBox is a MagicMock (as with mock.patch.object)."""

    def __init__(self, *modules, kinds=("critical", "warning", "information")):
        from unittest import mock

        self.shown = []

        def fake(parent, title, text, *a, **k):
            self.shown.append((title, text))
            return 0

        self._patches = [mock.patch.object(module, "QMessageBox",
                                           **{kind: fake for kind in kinds})
                         for module in modules]

    def __enter__(self):
        for patch in self._patches:
            patch.start()
        return self.shown

    def __exit__(self, *exc):
        for patch in reversed(self._patches):
            patch.stop()
        return False


# `python -m app.main ARGS` with faulthandler on SIGUSR1, so
# a child that does not exit can be asked for every thread's stack
APP_MAIN = [sys.executable, "-c",
            "import faulthandler, runpy, signal, sys; "
            "faulthandler.register(signal.SIGUSR1, all_threads=True); "
            "sys.argv[0] = 'app.main'; "
            "runpy.run_module('app.main', run_name='__main__', alter_sys=True)"]


def communicate_or_explain(test, proc, timeout, what):
    """`proc.communicate(timeout)`; on a timeout the child is asked for its
    thread stacks (SIGUSR1, when it registered faulthandler), killed, and the
    test fails with its stderr and stacks, so an intermittent hang explains
    itself. Returns (out, err)."""
    try:
        return proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.send_signal(signal.SIGUSR1)
        time.sleep(1.0)
    except (OSError, AttributeError):   # no SIGUSR1 on Windows: no stacks
        pass
    proc.kill()
    out, err = proc.communicate()
    if isinstance(err, bytes):
        err = err.decode("utf-8", "replace")
    test.fail(f"{what} did not exit within {timeout:.0f} s\n"
              f"--- child stderr (thread stacks last) ---\n{(err or '')[-6000:]}")


def wait_stopped(engine, job, qt=None, net: float = 120.0) -> str:
    """Wait for the EVENT that proves a stop happened - the job's
    runner thread has ended and its state is final - not for a short time
    window (they ran out under load). `net` is only a safety net. Pumps the
    Qt event loop when `qt` is given. Returns the job's state."""
    import time

    final = ("cancelled", "failed", "done", "needs_link")
    end = time.monotonic() + net
    while time.monotonic() < end:
        if qt is not None:
            qt.processEvents()
        if not engine.runner_alive(job.id) and job.state in final:
            break
        time.sleep(0.02)
    if qt is not None:
        qt.processEvents()
    return job.state
