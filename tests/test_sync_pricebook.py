import json
import tempfile
import unittest
from pathlib import Path

import yaml

from scripts import auto_promote_live_probes, sync_pricebook


EXISTING_BOOK = {
    "version": "2026-09-06.1",
    "unit": "per_million_tokens",
    "records": [
        {
            "platform": "deepseek",
            "model": "deepseek-v4-flash",
            "revision": "DeepSeek-V4-Flash-0731",
            "currency": "USD",
            "source": "https://api-docs.deepseek.com/quick_start/pricing/",
            "checked_at": "2026-09-06",
            "evidence": "documented",
            "peak": {"input": "0.44", "cached": "0.014", "output": "1.32"},
            "offpeak": {"input": "0.22", "cached": "0.007", "output": "0.66"},
        }
    ],
}

SAMPLE_OPENROUTER = {
    "data": [
        {
            "id": "openai/gpt-4o-mini",
            "name": "OpenAI: GPT-4o-mini",
            "pricing": {
                "prompt": "0.00000015",
                "completion": "0.0000006",
                "input_cache_read": "0.000000075",
            },
        },
        {
            "id": "anthropic/claude-sonnet-4",
            "name": "Anthropic: Claude Sonnet 4",
            "pricing": {
                "prompt": "0.000003",
                "completion": "0.000015",
                "input_cache_read": "0.0000003",
            },
        },
        {
            # Invalid negative/zero pricing must be ignored
            "id": "google/gemini-2.5-flash",
            "name": "Bad Zero",
            "pricing": {"prompt": "0", "completion": "-1"},
        },
    ]
}


class Tier0PricebookSyncTests(unittest.TestCase):
    def test_sync_preserves_hand_verified_and_adds_valid_curated_models(self):
        new_book, stats = sync_pricebook.build_synced_pricebook(
            EXISTING_BOOK, SAMPLE_OPENROUTER, today="2026-11-30"
        )
        self.assertTrue(stats["changed"])
        self.assertEqual(stats["added"], 2)
        self.assertEqual(stats["total"], 3)
        self.assertEqual(new_book["version"], "2026-11-30.1")

        by_key = {f"{r['platform']}:{r['model']}": r for r in new_book["records"]}
        # Hand-verified DeepSeek record preserved untouched
        self.assertEqual(by_key["deepseek:deepseek-v4-flash"]["offpeak"]["input"], "0.22")
        # OpenRouter models converted accurately to per-1M USD
        self.assertEqual(by_key["openai:gpt-4o-mini"]["peak"], {"input": "0.15", "cached": "0.075", "output": "0.6"})
        self.assertEqual(by_key["anthropic:claude-sonnet-4"]["peak"], {"input": "3", "cached": "0.3", "output": "15"})
        self.assertNotIn("google-ai-studio:gemini-2.5-flash", by_key)

    def test_anomaly_guardrail_blocks_extreme_single_step_jump(self):
        first_book, _ = sync_pricebook.build_synced_pricebook(
            EXISTING_BOOK, SAMPLE_OPENROUTER, today="2026-11-29"
        )
        spiked = {
            "data": [
                {
                    "id": "openai/gpt-4o-mini",
                    "name": "OpenAI: GPT-4o-mini",
                    # 10x spike -> blocked by 5x guardrail
                    "pricing": {"prompt": "0.0000015", "completion": "0.000006"},
                }
            ]
        }
        second_book, stats = sync_pricebook.build_synced_pricebook(
            first_book, spiked, today="2026-11-30"
        )
        self.assertEqual(stats["skipped_anomaly"], 1)
        by_key = {f"{r['platform']}:{r['model']}": r for r in second_book["records"]}
        self.assertEqual(by_key["openai:gpt-4o-mini"]["peak"]["input"], "0.15")


class Tier0LiveProbeFilterTests(unittest.TestCase):
    def test_only_verified_200_promote_live_probes_qualify(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "probe-good.yaml").write_text(yaml.safe_dump({
                "candidate_type": "capability_probe",
                "decision": "promote_live",
                "protocol_valid": True,
                "observed_status_code": 200,
            }), encoding="utf-8")
            (d / "probe-bad-status.yaml").write_text(yaml.safe_dump({
                "candidate_type": "capability_probe",
                "decision": "promote_live",
                "protocol_valid": True,
                "observed_status_code": 429,
            }), encoding="utf-8")
            (d / "probe-reject.yaml").write_text(yaml.safe_dump({
                "candidate_type": "capability_probe",
                "decision": "keep_claimed",
                "protocol_valid": False,
                "observed_status_code": 200,
            }), encoding="utf-8")

            self.assertEqual(auto_promote_live_probes.eligible_live_probe_ids(d), ["probe-good"])


if __name__ == "__main__":
    unittest.main()
