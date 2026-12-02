import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts import declarative_extract as de
from scripts import extract, tier1_autonomy


class DeclarativeExtractTests(unittest.TestCase):
    def test_loads_repo_extraction_rules_yaml_with_20_plus_platforms(self):
        rules = de.load_rules()
        self.assertIn("openrouter", rules)
        self.assertIn("deepseek", rules)
        self.assertGreaterEqual(len(rules), 20)

    def test_json_path_rule_extracts_deterministically(self):
        rule = {
            "type": "json_path",
            "fields": {
                "count": {"path": "data", "transform": "list_len"},
                "first_id": {"path": "data.0.id", "transform": "strip"},
            },
        }
        payload = json.dumps({"data": [{"id": " openai/gpt-4o "}, {"id": "deepseek/deepseek-chat"}]})
        extracted, status = de.apply_rule(rule, payload)
        self.assertEqual(status, "matched")
        self.assertEqual(extracted, {"count": 2, "first_id": "openai/gpt-4o"})

    def test_regex_rule_matches_and_falls_back_cleanly_on_drift(self):
        rule = {
            "type": "regex",
            "fields": {
                "price": {"pattern": r"(\$[0-9]+(?:\.[0-9]+)?)\s*/\s*1M", "group": 1, "transform": "strip"},
            },
        }
        extracted, status = de.apply_rule(rule, "Standard input rate: $0.44 / 1M tokens.")
        self.assertEqual(status, "matched")
        self.assertEqual(extracted, {"price": "$0.44"})

        missed, miss_reason = de.apply_rule(rule, "Page redesigned without pricing table.")
        self.assertIsNone(missed)
        self.assertEqual(miss_reason, "regex_miss:price")

    def test_url_scoping_and_quota_mapping_produce_grounded_proposed_payload(self):
        rules = de.load_rules()
        rule = de.find_rule(rules, "firecrawl", "https://docs.firecrawl.dev/rate-limits")
        self.assertIsNotNone(rule)
        self.assertIsNone(de.find_rule(rules, "firecrawl", "https://docs.firecrawl.dev/unrelated"))

        sample_text = "Rate Limits\nFree Plan includes 500 free credits upon signup with 5 RPM."
        proposed, quotes, status = de.build_proposed_from_rule(
            rule, sample_text, fallback_intro="Firecrawl 网页抓取 API"
        )
        self.assertEqual(status, "matched")
        self.assertEqual(proposed["free_quota"]["amount"], 500)
        self.assertEqual(proposed["free_quota"]["type"], "永久")
        ok, errs = tier1_autonomy.verify_evidence_grounding(sample_text, quotes)
        self.assertTrue(ok, errs)
        self.assertIsNotNone(extract.validate_extracted(proposed))

    def test_extract_main_uses_declarative_rule_with_zero_llm_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            platforms = root / "data" / "platforms"
            candidates = root / "data" / "candidates"
            reviews = root / "data" / "reviews"
            config_dir = root / "config"
            run_dir = root / "run"
            for d in (platforms, candidates, reviews, config_dir, run_dir):
                d.mkdir(parents=True)

            url = "https://docs.firecrawl.dev/rate-limits"
            text = "Rate Limits\nEvery Free Plan receives 1,000 free credits to test scraping."
            shash = extract.hashlib.sha256(text.encode("utf-8")).hexdigest()
            entry = {
                "slug": "firecrawl",
                "name": "Firecrawl",
                "source_urls": [url],
                "free_quota": {"amount": "500", "unit": "Credits", "type": "每月刷新"},
                "intro": "AI 爬虫与网页结构化提取工具。",
            }
            (platforms / "firecrawl.yaml").write_text(yaml.safe_dump(entry, allow_unicode=True), encoding="utf-8")
            (config_dir / "extraction-rules.yaml").write_text(
                (Path(__file__).resolve().parents[1] / "config" / "extraction-rules.yaml").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (config_dir / "llm.yaml").write_text("active: deepseek\nproviders:\n  deepseek:\n    model: deepseek-chat\n", encoding="utf-8")
            (run_dir / "changed.json").write_text(
                json.dumps([{"platform": "firecrawl", "url": url, "hash": shash, "text": text}]),
                encoding="utf-8",
            )

            argv = ["extract", "--input-dir", str(run_dir)]
            # Note: No API key configured in env at all — declarative extraction still succeeds!
            env = {"CHECK_PAID_ENABLED": "true"}
            with patch.object(extract, "ROOT", root), \
                 patch.object(extract, "PLATFORMS_DIR", platforms), \
                 patch.object(extract, "CANDIDATES_DIR", candidates), \
                 patch.object(extract, "CONFIG_FILE", config_dir / "llm.yaml"), \
                 patch.object(sys, "argv", argv), \
                 patch.dict(os.environ, env, clear=False), \
                 patch("scripts.check_state.GitState"), \
                 patch.object(extract, "execute_llm_call") as llm, \
                 patch("scripts.check_runner.paid_result") as paid:
                code = extract.main()

            self.assertEqual(code, 0)
            paid.assert_not_called()
            llm.assert_not_called()
            written = list(candidates.glob("update-firecrawl-*.yaml"))
            self.assertEqual(len(written), 1)
            cand = yaml.safe_load(written[0].read_text(encoding="utf-8"))
            self.assertEqual(cand["extractor"]["type"], "declarative_rule")
            self.assertTrue(cand["evidence_grounded"])
            self.assertEqual(cand["autonomy_tier"], "tier1_guarded")
            self.assertEqual(cand["proposed"]["free_quota"]["amount"], 1000)


if __name__ == "__main__":
    unittest.main()
