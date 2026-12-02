import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError

import yaml

from scripts.fleet_monitor import (
    collect_fleet_incidents,
    notify_fleet_incidents,
    probe_publisher_health,
)
from scripts.notify_workflow_failure import build_failure_card

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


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


class NotifyWorkflowFailureTests(unittest.TestCase):
    def test_build_failure_card_has_red_header_keyword_and_run_url(self):
        card = build_failure_card(
            workflow="Review candidate",
            job="review",
            status="cancelled",
            event="workflow_dispatch",
            repo="kimhero110/freetoken",
            run_id="123456",
            run_attempt="2",
        )
        self.assertEqual(card["msg_type"], "interactive")
        self.assertEqual(card["card"]["header"]["template"], "red")
        self.assertIn("FreeToken", card["card"]["header"]["title"]["content"])
        body = card["card"]["elements"][0]["text"]["content"]
        self.assertIn("Review candidate", body)
        self.assertIn("cancelled", body)
        btn_url = card["card"]["elements"][1]["actions"][0]["url"]
        self.assertEqual(btn_url, "https://github.com/kimhero110/freetoken/actions/runs/123456")


class PublisherHealthProbeTests(unittest.TestCase):
    def test_healthy_200_passes(self):
        body = json.dumps(
            {
                "ok": True,
                "version": "0.7.2",
                "writer_heartbeat_age_s": 12,
                "monitor_heartbeat_age_s": 18,
                "bots_expected": 3,
                "bots_alive": 3,
            }
        )
        ok, immediate, detail = probe_publisher_health(
            "https://publisher.tokens114.com/healthz",
            opener=lambda req, timeout=10: FakeResponse(body, 200),
        )
        self.assertTrue(ok)
        self.assertFalse(immediate)
        self.assertEqual(detail, "ok")

    def test_503_degraded_is_immediate(self):
        body = json.dumps({"ok": False, "degraded_reasons": ["monitor_heartbeat_stale"]})

        def _opener(req, timeout=10):
            raise HTTPError(req.full_url, 503, "Service Unavailable", {}, None)

        ok, immediate, detail = probe_publisher_health(
            "https://publisher.tokens114.com/healthz",
            opener=_opener,
        )
        self.assertFalse(ok)
        self.assertTrue(immediate)
        self.assertIn("503", detail)

    def test_stale_heartbeat_or_dead_bots_detected(self):
        body = json.dumps(
            {
                "ok": True,
                "writer_heartbeat_age_s": 1200,
                "monitor_heartbeat_age_s": 10,
                "bots_expected": 2,
                "bots_alive": 0,
            }
        )
        ok, immediate, detail = probe_publisher_health(
            "https://publisher.tokens114.com/healthz",
            opener=lambda req, timeout=10: FakeResponse(body, 200),
        )
        self.assertFalse(ok)
        self.assertTrue(immediate)
        self.assertIn("写稿线程心跳超时", detail)
        self.assertIn("飞书机器人子进程全部离线", detail)

    def test_network_error_uses_hysteresis(self):
        def _opener(req, timeout=10):
            raise TimeoutError("timed out")

        ok, immediate, detail = probe_publisher_health(
            "https://publisher.tokens114.com/healthz",
            opener=_opener,
        )
        self.assertFalse(ok)
        self.assertFalse(immediate)
        self.assertIn("不可达", detail)

    def test_401_auth_gated_healthz_is_treated_as_reachable(self):
        def _opener(req, timeout=10):
            raise HTTPError(req.full_url, 401, "Unauthorized", {}, None)

        ok, immediate, detail = probe_publisher_health(
            "https://publisher.tokens114.com/healthz",
            opener=_opener,
        )
        self.assertTrue(ok)
        self.assertFalse(immediate)
        self.assertEqual(detail, "auth_gated_401")

    def test_oauth_redirect_healthz_is_treated_as_reachable(self):
        class RedirectedResponse(FakeResponse):
            def geturl(self):
                return "https://auth.laoda.fun/authorize?client_id=abc"

        ok, immediate, detail = probe_publisher_health(
            "https://publisher.tokens114.com/healthz",
            opener=lambda req, timeout=10: RedirectedResponse("<html>login</html>", 200),
        )
        self.assertTrue(ok)
        self.assertFalse(immediate)
        self.assertEqual(detail, "auth_gated_redirect")


class FleetMonitorTests(unittest.TestCase):
    def test_collects_zombie_runs_failed_workflows_orphan_prs_and_publisher(self):
        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        stuck_at = (now - timedelta(minutes=65)).isoformat()
        failed_at = (now - timedelta(minutes=20)).isoformat()
        orphan_at = (now - timedelta(minutes=90)).isoformat()

        def _opener(req, timeout=30):
            url = req.full_url
            if "review-candidate.yml/runs" in url:
                return FakeResponse(
                    json.dumps(
                        {
                            "workflow_runs": [
                                {
                                    "id": 999,
                                    "status": "in_progress",
                                    "created_at": stuck_at,
                                    "html_url": "https://github.com/kimhero110/freetoken/actions/runs/999",
                                },
                                {
                                    "id": 998,
                                    "status": "completed",
                                    "conclusion": "failure",
                                    "head_branch": "main",
                                    "created_at": failed_at,
                                    "html_url": "https://github.com/kimhero110/freetoken/actions/runs/998",
                                },
                            ]
                        }
                    )
                )
            if "/pulls?" in url:
                return FakeResponse(
                    json.dumps(
                        [
                            {
                                "number": 308,
                                "title": "chore(data): record candidate review (reject)",
                                "head": {"ref": "auto/review-123-1"},
                                "created_at": orphan_at,
                                "html_url": "https://github.com/kimhero110/freetoken/pull/308",
                            },
                            {
                                "number": 290,
                                "title": "community submission",
                                "head": {"ref": "feat/qora"},
                                "created_at": orphan_at,
                                "html_url": "https://github.com/kimhero110/freetoken/pull/290",
                            },
                        ]
                    )
                )
            if "publisher.tokens114.com/healthz" in url:
                return FakeResponse(json.dumps({"ok": False, "degraded_reasons": ["monitor_stale"]}), 200)
            return FakeResponse(json.dumps({"workflow_runs": []}))

        incidents = collect_fleet_incidents(
            "kimhero110/freetoken",
            now=now.timestamp(),
            opener=_opener,
            publisher_health_url="https://publisher.tokens114.com/healthz",
        )
        keys = {item["key"] for item in incidents}
        self.assertIn("fleet:stuck:review-candidate.yml:999", keys)
        self.assertIn("fleet:failed:review-candidate.yml", keys)
        self.assertIn("fleet:orphan_pr:308", keys)
        self.assertNotIn("fleet:orphan_pr:290", keys)
        self.assertIn("fleet:publisher:health", keys)

    def test_notify_deduplicates_red_card_and_sends_green_recovery_card(self):
        store = FakeStore()
        sent = []
        t0 = 1_700_000_000.0
        incident = [
            {
                "key": "fleet:failed:review-candidate.yml",
                "summary": "review-candidate.yml 最近一次运行失败",
                "url": "https://github.com/kimhero110/freetoken/actions/runs/1",
                "immediate": True,
            }
        ]

        # 1st observation -> sends red P0 card
        self.assertEqual(notify_fleet_incidents(store, incident, lambda card: sent.append(card) or True, now=t0), 0)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["card"]["header"]["template"], "red")

        # 2nd observation (still open) -> deduplicated, no spam
        self.assertEqual(
            notify_fleet_incidents(store, incident, lambda card: sent.append(card) or True, now=t0 + 1800), 0
        )
        self.assertEqual(len(sent), 1)

        # 3rd observation (cleared) -> sends green recovery card
        self.assertEqual(notify_fleet_incidents(store, [], lambda card: sent.append(card) or True, now=t0 + 3600), 0)
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[1]["card"]["header"]["template"], "green")

    def test_non_immediate_incident_waits_for_two_consecutive_observations(self):
        store = FakeStore()
        sent = []
        t0 = 1_700_000_000.0
        blip = [
            {
                "key": "fleet:publisher:health",
                "summary": "publisher /healthz 不可达",
                "url": "https://publisher.tokens114.com/healthz",
                "immediate": False,
            }
        ]
        self.assertEqual(notify_fleet_incidents(store, blip, lambda card: sent.append(card) or True, now=t0), 0)
        self.assertEqual(len(sent), 0)
        self.assertEqual(notify_fleet_incidents(store, blip, lambda card: sent.append(card) or True, now=t0 + 1800), 0)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["card"]["header"]["template"], "red")


class AllWorkflowsReliabilityContractTests(unittest.TestCase):
    def test_every_workflow_job_has_timeout_and_failure_notification(self):
        for wf_path in sorted(WORKFLOWS.glob("*.yml")):
            data = yaml.load(wf_path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
            jobs = data.get("jobs") or {}
            self.assertTrue(jobs, f"{wf_path.name} has no jobs")
            for job_name, job in jobs.items():
                self.assertIn(
                    "timeout-minutes",
                    job,
                    f"{wf_path.name}:{job_name} missing timeout-minutes",
                )
                timeout_val = int(job["timeout-minutes"])
                self.assertGreater(timeout_val, 0)
                self.assertLessEqual(timeout_val, 60)
                uses_notify = any(
                    isinstance(step, dict) and step.get("uses") == "./.github/actions/notify-failure"
                    for step in (job.get("steps") or [])
                )
                self.assertTrue(
                    uses_notify,
                    f"{wf_path.name}:{job_name} missing ./.github/actions/notify-failure step",
                )


if __name__ == "__main__":
    unittest.main()
