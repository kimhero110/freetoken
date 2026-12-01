import json
import unittest

from scripts import declarative_extract as de


class DeclarativeExtractTests(unittest.TestCase):
    def test_loads_repo_extraction_rules_yaml(self):
        rules = de.load_rules()
        self.assertIn("openrouter", rules)
        self.assertIn("deepseek", rules)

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


if __name__ == "__main__":
    unittest.main()
