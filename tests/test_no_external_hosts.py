"""No code path in app/ or extension/ may contact any host
other than localhost, the Mozilla docs links, the placeholder constant and
the problem-report receiver (sent only when the user presses Send) and the
two update-check bases (only on the button or the user's switch).
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ROOT = Path(__file__).resolve().parent.parent

# Allow-listed URL patterns (these are not outbound network calls)
ALLOWED = [
    "127.0.0.1",
    "localhost",
    "mozilla.org",
    "example.invalid",  # the placeholder companion-app URL
    "schemas.microsoft.com/windows/2004/02/mit/task",  # Task Scheduler XML namespace
    # the project's problem-report receiver: the only outbound call, made only when the user presses Send
    "https://report.haulbay-reports.workers.dev/report",
]
# matched whole, so no other address on those hosts can slip in: the update
# check's API and page bases (app/support/updates.py); every address is built
# from them and RELEASES_REPO (owner/repository, not an address)
ALLOWED_EXACT = {"https://api.github.com", "https://github.com"}


class NoExternalHostsTest(unittest.TestCase):
    def test_no_http_urls_outside_allowlist(self):
        bad = []
        for d in ("app", "extension"):
            for path in (ROOT / d).rglob("*"):
                if not path.is_file() or path.suffix in (".png",):
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                for m in re.finditer(r"https?://[^\s\"'<>\\]+", text):
                    url = m.group(0)
                    if url in ALLOWED_EXACT or any(a in url for a in ALLOWED):
                        continue
                    bad.append((str(path.relative_to(ROOT)), m.group(0)))
        self.assertEqual(bad, [], f"disallowed host in code: {bad[:10]}")


if __name__ == "__main__":
    unittest.main()
