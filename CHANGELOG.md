# Changelog

## Unreleased

### Added

- A contact address, haulbay@proton.me, in the README, the privacy notice
  and on the website.
- A ready Chrome package, `haulbay-chrome-<version>.zip`, in every release:
  the folder Chrome loads plus `HOW-TO-INSTALL.txt`. The website's Chrome
  buttons download it directly; no build from source is needed.

## 0.8.2

### Added

- Settings > About shows the versions of Haulbay, ffmpeg and yt-dlp, and
  has "Check for updates". Haulbay asks GitHub for its newest release only
  when you press it, or once a week or at start-up if you switch the
  automatic check on (off by default). An update downloads only when you
  press Update, is checked against its signature and checksum (a file that
  does not match is deleted), and installs only when you press "Restart to
  apply the update".

### Changed

- The bundled parts are refreshed: yt-dlp 2026.12.12 and imageio-ffmpeg
  0.8.2 (the same ffmpeg build as before).
- When downloads are running, the restart question names the buttons you
  see after the restart: Continue, or Re-detect in browser for an expired
  link.

- The app and the browser add-on now carry their own version numbers: a
  new app version no longer needs a new add-on version.
- The privacy notice (PRIVACY.md) is brought up to date: the Windows
  folders, kept download parts, the links and downloads the add-on hands
  over, page reading without cookies, the planned website's visit counter,
  and a date with this changelog as the place where changes are listed.

### Fixed

- "Send a report": choosing "Just helping improve Haulbay" now shows the
  feedback hint; the old "What happened?" hint stayed on screen.
- Linux: with Haulbay minimized, the window a browser click opens (for
  example after a page read) now shows; it stayed hidden until Haulbay
  was restored. Windows already worked this way.
- Subtitles saved inside an MP4 now show when the video plays, without
  turning them on in the player (the track is marked as the default).
- VLC now shows the subtitle inside an MP4 too: VLC ignores the default
  mark there, so the track is also marked as forced. A player that honours
  that mark shows it every time; it can still be turned off.

## 0.8.1

### Fixed

- Windows: after Download, the quality window comes to the front more
  often. Each click starts a fresh helper that may pass the front to
  Haulbay, and the app notes in its log whether the window came forward.
- Reading a page the add-on caught nothing on now has one 40 s limit
  (it could take about 75 s), and Haulbay shows that it is reading.
- When the add-on hands a page to the app to read, its button says
  "Haulbay is reading the page..." instead of "Sent to app".

### Added

- "Send a report" (Settings > Support, and the tray menu): sends a
  cleaned problem report, only when the user presses Send. The privacy
  notice describes it. "Just helping improve Haulbay" has an optional
  feedback box.
- Chrome family: with limited site access ("On click") the page's
  Download says plainly that Haulbay can only see this site and the popup
  offers "Allow on all sites", instead of a long wait. Firefox is
  unchanged.
- The add-on tells the app a few plain facts about each Download click
  (where the title came from, how deep the player's frame sits, whether
  the stream came from the clicked frame and how old it is), so the
  app's log can explain random names and incomplete videos. Yes/no,
  small numbers and fixed words only, never a link or a title.

## 0.8.0

### Added (every system)

- A package of the add-on for the Chrome family (Chrome, Edge, Brave,
  Vivaldi, Opera), built from the same scripts as the Firefox add-on. It is
  a work in progress and is not published yet.

### Changed

- The add-on attaches its stream listeners once, when it starts, and keeps
  them idle while the app is not running (as the Chrome family requires).
  Nothing changes in what Firefox catches.
- On the Chrome family the add-on asks for the request headers it needs,
  notes form downloads without holding the request, ties a found stream to
  the tab's page, and the popup says when the user withheld the site.
  Firefox behaves as before.
- On the Chrome family the Download button of a player embedded from
  another site is drawn outside the player, as on Firefox (the Chrome
  package asks for the webNavigation permission for this).
- On the Chrome family a one-time notice, shown after install, says what
  Haulbay reads and that it goes only to the Haulbay app; until it is
  allowed the add-on catches nothing and its popup offers Allow. Firefox
  never shows it.

## 0.7.1 (never uploaded; its changes ship in 0.8.0)

### Added (every system)

- Add link with a video page address finds the video even when the page's
  player names no playlist: the app reads the page with yt-dlp (run as its
  own program with a time limit, only for kinds of page yt-dlp knows, no
  cookies). New dependency: yt-dlp (public domain).
- The page's Download button, on a page where the add-on caught nothing,
  hands the page to the app, which reads it the same way (add-on 0.7.1; an
  older app keeps the "No video stream detected yet" message).

### Changed (the add-on)

- The add-on no longer declares Firefox for Android (no `gecko_android`
  entry): it needs the desktop app, and the 0.7.0 listing wrongly said
  "Available on Firefox for Android".

## 0.7.0 (unreleased)

### Added (Linux)

- Installable packages: a `.deb` (Ubuntu, Debian, Mint), an `.rpm`
  (Fedora, openSUSE) and an Arch package, each with its own Python, Qt and
  a fallback ffmpeg inside; the package manager adds the few desktop
  libraries it needs. A `.tar.gz` installs for your account only, without
  root.
- The installed app connects itself to Firefox when it starts; `haulbay
  --register` does it by hand, and `haulbay --unregister` removes that
  connection, the login start and the scheduled start before an uninstall
  (`--purge` also deletes Haulbay's settings and history; your downloads
  are never touched).
- `./install.sh --uninstall` for a copy run from the source folder.
- The packages build on GitHub from the Actions tab; each one is installed and removed again on
  11 distributions as a check.

### Added (Windows)

Built and tested on Linux and by the Windows test run; the installer itself
and Firefox on Windows are not checked by hand yet.

- A Windows installer, `Haulbay-<version>-setup.exe`, for Windows 10 and 11
  (64-bit): it installs for everyone on the computer into
  `C:\Program Files\Haulbay` after one administrator prompt, with its own
  Python, Qt and ffmpeg inside. Haulbay itself never needs administrator
  rights. It is not signed yet, so Windows warns before the first start
  ("More info", then "Run anyway").
- The installer connects Haulbay to Firefox for every account; the first
  start of each account sets up its own start task. "Start at login" and
  the scheduled queue start use the Windows login entry and Task Scheduler,
  and "Shut down when done" uses Windows' own shutdown.
- The browser connection is a named pipe that only your account can open
  (no network port), and a download keeps running when Firefox closes.
- Uninstalling asks whether to remove your settings and history too; your
  downloads are never touched. If Firefox still keeps a part of Haulbay
  open, it asks you to close Firefox and Haulbay first, and anything still
  in use is removed at the next restart.
- The programs, the Start menu entry and the installer carry Haulbay's own
  icon.
- The installer builds on GitHub from the Actions tab, and is installed and removed again there as a
  check.

### Changed (every system)

- File names follow the Windows rules everywhere, so a file keeps working
  when copied to Windows: part downloads are named
  `Title [00.05.00-00.10.00]`, characters Windows forbids (a typed colon
  too) become spaces, names such as `con.mp4` get an underscore, no name
  ends in a dot or a space, and the whole path stays within 250 characters.
- On a desktop without a system tray (stock GNOME), the window always
  shows, also when Haulbay starts hidden or for a scheduled queue, and it
  says once that closing the window quits Haulbay.

### Fixed and added (a full review)

- Long videos no longer fail before the end when the site cuts off or
  stalls one part: the part is tried again.
- A video from a player with "skip intro" / "skip ending" plays with its
  full length and seeks: the parts are put together by a quick lossless
  ffmpeg copy, never joined byte by byte.
- "Convert to MP4" is on by default again. Off, a video stays `.ts`; with a
  subtitle track chosen it is saved as `.mkv`, because a `.ts` cannot hold
  text subtitles. A video whose copy could not be done is marked "Not
  converted".
- A "Convert to MP4" button for every saved video that is not an MP4, with
  Browse for a moved file: a copy (a re-encode only on a graphics chip
  that passed its test), every audio and text subtitle track kept, the
  original removed only after the MP4 is checked.
- Subtitles: the Download window lists the stream's subtitle tracks; the
  chosen one goes inside the video as a switchable track with its
  language (MP4: mov_text, MKV: WebVTT). If it cannot be added, the video is
  still saved and the row says so.
- Add link on a link the site refuses says so and points to the right-click
  entry. The player button sends the player's own file before any stream
  the tab caught.
- Cancel during the save ends "cancelled"; no cookies over plain http after
  a redirect; Remove deletes a file download's `.part`; switching off
  "Remember login cookies" clears the saved ones; a full disk is said
  plainly; error texts show no addresses or folder paths.

### Fixed (the hand test after the subtitles)

- The start of a saved video is its own start again. On a site whose part
  addresses differ only in a value the app treats as rotating (such as
  `?id=`), the first part was replaced by a part from the middle (since
  0.6.x); a measured part is now reused only in its own place.
- On a site that shows every video on the same page, another video of
  the same length is no longer called "already downloaded": a different
  video address, or different bytes in the parts the Download window
  measures, means a different video. With two videos of one length caught,
  the window starts on the newest.
- Subtitles a page loads by itself (a `.vtt` or `.srt` file, not listed in
  the stream) are caught by the add-on and listed in the Download window as
  "From the page: ..."; the chosen one goes inside the video like the
  stream's own tracks. Needs the new add-on build; no new permission. The
  player must have its subtitles on, so that the page loads the file.

### Changed (the add-on)

- The Download button sits outside the video's frame: above it, else below
  it, and inside the top-right corner only when there is no room at all.
  A player embedded from another site gets its button from the page around
  it, one button per player.
- A plain video or audio file whose address ends in a random token is named
  after the page's title. A name the site gives still wins.
- The add-on's blue is now the brand orange, with an amber focus ring.
- The page message and the popup no longer show the install links, which
  led nowhere. When Haulbay is not running, they say how to start it.

## Earlier work, part 11 (unreleased)

### Changed

- Extension 0.4.0 (not signed yet): the toolbar popup shows the size of a
  stream before you start ("~21 MiB"; hover says how it was estimated), and
  the download dialog replaces its first guess with the same answer.
- The popup says when a page plays a plain video file that Haulbay can't
  download yet, and its Diagnostics list what media the page loaded (host,
  type and status only).
- The connection to the extension survives a negative answer and two
  missed pings; a download waiting for a fresh link keeps waiting when the
  extension disconnects and asks again when it is back.

### Fixed

- Size checks on real sites: only a link that refuses both size requests
  stops a download before it starts.
- A rare crash when the app object was released on a background thread.

## Earlier work, part 10 (unreleased)

### Changed

- The bottom button row is back and the buttons on each row are gone. The
  bottom buttons act on the selected row; each is on only when its action is
  possible and says why on hover. A stopped row offers Continue, Re-detect
  and Remove; a running row Pause and Cancel. "Start over" is only in the
  Continue dialog.
- Every action (button, menu, shortcut) checks the download's state at that
  moment and refuses with a notice when it is not possible.
- The Size column shows "downloaded / total" while a download runs, for
  example "20.3 / 105 MiB", and the real size when it is finished.
- Settings > Appearance: System, Light or Dark. System follows the desktop.

### Fixed

- After a restart, the downloaded amount counts the parts that were kept.

## Earlier work, part 9 (unreleased)

### Changed

- New main window: Downloads and History tabs, buttons on each row, a
  right-click menu that says why an action is not possible, and no bottom
  button row. Keyboard: Space, Delete, Enter, Ctrl+F and Ctrl+, .
- Three indicators show the app, the browser and the extension. A live
  extension always counts as connected, whatever the add-on file says.
- A Size column, and a "Size: about ..." line in the download dialog before
  you press Download.
- The download dialog shows one entry per video and never a playlist
  address.
- The Continue dialog says why a decision is needed and defaults to "Not
  now".
- Settings uses plain wording and has a close-to-tray switch. Internal file
  paths moved to `--doctor`.
- The history database is upgraded once more; a copy is kept as
  `history.db.bak-2`.

### Fixed

- The same video in another quality or another audio track is no longer
  "Already downloaded"; the dialog names the quality.
- The Name column shows the name you typed; the page title is its tooltip.
- Continue without a saved link and without the browser waits for the link
  instead of failing, and asks the browser as soon as it connects.
- The History buttons act on the row selected in History.

## Earlier work, part 8 (unreleased)

### Changed

- A download that waits for a fresh browser link now shows "needs link"
  with the reason. The history database is upgraded once more; a copy is
  kept as `history.db.bak-1` next to `history.db.bak-0`.
- Retry continues a kept download with its saved link. When no usable link
  is left, the download asks the browser for one instead of failing.

### Fixed

- Quit finishes within about 5 seconds, also when a site stops answering,
  and every running download is shown as "cancelled" (not "failed") at the
  next start. Ctrl+C and the system's stop signal do the same.
- A download that was running when the app was killed comes back as
  "cancelled" and can be continued.
- Continue and Re-detect no longer start over when the site changes its
  links: the kept parts are checked by quality, audio track and part
  lengths.
- The file name you type stays the file name; the page title is no longer
  replaced by it.
- A pause during "preparing" is no longer lost.
- Starting the app while it is still closing (for example from the browser)
  no longer leaves a stuck second instance; a running app that does not
  answer is reported within 3 seconds.
- A malformed message from the browser no longer drops its connection.

## Earlier work, part 7 (unreleased)

### Added

- Settings: "Delete unfinished downloads automatically" (off by default) and
  "after (hours)". While it is off, nothing deletes cancelled or failed
  downloads by itself, so Retry and Re-detect work at any time.
- The history database has a version. Before it is upgraded, a copy is kept
  once as `history.db.bak-0` next to it.

### Fixed

- A damaged history database no longer stops the app from starting: it is
  moved aside as `history.db.corrupt-1` and a new one is started.
- A download that failed once and later finished is pruned like any other
  finished download.
- Cancel stops a slow download within about a second, and always ends as
  "cancelled", even when the site refuses a part at the same moment.
- A kept full-video fallback download can be continued: it is compared with
  the same parts it downloads.
- Settings are written safely (no half-written file) and a damaged settings
  file gives the defaults; asking for the socket path no longer creates
  folders.

### Changed

- History progress is written at most once per second per download.
- Code moved into `app/store/`, `app/hls/` and `app/media/` (same behaviour).

## Earlier work, part 6 (unreleased; no visible change)

### Fixed

- Download speed and time left follow the engine's own clock (it was set
  but never read).

### Changed

- Folder paths, the single-instance lock and login autostart live in
  `app/platform/`; scrubbing in `app/privacy/`; file names in
  `app/core/naming.py`. Same code, new place.
- The browser connection helper can no longer pick up the app's `platform`
  folder in place of Python's own module when Firefox starts it.
- Tests use documented public hooks instead of private names; a budget check
  keeps private reaches from growing.

### Removed

- About twenty unused functions, fields and aliases.

## Earlier work, part 5 (unreleased; tests only)

### Added

- A realistic local test site (fresh signature per playlist fetch, expiry on
  a fake clock, two origins, a redirect, AES with media sequence 7) and a fake
  Firefox (profiles, add-on states, fake process list, fake extension
  connection with faults).
- One restorable path seam for tests (`app.config.use_paths`,
  `tests/helpers.sandbox_paths`) and a guard test against replacing the app's
  path functions.

## Earlier work, part 4 (unreleased, extension 0.3.1)

### Fixed

- AES-128 segments without an IV use the media sequence number.
- Cancel during the ffmpeg merge stops ffmpeg and ends the job "cancelled";
  Quit stops all running downloads against one shared deadline.
- A bad finished file (no playable video, missing audio) drops its parts so
  Retry cannot reuse them; job folders are deleted only inside this app's
  own `jobs/` folder.
- History pruning removes only finished rows.
- Settings that cannot be saved are reported; an ffmpeg timeout gives a plain
  message.
- Two launches at the same moment can no longer both run; the first-run log
  file is created.
- The native host and its wrapper use the app's own socket path.
- Opaque path tokens are hidden in scrubbed log lines.

### Changed

- Extension 0.3.1: playlists are detected by URL path and content type only;
  segment floods can no longer push out the master playlist; Android minimum
  142.
- The gate checks that the public export passes too; the release workflow
  builds with `tools/build_extension.sh`.
- The unused `keep_failed` setting is gone (old settings files still load).

## Earlier work, part 3 (unreleased)

### Added

- Pressing Download on a full video that already has a download offers that
  download: the "Already downloading" notice, the Resume dialog for the same
  job, or a new "Already downloaded" dialog (open file, download again).
  Time-range cuts are always new downloads.
- History stores a video identity for full downloads: hashes and the probed
  duration only, never a URL.

### Changed

- The Resume dialog disables Resume, with a reason, when the new stream does
  not match the kept parts.
- History rows started before saved links existed are marked legacy: Retry
  and Re-detect are disabled with a plain explanation.

## Earlier work, part 2 (unreleased)

### Fixed

- Retry from a saved link no longer crashes on the tab's playlist list
  (`'list' object has no attribute 'decode'`), and the chosen audio track is
  remembered after a Retry.
- The file name typed in the download dialog is kept for part downloads and
  in the Resume dialog; a default name follows the chosen range again.

## Earlier work, part 1 (unreleased)

### Fixed

- Closing the window with "close to tray" on keeps downloads running; Quit
  cancels them so they stay resumable.
- The native host launches the app on demand even when a stale socket file
  was left behind.
- Tracebacks and relative "with url:" paths are scrubbed before they reach
  the log.
- Typed file names can no longer contain path parts.
- The Status header sorts by status and both tables show the sorted column.
- The installer's real-home override flag works in any position.
- `--doctor` fails a manifest whose wrapper is missing and runs its checks once.

### Changed

- `verify.sh` runs `pyflakes app tools`; pyflakes is a tests-only requirement.

## 0.3.0 (unreleased)

### Added

- Saved private links: Retry works with no time limit and after an app restart;
  an opt-in setting remembers login cookies for resuming.
- A real waiting/Re-detect flow: the app asks the extension for a fresh page
  link, the extension shows an in-page hint and watches for three minutes.
- A real Resume dialog: matching streams fetch only kept parts; changed
  streams start over with a plain explanation.
- History rows use the same Retry/Re-detect/Remove rules as live rows.

### Fixed

- A refused retry now waits for the browser instead of failing.
- App startup reconciles `waiting`, `preparing` and `merging` rows too.
- Resume errors no longer put signed URLs into the message.

## 0.2.0 (unreleased)

### Added

- A dormant-by-default extension link with a protocol-v2 hello/welcome, heartbeat,
  bounded reconnect backoff and visible browser connection status.
- Permanent add-on build tooling (`tools/build_extension.sh`,
  `tools/bump_version.py`) and release instructions.

## 0.1.0 (unreleased)

Initial public release candidate.

### Added

- HLS stream downloading from your own browser session (Firefox).
- Time ranges with fast (segment copy) and exact (re-encode) cuts.
- Audio follows the track your browser plays, with language/title tags.
- Download queue, history, tray, settings, plain-language failures.
- Native-messaging channel (Unix socket, no TCP port).
