import json
import unittest
from pathlib import Path

from scripts import tier1_autonomy as t1

ROOT = Path(__file__).resolve().parents[1]


class Tier1AutonomyTests(unittest.TestCase):
    def test_evidence_grounding_accepts_real_substring_and_blocks_hallucination(self):
        source = "Pricing: Every new account receives $5 free credit upon email signup."
        ok, errs = t1.verify_evidence_grounding(source, ["receives $5 free credit upon email"])
        self.assertTrue(ok, errs)

        bad_ok, bad_errs = t1.verify_evidence_grounding(source, ["receives $500 unlimited free tokens"])
        self.assertFalse(bad_ok)
        self.assertIn("quote_0_not_in_source", bad_errs)

    def test_tier_classification_escalates_top_platform_zeroing_and_expiry(self):
        top_entry = {"slug": "deepseek", "free_quota": {"amount": "500万", "unit": "Tokens", "type": "一次性赠送"}}
        tier, reason = t1.classify_update_tier(top_entry, {"free_quota": {"amount": "无免费额度"}})
        self.assertEqual(tier, "tier2_manual")
        self.assertEqual(reason, "top_platform_quota_zeroed")

        tier_exp, reason_exp = t1.classify_update_tier(top_entry, {"status": "expired"})
        self.assertEqual(tier_exp, "tier2_manual")
        self.assertEqual(reason_exp, "status_expired_or_deleted")

        normal_entry = {"slug": "demo-lab", "free_quota": {"amount": "100", "unit": "Requests", "type": "日额度"}}
        tier_ok, _ = t1.classify_update_tier(
            normal_entry, {"free_quota": {"amount": "200", "unit": "Requests", "type": "日额度"}}
        )
        self.assertEqual(tier_ok, "tier1_guarded")

    def test_quorum_and_circuit_breaker_and_stale_aging(self):
        obs = {"free_quota": {"amount": "200", "unit": "Requests"}}
        self.assertFalse(t1.has_quorum([obs], min_agree=2))
        self.assertTrue(t1.has_quorum([obs, obs], min_agree=2))

        safe = t1.apply_circuit_breaker(["a", "b", "c"], max_batch=5)
        self.assertFalse(safe["tripped"])
        self.assertEqual(len(safe["approved"]), 3)

        tripped = t1.apply_circuit_breaker(["a", "b", "c", "d", "e", "f"], max_batch=5)
        self.assertTrue(tripped["tripped"])
        self.assertEqual(tripped["approved"], [])
        self.assertEqual(len(tripped["held"]), 6)

        stale = t1.find_stale_platforms({"ok": 2, "dead-a": 7, "dead-b": 14}, threshold_days=7)
        self.assertEqual(stale, ["dead-a", "dead-b"])

    def test_normalize_verification_handles_all_existing_platforms_json_values(self):
        platforms = json.loads((ROOT / "data" / "platforms.json").read_text(encoding="utf-8"))
        for p in platforms:
            norm = t1.normalize_verification(p.get("verification"))
            self.assertIsInstance(norm["auth_methods"], list)
        self.assertEqual(
            t1.normalize_verification("邮箱/GitHub")["auth_methods"],
            t1.normalize_verification("GitHub / 邮箱")["auth_methods"],
        )
        self.assertTrue(t1.normalize_verification("海外手机号/绑定卡")["requires_card"])
        self.assertTrue(t1.normalize_verification("阿里云实名")["requires_kyc"])


if __name__ == "__main__":
    unittest.main()
