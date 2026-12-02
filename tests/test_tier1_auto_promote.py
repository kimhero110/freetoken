import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts import auto_promote_tier1_updates as promoter
from scripts import review_candidates


def _make_platform(slug: str, url: str = "https://docs.example.com/pricing", amount: str = "500") -> dict:
    return {
        "schema_version": 2,
        "slug": slug,
        "name": slug.title(),
        "category": "海外探索",
        "intro": "Verified developer platform.",
        "website": "https://example.com",
        "free_quota": {
            "type": "永久",
            "amount": amount,
            "unit": "Credits",
            "conditions": [],
        },
        "status": "active",
        "last_verified": "2026-10-01",
        "registration": {"url": "https://example.com/signup"},
        "requirements": {"phone": "unknown", "card": "unknown", "region": "unknown", "regions": [], "rpm": None, "tpm": None},
        "capabilities": {
            "operations": [],
            "tools": {k: "unknown" for k in ("curl", "openai_python", "openai_node", "cursor", "openclaw", "cherry_studio")},
        },
        "evidence": [{"url": url, "checked_at": "2026-10-01"}],
    }


def _make_candidate(
    platform: dict,
    *,
    proposed_amount=1000,
    extractor_type: str = "declarative_rule",
    grounded: bool = True,
    quotes: list[str] | None = None,
    source_seed: str = "s1",
) -> dict:
    slug = platform["slug"]
    url = platform["evidence"][0]["url"]
    shash = hashlib.sha256(f"{slug}:{source_seed}".encode("utf-8")).hexdigest()
    return {
        "candidate_type": "platform_update",
        "status": "pending_review",
        "platform_slug": slug,
        "name": platform["name"],
        "source_url": url,
        "source_hash": shash,
        "platform_hash": review_candidates._platform_hash(platform),
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "extractor": {"type": extractor_type} if extractor_type == "declarative_rule" else {"provider": "deepseek", "model": "deepseek-chat"},
        "evidence_excerpt": "",
        "current": {"free_quota": platform["free_quota"], "intro": platform["intro"]},
        "proposed": {
            "free_quota": {
                "amount": proposed_amount,
                "unit": "Credits",
                "type": "永久",
                "conditions": [],
            },
            "intro": platform["intro"],
        },
        "evidence_grounded": grounded,
        "evidence_quotes": quotes if quotes is not None else ["Every Free Plan receives 1,000 free credits"],
        "autonomy_tier": "tier1_guarded",
    }


class Tier1AutoPromoteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.platforms = self.root / "data" / "platforms"
        self.candidates = self.root / "data" / "candidates"
        self.reviews = self.root / "data" / "reviews"
        for d in (self.platforms, self.candidates, self.reviews):
            d.mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def _write_platform(self, slug: str, **kwargs) -> dict:
        p = _make_platform(slug, **kwargs)
        (self.platforms / f"{slug}.yaml").write_text(yaml.safe_dump(p, allow_unicode=True, sort_keys=False), encoding="utf-8")
        return p

    def _write_candidate(self, name: str, data: dict) -> Path:
        path = self.candidates / f"{name}.yaml"
        path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
        return path

    def test_promotes_declarative_grounded_and_blocks_unverified_or_top_zeroed(self):
        p_ok = self._write_platform("firecrawl")
        self._write_candidate("update-firecrawl-111111111111", _make_candidate(p_ok, proposed_amount=1000))

        # LLM single observation changing quota without quorum -> held for quorum
        p_llm = self._write_platform("serper")
        self._write_candidate(
            "update-serper-222222222222",
            _make_candidate(p_llm, proposed_amount=2500, extractor_type="llm"),
        )

        # LLM with 2 independent agreeing observations -> eligible via quorum!
        p_quorum = self._write_platform("linkup")
        self._write_candidate(
            "update-linkup-333333333333",
            _make_candidate(p_quorum, proposed_amount=4000, extractor_type="llm", source_seed="a"),
        )
        self._write_candidate(
            "update-linkup-444444444444",
            _make_candidate(p_quorum, proposed_amount=4000, extractor_type="llm", source_seed="b"),
        )

        # Top-15 platform zeroing quota -> escalated to tier2_manual!
        p_top = self._write_platform("deepseek")
        self._write_candidate(
            "update-deepseek-555555555555",
            _make_candidate(p_top, proposed_amount=0, extractor_type="declarative_rule"),
        )

        # Unverified grounding -> blocked!
        p_bad = self._write_platform("exa")
        self._write_candidate(
            "update-exa-666666666666",
            _make_candidate(p_bad, proposed_amount=999, grounded=False, quotes=[]),
        )

        plan = promoter.evaluate_tier1_candidates(self.candidates, self.platforms, self.reviews)
        self.assertFalse(plan["circuit_breaker_tripped"])
        self.assertEqual(len(plan["approved_for_run"]), 2)
        self.assertIn("update-firecrawl-111111111111", plan["approved_for_run"])
        self.assertTrue(any(cid.startswith("update-linkup-") for cid in plan["approved_for_run"]))
        self.assertEqual(plan["skipped"]["update-serper-222222222222"], "awaiting_quorum")
        self.assertEqual(plan["skipped"]["update-deepseek-555555555555"], "escalated:top_platform_quota_zeroed")
        self.assertEqual(plan["skipped"]["update-exa-666666666666"], "unverified_evidence_grounding")

    def test_circuit_breaker_holds_all_when_exceeding_max_batch(self):
        for idx in range(6):
            slug = f"lab-{idx}"
            p = self._write_platform(slug)
            self._write_candidate(f"update-{slug}-aaaaaaaaaaaa", _make_candidate(p, proposed_amount=800))

        plan = promoter.evaluate_tier1_candidates(self.candidates, self.platforms, self.reviews, max_batch=5)
        self.assertTrue(plan["circuit_breaker_tripped"])
        self.assertEqual(plan["approved_for_run"], [])
        self.assertEqual(len(plan["held_by_breaker"]), 6)

    def test_main_delegates_to_approve_candidate(self):
        p_ok = self._write_platform("firecrawl")
        self._write_candidate("update-firecrawl-111111111111", _make_candidate(p_ok, proposed_amount=1000))

        with patch.object(
            promoter,
            "evaluate_tier1_candidates",
            return_value={
                "eligible": ["update-firecrawl-111111111111"],
                "approved_for_run": ["update-firecrawl-111111111111"],
                "held_by_breaker": [],
                "circuit_breaker_tripped": False,
                "circuit_breaker_reason": "within_limit",
                "skipped": {},
            },
        ), patch.object(review_candidates, "approve_candidate", return_value=True) as mock_approve, \
             patch("sys.argv", ["auto_promote_tier1_updates.py"]):
            rc = promoter.main()

        self.assertEqual(rc, 0)
        mock_approve.assert_called_once_with("update-firecrawl-111111111111")


if __name__ == "__main__":
    unittest.main()
