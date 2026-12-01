import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts.auto_heal import (
    CIRCUIT_BREAKER_MAX_CANCELS,
    MAX_PR_MERGES_PER_RUN,
    heal_orphan_prs,
    heal_zombie_runs,
    run_auto_heal,
)
from scripts.lint_workflows import lint_directory, lint_workflow_file


class FakeResponse:
    def __init__(self, body, status=200):
        self.status = status
        self._body = body.encode("utf-8") if isinstance(body, str) else body

    def read(self, limit=-1):
        if limit is None or limit < 0 or limit > len(self._body):
            return self._body
        return self._body[:limit]

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeStore:
    def __init__(self):
        self.state = {"version": 1, "history": {}, "runs": {}, "calls": {}}

    def update(self, fn):
        return fn(self.state)


class ZombieRunAutoHealTests(unittest.TestCase):
    def test_cancels_zombie_in_progress_run_and_skips_waiting_human_gate(self):
        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        stuck_at = (now - timedelta(minutes=60)).isoformat()
        store = FakeStore()
        calls = []

        def _opener(req, timeout=30):
            calls.append((req.get_method(), req.full_url))
            if req.get_method() == "POST" and "/runs/101/cancel" in req.full_url:
                return FakeResponse("", 202)
            if "review-candidate.yml/runs" in req.full_url:
                return FakeResponse(
                    json.dumps(
                        {
                            "workflow_runs": [
                                {"id": 101, "status": "in_progress", "created_at": stuck_at},
                                {"id": 102, "status": "waiting", "created_at": stuck_at},
                            ]
                        }
                    )
                )
            return FakeResponse(json.dumps({"workflow_runs": []}))

        healed, trips = heal_zombie_runs(
            "kimhero110/freetoken", store, token="tok", now=now.timestamp(), opener=_opener
        )
        self.assertEqual(len(healed), 1)
        self.assertIn("#101", healed[0])
        self.assertEqual(trips, [])
        post_urls = [u for m, u in calls if m == "POST"]
        self.assertEqual(len(post_urls), 1)
        self.assertIn("/runs/101/cancel", post_urls[0])

    def test_circuit_breaker_trips_after_two_cancels_in_24h(self):
        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        stuck_at = (now - timedelta(minutes=60)).isoformat()
        store = FakeStore()
        # Pre-seed 2 recent cancels within 24h
        store.state["history"]["auto_heal"] = {
            "cancels": {
                "update.yml": [now.timestamp() - 3600, now.timestamp() - 1800],
            },
            "tripped": {},
        }
        post_calls = []

        def _opener(req, timeout=30):
            if req.get_method() == "POST":
                post_calls.append(req.full_url)
                return FakeResponse("", 202)
            if "update.yml/runs" in req.full_url:
                return FakeResponse(
                    json.dumps({"workflow_runs": [{"id": 555, "status": "in_progress", "created_at": stuck_at}]})
                )
            return FakeResponse(json.dumps({"workflow_runs": []}))

        healed, trips = heal_zombie_runs(
            "kimhero110/freetoken", store, token="tok", now=now.timestamp(), opener=_opener
        )
        self.assertEqual(healed, [])
        self.assertEqual(len(trips), 1)
        self.assertIn("熔断", trips[0])
        self.assertEqual(post_calls, [])

        # Second pass within 24h stays silent (no duplicate trip spam)
        healed2, trips2 = heal_zombie_runs(
            "kimhero110/freetoken", store, token="tok", now=now.timestamp() + 1800, opener=_opener
        )
        self.assertEqual(healed2, [])
        self.assertEqual(trips2, [])


class OrphanPrAutoHealTests(unittest.TestCase):
    def test_merges_only_green_mergeable_auto_prs_and_respects_cap(self):
        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        old = (now - timedelta(minutes=50)).isoformat()
        fresh = (now - timedelta(minutes=5)).isoformat()
        merged_nums = []
        deleted_refs = []

        prs = [
            {"number": 1, "draft": False, "created_at": old, "head": {"ref": "auto/review-1", "sha": "sha1"}},
            {"number": 2, "draft": False, "created_at": old, "head": {"ref": "auto/review-2", "sha": "sha2"}},
            {"number": 3, "draft": False, "created_at": old, "head": {"ref": "auto/review-3", "sha": "sha3"}},
            {"number": 4, "draft": False, "created_at": old, "head": {"ref": "auto/review-4", "sha": "sha4"}},
            {"number": 5, "draft": False, "created_at": old, "head": {"ref": "auto/red-5", "sha": "sha5"}},
            {"number": 6, "draft": False, "created_at": fresh, "head": {"ref": "auto/fresh-6", "sha": "sha6"}},
            {"number": 7, "draft": False, "created_at": old, "head": {"ref": "feat/human-7", "sha": "sha7"}},
        ]

        def _opener(req, timeout=30):
            url = req.full_url
            method = req.get_method()
            if method == "PUT" and "/merge" in url:
                num = int(url.split("/pulls/")[1].split("/")[0])
                merged_nums.append(num)
                return FakeResponse(json.dumps({"merged": True}), 200)
            if method == "DELETE" and "/git/refs/heads/" in url:
                deleted_refs.append(url)
                return FakeResponse("", 204)
            if "/pulls?state=open" in url:
                return FakeResponse(json.dumps(prs))
            if "/pulls/" in url:
                return FakeResponse(json.dumps({"mergeable": True}))
            if "/commits/sha5/check-runs" in url:
                return FakeResponse(
                    json.dumps({"check_runs": [{"status": "completed", "conclusion": "failure"}]})
                )
            if "/check-runs" in url:
                return FakeResponse(
                    json.dumps({"check_runs": [{"status": "completed", "conclusion": "success"}]})
                )
            return FakeResponse(json.dumps({}))

        healed, errors = heal_orphan_prs("kimhero110/freetoken", token="tok", now=now.timestamp(), opener=_opener)
        self.assertEqual(errors, [])
        self.assertEqual(len(healed), MAX_PR_MERGES_PER_RUN)
        self.assertEqual(merged_nums, [1, 2, 3])
        self.assertEqual(len(deleted_refs), 3)

    def test_kill_switch_disables_all_writes(self):
        store = FakeStore()
        cards = []
        res = run_auto_heal(
            "kimhero110/freetoken",
            store,
            lambda c: cards.append(c) or True,
            token="tok",
            enabled=False,
        )
        self.assertEqual(res, {"healed": [], "trips": []})
        self.assertEqual(cards, [])


class WorkflowLintGateTests(unittest.TestCase):
    def test_repo_workflows_pass_lint_gate(self):
        self.assertEqual(lint_directory(), [])

    def test_lint_catches_missing_timeout_concurrency_notify_and_watch(self):
        bad_wf = """
name: Bad Workflow
on:
  workflow_dispatch:
jobs:
  broken:
    runs-on: ubuntu-latest
    steps:
      - name: Brittle wait
        run: gh pr checks "$BRANCH" --watch --interval 10
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.yml"
            path.write_text(bad_wf, encoding="utf-8")
            errs = lint_workflow_file(path)
        joined = "\n".join(errs)
        self.assertIn("concurrency", joined)
        self.assertIn("timeout-minutes", joined)
        self.assertIn("notify-failure", joined)
        self.assertIn("gh pr checks --watch", joined)


if __name__ == "__main__":
    unittest.main()
