#!/usr/bin/env python3
"""Haulbay entry point.

Runs the extension channel server plus the desktop UI. With --no-ui it stays
headless (tray-less systems, servers) so the extension can still submit jobs.

Usage:
  python3 -m app.main            # normal desktop run
  python3 -m app.main --no-ui    # channel only
  python3 -m app.main --tray     # start hidden in the tray
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time

from . import APP_NAME, __version__
from .context import App
from .platform import channel, paths
from .platform import console as platform_console
from .platform import quit as platform_quit
from .platform.lock import release_instance_lock, take_instance_lock
from .privacy.logfilter import console_handler

log = logging.getLogger("haulbay")


# a running instance must answer "show your window" within this time
ANSWER_SECONDS = 3.0
# a quitting instance gets this long to finish before a new launch goes on
QUIT_WAIT_SECONDS = 5.0
AFTER_UPDATE_SECONDS = 10.0     # the old copy is quitting
NO_ANSWER = ("Haulbay seems to be running but did not answer within 3 seconds "
             "(it may be closing or stuck). Wait a few seconds and start it "
             "again; if this keeps happening, check for an old Haulbay process.")


def _ask(action: str) -> str:
    """Send one request to a running instance: "answered", "silent" (it
    accepted the connection but did not answer in ANSWER_SECONDS) or "none"
    (nothing listens)."""
    sock_path = paths.socket_path()
    if not channel.exists(sock_path):
        return "none"
    try:
        s = channel.connect(sock_path, ANSWER_SECONDS)
    except OSError:
        return "none"
    try:
        try:
            s.sendall((json.dumps({"v": 2, "type": action, "id": f"launch-{action}"})
                       + "\n").encode())
            return "answered" if s.recv(200) else "silent"
        except OSError:      # includes the timeout
            return "silent"
    finally:
        s.close()


def _install_thread_excepthook() -> None:
    """A crash in any thread becomes one scrubbed log line (no URL, token or
    traceback on the console); the details go to the debug log only."""
    from .privacy.scrub import scrub_message

    def hook(args):
        if args.exc_type is SystemExit:
            return
        log.error("a background task stopped: %s",
                  scrub_message(f"{args.exc_type.__name__}: {args.exc_value}"))
        log.debug("details", exc_info=(args.exc_type, args.exc_value,
                                       args.exc_traceback))

    threading.excepthook = hook


def _wait_for_quitting_instance() -> None:
    """An instance that is quitting keeps its mark until it
    has released the lock; wait for that (bounded) instead of colliding."""
    mark = paths.quit_mark_path()
    deadline = time.monotonic() + QUIT_WAIT_SECONDS
    while _fresh_mark(mark) and time.monotonic() < deadline:
        time.sleep(0.1)


def _lock_free() -> bool:
    """The instance lock can be taken (it is given back at once)."""
    if take_instance_lock():
        release_instance_lock()
        return True
    return False


def wait_for_old_copy(ask=None, seconds: float = AFTER_UPDATE_SECONDS,
                      step: float = 0.2, lock_free=None) -> bool:
    """--after-update (plan 6.5): the copy that installed this one is still
    quitting; wait (bounded) until nothing answers AND its instance lock is
    free, instead of asking it to show its window or exiting. True: it has
    gone."""
    ask, lock_free = ask or _ask, lock_free or _lock_free
    deadline = time.monotonic() + seconds
    while ask("ping") != "none" or not lock_free():
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)
    return True


def _fresh_mark(mark) -> bool:
    from .core.lifecycle import mark_is_fresh

    return mark_is_fresh(mark)


def _doctor_main() -> int:
    from .doctor import format_report, run_checks
    from .logging_setup import tail_log

    checks = run_checks()
    print(format_report(checks))
    # the internal paths live here, not in the Settings dialog
    print(f"\nExtension channel: {channel.describe(paths.socket_path())}")
    print(f"History file:      {paths.db_path()}")
    tail = tail_log(20)
    if tail:
        print("\n--- last 20 log lines ---")
        print(tail)
    return 0 if all(c.ok for c in checks) else 1


def _register_main() -> int:
    """Write this user's Firefox connection."""
    from .platform import register

    try:
        path = register.register()
    except OSError as e:
        print(f"The Firefox connection could not be written: {e.strerror or e}. "
              "Check that your home folder is writable, then try again.")
        return 1
    if path is None:
        print("Haulbay runs from its source folder: run ./install.sh there to "
              "connect Firefox (it writes the program Firefox starts).")
        return 1
    print(f"Firefox can now reach Haulbay ({path}). Reload the Haulbay add-on "
          "if it was already open.")
    return 0


def _unregister_main(purge: bool) -> int:
    """Remove every per-user trace; never downloads."""
    from .platform import register

    # a running Haulbay (answering or not, or still starting) keeps its files
    if _ask("ping") != "none" or not take_instance_lock():
        print("Haulbay is running. Quit it first (tray menu > Quit), then run this again.")
        return 1
    try:
        removed = register.unregister(purge)
    except OSError as e:
        print(f"Not everything could be removed: {e.strerror or e}. Try again; "
              "if it keeps failing, check the folder's permissions.")
        return 1
    finally:
        release_instance_lock()
    print("Removed: " + (", ".join(removed) if removed else "nothing was set up") + ".")
    kept = "Your downloads are kept." if purge else \
        "Your downloads, settings and history are kept (add --purge to remove settings and history)."
    print(kept)
    return 0


def _size_report_main() -> int:
    """A plain summary of the last 20 size records (numbers
    only, no names) for the user to paste. Reads only."""
    from .core import size_record

    print(size_record.report(size_record.load_recent(20), size_record.count()))
    return 0


def main() -> int:
    platform_console.attach_parent_console()
    parser = argparse.ArgumentParser(description="Haulbay - HLS downloader")
    parser.add_argument("--no-ui", action="store_true", help="run the extension channel only")
    parser.add_argument("--tray", action="store_true", help="start hidden in the tray")
    parser.add_argument("--scheduled", action="store_true",
                        help="started by the system timer for a scheduled queue "
                             "(exits at once when Haulbay already runs)")
    parser.add_argument("--verbose", action="store_true", help="debug logging to stderr")
    parser.add_argument("--doctor", action="store_true",
                        help="run a plain-language self-check and exit")
    parser.add_argument("--size-report", action="store_true",
                        help="print a summary of the last 20 download sizes and exit")
    parser.add_argument("--register", action="store_true",
                        help="connect Firefox to Haulbay for this user and exit")
    parser.add_argument("--unregister", action="store_true",
                        help="remove what Haulbay set up for this user (Firefox "
                             "connection, start at login, scheduled start) and exit; "
                             "downloads, settings and history are kept")
    parser.add_argument("--purge", action="store_true",
                        help="with --unregister: also remove settings, history and cache")
    parser.add_argument("--after-update", action="store_true",
                        help="started by Haulbay after it installed an update")
    parser.add_argument("--version", action="version",
                        version=f"{APP_NAME} {__version__}",
                        help="print the version and exit")
    args = parser.parse_args()

    if args.purge and not args.unregister:
        parser.error("--purge only works together with --unregister")
    if args.register:
        return _register_main()
    if args.unregister:
        return _unregister_main(args.purge)
    if args.doctor:
        return _doctor_main()
    if args.size_report:
        return _size_report_main()

    level = logging.DEBUG if args.verbose else logging.INFO
    from . import logging_setup

    console = console_handler(sys.stderr)
    console.setLevel(level)     # detailed logs raise the file only, not the console
    logging.basicConfig(level=level, handlers=[console])
    # <state_dir>/logs/haulbay.log (rotating, URLs stripped of their query
    # strings): warnings, errors and the app.diag lines, everything when the Settings switch
    # "Keep detailed logs" is on (on for a new install, off for one from before)
    try:
        from .store import settings as cfg

        detailed = cfg.Settings.load().diagnostic_logging
    except Exception:               # an unreadable settings file: the quiet default
        detailed = False
    try:
        logging_setup.start_logging(paths.state_dir(), detailed)
    except OSError as e:
        print(f"warning: no log file could be created: {e}", file=sys.stderr)
    for noisy in ("urllib3", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _install_thread_excepthook()

    if args.after_update and not wait_for_old_copy():
        log.warning("after an update: the old Haulbay did not quit within 10 s")
    _wait_for_quitting_instance()
    answer = _ask("ping")
    if answer == "answered" and args.scheduled:
        # the running Haulbay's own tick starts the queue
        log.info("scheduled launch: Haulbay already runs - this launch exits")
        return 0
    if answer == "answered":
        print("Haulbay is already running - asking it to show its window.")
        if _ask("focus") != "answered":
            log.warning("second launch: the running instance did not show its window")
            print(NO_ANSWER)
            return 1
        return 0
    if answer == "silent":
        log.warning("second launch: the running instance did not answer within 3 s")
        print(NO_ANSWER)
        return 1

    try:
        paths.ensure_socket_dir()
    except OSError as e:
        print(f"warning: the socket folder could not be created: {e}", file=sys.stderr)
    if not take_instance_lock():
        # two launches at the same moment: the loser exits quietly
        log.info("another instance is starting (or closing) - this launch exits")
        print("Another Haulbay is starting or closing; this launch exits.")
        return 0

    _ensure_registered()
    app = App()
    from .core import lifecycle
    from .ipc.server import ExtensionServer

    # SIGINT/SIGTERM are handled BEFORE the socket exists: a stop signal
    # that arrives as soon as the app is reachable still runs the Quit. The
    # handler only sets this lock-free flag; the main thread does the rest
    stop = lifecycle.StopRequest()
    platform_quit.install_signal_handlers(stop.set)
    platform_quit.install_stack_dump()       # kill -USR1: every thread's stack

    server = ExtensionServer(app)
    server.start()

    if args.no_ui:
        server.headless = True
        print(f"Haulbay channel listening on {server.path}")
        app.ticker = start_schedule(app, catch_up=args.scheduled)
        start_encoder_check()
        stop.wait()
        stop.take()
        _stop_schedule(app)     # no tick starts a queue during the Quit
        report = lifecycle.shutdown(app.engine, server=server)
        return _finish(app, 0, report)

    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QIcon

    from .ui.main_window import MainWindow, make_icon

    qt_app = QApplication(sys.argv)
    qt_app.setQuitOnLastWindowClosed(False)
    qt_app.setWindowIcon(QIcon(make_icon()))

    window = MainWindow(app, server)
    platform_quit.install(qt_app, window.quit_app)    # Windows: the session's end
    # after the window: the launch tick's "Started late" note reaches it
    app.ticker = start_schedule(app, catch_up=args.scheduled)
    start_encoder_check()
    from .ui.dialogs import join_live_probes

    def _join_probes():
        # probe threads get the same 5 s as the Quit (was 30 s)
        try:
            join_live_probes(int(lifecycle.DEADLINE * 1000))
        except Exception:
            pass

    qt_app.aboutToQuit.connect(_join_probes)

    def _join_report_workers():
        # a report being prepared or sent
        try:
            from .ui.report_dialog import join_report_workers
            join_report_workers(int(lifecycle.DEADLINE * 1000))
        except Exception:
            pass

    qt_app.aboutToQuit.connect(_join_report_workers)

    window.start(hidden=args.tray or args.scheduled)      # no tray, no hiding

    # SIGINT and SIGTERM run the same Quit as the tray; the
    # timer gives Python a chance to run its signal handler during exec()
    # and then sees the flag on the GUI thread
    from PySide6.QtCore import QTimer

    def _poll_stop():
        if stop.take():
            window.quit_app()

    wake = QTimer()
    wake.timeout.connect(_poll_stop)
    wake.start(250)

    if stop.take():         # a stop signal came while the window was built
        _stop_schedule(app)     # no tick starts a queue during the Quit
        report = lifecycle.shutdown(app.engine, server=server)
        return _finish(app, 0, report, ui=(wake, window))
    rc = qt_app.exec()
    _stop_schedule(app)
    report = lifecycle.shutdown(app.engine, server=server)
    return _finish(app, rc, report, ui=(wake, window))


def _ensure_registered() -> None:
    """The installed app writes this user's Firefox
    connection when it is missing or stale (only here, never from App())."""
    from .platform import register

    try:
        if register.ensure():
            log.info("Firefox connection registered for this user")
    except OSError as e:
        log.warning("the Firefox connection could not be written: %s",
                    e.strerror or e.__class__.__name__)


def start_schedule(app, catch_up: bool):
    """The 30 s schedule tick, and the system timer kept in
    step with every queue change. Only here: an App built by a test
    never reaches the real systemctl."""
    from datetime import datetime

    from .core import schedule
    from .core.scheduler import Ticker
    from .platform import start_timer

    order = threading.Lock()

    def apply_latest():
        # read the queues under the lock, so the last change wins
        with order:
            start_timer.apply(schedule.timer_calendar(app.queues.all(), datetime.now()))

    def refresh_timer():
        # systemctl never runs on the window's thread (it may wait up to 10 s)
        threading.Thread(target=apply_latest, name="haulbay-timer", daemon=True).start()

    app.queues.on_changed.append(refresh_timer)
    refresh_timer()         # a failure last time, or a schedule that ended while closed
    ticker = Ticker(app.queues, catch_up=catch_up,
                    on_note=lambda q, text: app.signals.queue_note.emit(q.name, text))
    ticker.start()
    return ticker


def start_encoder_check():
    """The graphics chip's 1 s test encode, once, in the background
    (only here: an App built by a test never runs it). None without ffmpeg."""
    from .media import encoders, tools

    ffmpeg = tools.find_tool("ffmpeg")
    if not ffmpeg:
        return None
    t = threading.Thread(target=encoders.check, args=(ffmpeg,), name="haulbay-encoders",
                         daemon=True)
    t.start()
    return t


def _stop_schedule(app) -> None:
    ticker = getattr(app, "ticker", None)
    if ticker is not None:
        ticker.stop()


def close_ui(*objects) -> None:
    """Destroy the window (with its tray, icons and pixmaps) and the wake
    timer while the QApplication still exists. Left to Python they die only
    after main() returns, after the QApplication (a closure keeps the
    window): Qt forbids that order, and on X it corrupted the heap at exit
    (seen on a Linux install test)."""
    import shiboken6

    for obj in objects:
        if shiboken6.isValid(obj):
            shiboken6.delete(obj)


def _finish(app, rc: int, report, ui=()) -> int:
    """The last steps of every exit: delete the measured parts, close the
    history, give the lock back,
    then remove the "shutting down" mark. A runner still stuck in a
    stalled read must not hold the process: its threads are daemons, and
    when some are left the process ends at once."""
    from .core import lifecycle

    close_ui(*ui)
    _stop_schedule(app)
    try:     # the Download window's measured parts
        app.sizes.close()
    except Exception:
        log.exception("measured parts could not be removed")
    try:
        app.history.close()
    except Exception:
        log.exception("history could not be closed")
    release_instance_lock()
    lifecycle.remove_quit_mark()
    if report is not None and report.still_running:
        logging.shutdown()
        os._exit(rc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
