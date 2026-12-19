"""The main window's download flow (a MainWindow mixin): submit, the
duplicate check, create-and-submit, the same-video offer, Add URL, the
waiting tick, the Continue offer and re-detect problems."""

from __future__ import annotations

import logging
import re
import threading
import uuid
from urllib.parse import urlsplit
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QMessageBox
from ..core import states
from ..core.job import settle_handover
from .. import file_jobs
from ..platform import foreground, reveal
from ..files import names, piece_address
from ..core.naming import default_filename, sanitize_filename
from ..context import DetectionRequest, is_full_download
from ..identity import content_of, same_title
from .file_dialog import FileDialog
from .queue_panel import add_queue_button
from ..core.resume import ResumeInspection
from .format import display_text

# app.hls.page_reader.TIMEOUT: the UI may not import app.hls; a test ties them
PAGE_READ_SECONDS = 40
log = logging.getLogger("haulbay")
diag = logging.getLogger("app.diag")


def _log_job_made(job, req: DetectionRequest, data: dict) -> None:
    """Where the title came from and how the name
    was made; shapes and lengths only, never the title or the name. A log
    line never fails a download (review)."""
    try:
        if data.get("pick"):        # the Download window's choice
            diag.info("diag request %s: %s", req.request_id, data["pick"])
        title = (req.title or "").strip()
        typed = data.get("filename") != default_filename(req.title, data.get("start"),
                                                         data.get("end"))
        before, after = ((data.get("filename") or "", job.filename_base) if typed
                         else (title, sanitize_filename(title, "")))
        diag.info("diag job %s: kind=hls from request %s path=%s title shape=%s len=%d "
                  "name from=%s shape=%s len=%d %s", job.id, req.request_id,
                  getattr(req, "source", "stream"), names.shape(title), len(title),
                  "typed" if typed else "default", names.shape(job.filename_base),
                  len(job.filename_base), names.change_facts(before, after))
    except Exception:       # noqa: BLE001 - a diagnosis only
        log.debug("the job line could not be written", exc_info=True)


def _log_file_job_made(job, offer, typed: bool, keep_name: bool) -> None:
    """T2 for a file job: its path and who names it; never fails a download."""
    try:
        title = (getattr(offer, "title", "") or "").strip()
        diag.info("diag job %s: kind=file path=%s title shape=%s len=%d name from=%s",
                  job.id, "add-link" if offer is None else (
                      "takeover" if offer.takeover else "file"),
                  names.shape(title), len(title),
                  "typed" if typed else ("window" if keep_name else "prepare"))
    except Exception:       # noqa: BLE001 - a diagnosis only
        log.debug("the file job line could not be written", exc_info=True)


class FlowMixin:
    """MainWindow methods that start, offer and continue downloads."""

    _page_busy = False      # an Add link / page.open reading runs (one at a time)

    def _submit(self, req: DetectionRequest, data: dict,
                streams: list[tuple]) -> None:
        try:
            self._create_and_submit(req, data, streams)
        except Exception as e:  # noqa: BLE001 - reported to the user
            self._report_slot_error("starting the download", e)
        finally:
            sizes = getattr(self._app, "sizes", None)
            if sizes is not None and hasattr(sizes, "release"):
                for url, _cap in streams:   # parts no job took
                    sizes.release(url)

    def _already_queued(self, playlist_url: str, data: dict) -> bool:
        """Pressing Download twice for the same stream must not create two
        jobs: same playlist, mode, range and quality, still
        active. A different quality stays an independent job."""
        active = states.ACTIVE - {states.NEEDS_LINK}
        for job in self._app.engine.jobs():
            if job.state not in active:
                continue
            if job.stream.playlist_url != playlist_url:
                continue
            if (job.mode, job.start, job.end, job.quality) != (
                    data["mode"], data.get("start"), data.get("end"),
                    data.get("quality") or ""):
                continue
            return True
        return False

    def _create_and_submit(self, req: DetectionRequest, data: dict,
                           streams: list[tuple]) -> None:
        playlist_url = data["stream_url"]
        quality_uri = data.get("quality_uri")
        # the job keeps the MASTER url (audio renditions live there); the
        # variant picked in the dialog is recorded separately
        if quality_uri == playlist_url:
            quality_uri = ""
        # counts only, no address (did a master ever arrive?)
        log.info("the window had %d playlist(s) from the page; the chosen one %s",
                 len(req.streams), "lists qualities" if quality_uri else "is a single quality")
        capture = None
        for url, cap in streams:
            if url == playlist_url:
                capture = cap
                break
        if capture is None:
            QMessageBox.critical(self, "Session lost",
                                 "Could not reuse the captured headers for this stream.")
            return
        # the measured parts' bytes tell two videos of one page apart
        content = content_of(getattr(data.get("size_answer"), "sizes", None))
        if is_full_download(data["mode"], data.get("start"), data.get("end")):
            # the same FULL video again: offer the earlier download (15c-2)
            # with the quality and audio chosen in the dialog
            ident = self._app.identity_for(
                req.page_url, playlist_url, data.get("duration"),
                data.get("quality_attrs"), data.get("quality_index"),
                data.get("audio_name") or "", content=content)
            match = self._same_titled(self._app.find_same_video(ident), req.title)
            if match is not None and not self._offer_same_video(
                    match, req, playlist_url, capture):
                return
        if self._already_queued(playlist_url, data):
            QMessageBox.information(
                self, "Already downloading",
                "This stream is already in the queue with the same settings.")
            return
        job = self._app.create_job(
            stream_url=playlist_url,
            capture=capture,
            mode=data["mode"],
            start=data.get("start"), end=data.get("end"),
            exact=bool(data.get("exact")),
            quality=data.get("quality") or "",
            title=req.title,
            filename_base=data["filename"],
            out_dir=data["out_dir"],
            page_url=req.page_url,
            is_master=bool(quality_uri),
            variant_uri=quality_uri or "",
            variant_attrs=data.get("quality_attrs"),
            variant_index=data.get("quality_index"),
            audio_key=data.get("audio_key"),
            audio_name=data.get("audio_name") or "",
            subtitle_uri=data.get("subtitle_uri") or "",
            subtitle_lang=data.get("subtitle_lang") or "",
            tab_playlists=[(s.playlist_url, s.at or 0) for s in sorted(
                req.streams, key=lambda s: s.at or 0, reverse=True)
                if s.playlist_url],
            duration=data.get("duration"),
            identity_content=content,
        )
        self._dismissed.discard(job.id)
        job.size_estimate = data.get("size_estimate")   # the dialog's guess
        # the dialog says how good its total is (1 rough, 2 sampled)
        job.size_quality = (data.get("size_quality") or 1) if job.size_estimate else 0
        self._hand_over_measured(job, data, playlist_url, quality_uri)
        self._submit_new(job, data.get("to_queue"))
        _log_job_made(job, req, data)        # after submit: the job has its id
        self._restore_window()
        self.tray_show_message(_started(job, self._app.queues), req.title)

    @staticmethod
    def _same_titled(match, title):
        """An earlier download of another page title is another
        video; the log line says why, without an address.
        shortcut: only the newest match is checked, so an older same-titled
        row is a fresh download; move into find_same_video if that matters."""
        if match is None:
            return None
        earlier = match.job.title if match.job is not None else (match.row or {}).get("title")
        if not same_title(earlier, title):
            log.info("an earlier download had the same fingerprint but another page "
                     "title: a new download")
            return None
        log.info("an earlier download matched (%s): the same fingerprint and page "
                 "title", match.kind)
        return match

    def _hand_over_measured(self, job, data: dict, playlist_url: str, quality_uri: str) -> None:
        """The parts the window measured for this quality go to
        the job (reused, never fetched twice), with what the size record
        keeps about the measuring."""
        sizes = getattr(self._app, "sizes", None)
        if sizes is None or not hasattr(sizes, "take_parts"):
            return
        job.measured_parts = sizes.take_parts(
            playlist_url, [quality_uri or playlist_url, data.get("audio_uri") or ""])
        answer = data.get("size_answer")
        if answer is not None:
            job.size_error = int(getattr(answer, "error", 0) or 0)   # the stated range
            job.size_measured = answer.sizes
            job.size_why = answer.why
            job.size_check = answer.check or sizes.check(playlist_url)

    def _raise_open(self, key) -> bool:
        """True (and the window comes to the front) when a confirm window
        for `key` is open already: callers check BEFORE building a new one."""
        old = self._windows.get(key)
        if old is None:
            return False
        old.raise_()
        old.activateWindow()
        foreground.to_front(old)
        return True

    def _release_open_offers(self) -> None:
        """Quit with a window open: Firefox keeps its copy of each file
        no window answered (never a Cancel, which would cancel it)."""
        for dialog in list(self._windows.values()):
            offer = getattr(dialog, "haulbay_offer", None)
            if offer is not None:
                offer.done()
                offer.settle(False)

    def _delete_ownerless_windows(self) -> None:
        """Quit: a confirm window with no owner (seen on Windows) is
        deleted now, not left for Python's shutdown after the QApplication
        (the Windows exit crash order); an owned one goes with the main
        window. Deleting it fires no `finished`: Firefox keeps its copy."""
        import shiboken6
        for key, dialog in list(self._windows.items()):
            if dialog.parent() is None:
                self._windows.pop(key, None)
                shiboken6.delete(dialog)
        last = self._last_resume_dialog       # the test hook keeps the last one
        if last is not None and shiboken6.isValid(last) and last.parent() is None:
            self._last_resume_dialog = None
            shiboken6.delete(last)

    def open_window_count(self) -> int:
        """Test/UI hook: confirm windows open now."""
        return len(self._windows)

    def _open_window(self, dialog, key, on_finished) -> None:
        """Open a confirm window without a nested event loop and without
        modality: several stay open side by side and are
        answered in any order. `on_finished(accepted)` runs when it closes."""
        self._windows[key] = dialog

        def finished(result: int) -> None:
            self._windows.pop(key, None)
            try:
                on_finished(result == QDialog.Accepted)
            except Exception as e:  # noqa: BLE001 - reported to the user
                self._report_slot_error("starting the download", e)
            finally:
                dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.setWindowModality(Qt.NonModal)    # one window never blocks another
        try:
            dialog.show()
            foreground.to_front(dialog)     # Windows: it opened behind the browser
        except Exception:
            self._windows.pop(key, None)
            dialog.deleteLater()
            raise

    def _on_file_request(self, offer) -> None:
        """A file the user picked in the browser (popup or right-click).
        A file job waiting for a fresh link takes it; otherwise one
        confirm. The offer is released when the user has answered."""
        handed = False
        try:
            capture = file_jobs.browser_capture(offer.url, offer.headers, offer.user_agent,
                                                offer.referrer or offer.page)
            waiting = file_jobs.waiting_job(self._app.engine.jobs(), offer.url, offer.total)
            if waiting is not None:
                if offer.takeover:      # its first request answers Firefox
                    settle_handover(waiting, False)    # an older offer first
                    waiting.on_handover, offer.answer = offer.answer, None
                if not file_jobs.take_fresh_link(self._app.engine, waiting, offer.url, capture):
                    settle_handover(waiting, False)    # not continued: Firefox keeps it
                self.tray_show_message("Download continues", waiting.filename_base or waiting.title)
                return
            info = file_jobs.offer_info(offer.url, offer.name, offer.total, offer.mime, offer.title,
                                        pieced=bool(offer.piece_size))
            # the browser only knows the URL's name; the site's own name wins
            handed = self._offer_file(offer.url, info, capture=capture, page_url=offer.page,
                                      keep_name=False, offer=offer)
        except Exception as e:  # noqa: BLE001 - reported to the user
            self._report_slot_error("offering the file", e)
        finally:
            if not handed:          # an open window settles the offer when it closes
                offer.done()
                offer.settle(False)     # not taken (yet): Firefox keeps its copy

    def _offer_file(self, url: str, info: dict, capture=None, page_url: str = "",
                    keep_name: bool = True, offer=None) -> bool:
        """One confirm for a direct file link (principle 5), then a
        file job into its category's folder, as is. The
        window does not block; True: it settles `offer` when closed."""
        # every piece's address of one file opens ONE window
        key = ("file", piece_address.resource_key(url) if getattr(offer, "piece_size", 0) else url)
        if self._raise_open(key):    # the same file again: its window is open
            return False
        folder = self._app.settings.folder_for(info["category"])
        dialog = FileDialog(info, folder, parent=foreground.owner(self))
        dialog.haulbay_offer = offer
        if offer is None or not offer.takeover:
            # a Firefox take-over is answered by the job's first request, so
            # it never waits in a queue (Firefox would wait for that answer)
            add_queue_button(dialog, self._app.queues.all(), dialog.confirm)

        def finished(accepted: bool) -> None:
            try:
                if not accepted or not dialog.choice:
                    if offer is not None:
                        offer.settle(True)   # 0.6.1: Cancel cancels Firefox's paused copy too
                    return
                self._start_file_job(dialog, url, info, folder, capture, page_url,
                                     keep_name, offer)
            finally:
                if offer is not None:
                    offer.done()
                    offer.settle(False)     # not taken (yet): Firefox keeps its copy

        self._open_window(dialog, key, finished)
        return True

    def _start_file_job(self, dialog, url: str, info: dict, folder: str, capture,
                        page_url: str, keep_name: bool, offer) -> None:
        choice = dialog.choice
        if dialog.remember_check.isChecked():         # saved once, atomically
            self._app.settings.category_dirs[dialog.category] = dialog.chosen_folder()
            if not self._app.settings.save():
                QMessageBox.warning(self, "Not remembered",
                                    "The location could not be saved. It applies until "
                                    "Haulbay is closed.")
        job = None
        try:
            job = file_jobs.new_file_job(url, capture=capture or file_jobs.capture_for(url),
                                         out_dir=choice["folder"] or folder,
                                         name=choice["name"] or (info["name"] if keep_name else ""),
                                         title=choice["name"] or info["name"], page_url=page_url,
                                         mode=choice["mode"],
                                         # names a token file at preparing
                                         name_title=getattr(offer, "title", "") or "",
                                         piece_size=getattr(offer, "piece_size", 0) or 0)
            if choice["folder"]:
                job.file_folder = choice["folder"]      # the picked folder, as is
            if offer is not None and offer.takeover:
                # the job's first request decides taken / released
                job.on_handover, offer.answer = offer.answer, None
            self._submit_new(job, choice.get("to_queue"))
        except Exception as e:  # noqa: BLE001 - reported to the user
            if job is not None:
                settle_handover(job, False)  # fail open: Firefox keeps its copy
            self._report_slot_error("starting the download", e)
            return
        _log_file_job_made(job, offer, bool(choice["name"]), keep_name)
        self.tray_show_message(_started(job, self._app.queues), info["name"])

    def _offer_same_video(self, match, req: DetectionRequest, playlist_url: str,
                          capture) -> bool:
        """True when a new job should still be created ("Download again")."""
        if match.kind == "active":
            QMessageBox.information(
                self, "Already downloading",
                "This stream is already in the queue with the same settings.")
            return False
        if match.kind == "resumable":
            job = match.job or self._app.engine.adopt_history(match.row)
            self._dismissed.discard(job.id)
            try:
                inspection = self._app.engine.inspect_resume(job, capture, playlist_url)
            except Exception as e:  # noqa: BLE001 - shown as a reason
                inspection = ResumeInspection(
                    matches=False,
                    reasons=[display_text(str(e)).splitlines()[0]
                             if str(e) else "The new link could not be read."])
            from .continue_dialog import ContinueDialog

            dialog = ContinueDialog(job, inspection, foreground.owner(self))
            self._last_resume_dialog = dialog
            QTimer.singleShot(0, lambda: foreground.to_front(dialog))     # once shown
            if dialog.exec() == QDialog.Accepted and (
                    dialog.choice == "start_over"
                    or (dialog.choice == "resume" and inspection.matches)):
                self._app.resume_same_video(
                    job, capture, playlist_url, req.page_url, dialog.job_name(),
                    start_over=dialog.choice == "start_over")
                self._render_jobs()
            return False
        # done
        from .already_dialog import AlreadyDownloadedDialog

        if match.job is not None:
            title, finished, path = (match.job.title, match.job.last_attempt,
                                     match.job.path)
        else:
            row = match.row
            title, path = row.get("title") or "", row.get("path") or ""
            finished = row.get("last_attempt") or row.get("updated")
        quality = (match.job.quality if match.job is not None
                   else (match.row.get("quality") or ""))
        dialog = AlreadyDownloadedDialog(title, finished, path, foreground.owner(self),
                                         quality=quality)
        QTimer.singleShot(0, lambda: foreground.to_front(dialog))         # once shown
        if dialog.exec() != QDialog.Accepted:
            return False
        if dialog.choice == "open" and dialog.file_exists:
            reveal.open_file(path)      # not Qt: 6.12 asks "Open with" every time
            return False
        return dialog.choice == "again"

    def _add_link(self) -> None:
        """"Add link": one address, any kind."""
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(
            self, "Add link", "Address of a file, a video page or a playlist:")
        if ok:
            self.add_link(text)

    def _probe_page(self, url: str, bridge) -> None:
        # a worker thread: the page is read by the app facade (the
        # UI does no network itself)
        # a direct file link becomes a file download (one
        # ranged GET says so); a web page is searched for streams as before
        try:
            info = file_jobs.look_at(url)
            if info and info.get("problem"):       # said, never a page search
                result = {"url": url, "error": info["problem"],
                          "error_title": "Cannot download that link"}
            elif info and info.get("manifest"):    # a playlist address: that stream itself
                # the file's name, never its query (a token would become the title)
                parts = urlsplit(url)
                result = {"url": url, "streams": [url],
                          "title": parts.path.rsplit("/", 1)[-1] or parts.hostname or "video"}
            else:
                result = {"url": url, "file": info} if info else self._app.find_page_streams(url)
        except Exception as e:  # noqa: BLE001 - told in plain words, never the address
            log.warning("looking at an address failed: %s", e.__class__.__name__)
            result = {"url": url, "error": "Something went wrong while reading that address. "
                                           "Check it, then try Add link again."}
        # the read's facts under the id its job line names
        result["read_id"] = uuid.uuid4().hex[:12]
        facts = result.get("diag") or ("used=file-name" if result.get("streams") == [url] else "")
        if facts:
            diag.info("diag request %s: page read %s", result["read_id"], facts)
        try:
            bridge.result.emit(result)
        except RuntimeError:      # the window (and its bridge) is gone already
            log.debug("page probe finished after its window closed")

    def page_from_browser(self, url: str) -> None:
        """The page's button sent its page: read it as Add link does, and say
        so where it is seen (Windows test 6: the window is often hidden)."""
        busy = self._page_busy
        self.add_link(url)
        if self._page_busy and not busy:
            self.tray_show_message("Reading the page",
                                   f"Haulbay is reading the page (up to {PAGE_READ_SECONDS} s)...")

    def add_link(self, url: str) -> None:
        """Test/UI hook: what "Add link" does with the typed address."""
        url = (url or "").strip()
        if not url:
            return
        if not re.match(r"^https?://", url, re.I):
            url = "https://" + url
        # one page at a time (the browser's page.open may repeat)
        if self._page_busy:
            self._notice("still reading the last address; try again in a moment")
            return
        self._page_busy = True
        self._notice("looking at the address...")
        threading.Thread(target=self._probe_page, args=(url, self._page_bridge),
                         daemon=True).start()

    def _tick_waiting(self) -> None:
        now = self._app.clock_now()
        waiting = [j for j in self._app.engine.jobs() if j.state == states.NEEDS_LINK]
        for job in waiting:
            until = getattr(job, "waiting_until", None)
            if until and now >= until and self._app.is_waiting(job.id):
                self._app.stop_redetect(
                    job.id, self._server.push,
                    "The browser did not send a fresh link within 2 minutes. "
                    "Open the video page, press play, then click Continue again.")
                self._notice(
                    "waiting timed out - open the video page, press play, then click Continue")
                break
        # a running download's speed is redrawn each second, so a
        # stall reads 0 without waiting for the next part
        if waiting or any(j.state == states.DOWNLOADING for j in self._app.engine.jobs()):
            self._render_jobs()

    def _on_resume_ready(self, offer) -> None:
        job = offer.job
        if job.state != states.NEEDS_LINK or job.id in self._dismissed:
            return
        if offer.key_changed:
            answer = QMessageBox.question(
                self, "Is this new link?",
                "The fresh link is a different stream on the same page.\n\n"
                "Use it for the kept download?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                self._app.ask_redetect(job.id, self._server.push)
                self._notice(
                    "still waiting - play the original video, then wait for its link")
                return
        from .continue_dialog import ContinueDialog

        dialog = ContinueDialog(job, offer.inspection, foreground.owner(self))
        self._last_resume_dialog = dialog
        QTimer.singleShot(0, lambda: foreground.to_front(dialog))         # once shown
        if dialog.exec() == QDialog.Accepted:
            if dialog.choice in ("resume", "start_over"):
                self._app.apply_resume(
                    offer, dialog.job_name(), start_over=dialog.choice == "start_over")
                self._notice(
                    "downloading the missing parts" if dialog.choice == "resume"
                    else "starting the kept download over")
            return
        self._app.stop_redetect(
            job.id, self._server.push,
            "Resume was cancelled. The kept parts and saved link are ready for "
            "Continue later.", state="cancelled")
        self._notice("resume cancelled - kept parts are still available")

    def _on_redetect_problem(self, title: str, message: str) -> None:
        self._notice(display_text(message).splitlines()[0])
        self.tray_show_message("Could not resume " + (title or "download"), message)

    def _redetect_ack_timeout(self, nonce: str) -> None:
        if nonce not in self._app.pending_redetect:
            return
        ack = self._app.redetect_ack_state(nonce)
        if ack is None:
            job_id = self._app.redetect_nonces().get(nonce)
            self._notice("The extension did not answer")
            if job_id and self._app.is_waiting(job_id):
                self._app.stop_redetect(
                    job_id, self._server.push,
                    "The Firefox extension did not acknowledge the re-detect request. "
                    "Reload the video page and click Continue again.")
        elif ack is False:
            self._notice(
                "The stream is no longer on the page - reload the page and play it again")


def _started(job, book) -> str:
    """The bubble title: started now, or waiting in the queue it was added to."""
    if job.by_hand or job.queue_id is None:
        return "Download started"
    queue = book.queue(job.queue_id)
    return f"Added to {queue.name}" if queue is not None else "Download started"
