"""Regression contracts for independent portfolio and private Wealth releases."""
import fnmatch
from pathlib import Path
import re
import unittest

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def paths_for(workflow, event):
    block = re.search(rf"^  {event}:\n(.*?)(?=^  \w)", workflow, re.M | re.S).group(1)
    return [line.strip().strip("'\"") for line in re.findall(r"^      - (.+)$", block, re.M)]


def selected(paths, patterns):
    def matches(path, pattern):
        return fnmatch.fnmatchcase(path, pattern) or ("**/" in pattern and fnmatch.fnmatchcase(path, pattern.replace("**/", "")))
    for path in paths:
        include = False
        for pattern in patterns:
            if matches(path, pattern.lstrip("!")):
                include = not pattern.startswith("!")
        if include:
            return True
    return False


class ReleaseRouting(unittest.TestCase):
    def setUp(self):
        self.pages = (WORKFLOWS / "pages.yml").read_text()
        self.wealth = (WORKFLOWS / "wealth-akahu-oracle.yml").read_text()

    def test_each_change_selects_its_own_project(self):
        for event in ("push", "pull_request"):
            p, w = paths_for(self.pages, event), paths_for(self.wealth, event)
            for path, expected in [
                ("tools/wealth-calculator/site/index.html", (False, True)),
                ("tools/wealth-calculator/browser.test.mjs", (False, True)),
                ("tools/wealth-calculator/akahu-service/expense_service.py", (False, True)),
                ("tools/wealth-calculator/README.md", (False, False)),
                ("tools/wealth-calculator/akahu-service/README.md", (False, False)),
                ("tools/portfolio/site/index.html", (True, False)),
                ("tools/ferry-dashboard/site/index.html", (False, False)),
                ("tools/ibkr-trader/server.py", (False, False)),
                (".github/workflows/pages.yml", (True, False)),
                (".github/workflows/wealth-akahu-oracle.yml", (False, True)),
            ]:
                with self.subTest(event=event, path=path):
                    self.assertEqual((selected([path], p), selected([path], w)), expected)

    def test_insider_operator_guide_matches_real_dispatch_and_permissions(self):
        daily = (WORKFLOWS / "insider-daily.yml").read_text()
        guide = (WORKFLOWS.parents[1] / "tools/insider-cronjob/README.md").read_text()
        self.assertIn(daily.splitlines()[0].removeprefix("name: "), guide)
        self.assertRegex(daily, r"(?m)^  workflow_dispatch:\s*\npermissions:\s*\n  contents: read$")
        self.assertIn("no custom inputs", guide)
        self.assertIn("real Discord message", guide)
        for key in re.findall(r"(?:secrets|vars)\.([A-Z_]+)", daily):
            self.assertIn(f"`{key}`", guide)
        self.assertNotRegex(guide, r"\b(?:PAT|update_vars|update_secrets)\b")

    def test_no_public_wealth_assets_or_pages_dependency(self):
        self.assertNotIn("wealth-calculator", self.pages)
        self.assertNotIn("download-artifact", self.pages)
        self.assertIn("{'index.html','portfolio'}", self.pages)
        self.assertNotIn("deploy-pages@", self.wealth)
        self.assertNotIn("pages.yml", self.wealth)
        self.assertNotIn("schedule:", self.wealth)
        self.assertIn("needs: [test, publication_guard]", self.wealth)
        self.assertIn("environment: rad-operator", self.wealth)
        self.assertIn("github.event_name != 'pull_request' && needs.test.result == 'success'", self.wealth)
        self.assertEqual(self.wealth.count("name: wealth-tested-site-${{ github.sha }}"), 2)
        for level in ["Wealth L1", "Wealth L2", "Wealth L3"]:
            self.assertLess(self.wealth.index(level), self.wealth.index("Upload only the successfully tested static release"))


if __name__ == "__main__":
    unittest.main()
