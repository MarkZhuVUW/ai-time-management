from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from check_paper import check

class PaperReleaseGate(unittest.TestCase):
    def test_exact_credentialed_job_not_network_only_or_wrong_commit(self):
        sha="a"*40
        run={"head_sha":sha,"conclusion":"success","event":"workflow_dispatch","head_branch":"master","id":1}
        jobs=[{"name":"network","conclusion":"success"}]
        def read(path):return {"workflow_runs":[run]} if "workflow" in path else {"jobs":jobs}
        with self.assertRaises(RuntimeError):check("owner/repo",sha,read)
        jobs.append({"name":"paper","conclusion":"success","steps":[{"name":"Fresh authenticated Paper browser acceptance (no order writes)","conclusion":"success"}]})
        self.assertTrue(check("owner/repo",sha,read))
        run["event"]="push"
        self.assertTrue(check("owner/repo",sha,read))
        run["event"]="pull_request"
        with self.assertRaises(RuntimeError):check("owner/repo",sha,read)
        run["event"]="push"
        jobs[-1]["steps"][0]["conclusion"]="skipped"
        with self.assertRaises(RuntimeError):check("owner/repo",sha,read)
        run["head_sha"]="b"*40
        with self.assertRaises(RuntimeError):check("owner/repo",sha,read)
        with self.assertRaises(ValueError):check("owner/repo","not-a-sha",read)
