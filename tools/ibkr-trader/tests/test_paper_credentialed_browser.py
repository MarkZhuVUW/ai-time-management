"""Fail-closed guard tests for the isolated real-Paper acceptance tool."""
import json
import unittest
from paper_credentialed_browser import paper_credentials, validate_runner


class PaperAcceptanceGuards(unittest.TestCase):
    def test_runner_restricts_repository_event_branch_and_host(self):
        allowed = {"GITHUB_REPOSITORY_ID":"1493607562", "GITHUB_REF":"refs/heads/master",
                   "GITHUB_EVENT_NAME":"workflow_dispatch", "RUNNER_ENVIRONMENT":"github-hosted"}
        validate_runner(allowed)
        for key, invalid in (("GITHUB_REPOSITORY_ID","1"), ("GITHUB_REF","refs/heads/other"),
                             ("GITHUB_EVENT_NAME","pull_request"), ("RUNNER_ENVIRONMENT","self-hosted")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_runner({**allowed, key:invalid})

    def test_credentials_only_distinct_paper_username_and_password(self):
        self.assertEqual(paper_credentials(json.dumps({"username":"syntheticpaper","password":"fixture"})),
                         ("syntheticpaper","fixture"))
        cases = [{"username":"syntheticlive","password":"fixture"},
                 {"username":"paper","password":""}, {"username":"paper","password":"fixture\n"},
                 {"username":"paper","password":"fixture","live":True}, []]
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ValueError):
                paper_credentials(json.dumps(value))


if __name__ == "__main__":
    unittest.main()
