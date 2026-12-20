# Privacy

Last updated: 2026-12-20.

Haulbay runs entirely on your own computer. It reads the requests your browser
makes for a video or a file and replays them locally to download it. It has
no account, no telemetry, no analytics and no advertising, and it never sends
anything to its developers by itself. The one exception is a report you choose
to send (below). Checking for updates asks GitHub, not the developers, and
only when you press the button or switch the automatic check on (below).

## What Haulbay stores

- **Settings and history** in your own folders: on Linux `~/.config/haulbay`
  and `~/.local/state/haulbay`, on Windows `%APPDATA%\haulbay` and
  `%LOCALAPPDATA%\haulbay`. History keeps titles, a shortened form of the
  page's and the video's or file's address (the host and the last plain
  parts of the path: no query string, signatures or expiry), range, quality,
  size, queue, output path and state.
- **Temporary parts** in your cache folder (on Linux `~/.cache/haulbay`, on
  Windows `%LOCALAPPDATA%\cache\haulbay`) while a download runs, removed when
  it finishes or when you remove it. A paused, stopped or failed download
  keeps them so it can continue later: until you remove it, or, if you tick
  Settings > "Delete unfinished downloads automatically", for the number of
  hours set there.
- **A log** in the `logs` folder of your state folder. With Settings >
  Support > "Keep detailed logs for troubleshooting" switched on (on for a
  new install; an install from before keeps it off) it keeps each step and
  the size measurements of your last 200 downloads (the log itself is kept to
  at most 50 MB), so a report you choose to send can show what happened.
  Switched off, it keeps warnings, errors and short lines per download or page read
  (numbers and fixed words only: no names, titles or links). Links, addresses and your
  home folder are left out. Nothing from the log leaves your computer unless
  you send a report (below).

## What Haulbay does NOT store

- Request headers, cookies and user agent are kept in memory while a download
  can still be retried, and scrubbed when it is done or removed, and when the
  app closes. The one exception is your choice: so that
  Retry still works after a restart, an unfinished download keeps its full
  address and its harmless headers in a file in your state folder (on Linux
  readable only by your account; on Windows protected by your user
  profile's own permissions); cookies go into that file only if you turn
  on Settings > "Remember the site login so a stopped download can be
  continued later".
- URL query strings and path signatures are removed before anything is written
  to the log, history or the UI, so expiring tokens and your own IP address
  never reach a file, except the one link file described above.
- No usage data leaves your machine by itself.

## Reports you choose to send

Settings > Support > "Send a report…" (also "Report a problem…" in the tray
menu) builds a report and shows it to you in full. It is sent only when you
press Send, and never automatically. You can also save it to a file instead
and share it however you like.

A report holds: the Haulbay, system, Python, PySide6 and ffmpeg versions; a
fixed list of settings that do not identify you; the self-check; the log
lines of the last 7 days of use; with detailed logs on, the size measurements (numbers only)
of recent downloads; and what you typed into the text box (the problem
description, or your feedback if you chose to write some).

Haulbay removes links or site names, file names or folders, page titles,
audio track names (only their language codes stay), cookies, passwords or tokens, IP addresses, your user name and your
computer's name before it shows you the report. The removal is automatic, so
read it before you press Send, and do not type anything private into the
text box.

Who receives it: the Haulbay developer. Reports travel to and are stored on
Cloudflare, a service the developer uses to receive them; Cloudflare's
servers may be outside your country. Why: to find and fix problems (legal
basis: your consent, given by pressing Send). To stop one internet connection
from sending more than 6 reports a day, a scrambled form of your IP address is
counted for the current day only (legal basis: our legitimate interest in
keeping the service free of spam). The key that scrambles it is deleted at the
end of each day, and your address is never stored with the report. Like any
network that carries a connection, Cloudflare sees your IP address when you
send. Reports are deleted after 30 days.

To have a report deleted sooner, or to ask what we hold, open an issue on
Haulbay's public code page (PUBLIC CODE ADDRESS: added when the code is
published) and quote only the report ID shown after sending (never the
report itself). Without the ID we cannot tell which report is
yours. You may also complain to your data protection authority.

## Checking for updates

Haulbay asks GitHub for the list of its releases only when you press
Settings > About > **Check for updates**, or, if you switch on "Check for
updates automatically", which is off by default, once a week or once at start-up,
whichever you chose. GitHub sees your IP address and the Haulbay version,
as any website you visit would. Nothing else is sent: no cookie, no login,
nothing about your downloads, settings or computer.

When you press **Update** (or **Download update**), Haulbay downloads the
file for your kind of install from GitHub and checks it against a list the
developer signs with a key kept offline. A file whose signature or checksum
does not match is deleted. Nothing is installed until you press **Restart to
apply the update**; for the .deb, .rpm and Arch packages your system then
asks for your password, on Windows the setup asks for administrator rights.

## The browser add-on

The add-on (for Firefox, and from the same code for the Chrome family,
tested on Chrome) talks only to the Haulbay app on this computer, through the
browser's native messaging. It passes on the address and title of the page
you download from, the addresses of the video and its parts, and the
request headers and cookies your browser used for them. It also passes on
the address of a link you choose "Download with Haulbay" on, and of a
download you start in the browser, so the app can download it; a download
started in a private window is left to the browser. It sends them only
to the Haulbay app, never to the developers or to any server, and keeps
nothing on disk except, in the Chrome family, your answer to the one-time
notice. The add-on itself never sends anything to the developers. A report
sent from the desktop app holds nothing the add-on collected (no page
addresses, titles or cookies).

- **Firefox** shows what the add-on collects when you install it.
- **The Chrome family** shows a one-time notice after install. Until you
  choose Allow, the add-on does not connect to the app and catches nothing;
  "Not now" leaves it that way, and its toolbar button offers Allow later.
  The add-on remembers only that answer.

The use of information received from the add-on adheres to the Chrome Web
Store User Data Policy, including the Limited Use requirements: it is used
only to download what you ask for, never sold, never shared, and never used
for anything else.

## The website

The Haulbay website (planned at haulbay.pages.dev, not online yet) will
count visits with Cloudflare Web Analytics, which sets no cookies.
Cloudflare, which hosts it, sees visitors' IP addresses, like any website
host. The page that shows this notice online is separate: it has no
analytics and no scripts; Cloudflare hosts it too and sees its visitors'
IP addresses in the same way.

## Third parties

Haulbay talks only to the hosts of what you ask it to download: the
video's or file's own hosts (with the servers its player uses for parts,
keys and subtitles), and the page itself, with the hosts that page's own
player uses, when you ask Haulbay to find the video on a page (from the
add-on or with Add link). It reads such a page
without your cookies; for some pages it uses the yt-dlp tool for this,
also without your cookies. It talks to the add-on over a channel on your
computer that only your account can use (a Unix socket on Linux, a named
pipe on Windows), only when you send a report, to the report receiver
on Cloudflare, and, only when you check for updates or download one, to
GitHub (above). The developers of Haulbay cannot see what you download, unless you
send a report, and a report leaves out links, site names and file names.

## Contact

Questions about this notice: haulbay@proton.me.

## Changes to this notice

When this notice changes, the date at the top changes and `CHANGELOG.md`
lists the change with the version that brings it.
