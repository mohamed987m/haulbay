"""The report receiver (server/report_worker/).

worker.js runs under quickjs with tests_js/server/report_worker.test.js
(Cloudflare's parts are fakes there; the Worker's code is the real file).
The ES-module lines are rewritten for quickjs only in this runner. The
config is read too: logs off, no account id, the two bindings.

quickjs is required (verify.sh fails without it, as for the add-on tests).
"""

from __future__ import annotations

import json
import re
import tomllib
import unittest
from pathlib import Path

import quickjs

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "server" / "report_worker"
TEST_JS = ROOT / "tests_js" / "server" / "report_worker.test.js"
MARKER = "/* ===================== ASSERTIONS ===================== */"


def as_script(src: str) -> str:
    """The module as a plain script: the one import becomes a base class,
    `export` words go, the default export becomes a global."""
    imp = 'import { DurableObject } from "cloudflare:workers";'
    if src.count(imp) != 1:
        raise AssertionError("worker.js must import DurableObject exactly once")
    src = src.replace(imp, "class DurableObject { constructor(ctx, env) "
                           "{ this.ctx = ctx; this.env = env; } }")
    src = src.replace("export default {", "globalThis.worker = {")
    src = re.sub(r"^export (const|function|async function|class) ", r"\1 ", src, flags=re.M)
    if "export " in re.sub(r"//.*", "", src):
        raise AssertionError("worker.js has an export form this runner does not know")
    names = re.findall(r"^(?:const|function|async function|class) (\w+)", src, flags=re.M)
    return src + "\n" + "".join(f"globalThis.{n} = {n};\n" for n in names)


class WorkerScriptTest(unittest.TestCase):
    def test_the_worker_under_quickjs(self):
        test_src = TEST_JS.read_text(encoding="utf-8")
        stubs, checks = test_src.split(MARKER)
        ctx = quickjs.Context()
        ctx.eval(stubs)
        ctx.eval(as_script((WORKER / "worker.js").read_text(encoding="utf-8")))
        ctx.eval(checks)
        ctx.eval("Promise.resolve(globalThis.__run()).then(r => { globalThis.__results = r; },"
                 " e => { globalThis.__error = String(e && e.stack || e); })")
        for _ in range(200000):
            if not ctx.execute_pending_job():
                break
        error = ctx.eval("globalThis.__error && String(globalThis.__error)")
        self.assertFalse(error, error)
        results = json.loads(ctx.eval("JSON.stringify(globalThis.__results || null)") or "null")
        self.assertTrue(results, "no assertions ran")
        for r in results:
            self.assertTrue(r["ok"], f"{r['name']}: {r['detail']}")

    def test_the_worker_never_logs(self):
        src = (WORKER / "worker.js").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"\bconsole\.")


class WorkerConfigTest(unittest.TestCase):
    def setUp(self):
        self.raw = (WORKER / "wrangler.toml").read_text(encoding="utf-8")
        self.cfg = tomllib.loads(self.raw)

    def test_logs_are_off(self):
        self.assertIs(self.cfg["observability"]["enabled"], False)

    def test_the_committed_config_keeps_the_placeholder(self):
        # the real KV id goes into the untracked wrangler.local.toml
        self.assertEqual([k["id"] for k in self.cfg["kv_namespaces"]],
                         ["PUT-THE-KV-NAMESPACE-ID-HERE"])
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for line in ("server/report_worker/wrangler.local.toml", "server/report_worker/.wrangler/",
                     "server/report_worker/node_modules/"):
            self.assertIn(line, ignored)

    def test_no_account_id_or_secret(self):
        self.assertNotIn("account_id", self.cfg)
        self.assertNotRegex(self.raw.lower(), r"token|secret|password")

    def test_the_bindings(self):
        self.assertEqual(self.cfg["name"], "report")
        self.assertEqual(self.cfg["main"], "worker.js")
        self.assertIn("compatibility_date", self.cfg)
        self.assertEqual([k["binding"] for k in self.cfg["kv_namespaces"]], ["REPORTS"])
        self.assertEqual([(d["name"], d["class_name"]) for d in self.cfg["durable_objects"]["bindings"]],
                         [("LIMITS", "Limits")])
        self.assertEqual(self.cfg["migrations"][0]["new_sqlite_classes"], ["Limits"])


if __name__ == "__main__":
    unittest.main()
