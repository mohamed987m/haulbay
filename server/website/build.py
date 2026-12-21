"""Make the Haulbay website (site/) from the texts below.

Run it after every change here or to README.md, PRIVACY.md, brand/mark.svg
or the screenshots, and commit the result; tests/test_website.py fails
while the committed site and this script's output differ. Standard library
only.

Every sentence that claims something about Haulbay is written with claim()
and must appear word for word in README.md or PRIVACY.md (the test checks
it), so the website never says more than the documents that are checked
against tests and hand tests.
"""

from __future__ import annotations

import html
import json
import re
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SITE = HERE / "site"

# The project name is `haulbay` (free pages.dev address). If
# Cloudflare shows another address when the project is made, put that one here.
SITE_URL = "https://haulbay.pages.dev"

# Filled in at the going-public step; until then every one is a marked placeholder.
LINKS = {
    "releases": "https://github.com/mohamed987m/haulbay/releases",
    "firefox": "https://addons.mozilla.org/firefox/addon/haulbay/",
    "source": "https://github.com/mohamed987m/haulbay",
    "privacy_md": "https://github.com/mohamed987m/haulbay/blob/main/PRIVACY.md",
}

# Screenshots and the demo live in site/img/. A missing file is left off the
# page and printed as a placeholder by the build. PNG only (its size is read
# from the file).
SHOTS = [
    ("button.png", "The Download button over a playing video"),
    ("dialog.png", "Haulbay asks: the full video or a part of it"),
    ("queue.png", "The download list with one paused and one running download"),
    ("settings.png", "Settings, Support"),
]
CHROME_SHOT = ("chrome-load-unpacked.png", "Chrome's extensions page with Developer mode on")
DEMO = ("demo.webm", "demo.png")    # the clip and its still image

CLAIMS: list[tuple[str, str]] = []   # (source file, text), checked by the test


def inline(text: str) -> str:
    out = html.escape(text, quote=False)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    if "`" in out or "*" in out:
        raise ValueError(f"Markdown this script does not know: {text!r}")
    return out


def claim(text: str, source: str = "README.md") -> str:
    """A claim about Haulbay, copied word for word from README.md or PRIVACY.md."""
    CLAIMS.append((source, text))
    return inline(text)


# the app version the buttons download: rebuild and redeploy after every release
VERSION = re.search(r'__version__ = "([^"]+)"',
                    (ROOT / "app" / "__init__.py").read_text(encoding="utf-8")).group(1)
SETUP = f"Haulbay-{VERSION}-setup.exe"
# the add-on keeps its own version; the Chrome zip is named by it, in the app's release
ADDON_VERSION = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))["version"]
CHROME_ZIP = f"haulbay-chrome-{ADDON_VERSION}.zip"


def download(name: str) -> str:
    """The release file itself, so a click starts the download."""
    return f"{LINKS['releases']}/download/v{VERSION}/{name}"


def link(key: str, label: str, cls: str = "") -> str:
    attr = f' class="{cls}"' if cls else ""
    return f'<a{attr} href="{html.escape(LINKS[key])}">{label}</a>'


def figure(name: str, alt: str, missing: list[str], lazy: bool = True) -> str:
    if not (SITE / "img" / name).exists():
        missing.append(f"img/{name}")
        return ""
    width, height = struct.unpack(">II", (SITE / "img" / name).read_bytes()[16:24])
    loading = ' loading="lazy"' if lazy else ""
    return (f'<figure><img src="/img/{name}" alt="{html.escape(alt)}" width="{width}" '
            f'height="{height}"{loading}>'
            f"<figcaption>{html.escape(alt)}</figcaption></figure>")


def demo(missing: list[str]) -> str:
    clip, still = DEMO
    if not (SITE / "img" / clip).exists() or not (SITE / "img" / still).exists():
        missing.append(f"img/{clip} + img/{still}")
        return ""
    return (f'<figure><video src="/img/{clip}" poster="/img/{still}" controls muted '
            f'preload="none" playsinline></video><figcaption>A short demo, made on a '
            f"local test page</figcaption></figure>")


STYLE = """\
:root { color-scheme: light dark;
  --bg: #fbfaf8; --surface: #fff; --text: #1c1917; --muted: #57534e; --line: #e7e5e4;
  --accent: #c2410c; --accent-ink: #fff; --accent-soft: #fff1e8;
  --shadow: 0 1px 2px rgba(0,0,0,.06), 0 8px 24px rgba(0,0,0,.08);
  --radius: 12px; --wide: 72rem; }
@media (prefers-color-scheme: dark) { :root {
  --bg: #141416; --surface: #1c1c1f; --text: #ececec; --muted: #a8a29e; --line: #2e2e33;
  --accent: #fb923c; --accent-ink: #1a1208; --accent-soft: #2a1c12;
  --shadow: 0 1px 2px rgba(0,0,0,.4), 0 10px 30px rgba(0,0,0,.45); } }
* { box-sizing: border-box; }
html { -webkit-font-smoothing: antialiased; }
@media (prefers-reduced-motion: no-preference) { html { scroll-behavior: smooth; } }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 1.0625rem/1.6 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
a { color: var(--accent); }
:focus-visible { outline: 3px solid var(--accent); outline-offset: 3px; border-radius: 6px; }
h1, h2, h3 { line-height: 1.15; letter-spacing: -.015em; text-wrap: balance; }
h1 { font-size: clamp(2rem, 1.4rem + 2.6vw, 3.1rem); margin: 1.5rem 0 1rem; }
h2 { font-size: clamp(1.45rem, 1.2rem + 1vw, 2rem); margin: 3.5rem 0 1.25rem; scroll-margin-top: 1rem; }
h3, h4 { font-size: 1.1rem; margin: 0 0 .9rem; }
p, li { text-wrap: pretty; }
p, main > ul, main > ol { max-width: 70ch; }
li { margin: .35rem 0; }
code { font: .9em ui-monospace, monospace; padding: .05em .3em; border-radius: 4px;
  background: var(--accent-soft); }
.skip { position: absolute; left: -999px; }
.skip:focus { left: 1rem; top: 1rem; z-index: 1; padding: .5rem 1rem; background: var(--surface); }
header, main, .foot { max-width: var(--wide); margin: 0 auto; padding: 0 1.25rem; }
header { display: flex; flex-wrap: wrap; align-items: center; gap: .75rem 1.5rem; padding-top: 1rem; }
header .home { display: flex; align-items: center; gap: .55rem; margin-right: auto;
  font-weight: 750; font-size: 1.2rem; color: inherit; text-decoration: none; }
header img { width: 32px; height: 32px; }
nav { display: flex; flex-wrap: wrap; gap: .5rem; }
main { padding-bottom: 2rem; overflow-wrap: break-word; }
.buttons { display: flex; flex-wrap: wrap; gap: .75rem; margin: 1.5rem 0 1rem; }
.button { display: inline-flex; flex-direction: column; justify-content: center; min-height: 44px;
  padding: .55rem 1.1rem; border-radius: 10px; text-decoration: none; font-weight: 650;
  color: var(--text); background: var(--surface); border: 1px solid var(--line);
  box-shadow: 0 1px 2px rgba(0,0,0,.05);
  transition-property: border-color, background-color, transform; transition-duration: .15s; }
.button:hover { border-color: var(--accent); }
.button:active { transform: scale(.97); }
.button.main { background: var(--accent); color: var(--accent-ink); border-color: var(--accent); }
.button.main:hover { filter: brightness(1.08); }
.button small { font-weight: 450; font-size: .8rem; opacity: .9; }
nav { width: 100%; }
nav .button { flex: 1; align-items: center; min-height: 40px; padding: .4rem .5rem; font-size: .9rem; }
.lead { font-size: 1.15rem; color: var(--muted); }
.fine { font-size: .92rem; color: var(--muted); }
figure { margin: 2rem 0; }
figure img, figure video { display: block; max-width: 100%; height: auto; margin: 0 auto;
  border-radius: 10px; outline: 1px solid rgba(0,0,0,.1); outline-offset: -1px;
  box-shadow: var(--shadow); }
figcaption { font-size: .88rem; color: var(--muted); margin-top: .7rem; text-align: center; }
.hero { display: grid; grid-template-areas: "text" "block" "picture"; }
.hero > div { grid-area: text; }
.hero > figure { grid-area: picture; }
.hero > .panel { grid-area: block; }
.panel { padding: 1.5rem; border-radius: 16px; background: var(--surface); border: 1px solid var(--line); }
.panel h2 { margin-top: 0; }
.step { display: inline-grid; place-items: center; width: 1.8rem; height: 1.8rem; margin-right: .5rem;
  border-radius: 50%; background: var(--accent); color: var(--accent-ink); font-size: .95rem; }
.two, .browsers, .features, .steps, .privacy { display: grid; gap: 1rem; }
.browser { display: flex; gap: .85rem; padding: 1rem 1.1rem; border-radius: var(--radius);
  border: 1px solid var(--line); background: var(--bg); }
.browser p { margin: 0 0 .6rem; }
.browser .button { margin-top: .2rem; }
.tag { margin-left: .4rem; padding: .1rem .5rem; border-radius: 99px; font-size: .75rem; font-weight: 700;
  vertical-align: middle; background: var(--accent-soft); color: var(--accent); }
.tag.hand { background: none; color: var(--muted); border: 1px solid var(--line); }
svg.icon { flex: none; width: 28px; height: 28px; color: var(--accent); }
.features { list-style: none; padding: 0; max-width: none; }
.features li, .privacy li { margin: 0; padding: 1.2rem; border-radius: var(--radius);
  border: 1px solid var(--line); background: var(--surface);
  transition-property: border-color, transform; transition-duration: .15s; }
.features li:hover { border-color: var(--accent); transform: translateY(-2px); }
.features svg.icon { padding: 6px; box-sizing: content-box; border-radius: 9px; background: var(--accent-soft); }
.features p { margin: .75rem 0 0; }
.features strong:first-child { display: block; font-size: 1.05rem; }
.steps { counter-reset: step; list-style: none; padding: 0; max-width: none; }
.steps li { counter-increment: step; margin: 0; padding: 1rem 1.1rem; background: var(--surface);
  border-left: 3px solid var(--accent); border-radius: 0 10px 10px 0; }
.steps li::before { content: counter(step); display: block; font-weight: 800; font-size: 1.4rem;
  color: var(--accent); }
.privacy { list-style: none; padding: 0; max-width: none; }
.questions { max-width: 52rem; border-top: 1px solid var(--line); }
details { border-bottom: 1px solid var(--line); }
summary { display: flex; justify-content: space-between; gap: 1rem; padding: .9rem .25rem;
  font-weight: 650; cursor: pointer; list-style: none; }
summary::-webkit-details-marker { display: none; }
summary::after { content: "+"; color: var(--accent); font-size: 1.3rem; line-height: 1; }
details[open] summary::after { content: "\\2212"; }
summary:hover { color: var(--accent); }
details p { margin: 0 .25rem 1rem; color: var(--muted); }
.note { padding: .75rem 1rem; border-left: 4px solid var(--accent); background: var(--accent-soft);
  border-radius: 0 6px 6px 0; }
.table { overflow-x: auto; }
pre { overflow-x: auto; margin: .5rem 0 1rem; padding: .8rem 1rem; border-radius: 8px;
  background: var(--surface); border: 1px solid var(--line); }
pre code { padding: 0; background: none; }
table { border-collapse: collapse; font-size: .92rem; }
th, td { text-align: left; padding: .45rem .6rem; border-bottom: 1px solid var(--line); vertical-align: top; }
footer { margin-top: 2rem; border-top: 1px solid var(--line); font-size: .92rem; color: var(--muted); }
.foot { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 0 1.5rem; padding-block: .75rem 1.5rem; }
@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
/* tablet */
@media (min-width: 40rem) {
  .browsers, .features, .steps, .privacy { grid-template-columns: repeat(2, 1fr); }
  .panel { padding: 2rem; }
  nav { width: auto; }
  nav .button { flex: none; padding: .4rem .9rem; font-size: .95rem; }
}
/* desktop: picture beside the heading, three cards; four steps once they fit */
@media (min-width: 64rem) {
  .hero { grid-template-columns: 1.1fr .9fr; grid-template-areas: "text picture" "block block";
    column-gap: 3rem; align-items: center; }
  .hero figure { margin: 1.5rem 0 2.5rem; }
  .two { grid-template-columns: 1fr 1.2fr; gap: 2.5rem; }
  .two .browsers { grid-template-columns: 1fr; }
  .features { grid-template-columns: repeat(3, 1fr); }
}
@media (min-width: 72rem) { .steps { grid-template-columns: repeat(4, 1fr); } }
"""

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{description}">
{canonical}<link rel="icon" href="/mark.svg" type="image/svg+xml">
<link rel="stylesheet" href="/style.css">
{extra}</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header>
<a class="home" href="/"><img src="/mark.svg" alt="" width="32" height="32">Haulbay</a>
<nav aria-label="Main"><a class="button" href="/#how">How it works</a><a class="button" href="/#privacy">Privacy</a><a class="button" href="/install/">Install guide</a></nav>
</header>
<main id="main">
{body}
</main>
<footer>
<div class="foot"><p>Haulbay is free and open source, under the MIT licence.</p>
<p>{source}</p>
<p>Contact: <a href="mailto:haulbay@proton.me">haulbay@proton.me</a></p></div>
</footer>
</body>
</html>
"""


def previews(path: str, title: str, description: str) -> str:
    """Open Graph tags: what a shared link shows in chats and on social sites."""
    tags = [("og:type", "website"), ("og:site_name", "Haulbay"), ("og:url", SITE_URL + path),
            ("og:title", title), ("og:description", description)]
    name, alt = "card.png", "Haulbay, a free, open-source download manager, beside its download dialog"
    if (SITE / "img" / name).exists():
        width, height = struct.unpack(">II", (SITE / "img" / name).read_bytes()[16:24])
        tags += [("og:image", f"{SITE_URL}/img/{name}"), ("og:image:width", str(width)),
                 ("og:image:height", str(height)), ("og:image:alt", alt)]
    return "".join(f'<meta property="{k}" content="{html.escape(v)}">\n' for k, v in tags)


def page(path: str | None, title: str, description: str, body: str, extra: str = "") -> str:
    canonical = f'<link rel="canonical" href="{SITE_URL}{path}">\n' if path else ""
    if path:
        extra = previews(path, title, description) + extra
    return PAGE.format(title=html.escape(title), description=html.escape(description),
                       canonical=canonical, extra=extra, body=body.strip(),
                       source=link("source", "GitHub"))


def structured_data() -> str:
    # no ratings or reviews: there are none to show honestly. WebSite names the
    # site for Google's site-name line; alternateName is the spaced spelling only
    # (typos are left to the search engines' own spelling correction, never listed).
    data = {"@context": "https://schema.org", "@graph": [{
        "@type": "WebSite",
        "name": "Haulbay",
        "alternateName": "Haul Bay",
        "url": SITE_URL + "/",
    }, {
        "@type": "SoftwareApplication",
        "name": "Haulbay",
        "description": "A free, open-source download manager for Linux and Windows.",
        "url": SITE_URL + "/",
        "applicationCategory": "UtilitiesApplication",
        "applicationSubCategory": "Download manager",
        "operatingSystem": "Linux, Windows",
        "softwareVersion": VERSION,
        "downloadUrl": LINKS["releases"],
        "sameAs": [LINKS["source"], LINKS["firefox"]],
        "isAccessibleForFree": True,
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
    }]}
    return ('<script type="application/ld+json">'
            + json.dumps(data, separators=(",", ":")) + "</script>\n")


# Line icons drawn inline (nothing to load), one per feature card, by meaning.
ICON_PATHS = {
    "cut": '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/>'
           '<path d="M20 4 8.1 15.9M14.5 14.5 20 20M8.1 8.1 12 12"/>',
    "list": '<path d="M4 6h16M4 12h16M4 18h10"/>',
    "pause": '<rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/>',
    "subtitles": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 15h4M13 15h4M7 11h10"/>',
    "frame": '<circle cx="12" cy="12" r="7"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/>',
    "shield": '<path d="M12 3 5 6v5c0 4.5 3 8.5 7 10 4-1.5 7-5.5 7-10V6z"/>',
    "addon": '<path d="M10 3.5a2 2 0 1 1 4 0V5h3a1 1 0 0 1 1 1v3h1.5a2 2 0 1 1 0 4H18v4a1 1 0 0 1-1 '
             '1h-4v-1.5a2 2 0 1 0-4 0V18H5a1 1 0 0 1-1-1v-4h1.5a2 2 0 1 0 0-4H4V6a1 1 0 0 1 1-1h5z"/>',
}


def icon(name: str) -> str:
    return ('<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" '
            f'aria-hidden="true">{ICON_PATHS[name]}</svg>')


def browsers(level: int = 3) -> str:
    """Firefox from its store, Chrome by hand: two cards that say which is which."""
    h = f"h{level}"
    return f"""<div class="browsers">
<div class="browser">{icon("addon")}<div>
<{h}>Firefox <span class="tag">Official add-on store</span></{h}>
<p>{claim("**Firefox 140+:** the Haulbay add-on on addons.mozilla.org.")}</p>
{link("firefox", "Add to Firefox", "button main")}</div></div>
<div class="browser">{icon("addon")}<div>
<{h}>Chrome <span class="tag hand">By hand for now</span></{h}>
<p>{claim("**Chrome 148+, by hand for now** (until the add-on is in the Chrome Web "
          "Store)")}.</p>
<a class="button" href="{html.escape(download(CHROME_ZIP))}">Download for Chrome</a>
<a href="/chrome/">How to install it</a></div></div>
</div>"""


def home(missing: list[str]) -> str:
    shots = dict(SHOTS)
    features = "\n".join(f"<li>{icon(name)}<p>{text}</p></li>" for name, text in (
        ("cut", claim("**Whole video or a time range** (for example 1:20 to 4:05), without "
                      "re-encoding by default.")),
        ("list", claim("**Streams and files:** HLS playlists, DASH manifests and plain video "
                       "files are recognised; ordinary downloads too.")),
        ("pause", claim("**Queues, pause and resume, Retry** that fetches only the missing parts.")),
        ("subtitles", claim("**Subtitles inside the video** when the stream has them.")),
        ("shield", claim("**Private by default:** no telemetry, no analytics in the app, no account.")),
        ("frame", claim("**Fast cut (default):** the parts around your range are downloaded and cut "
                        "without re-encoding, so the file may start up to one part earlier than "
                        "you asked.")
         + " " + claim("**Exact cut** (a checkbox in the dialog, or the default in Settings): "
                       "re-encodes from the exact frame; slower.")),
    ))
    body = f"""
<section class="hero"><div>
<h1>{claim("Haulbay is a free, open-source download manager for Linux and Windows.")}</h1>
<p class="lead">{claim("Download the video you are watching, the whole thing or just a part, plus "
          "ordinary files, with queues, pause and resume. A browser add-on hands "
          "Haulbay the same session your browser already uses, so there is nothing "
          "to copy or type.")}</p>
</div>
{figure("dialog.png", shots["dialog.png"], missing, lazy=False)}
<section class="panel" id="get">
<h2>Two steps: the app, then the browser add-on</h2>
<div class="two">
<div><h3><span class="step">1</span> Install the app</h3>
<div class="buttons"><a class="button main" href="/linux/">Download for Linux</a>
<a class="button main" href="{html.escape(download(SETUP))}">Download for Windows<small>Windows 10 / 11</small></a></div>
</div>
<div><h3><span class="step">2</span> Add it to your browser</h3>
{browsers(4)}</div>
</div>
</section>
</section>
{demo(missing)}
<h2>What it does</h2>
<ul class="features">
{features}
</ul>
{figure("queue.png", shots["queue.png"], missing)}
<h2 id="how">How it works</h2>
{figure("button.png", shots["button.png"], missing)}
<ol class="steps">
<li>{claim("Play a video. A **Download** button appears above the player.")}</li>
<li>{claim("Click it. Haulbay asks **Full video** or **Part of it**.")}
{claim("For a part, enter **From** and **To** as `HH:MM:SS`, `MM:SS`, plain seconds, or "
       "`95m` / `1h30m`.")}</li>
<li>{claim("Choose the quality (and subtitles, when the stream has them), folder "
           "and file name, then **Download**, or **Add to queue** to start it later.")}</li>
<li>{claim("Files: right-click a link and choose **Download with Haulbay**, or let "
           "Haulbay take the downloads you start in the browser.")}</li>
</ol>
<p>{claim("**Pause** keeps the parts already downloaded; **Retry** fetches only the "
          "missing parts.")}
{claim("If a link has expired, Haulbay asks the browser for a fresh one (**Re-detect in "
       "browser**).")}
{claim("Queues can start at a set time.")}</p>
<h2>Questions and answers</h2>
<div class="questions">
<details><summary>Does it download copy-protected video or live streams?</summary>
<p>{claim("Haulbay does not download copy-protected (DRM) video or live streams.")}
{claim("Streams with plain AES-128 work.")}
{claim("You are responsible for following the terms of the sites you use and the "
       "copyright law where you live.")}</p></details>
<details><summary>What if a part of a video keeps failing?</summary>
<p>{claim("If a range keeps failing, Haulbay downloads the whole video and cuts the range "
          "from it, and says so on the row.")}</p></details>
<details><summary>Which browsers work?</summary>
<p>{claim("The snap Firefox works (verified with Firefox 155). Flatpak Firefox is "
          "**UNVERIFIED and not supported**.")}
{claim("Only Chrome is tested; other Chrome-family browsers may work but are not checked.")}</p></details>
<details><summary>Something does not work. What now?</summary>
<p>{claim("**First, run `haulbay --doctor`.** It checks Qt, ffmpeg, the browser, "
          "the connection file and the channel, says what is wrong in plain words, "
          "and shows the last log lines.")}</p></details>
</div>
<h2 id="privacy">Privacy</h2>
<ul class="privacy">
<li>{claim("It has no account, no telemetry, no analytics and no advertising, and it never "
       "sends anything to its developers by itself.", "PRIVACY.md")}
{claim("The one exception is a report you choose to send", "PRIVACY.md")}: Haulbay
{claim("builds a report and shows it to you in full. It is sent only when you press "
       "Send, and never automatically.", "PRIVACY.md")}</li>
<li>{claim("Checking for updates asks GitHub, not the developers, and only when you press "
           "the button or switch the automatic check on", "PRIVACY.md")}.
{claim("GitHub sees your IP address and the Haulbay version, as any website you visit "
       "would.", "PRIVACY.md")}
{claim("A file whose signature or checksum does not match is deleted.", "PRIVACY.md")}</li>
<li>{claim("Request headers, cookies and user agent are kept in memory while a download "
           "can still be retried, and scrubbed when it is done or removed, and when the "
           "app closes.", "PRIVACY.md")}
The one exception: {claim("so that Retry still works after a restart, an unfinished download "
                          "keeps its full address and its harmless headers in a file in your "
                          "state folder", "PRIVACY.md")};
{claim("cookies go into that file only if you turn on Settings > \"Remember the site "
       "login so a stopped download can be continued later\".", "PRIVACY.md")}</li>
<li>{claim("The add-on reaches the app only on your computer")}.
This website {claim("will count visits with Cloudflare Web Analytics, which sets no "
                           "cookies.", "PRIVACY.md")}
{claim("Cloudflare, which hosts it, sees visitors' IP addresses, like any website "
       "host.", "PRIVACY.md")}</li>
</ul>
<p>The full notice is {link("privacy_md", "PRIVACY.md on GitHub")}.</p>
{figure("settings.png", shots["settings.png"], missing)}
"""
    return page("/", "Haulbay: free, open-source download manager for Linux and Windows",
                "Haulbay is a free, open-source download manager for Linux and Windows "
                "with a browser add-on. Save a whole video stream or just a time range, "
                "plus ordinary files.",
                body, structured_data())


LINUX_ROWS = [
    ("Ubuntu 22.04+, Debian 12+, Linux Mint 22", "`haulbay_<version>-1_amd64.deb`",
     "`sudo apt install ./haulbay_<version>-1_amd64.deb`"),
    ("Fedora 42+", "`haulbay-<version>-1.x86_64.rpm`",
     "`sudo dnf install ./haulbay-<version>-1.x86_64.rpm`"),
    ("openSUSE Leap 15.6, Tumbleweed", "`haulbay-<version>-1.x86_64.rpm`",
     "`sudo zypper install --allow-unsigned-rpm ./haulbay-<version>-1.x86_64.rpm`"),
    ("Arch", "`haulbay-<version>-1-x86_64.pkg.tar.zst`",
     "`sudo pacman -U ./haulbay-<version>-1-x86_64.pkg.tar.zst`"),
    ("any other x86_64 Linux (glibc 2.34+)", "`haulbay-<version>-linux-x86_64.tar.gz`",
     "unpack it, then `./install-user.sh` (no root; only for you)"),
]


def install() -> str:
    body = f"""
<h1>Install Haulbay</h1>
<p>Haulbay has two parts: the app, and an add-on for your browser.
The files are on the {link("releases", "download page")}.</p>
<h2>Linux</h2>
<p>Packages for Ubuntu, Debian, Linux Mint, Fedora, openSUSE and Arch, and an archive for
any other Linux: <a href="/linux/">install on Linux</a>.</p>
<h2>Windows</h2>
<p><a class="button main" href="{html.escape(download(SETUP))}">Download for Windows</a></p>
<p>{claim("Run `Haulbay-<version>-setup.exe` from the release, then install the "
          "Haulbay add-on in Firefox, or load it in Chrome (below).")}
{claim("Made for Windows 10 and 11; tested on Windows 11.")}</p>
<p class="note">{claim("Windows may warn that the installer comes from an unknown "
                       "publisher; if you trust the download, choose **More info**, then "
                       "**Run anyway**.")}</p>
<p>{claim("Uninstall Haulbay from Windows' list of installed apps.")}</p>
<h2>The browser add-on</h2>
{browsers()}
<p>{claim("The snap Firefox works (verified with Firefox 155). Flatpak Firefox is "
          "**UNVERIFIED and not supported**.")}</p>
<h2>If something does not work</h2>
<p>{claim("**First, run `haulbay --doctor`.** It checks Qt, ffmpeg, the browser, "
          "the connection file and the channel, says what is wrong in plain words, "
          "and shows the last log lines.")}</p>
"""
    return page("/install/", "Install Haulbay on Linux or Windows",
                "How to install Haulbay: packages for Ubuntu, Debian, Fedora, openSUSE "
                "and Arch, a Windows installer, and the browser add-on.", body)


LINUX_IDS = ("deb", "fedora", "opensuse", "arch", "other")


def linux() -> str:
    def real(text: str) -> str:     # the README's `<version>` names, as released
        return text.strip("`").replace("<version>", VERSION)

    def name(system: str) -> str:
        return html.escape("A" + system[1:] if system.startswith("any ") else system)

    systems = "\n".join(
        f'<tr><td><a href="#{key}">{name(system)}</a></td><td><code>'
        f'{re.search(r"[.](deb|rpm|pkg[.]tar[.]zst|tar[.]gz)`$", file).group()[:-1]}</code></td></tr>'
        for key, (system, file, _) in zip(LINUX_IDS, LINUX_ROWS))
    sections = []
    for key, (system, file, command) in zip(LINUX_IDS, LINUX_ROWS):
        how = (f"<li>Install it:<pre><code>{html.escape(real(command))}</code></pre></li>"
               if command.startswith("`") and command.endswith("`") and command.count("`") == 2
               else f"<li>{inline(command[0].upper() + command[1:])}.</li>")
        sections.append(f"""<h2 id="{key}">{name(system)}</h2>
<ol>
<li>Download <a href="{html.escape(download(real(file)))}"><code>{html.escape(real(file))}</code></a>.</li>
{how}
</ol>""")
    body = f"""
<h1>Install Haulbay on Linux</h1>
<p>{claim("Download the file for your system from the release and install it with "
          "your package manager. It brings everything Haulbay needs and adds a menu "
          "entry; the first start connects Firefox.")}</p>
<div class="table"><table>
<thead><tr><th>System</th><th>Package</th></tr></thead>
<tbody>
{systems}
</tbody>
</table></div>
<p class="fine">{claim("The packages are checked on clean Ubuntu 22.04, 24.04 and 26.04, Debian 12 "
       "and 13, Linux Mint 22, Fedora, openSUSE Leap 15.6 and Tumbleweed, and Arch "
       "(install, start, remove); a real Firefox on each of them is not.")}</p>
{chr(10).join(sections)}
<h2>Next: start it and add the browser add-on</h2>
<p>{claim("Then start Haulbay from the menu (or `haulbay`) once, and install the "
          "Haulbay add-on in Firefox.")}</p>
{browsers()}
<h2>Uninstall</h2>
<p>{claim("**Uninstall.** First, as each user who used Haulbay, run "
          "`haulbay --unregister` (add `--purge` to also remove settings and history; "
          "downloads are never removed).")}
{claim("Then remove the package (`sudo apt remove haulbay`, `sudo dnf remove haulbay`, "
       "`sudo zypper remove haulbay`, `sudo pacman -R haulbay`) or run "
       "`./install-user.sh --uninstall [--purge]` from the unpacked archive.")}</p>
"""
    return page("/linux/", "Install Haulbay on Linux",
                "Install Haulbay on Ubuntu, Debian, Linux Mint, Fedora, openSUSE or Arch "
                "with a package, or on any other Linux from the archive.", body)


def chrome(missing: list[str]) -> str:
    body = f"""
<h1>Add Haulbay to Chrome by hand</h1>
<p class="note">{claim("**Chrome 148+, by hand for now** (until the add-on is in the Chrome "
                       "Web Store)")}.
{claim("Chrome shows a warning for add-ons loaded this way.")}
{claim("Only Chrome is tested; other Chrome-family browsers may work but are not "
       "checked.")}</p>
<ol>
<li>Install the Haulbay app first (<a href="/install/">Install</a>) and start it once.</li>
<li><a class="button main" href="{html.escape(download(CHROME_ZIP))}">Download {CHROME_ZIP}</a></li>
<li>Unzip it. {claim("Keep the folder `haulbay-chrome-<version>` where it can stay: Chrome "
                     "loads the add-on from it every time.")}</li>
<li>{claim("Open `chrome://extensions`, switch on **Developer mode**")}.</li>
<li>Choose <strong>Load unpacked</strong> and pick the folder
<code>{CHROME_ZIP[:-4]}</code>, the one that holds <code>manifest.json</code>.</li>
<li>{claim("**The Chrome family** shows a one-time notice after install. Until you "
           "choose Allow, the add-on does not connect to the app and catches nothing",
           "PRIVACY.md")}.</li>
</ol>
<p>{claim("The zip's `HOW-TO-INSTALL.txt` has the same steps.")}
To update, remove Haulbay from <code>chrome://extensions</code> and load the new folder.</p>
{figure(*CHROME_SHOT, missing)}
<h2>Good to know</h2>
<p>{claim("The Chrome build loaded by hand uses a public test key, so any add-on built "
          "with that key can reach the app, until the store's id replaces it.")}</p>
"""
    return page("/chrome/", "Add Haulbay to Chrome by hand",
                "How to load the Haulbay add-on into Chrome by hand until it is in the "
                "Chrome Web Store: download the zip, unzip it, switch on Developer mode, "
                "Load unpacked.", body)


NOT_FOUND = """
<h1>Page not found</h1>
<p>This page does not exist. Go to the <a href="/">Haulbay home page</a>.</p>
"""

PAGES = ("/", "/install/", "/linux/", "/chrome/")


def sitemap() -> str:
    urls = "".join(f"<url><loc>{SITE_URL}{p}</loc></url>\n" for p in PAGES)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + urls + "</urlset>\n")


ROBOTS = f"User-agent: *\nAllow: /\n\nSitemap: {SITE_URL}/sitemap.xml\n"

# Only Cloudflare's visit counter may run; everything else comes from the site itself.
HEADERS = """\
/*
  Content-Security-Policy: default-src 'none'; script-src https://static.cloudflareinsights.com; connect-src https://cloudflareinsights.com; style-src 'self'; img-src 'self'; media-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
"""


# IndexNow (Bing and others): a notice of new pages is accepted only for a site
# serving <key>.txt with this key. Public by design, not a secret.
INDEXNOW_KEY = "cb0f53c21a7ce8599399c0856add598a"


def render() -> tuple[dict[str, str], list[str]]:
    """Every generated text file of site/ by its path, and the missing images."""
    CLAIMS.clear()
    missing: list[str] = []
    files = {
        "index.html": home(missing),
        "install/index.html": install(),
        "linux/index.html": linux(),
        "chrome/index.html": chrome(missing),
        "404.html": page(None, "Page not found - Haulbay", "Page not found.", NOT_FOUND),
        "style.css": STYLE,
        "sitemap.xml": sitemap(),
        "robots.txt": ROBOTS,
        "_headers": HEADERS,
        f"{INDEXNOW_KEY}.txt": INDEXNOW_KEY,
        "mark.svg": (ROOT / "brand" / "mark.svg").read_text(encoding="utf-8"),
    }
    return files, missing


def main() -> int:
    files, missing = render()
    for rel, text in files.items():
        target = SITE / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote site/{rel}")
    for name in missing:
        print(f"PLACEHOLDER: site/{name} not made yet, left off the page")
    return 0


if __name__ == "__main__":
    sys.exit(main())
