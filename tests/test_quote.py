"""The Home quote card: the setting, and quote.js run in node against a stand-in page."""
import json
import os
import shutil
import subprocess
import unittest

import harness  # noqa: F401  (puts the repo root on sys.path)
from core import config

QUOTE_JS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "stack", "landing", "site", "js", "quote.js")
URL = "https://quote.example.test/q"
GOOD = {"quote": "Start small.", "author": "Alex Example"}

PAGE = """
const fs = require('fs');
const [url, answer, kept] = JSON.parse(process.argv[1]);
const text = { '.q': {}, '.by': {} }, box = { hidden: true, querySelector: (s) => text[s] }, refresh = { addEventListener() {} };
const store = kept ? { quote: JSON.stringify(kept) } : {};
const localStorage = { setItem: (k, v) => { store[k] = v; }, removeItem: (k) => { delete store[k]; } };
const stored = (k) => JSON.parse(store[k] || 'null');
const $ = (s) => (s === '#quote' ? box : refresh);
const CFG = { layout: url ? { quote_url: url } : undefined }, CFG_READY = Promise.resolve();
const document = { hidden: false, addEventListener() {} };
const asked = [];
const getJSON = async (u) => { asked.push(u); if (answer === 'down') throw new Error('502'); return answer; };
const setTimeout = () => {};
eval(fs.readFileSync(process.argv[2], 'utf8') + ';globalThis.wait = quoteWait;');
process.nextTick(() => setImmediate(() => process.stdout.write(JSON.stringify({
  hidden: box.hidden, quote: text['.q'].textContent || '', author: text['.by'].textContent || '', asked, kept: stored('quote'),
  waits: [[9, 0, 0], [9, 0, 59], [9, 1, 0], [9, 59, 30]].map(([h, m, s]) => wait(new Date(2026, 10, 3, h, m, s)) / 1000) }))));
"""


def run(answer, url=URL, kept=None):
    out = subprocess.run(["node", "-e", PAGE, json.dumps([url, answer, kept]), QUOTE_JS], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


class Setting(unittest.TestCase):
    def test_quote_url_is_a_known_dashboard_setting(self):
        self.assertEqual(config.check({"dashboard": {"quote_url": URL}}), [])
        self.assertTrue(config.check({"dashboard": {"quote_url": 5}}))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class QuoteCard(unittest.TestCase):
    def test_shows_the_quote_and_keeps_it_for_next_time(self):
        r = run(GOOD)
        self.assertEqual((r["hidden"], r["quote"], r["author"]), (False, GOOD["quote"], GOOD["author"]))
        self.assertEqual(r["kept"], {"url": URL, **GOOD})

    def test_off_when_no_address_is_set(self):
        r = run(GOOD, url="", kept={"url": URL, **GOOD})
        self.assertEqual((r["hidden"], r["asked"]), (True, []))

    def test_a_failed_or_empty_answer_hides_the_card_and_forgets_the_old_quote(self):
        for answer in ("down", {}, {"quote": "  ", "author": "Alex Example"}, {"quote": "Start small.", "author": ""}, None):
            r = run(answer, kept={"url": URL, **GOOD})
            self.assertEqual((r["hidden"], r["kept"]), (True, None), answer)

    def test_the_next_fetch_is_a_minute_past_the_hour(self):
        self.assertEqual(run(GOOD)["waits"], [60, 1, 3600, 90])


if __name__ == "__main__":
    unittest.main()
