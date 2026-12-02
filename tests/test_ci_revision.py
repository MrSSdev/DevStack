import os
from pathlib import Path
import subprocess
import tempfile
import unittest


VERIFIER = Path(__file__).with_name("verify-ci-revision.sh").resolve()


class ExactCIRevisionTest(unittest.TestCase):
    def setUp(self):
        fixture = self.enterContext(tempfile.TemporaryDirectory())
        self.repo = Path(fixture)
        self.git("init", "--quiet", "--object-format=sha1")
        self.git("config", "user.name", "DevStack CI fixture")
        self.git("config", "user.email", "ci@example.invalid")
        tree = self.git("write-tree")
        self.previous = self.git("commit-tree", tree, "-m", "predecessor")
        self.base = self.git("commit-tree", tree, "-p", self.previous, "-m", "base")
        self.topic = self.git("commit-tree", tree, "-p", self.previous, "-m", "topic")
        self.candidate = self.git(
            "commit-tree", tree, "-p", self.base, "-p", self.topic, "-m", "candidate"
        )

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.repo, text=True
        ).strip()

    def verify(self, revision, mode, overrides):
        self.git("checkout", "--quiet", "--detach", revision)
        env = {
            **os.environ,
            "GITHUB_REPOSITORY": "MrSSdev/DevStack",
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": self.candidate,
            "GITHUB_BASE_REF": "",
            "EVENT_REF": "refs/heads/main",
            "EVENT_DELETED": "false",
            "EVENT_BEFORE": self.base,
            "EVENT_AFTER": self.candidate,
            "EVENT_BASE": "",
            "EVENT_TOPIC": "",
            **overrides,
        }
        return subprocess.run(
            ["bash", str(VERIFIER), mode], cwd=self.repo, env=env,
            capture_output=True, text=True, check=False,
        )

    def test_integrated_accepts_exact_push_on_both_branches(self):
        for branch in ("main", "main-dot"):
            with self.subTest(branch=branch):
                ref = f"refs/heads/{branch}"
                result = self.verify(
                    self.candidate, "integrated", {"GITHUB_REF": ref, "EVENT_REF": ref}
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"event=push ref={ref} mode=integrated", result.stdout)
                self.assertIn(f"checkout={self.candidate}", result.stdout)

    def test_integrated_rejects_wrong_event_ref_repo_or_sha(self):
        cases = (
            (self.candidate, {"GITHUB_EVENT_NAME": "workflow_dispatch"}),
            (self.candidate, {"GITHUB_EVENT_NAME": "pull_request_target"}),
            (self.candidate, {"GITHUB_REPOSITORY": "fixture/DevStack"}),
            (self.candidate, {"GITHUB_REF": "refs/heads/topic", "EVENT_REF": "refs/heads/topic"}),
            (self.candidate, {"GITHUB_REF": "refs/tags/main", "EVENT_REF": "refs/tags/main"}),
            (self.candidate, {"EVENT_REF": "refs/heads/main-dot"}),
            (self.candidate, {"EVENT_DELETED": "true"}),
            (self.candidate, {"EVENT_AFTER": ""}),
            (self.candidate, {"EVENT_AFTER": self.topic}),
            (self.topic, {}),
        )
        for checkout, overrides in cases:
            with self.subTest(checkout=checkout, overrides=overrides):
                result = self.verify(checkout, "integrated", overrides)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, "")

    def test_pr_checks_both_candidate_parents_and_exact_topic(self):
        for branch in ("main", "main-dot"):
            event = {
                "GITHUB_EVENT_NAME": "pull_request",
                "GITHUB_REF": "refs/pull/88/merge",
                "GITHUB_BASE_REF": branch,
                "EVENT_REF": f"refs/heads/{branch}",
                "EVENT_BEFORE": "",
                "EVENT_AFTER": "",
                "EVENT_BASE": self.base,
                "EVENT_TOPIC": self.topic,
            }

            for mode, checkout, overrides, status in (
                ("candidate", self.candidate, {}, 0),
                ("topic", self.topic, {}, 0),
                ("candidate", self.topic, {}, 1),
                ("topic", self.candidate, {}, 1),
                ("candidate", self.candidate, {"EVENT_BASE": self.topic, "EVENT_TOPIC": self.base}, 1),
                ("candidate", self.candidate, {"EVENT_REF": "refs/heads/topic"}, 1),
                ("candidate", self.candidate, {"GITHUB_REF": "refs/heads/main"}, 1),
            ):
                with self.subTest(branch=branch, mode=mode, checkout=checkout, overrides=overrides):
                    result = self.verify(checkout, mode, {**event, **overrides})
                    self.assertEqual(result.returncode, status, result.stderr)
                    if status == 0:
                        self.assertIn(f"mode={mode}", result.stdout)
                        self.assertIn(f"checkout={checkout}", result.stdout)

    def test_manual_is_labelled_separately_from_push(self):
        result = self.verify(
            self.candidate, "manual", {"GITHUB_EVENT_NAME": "workflow_dispatch"}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("event=workflow_dispatch ref=refs/heads/main mode=manual", result.stdout)


if __name__ == "__main__":
    unittest.main()
