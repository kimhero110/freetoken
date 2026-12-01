import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def run_blocks(workflow: str) -> str:
    return "\n".join(
        match.group(1)
        for match in re.finditer(r"^\s+run:\s*\|\s*\n((?:\s{10,}.*\n?)*)", workflow, re.MULTILINE)
    )


class ReviewCandidateNoopContractTests(unittest.TestCase):
    def test_empty_index_after_a_successful_review_is_an_idempotent_noop(self):
        import yaml

        workflow = (WORKFLOWS / "review-candidate.yml").read_text(encoding="utf-8")
        loaded = yaml.load(workflow, Loader=yaml.BaseLoader)
        job = loaded["jobs"]["review"]
        self.assertEqual(job["environment"], "production")
        self.assertEqual(job["if"], "github.ref == 'refs/heads/main'")
        self.assertEqual(loaded["permissions"]["contents"], "read")

        apply_step = next(step for step in job["steps"] if step["name"] == "Apply and preserve the human decision")
        self.assertEqual(apply_step["id"], "apply")
        quiet_branch = apply_step["run"].split("git diff --cached --quiet", 1)[1].split("git commit", 1)[0]
        self.assertIn("idempotent no-op", quiet_branch)
        self.assertIn("exit 0", quiet_branch)
        self.assertNotIn("exit 1", quiet_branch)
        self.assertIn('echo "noop=true" >> "$GITHUB_OUTPUT"', quiet_branch)

        merge_step = next(step for step in job["steps"] if step["name"] == "Merge the reviewed change through a gated pull request")
        self.assertEqual(merge_step["if"], "${{ success() && steps.apply.outputs.noop != 'true' }}")
        self.assertIn("git pull --rebase origin main", merge_step["run"])
        self.assertIn('gh pr create --base main --head "$BRANCH"', merge_step["run"])
        self.assertIn('gh pr checks "$BRANCH" --watch --interval 10', merge_step["run"])
        self.assertIn('gh pr merge "$BRANCH" --merge --delete-branch', merge_step["run"])

        notify_step = next(step for step in job["steps"] if step["name"] == "Send isolated approval notification")
        self.assertIn("steps.apply.outputs.noop != 'true'", notify_step["if"])
        self.assertIn("inputs.decision == 'approve'", notify_step["if"])


class ReviewCandidateAnnotationContractTests(unittest.TestCase):
    def test_annotated_approval_inputs_exist_but_actor_stays_authoritative(self):
        workflow = (WORKFLOWS / "review-candidate.yml").read_text(encoding="utf-8")
        self.assertIn("approver_via:", workflow)
        self.assertIn("approver_id:", workflow)
        blocks = run_blocks(workflow)
        self.assertIn('REVIEWER: ${{ github.actor }}', workflow)
        self.assertNotIn("${{ inputs.approver", blocks)

    def test_dispatch_titles_and_inputs_match_publisher_contract(self):
        import yaml
        expected = {
            "review-candidate.yml": ({"candidate_id", "decision", "approver_via", "approver_id", "ticket_id"},
                                     "intake:${{ inputs.ticket_id }}:${{ inputs.decision }}:${{ inputs.candidate_id }}"),
        }
        for filename, (fields, title) in expected.items():
            workflow = yaml.load((WORKFLOWS / filename).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
            self.assertEqual(set(workflow["on"]["workflow_dispatch"]["inputs"]), fields)
            self.assertEqual(workflow["run-name"], title)


class VerifyUnverifiedWorkflowContractTests(unittest.TestCase):
    def setUp(self):
        self.workflow = (WORKFLOWS / "verify-unverified.yml").read_text(encoding="utf-8")

    def test_dispatch_and_periodic_cost_window_schedule(self):
        self.assertIn("workflow_dispatch:", self.workflow)
        self.assertIn('cron: "30 18 */2 * *"', self.workflow)
        self.assertIn("--stale-days 7", self.workflow)
        self.assertIn("sys.exit(1)", self.workflow)
        self.assertIn("if: github.ref == 'refs/heads/main'", self.workflow)
        self.assertEqual(self.workflow.count("workflow_dispatch:"), 1)

    def test_never_touches_canonical_platforms_or_approves(self):
        self.assertNotIn("git add data/platforms", self.workflow)
        self.assertNotIn("--approve", self.workflow)
        self.assertNotIn("review_candidates --approve", self.workflow)
        self.assertNotIn("last_verified", self.workflow)

    def test_app_token_concurrency_and_hash_locked_deps(self):
        self.assertIn(
            "actions/create-github-app-token@bcd2ba49218906704ab6c1aa796996da409d3eb1",
            self.workflow,
        )
        self.assertIn("token: ${{ steps.app-token.outputs.token }}", self.workflow)
        self.assertIn("group: freetoken-main-writer", self.workflow)
        self.assertIn("cancel-in-progress: false", self.workflow)
        self.assertIn("pip install --require-hashes -r scripts/requirements.lock", self.workflow)

    def test_publishes_candidates_but_never_deploys(self):
        self.assertIn("python -m scripts.publish_candidates", self.workflow)
        self.assertIn("python scripts/verify_unverified.py --list-only", self.workflow)
        self.assertIn("--finalize", self.workflow)
        self.assertNotIn("npm run build", self.workflow)
        self.assertNotIn("git push origin main", self.workflow)


if __name__ == "__main__":
    unittest.main()
