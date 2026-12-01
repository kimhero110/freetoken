import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts import extract, review_candidates


class CandidatePruneAndSupersedeTests(unittest.TestCase):
    def test_write_update_candidate_supersedes_older_same_source(self):
        entry = {
            "name": "Demo",
            "source_urls": ["https://example.com/pricing"],
            "free_quota": {"amount": "100", "unit": "Requests", "type": "日额度"},
            "intro": "old",
        }
        provider = extract.Provider(
            id="witkit", name="Witkit", base_url="https://example.invalid",
            model="deepseek-v4-flash", api_key="test-key",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            platforms, candidates = root / "platforms", root / "candidates"
            platforms.mkdir()
            candidates.mkdir()
            (platforms / "demo.yaml").write_text(yaml.safe_dump(entry), encoding="utf-8")

            h1 = "a" * 64
            h2 = "b" * 64
            h3 = "c" * 64
            proposed = {"free_quota": {"amount": "200", "unit": "Requests", "type": "日额度"}, "intro": "new"}

            with patch.object(extract, "PLATFORMS_DIR", platforms), \
                 patch.object(extract, "CANDIDATES_DIR", candidates):
                p1 = extract.write_update_candidate("demo", "https://example.com/pricing", h1, "", proposed, provider)
                # Different source URL for same slug must remain untouched
                p_other = extract.write_update_candidate("demo", "https://example.com/docs", h3, "", proposed, provider)
                p2 = extract.write_update_candidate("demo", "https://example.com/pricing", h2, "", proposed, provider)

            self.assertFalse(p1.exists())
            self.assertTrue(p2.exists())
            self.assertTrue(p_other.exists())

    def test_is_null_wipe_of_real_quota(self):
        real_entry = {"free_quota": {"amount": "500", "unit": "Tokens", "type": "日额度"}}
        no_free_entry = {"free_quota": {"amount": "无免费额度", "unit": None, "type": "无免费层"}}
        null_wipe = {"free_quota": {"amount": None, "unit": None, "type": None, "conditions": []}}
        real_change = {"free_quota": {"amount": "1000", "unit": "Tokens", "type": "日额度"}}

        self.assertTrue(extract.is_null_wipe_of_real_quota(real_entry, null_wipe))
        self.assertFalse(extract.is_null_wipe_of_real_quota(no_free_entry, null_wipe))
        self.assertFalse(extract.is_null_wipe_of_real_quota(real_entry, real_change))

    def test_prune_superseded_removes_duplicates_and_null_wipes_but_keeps_newest_and_discoveries(self):
        entry = {"name": "Demo", "free_quota": {"amount": "100", "unit": "Credits", "type": "一次性赠送"}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            platforms, candidates = root / "platforms", root / "candidates"
            platforms.mkdir()
            candidates.mkdir()
            (platforms / "demo.yaml").write_text(yaml.safe_dump(entry), encoding="utf-8")

            # Two real updates for same (demo, pricing) -> older removed, newer kept
            (candidates / "update-demo-111111111111.yaml").write_text(yaml.safe_dump({
                "candidate_type": "platform_update",
                "status": "pending_review",
                "platform_slug": "demo",
                "source_url": "https://example.com/pricing",
                "captured_at": "2026-10-01T00:00:00+00:00",
                "proposed": {"free_quota": {"amount": "200", "unit": "Credits", "type": "一次性赠送"}},
            }), encoding="utf-8")
            (candidates / "update-demo-222222222222.yaml").write_text(yaml.safe_dump({
                "candidate_type": "platform_update",
                "status": "pending_review",
                "platform_slug": "demo",
                "source_url": "https://example.com/pricing",
                "captured_at": "2026-11-01T00:00:00+00:00",
                "proposed": {"free_quota": {"amount": "300", "unit": "Credits", "type": "一次性赠送"}},
            }), encoding="utf-8")
            # One null-wipe noise candidate -> removed
            (candidates / "update-demo-333333333333.yaml").write_text(yaml.safe_dump({
                "candidate_type": "platform_update",
                "status": "pending_review",
                "platform_slug": "demo",
                "source_url": "https://example.com",
                "captured_at": "2026-11-02T00:00:00+00:00",
                "proposed": {"free_quota": {"amount": None, "unit": None, "type": None, "conditions": []}},
            }), encoding="utf-8")
            # One new platform discovery -> kept
            (candidates / "newplat.yaml").write_text(yaml.safe_dump({
                "slug": "newplat", "name": "NewPlat",
            }), encoding="utf-8")

            with patch.object(review_candidates, "PLATFORMS_DIR", platforms), \
                 patch.object(review_candidates, "CANDIDATES_DIR", candidates), \
                 patch.object(review_candidates, "LOCK_FILE", root / "review.lock"):
                result = review_candidates.prune_superseded_candidates(dry_run=False)

            self.assertEqual(result["superseded"], ["update-demo-111111111111.yaml"])
            self.assertEqual(result["null_wipes"], ["update-demo-333333333333.yaml"])
            self.assertEqual(result["remaining"], 2)
            kept = sorted(p.name for p in candidates.glob("*.yaml"))
            self.assertEqual(kept, ["newplat.yaml", "update-demo-222222222222.yaml"])


if __name__ == "__main__":
    unittest.main()
