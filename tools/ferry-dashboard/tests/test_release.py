"""Only approved branch events and frontend changes may release Ferry."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SELECTOR = Path(__file__).resolve().parents[1] / "scripts/select_release.sh"


class ReleaseSelectionTests(unittest.TestCase):
    def test_frontend_changes_only_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)

            def git(*args):
                return subprocess.check_output(
                    ["git", "-c", "user.name=Test", "-c", "user.email=test@example.test", *args],
                    cwd=repo, stderr=subprocess.DEVNULL, text=True,
                ).strip()

            def commit(path, value):
                file = repo / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(value)
                git("add", path)
                git("commit", "-qm", value)
                return git("rev-parse", "HEAD")

            def select(event, branch, before, after):
                output = repo / "output"
                output.write_text("")
                env = dict(os.environ, GITHUB_EVENT_NAME=event, GITHUB_REF=branch,
                           BASE=before, GITHUB_SHA=after, GITHUB_OUTPUT=str(output))
                result = subprocess.run(["bash", str(SELECTOR)], cwd=repo, env=env, capture_output=True)
                return result.returncode, output.read_text().strip()

            git("init", "-q")
            base = commit("tools/ferry-dashboard/site/app.mjs", "v1")
            unrelated = commit("tools/wealth-calculator/site/index.html", "wealth")
            tests = commit("tools/ferry-dashboard/tests/example.py", "test")
            frontend = commit("tools/ferry-dashboard/site/app.mjs", "v2")
            master = "refs/heads/master"
            self.assertEqual(select("push", master, base, unrelated), (0, "publish=false"))
            self.assertEqual(select("push", master, unrelated, tests), (0, "publish=false"))
            self.assertEqual(select("push", master, tests, frontend), (0, "publish=true"))
            self.assertEqual(select("pull_request", master, base, frontend), (0, "publish=false"))
            self.assertEqual(select("push", "refs/heads/other", base, frontend), (0, "publish=false"))
            self.assertEqual(select("workflow_dispatch", master, "", frontend), (0, "publish=true"))
            self.assertNotEqual(select("push", master, "invalid", frontend)[0], 0)


if __name__ == "__main__":
    unittest.main()
