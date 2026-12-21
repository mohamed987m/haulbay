# Haulbay

**Haulbay is a free, open-source download manager for Linux and Windows.**
Download the video you are watching, the whole thing or just a part, plus
ordinary files, with queues, pause and resume. A browser add-on hands
Haulbay the same session your browser already uses, so there is nothing
to copy or type.

![Haulbay asks: the full video or a part of it](https://haulbay.pages.dev/img/dialog.png)

- **Whole video or a time range** (for example 1:20 to 4:05), without
  re-encoding by default.
- **Streams and files:** HLS playlists, DASH manifests and plain video
  files are recognised; ordinary downloads too.
- **Queues, pause and resume, Retry** that fetches only the missing parts.
- **Subtitles inside the video** when the stream has them.
- **Private by default:** no telemetry, no analytics in the app, no account.
- **Linux** (.deb, .rpm, Arch, tarball) and **Windows** (installer).
  **Firefox** add-on on addons.mozilla.org; **Chrome** downloaded and
  loaded by hand for now (other Chrome-family browsers are untested)
  ([how](https://haulbay.pages.dev/chrome/)).

**[Download](https://github.com/mohamed987m/haulbay/releases)** ·
**[Firefox add-on](https://addons.mozilla.org/firefox/addon/haulbay/)** ·
**[Website](https://haulbay.pages.dev)**

Haulbay does not download copy-protected (DRM) video or live streams.
You are responsible for following the terms of the sites you use and the
copyright law where you live.

## Install

### Linux

Download the file for your system from the release and install it with
your package manager. It brings everything Haulbay needs and adds a menu
entry; the first start connects Firefox.

| System | File | Install |
|---|---|---|
| Ubuntu 22.04+, Debian 12+, Linux Mint 22 | `haulbay_<version>-1_amd64.deb` | `sudo apt install ./haulbay_<version>-1_amd64.deb` |
| Fedora 42+ | `haulbay-<version>-1.x86_64.rpm` | `sudo dnf install ./haulbay-<version>-1.x86_64.rpm` |
| openSUSE Leap 15.6, Tumbleweed | `haulbay-<version>-1.x86_64.rpm` | `sudo zypper install --allow-unsigned-rpm ./haulbay-<version>-1.x86_64.rpm` |
| Arch | `haulbay-<version>-1-x86_64.pkg.tar.zst` | `sudo pacman -U ./haulbay-<version>-1-x86_64.pkg.tar.zst` |
| any other x86_64 Linux (glibc 2.34+) | `haulbay-<version>-linux-x86_64.tar.gz` | unpack it, then `./install-user.sh` (no root; only for you) |

Then start Haulbay from the menu (or `haulbay`) once, and install the
Haulbay add-on in Firefox. The packages are checked on clean Ubuntu 22.04,
24.04 and 26.04, Debian 12 and 13, Linux Mint 22, Fedora, openSUSE Leap 15.6
and Tumbleweed, and Arch (install, start, remove); a real Firefox on each of
them is not.

**Uninstall.** First, as each user who used Haulbay, run
`haulbay --unregister` (add `--purge` to also remove settings and history;
downloads are never removed). Then remove the package (`sudo apt remove
haulbay`, `sudo dnf remove haulbay`, `sudo zypper remove haulbay`,
`sudo pacman -R haulbay`) or run `./install-user.sh --uninstall [--purge]`
from the unpacked archive.

### Windows

Run `Haulbay-<version>-setup.exe` from the release, then install the
Haulbay add-on in Firefox, or load it in Chrome (below). Windows may warn
that the installer comes from an unknown publisher; if you trust the
download, choose **More info**, then **Run anyway**. Made for Windows 10
and 11; tested on Windows 11.
Uninstall Haulbay from Windows' list of installed apps.

### The browser add-on

- **Firefox 140+:** the Haulbay add-on on addons.mozilla.org. The snap
  Firefox works (verified with Firefox 155). Flatpak Firefox is
  **UNVERIFIED and not supported**.
- **Chrome 148+, by hand for now** (until the add-on is in the Chrome Web
  Store): download `haulbay-chrome-<version>.zip` from the release and unzip
  it. Keep the folder `haulbay-chrome-<version>` where it can stay: Chrome
  loads the add-on from it every time. Open `chrome://extensions`, switch on
  **Developer mode**, choose **Load unpacked** and pick that folder. The
  zip's `HOW-TO-INSTALL.txt` has the same steps. Chrome shows a warning for
  add-ons loaded this way. Only Chrome is tested; other Chrome-family
  browsers may work but are not checked. Built from this source with
  `./tools/build_extension.sh`, the same folder is
  `dist/haulbay-chromium-<version>/`; the `haulbay-chromium-<version>.zip`
  is for the store and does not connect when loaded by hand.

## Using it

1. Play a video. A **Download** button appears above the player. The
   toolbar button lists what the add-on caught in the current tab.
2. Click it. Haulbay asks **Full video** or **Part of it**. For a part,
   enter **From** and **To** as `HH:MM:SS`, `MM:SS`, plain seconds, or
   `95m` / `1h30m`. An empty end means to the end of the video.
3. Choose the quality (and subtitles, when the stream has them), folder
   and file name, then **Download**, or **Add to queue** to start it later.
4. Files: right-click a link and choose **Download with Haulbay**, or let
   Haulbay take the downloads you start in the browser. In the app,
   **Add link** takes the address of a file, a video page or a playlist.

The window shows progress, speed and remaining time. **Pause** keeps the
parts already downloaded; **Retry** fetches only the missing parts. If a
link has expired, Haulbay asks the browser for a fresh one (**Re-detect in
browser**). Queues can start at a set time.

- **Fast cut (default):** the parts around your range are downloaded and
  cut without re-encoding, so the file may start up to one part earlier
  than you asked.
- **Exact cut** (a checkbox in the dialog, or the default in Settings):
  re-encodes from the exact frame; slower.
- If a range keeps failing, Haulbay downloads the whole video and cuts the
  range from it, and says so on the row.
- DRM, SAMPLE-AES and live streams are refused with a plain message.
  Streams with plain AES-128 work.
- Parallel parts per download: 2 by default, 4, 8 or 16 in Settings (some
  sites slow down or block at high rates).

## Updating

Settings > About > **Check for updates** asks whether a newer Haulbay
exists; Settings > About can also check by itself, once a week or once at
start-up (off by default). When one exists, **Update** downloads it and
checks its signature; nothing is installed yet. A **Restart to apply the
update** button then stays at the top of the window (and in About and the
tray menu) until you choose it. It waits for any save in progress, asks
before pausing running downloads, and installs: on Linux through your
system's password window (the .deb, .rpm and Arch packages) or the user
archive's own script, on Windows through the setup's administrator prompt.
Whatever cannot be done that way offers **Open download page** instead,
where you can always install by hand. A copy run from its source code is
updated with git.

## Privacy and security

What Haulbay and its add-on read, and where it goes: [PRIVACY.md](PRIVACY.md).

- **Logs stay on your computer.** Haulbay keeps a log in its logs folder
  (Settings > Support > Open logs folder). It sends nothing by itself. If you
  want help, or want to help, Settings > Support > **Send a report…** shows
  you the exact report first; it goes to the developer only when you press
  Send. Haulbay removes links, site names, file names, cookies and passwords
  from it first; read it before you send.
- No manual headers: the add-on captures the request headers, cookies and
  user agent of the video's own request, and the app replays them. `Cookie`
  and `Authorization` go back only to the host they came from; the other
  headers go to every host the video uses.
- Headers, cookies and the access tokens in URLs are never written to logs
  or `history.db`; history strips query strings. So that Retry works after a
  restart, each unfinished download has one link file,
  `<state>/links/<job_id>.json` (on Linux: directory 0700, file 0600). It
  holds the full address and the harmless headers; cookies only with
  Settings > **Remember the site login so a stopped download can be
  continued later** (off by default).
- The add-on reaches the app only on your computer: on Linux through a Unix
  socket under `XDG_RUNTIME_DIR` (socket 0600), on Windows through a named
  pipe for your account. No TCP port is opened. The socket is readable only
  by your user account, but **any program running as your user can connect
  to it**: the boundary is your account, not just the add-on. Firefox
  starts Haulbay's connector only for the Haulbay add-on. The Chrome build
  loaded by hand uses a public test key, so any add-on built with that key
  can reach the app, until the store's id replaces it.

## Troubleshooting

- **First, run `haulbay --doctor`.** It checks Qt, ffmpeg, the browser,
  the connection file and the channel, says what is wrong in plain words,
  and shows the last log lines.
- **The add-on says the app is not running:** start Haulbay once (it writes
  your own browser connection), or run `haulbay --register`, then reload the
  add-on. If Firefox asks whether the add-on may start a program, choose
  **Allow**.
- **No tray icon:** some desktops show tray icons only with an extension.
  Without a tray, Haulbay keeps its window open, says so once, and closing
  the window quits Haulbay.

## Build from source

```bash
./install.sh               # venv + dependencies, browser connection, menu entry
./install.sh --uninstall   # remove this user's setup again (downloads kept)
./verify.sh                # the full check: tests, extension tests, self-check
./tools/build_extension.sh # the Firefox and Chrome add-on zips in dist/
```

`./install.sh --no-pip --no-desktop --dry-run` shows what it would do.
Start the app with `.venv/bin/python -m app.main`. `verify.sh` needs
`quickjs` (`pip install quickjs`) for the add-on tests and fails without
it. ffmpeg is looked up in `PATH`, then `$HAULBAY_FFMPEG`, then the
bundled imageio build.

## Contact

Questions, bugs or ideas: open an issue on GitHub, or write to
haulbay@proton.me.

## Licence

Haulbay is under the MIT licence ([LICENSE](LICENSE)). The packaged builds
include ffmpeg and other parts under their own licences:
`packaging/THIRD_PARTY_LICENSES.txt`.
