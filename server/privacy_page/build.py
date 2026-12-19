"""Make the public privacy page (site/index.html) from PRIVACY.md.

Run it after every change to PRIVACY.md and commit both; the test
tests/test_privacy_page.py fails while the two differ. Standard library
only. It knows just the Markdown PRIVACY.md uses (# and ## titles,
paragraphs, "- " lists with two-space continuation lines, **bold**,
`code`) and stops with an error on anything else, so a new construct can
never be shown wrongly without notice.
"""

from __future__ import annotations

import html
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent.parent / "PRIVACY.md"
PAGE = HERE / "site" / "index.html"

# Same colours, type and logo as the website (server/website/site/style.css);
# written into the page because it may load nothing from elsewhere.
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
body { margin: 0; background: var(--bg); color: var(--text);
  font: 1.0625rem/1.6 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
header, main { max-width: 48rem; margin: 0 auto; padding: 0 1.25rem; }
header { display: flex; align-items: center; gap: .55rem; padding-top: 1rem;
  font-weight: 750; font-size: 1.2rem; }
header svg { width: 32px; height: 32px; }
main { margin-top: 1.5rem; margin-bottom: 3rem; padding: 1.5rem 1.25rem 2rem; overflow-wrap: break-word;
  background: var(--surface); border: 1px solid var(--line); border-radius: 16px; box-shadow: var(--shadow); }
h1, h2 { line-height: 1.15; letter-spacing: -.015em; text-wrap: balance; }
h1 { font-size: clamp(2rem, 1.4rem + 2.6vw, 2.6rem); margin: .5rem 0 1rem; }
h2 { font-size: clamp(1.3rem, 1.15rem + .6vw, 1.6rem); margin: 2.5rem 0 .9rem; padding-top: 1.5rem;
  border-top: 1px solid var(--line); }
p, li { text-wrap: pretty; }
ul { padding-left: 1.25rem; }
li { margin: .5rem 0; }
li::marker { color: var(--accent); }
strong { font-weight: 650; }
code { font: .9em ui-monospace, monospace; padding: .05em .3em; border-radius: 4px;
  background: var(--accent-soft); }
@media (min-width: 40rem) { main { padding: 2rem 2.5rem 2.5rem; } }"""

# The website's logo (server/website/site/mark.svg), inline; the name beside it is the label.
MARK = ('<svg viewBox="0 0 64 64" aria-hidden="true">'
        '<rect x="2" y="2" width="60" height="60" rx="14" fill="#c2410c"/>'
        '<path d="M20 27L32 39L44 27" fill="none" stroke="#ffd166" stroke-width="8" '
        'stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M20 15V49M44 15V49" fill="none" stroke="#ffffff" stroke-width="8" '
        'stroke-linecap="round"/></svg>')

TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta name="robots" content="noindex">
<title>Haulbay privacy policy</title>
<style>
{style}
</style>
</head>
<body>
<header>{mark}Haulbay</header>
<main>
{body}
</main>
</body>
</html>
"""


def inline(text: str) -> str:
    out = html.escape(text, quote=False)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    if "`" in out or "*" in out or "](" in out:
        raise ValueError(f"Markdown this script does not know: {text!r}")
    return out


def convert(markdown: str) -> str:
    parts = []
    for block in re.split(r"\n\s*\n", markdown.strip()):
        lines = block.split("\n")
        first = lines[0]
        if first.startswith("# ") or first.startswith("## "):
            if len(lines) > 1:
                raise ValueError(f"A title must stand alone: {first!r}")
            tag = "h1" if first.startswith("# ") else "h2"
            parts.append(f"<{tag}>{inline(first.split(' ', 1)[1])}</{tag}>")
        elif first.startswith("- "):
            items: list[list[str]] = []
            for line in lines:
                if line.startswith("- "):
                    items.append([line[2:]])
                elif line.startswith("  ") and not line.startswith("   "):
                    items[-1].append(line[2:])
                else:
                    raise ValueError(f"A list line this script does not know: {line!r}")
            parts.append("<ul>\n" + "\n".join(
                f"<li>{inline(' '.join(item))}</li>" for item in items) + "\n</ul>")
        else:
            for line in lines:
                if re.match(r"\s|#|-|>|\d+\.|\||```", line):
                    raise ValueError(f"A line this script does not know: {line!r}")
            parts.append(f"<p>{inline(' '.join(lines))}</p>")
    return "\n".join(parts)


def render(markdown: str) -> str:
    return TEMPLATE.format(style=STYLE, mark=MARK, body=convert(markdown))


def main() -> int:
    page = render(SOURCE.read_text(encoding="utf-8"))
    PAGE.parent.mkdir(exist_ok=True)
    PAGE.write_text(page, encoding="utf-8", newline="\n")
    print(f"wrote {PAGE.relative_to(HERE)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
