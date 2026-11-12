import json
import os
import re
import unittest
import hashlib

from _load import ROOT

SKILLS = ["trader-copycat", "trader-news", "trader-budget", "trader-pelosi", "trader-analyst",
          "trader-screener", "trader-risk", "trader-broker", "trader-tax", "trader-alerts",
          "trader-rebalance", "trader-smc", "trader-kronos", "trader-orchestrator",
          "trader-brain"]
# skills that can lead to an order carry the safety block
ORDER_PATH = ["trader-copycat", "trader-budget", "trader-pelosi", "trader-risk", "trader-broker",
              "trader-tax", "trader-alerts", "trader-rebalance"]
STALE_US = ["Alpaca", "NYSE", "NASDAQ", "House Clerk", "America/New_York",
            "place_stock_order", "sec_user_agent", "SEC_USER_AGENT", "company_tickers",
            "pdftotext", "disclosures-clerk", "AAPL", "GOOGL", "AXP", "notional_usd",
            "min_order_usd"]
STALE_RX = re.compile(r"\b(?:%s)\b" % "|".join(re.escape(s) for s in STALE_US))


def frontmatter(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return (m.group(1) if m else ""), text


def every_text_file():
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "vendor")]
        for f in files:
            if f.endswith((".md", ".py", ".json", ".csv", ".txt", ".xml", ".html")) or f == "LICENSE":
                yield os.path.join(base, f)


class Repo(unittest.TestCase):
    def test_eleven_skill_folders_at_the_root(self):
        found = sorted(d for d in os.listdir(ROOT)
                       if os.path.isfile(os.path.join(ROOT, d, "SKILL.md")))
        self.assertEqual(found, sorted(SKILLS))

    def test_root_layout(self):
        root = sorted(d for d in os.listdir(ROOT) if not d.startswith(".git"))
        expected = sorted([".claude-plugin", "LICENSE", "README.md", "tests"] + SKILLS)
        for item in expected:
            self.assertIn(item, root, "missing: %s" % item)
        # Local run logs, launchers, and reports are valid workspace contents.
        # Check required packaged inputs instead of arbitrary filename bans.

    def test_frontmatter_name_and_description(self):
        for s in SKILLS:
            fm, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            self.assertIn("name: %s\n" % s, fm + "\n", s)
            self.assertRegex(fm, r"description: ", s)
            self.assertGreater(len(fm), 40, "%s needs meaningful metadata" % s)
            self.assertIn("python", text.lower(), "%s has no executable workflow" % s)

    def test_skill_files_are_india_native(self):
        for s in SKILLS:
            fm, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            self.assertIsNone(STALE_RX.search(fm + text), "%s has a stale US term" % s)
        for path in every_text_file():
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            rel = os.path.relpath(path, ROOT)
            if rel == os.path.join("tests", "test_repo.py"):
                continue
            m = STALE_RX.search(text)
            self.assertIsNone(m, "%s still mentions %s" % (rel, m.group(0) if m else "?"))

    def test_the_shared_session_util_travels_with_every_folder(self):
        hashes = set()
        for s in SKILLS:
            self.assertTrue(os.path.isfile(os.path.join(ROOT, s, "trader_india_utils.py")),
                            s)
            with open(os.path.join(ROOT, s, "trader_india_utils.py"), "rb") as fh:
                hashes.add(hashlib.sha256(fh.read()).hexdigest())
        self.assertEqual(len(hashes), 1, "shared helpers drifted between standalone skills")

    def test_plugin_manifest_points_at_the_root_skills(self):
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json")) as fh:
            plugin = json.load(fh)
        self.assertEqual(plugin["name"], "trader-skill")
        self.assertEqual(plugin["skills"], "./")
        self.assertIn("15", plugin["description"])
        self.assertIn("Indian", json.dumps(plugin))
        self.assertEqual(plugin["license"], "SEE LICENSE IN LICENSE")
        with open(os.path.join(ROOT, ".claude-plugin", "marketplace.json")) as fh:
            market = json.load(fh)
        self.assertEqual(market["name"], "trader-skill")
        self.assertEqual(market["plugins"][0]["name"], "trader-skill")
        self.assertIn("India", market["plugins"][0]["description"])

    def test_readme_carries_the_india_copy(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            readme = " ".join(fh.read().split())
        self.assertTrue(readme.startswith("# Trader Skill Pack"),
                        "README must start with the title")
        for s in SKILLS:
            self.assertIn("/" + s, readme, s)
        for word in ("NSE", "SEBI", "whole shares", "RELIANCE", "Zerodha",
                     "Kronos", "SMC", "playbook", "Installation",
                     "TradingView", "Safety"):
            self.assertIn(word, readme, word)

    def test_ignore_file_is_valid_utf8_without_nul(self):
        with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as fh:
            self.assertNotIn("\x00", fh.read())

    def test_paper_trading_and_whole_shares_are_the_default(self):
        with open(os.path.join(ROOT, "trader-budget", "config.example.json")) as fh:
            cfg = json.load(fh)
        self.assertIs(cfg["paper"], True)
        self.assertIs(cfg["whole_shares_only"], True)
        self.assertEqual(cfg["currency"], "INR")
        self.assertEqual(cfg["exchange"], "NSE")
        self.assertIs(cfg.get("allow_intraday", False), False)
        self.assertIs(cfg.get("allow_fno", False), False)


if __name__ == "__main__":
    unittest.main()
