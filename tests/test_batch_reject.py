"""清积压不该按十几次按钮，否则没有人会去清。"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts import review_candidates


class BatchRejectTests(unittest.TestCase):
    def reject(self, text, results=None):
        outcomes = list(results or [])

        def one(item):
            return outcomes.pop(0) if outcomes else True
        with patch.object(review_candidates, "reject_candidate", side_effect=one) as rejected:
            ok = review_candidates.reject_many(text)
        return ok, [c.args[0] for c in rejected.call_args_list]

    def test_one_id_still_works(self):
        ok, called = self.reject("update-chutes-ai-42ea1a3529c8")
        self.assertTrue(ok)
        self.assertEqual(called, ["update-chutes-ai-42ea1a3529c8"])

    def test_a_comma_separated_list_is_processed_in_order(self):
        ok, called = self.reject("update-a, update-b ,update-c")
        self.assertTrue(ok)
        self.assertEqual(called, ["update-a", "update-b", "update-c"])

    def test_a_repeated_id_is_only_attempted_once(self):
        _, called = self.reject("update-a,update-a")
        self.assertEqual(called, ["update-a"])

    def test_one_bad_id_does_not_abandon_the_rest(self):
        # 前面已经归档的不会因为后面一条打错而回滚，所以停下来没有好处。
        ok, called = self.reject("update-a,update-bad,update-c", results=[True, False, True])
        self.assertFalse(ok)
        self.assertEqual(called, ["update-a", "update-bad", "update-c"])

    def test_an_empty_list_is_refused(self):
        ok, called = self.reject("  , ,")
        self.assertFalse(ok)
        self.assertEqual(called, [])


class ApproveStaysSingleTests(unittest.TestCase):
    def test_approving_a_list_is_refused(self):
        # 批准会改正式数据并触发构建与发布，一次一条人才看得住。
        with patch.object(review_candidates, "approve_candidate") as approved, \
             patch("sys.argv", ["review_candidates.py", "--approve", "update-a,update-b"]):
            code = review_candidates.main()
        approved.assert_not_called()
        self.assertEqual(code, 2)

    def test_approving_one_is_unchanged(self):
        with patch.object(review_candidates, "approve_candidate", return_value=True) as approved, \
             patch("sys.argv", ["review_candidates.py", "--approve", "update-a"]):
            code = review_candidates.main()
        approved.assert_called_once_with("update-a")
        self.assertEqual(code, 0)


class RepeatRejectionTests(unittest.TestCase):
    """Re-rejecting a candidate that already has a rejected archive must not raise.

    October review runs died on the first id because ``*-rejected.yaml`` already
    existed, so none of the later candidates in the batch were archived.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.candidates = root / "candidates"
        self.reviews = root / "reviews"
        self.cache = root / "cache"
        self.candidates.mkdir()
        self.reviews.mkdir()
        self.cache.mkdir()
        self.patches = [
            patch.object(review_candidates, "CANDIDATES_DIR", self.candidates),
            patch.object(review_candidates, "REVIEWS_DIR", self.reviews),
            patch.object(review_candidates, "LOCK_FILE", self.cache / "review.lock"),
            patch.object(review_candidates, "HASHES_FILE", self.cache / "hashes.json"),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def write_candidate(self, stem, payload):
        path = self.candidates / f"{stem}.yaml"
        path.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
        return path

    def test_identical_republish_is_removed_and_original_audit_is_kept(self):
        payload = {"candidate_type": "new_platform", "platform_slug": "aimlapi", "status": "pending_review"}
        archived = {
            **payload,
            "review": {
                "decision": "rejected",
                "reviewed_at": "2026-09-23T13:13:11.375447+00:00",
                "reviewer": "kimhero110",
            },
        }
        self.write_candidate("aimlapi", payload)
        archive = self.reviews / "aimlapi-rejected.yaml"
        archive.write_text(yaml.safe_dump(archived, allow_unicode=True, sort_keys=False), encoding="utf-8")
        original = archive.read_bytes()

        self.assertTrue(review_candidates.reject_candidate("aimlapi"))

        self.assertFalse((self.candidates / "aimlapi.yaml").exists())
        self.assertEqual(archive.read_bytes(), original)
        self.assertEqual([path.name for path in self.reviews.glob("aimlapi-rejected*.yaml")], ["aimlapi-rejected.yaml"])

    def test_changed_payload_is_archived_beside_the_original_and_a_retry_skips(self):
        original_payload = {"candidate_type": "new_platform", "platform_slug": "demo", "intro": "old"}
        revised_payload = {"candidate_type": "new_platform", "platform_slug": "demo", "intro": "new"}
        archive = self.reviews / "demo-rejected.yaml"
        archive.write_text(
            yaml.safe_dump({**original_payload, "review": {"decision": "rejected", "reviewer": "kimhero110"}}, allow_unicode=True),
            encoding="utf-8",
        )
        original = archive.read_bytes()
        self.write_candidate("demo", revised_payload)

        self.assertTrue(review_candidates.reject_candidate("demo"))

        self.assertFalse((self.candidates / "demo.yaml").exists())
        self.assertEqual(archive.read_bytes(), original)
        siblings = sorted(path.name for path in self.reviews.glob("demo-rejected*.yaml"))
        self.assertEqual(len(siblings), 2)
        extra = next(name for name in siblings if name != "demo-rejected.yaml")
        extra_record = yaml.safe_load((self.reviews / extra).read_text(encoding="utf-8"))
        self.assertEqual(extra_record["intro"], "new")
        self.assertEqual(extra_record["review"]["decision"], "rejected")

        self.write_candidate("demo", revised_payload)
        self.assertTrue(review_candidates.reject_candidate("demo"))
        self.assertFalse((self.candidates / "demo.yaml").exists())
        self.assertEqual(sorted(path.name for path in self.reviews.glob("demo-rejected*.yaml")), siblings)
        self.assertEqual(archive.read_bytes(), original)

    def test_first_duplicate_does_not_abort_the_rest_of_the_batch(self):
        payload = {"candidate_type": "new_platform", "platform_slug": "aimlapi", "status": "pending_review"}
        self.write_candidate("aimlapi", payload)
        (self.reviews / "aimlapi-rejected.yaml").write_text(
            yaml.safe_dump({**payload, "review": {"decision": "rejected", "reviewer": "kimhero110"}}, allow_unicode=True),
            encoding="utf-8",
        )
        self.write_candidate("update-featherless-ai-2c740d9a5f67", {
            "candidate_type": "new_platform",
            "platform_slug": "featherless-ai",
            "status": "pending_review",
        })

        self.assertTrue(review_candidates.reject_many(
            "aimlapi,update-featherless-ai-2c740d9a5f67"
        ))

        self.assertFalse((self.candidates / "aimlapi.yaml").exists())
        self.assertFalse((self.candidates / "update-featherless-ai-2c740d9a5f67.yaml").exists())
        archived = yaml.safe_load(
            (self.reviews / "update-featherless-ai-2c740d9a5f67-rejected.yaml").read_text(encoding="utf-8")
        )
        self.assertEqual(archived["review"]["decision"], "rejected")

    def test_duplicate_platform_update_still_records_the_source_hash(self):
        payload = {
            "candidate_type": "platform_update",
            "platform_slug": "demo",
            "source_url": "https://example.com/source",
            "source_hash": "a" * 64,
        }
        self.write_candidate("update-demo-aaaaaaaaaaaa", payload)
        (self.reviews / "update-demo-aaaaaaaaaaaa-rejected.yaml").write_text(
            yaml.safe_dump({**payload, "review": {"decision": "rejected"}}, allow_unicode=True),
            encoding="utf-8",
        )

        self.assertTrue(review_candidates.reject_candidate("update-demo-aaaaaaaaaaaa"))

        hashes = json.loads((self.cache / "hashes.json").read_text(encoding="utf-8"))
        self.assertEqual(hashes["https://example.com/source"], "a" * 64)
        self.assertFalse((self.candidates / "update-demo-aaaaaaaaaaaa.yaml").exists())

    def test_existing_approval_is_still_refused(self):
        path = self.write_candidate("demo", {"candidate_type": "new_platform", "platform_slug": "demo"})
        (self.reviews / "demo-approved.yaml").write_text("candidate_type: new_platform\n", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "审核记录已存在: demo-approved.yaml"):
            review_candidates._archive_candidate(path, "approved")

        self.assertTrue(path.exists())
        self.assertFalse((self.reviews / "demo-rejected.yaml").exists())

    def test_missing_candidate_with_reject_archive_is_a_skip(self):
        payload = {"candidate_type": "new_platform", "platform_slug": "aimlapi", "status": "pending_review"}
        archive = self.reviews / "aimlapi-rejected.yaml"
        archive.write_text(
            yaml.safe_dump({**payload, "review": {"decision": "rejected", "reviewer": "kimhero110"}}, allow_unicode=True),
            encoding="utf-8",
        )
        original = archive.read_bytes()
        before = sorted(path.name for path in self.reviews.iterdir())

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertTrue(review_candidates.reject_candidate("aimlapi"))

        self.assertIn("[SKIP]", output.getvalue())
        self.assertIn("aimlapi", output.getvalue())
        self.assertNotIn("未找到候选源", output.getvalue())
        self.assertEqual(archive.read_bytes(), original)
        self.assertEqual(sorted(path.name for path in self.reviews.iterdir()), before)
        self.assertFalse((self.candidates / "aimlapi.yaml").exists())

    def test_sibling_reject_archive_counts_when_the_pending_file_is_gone(self):
        (self.reviews / f"demo-rejected-{'ab' * 6}.yaml").write_text(
            yaml.safe_dump({"platform_slug": "demo", "review": {"decision": "rejected"}}, allow_unicode=True),
            encoding="utf-8",
        )

        self.assertTrue(review_candidates.reject_candidate("demo"))
        self.assertEqual(
            sorted(path.name for path in self.reviews.glob("demo-rejected*.yaml")),
            ["demo-rejected-abababababab.yaml"],
        )

    def test_missing_candidate_without_reject_archive_still_fails(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertFalse(review_candidates.reject_candidate("aimlapi"))
        self.assertIn("未找到候选源", output.getvalue())
        self.assertEqual(list(self.reviews.iterdir()), [])

    def test_missing_candidate_with_only_an_approval_record_still_fails(self):
        (self.reviews / "aimlapi-approved.yaml").write_text("candidate_type: new_platform\n", encoding="utf-8")
        self.assertFalse(review_candidates.reject_candidate("aimlapi"))
        self.assertFalse((self.reviews / "aimlapi-rejected.yaml").exists())

    def test_a_longer_rejected_id_does_not_skip_a_missing_shorter_id(self):
        (self.reviews / "portkey-rejected.yaml").write_text(
            yaml.safe_dump({"platform_slug": "portkey", "review": {"decision": "rejected"}}, allow_unicode=True),
            encoding="utf-8",
        )
        self.assertFalse(review_candidates.reject_candidate("port"))
        self.assertFalse((self.reviews / "port-rejected.yaml").exists())

    def test_unrelated_review_filename_does_not_count_as_a_reject_record(self):
        (self.reviews / "aimlapi-rejected-notes.yaml").write_text("nope: true\n", encoding="utf-8")
        self.assertFalse(review_candidates.reject_candidate("aimlapi"))

    def test_batch_of_already_archived_ids_succeeds_without_writing(self):
        before = {}
        for stem in ("aimlapi", "avian"):
            path = self.reviews / f"{stem}-rejected.yaml"
            path.write_text(
                yaml.safe_dump({"platform_slug": stem, "review": {"decision": "rejected"}}, allow_unicode=True),
                encoding="utf-8",
            )
            before[path.name] = path.read_bytes()

        self.assertTrue(review_candidates.reject_many("aimlapi,avian"))

        self.assertEqual({path.name: path.read_bytes() for path in self.reviews.iterdir()}, before)
        self.assertEqual(list(self.candidates.iterdir()), [])

    def test_already_archived_id_does_not_abort_a_new_reject_in_the_same_batch(self):
        (self.reviews / "aimlapi-rejected.yaml").write_text(
            yaml.safe_dump({"platform_slug": "aimlapi", "review": {"decision": "rejected"}}, allow_unicode=True),
            encoding="utf-8",
        )
        self.write_candidate("upstage", {
            "candidate_type": "new_platform",
            "platform_slug": "upstage",
            "status": "pending_review",
        })

        self.assertTrue(review_candidates.reject_many("aimlapi,upstage"))

        archived = yaml.safe_load((self.reviews / "upstage-rejected.yaml").read_text(encoding="utf-8"))
        self.assertEqual(archived["review"]["decision"], "rejected")
        self.assertFalse((self.candidates / "upstage.yaml").exists())

    def test_cli_reject_of_a_gone_candidate_exits_zero(self):
        (self.reviews / "aimlapi-rejected.yaml").write_text(
            yaml.safe_dump({"platform_slug": "aimlapi", "review": {"decision": "rejected"}}, allow_unicode=True),
            encoding="utf-8",
        )
        with patch("sys.argv", ["review_candidates.py", "--reject", "aimlapi"]):
            code = review_candidates.main()
        self.assertEqual(code, 0)

    def test_a_longer_id_is_not_the_same_rejection(self):
        payload = {"candidate_type": "new_platform", "platform_slug": "port", "status": "pending_review"}
        self.write_candidate("port", payload)
        (self.reviews / "portkey-rejected.yaml").write_text(
            yaml.safe_dump({**payload, "platform_slug": "portkey", "review": {"decision": "rejected"}}, allow_unicode=True),
            encoding="utf-8",
        )

        self.assertTrue(review_candidates.reject_candidate("port"))

        self.assertTrue((self.reviews / "port-rejected.yaml").exists())
        self.assertTrue((self.reviews / "portkey-rejected.yaml").exists())


class VerificationRefreshOnReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.platforms = root / "platforms"
        self.candidates = root / "candidates"
        self.reviews = root / "reviews"
        self.cache = root / "cache"
        for d in (self.platforms, self.candidates, self.reviews, self.cache):
            d.mkdir()
        self.patches = [
            patch.object(review_candidates, "PLATFORMS_DIR", self.platforms),
            patch.object(review_candidates, "CANDIDATES_DIR", self.candidates),
            patch.object(review_candidates, "REVIEWS_DIR", self.reviews),
            patch.object(review_candidates, "LOCK_FILE", self.cache / "review.lock"),
            patch.object(review_candidates, "HASHES_FILE", self.cache / "hashes.json"),
            patch.object(review_candidates, "GENERATED_FILES", ()),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def _platform(self, slug="demo", status="active", last_verified="2026-10-26"):
        return {
            "schema_version": 2,
            "slug": slug,
            "name": "Demo",
            "category": "海外主流",
            "intro": "Demo API",
            "website": "https://example.com",
            "free_models": ["demo-1"],
            "free_quota": {
                "type": "永久免费",
                "amount": 1000,
                "unit": "次/天",
                "reset_period": "每日",
                "details": "每日 1000 次免费调用",
                "conditions": [],
            },
            "status": status,
            "last_verified": last_verified,
            "source_urls": ["https://example.com/pricing", "https://example.com/docs"],
            "evidence": [
                {"url": "https://example.com/pricing", "checked_at": "2026-10-26"},
            ],
            "registration": {"url": "https://example.com/signup"},
            "requirements": {
                "phone": "unknown",
                "card": "unknown",
                "region": "unknown",
                "regions": [],
                "rpm": None,
                "tpm": None,
            },
            "capabilities": {
                "operations": [],
                "tools": {
                    "curl": "unknown",
                    "openai_python": "unknown",
                    "openai_node": "unknown",
                    "cursor": "unknown",
                    "openclaw": "unknown",
                    "cherry_studio": "unknown",
                },
            },
        }

    def test_rejecting_update_on_verified_platform_refreshes_last_verified_and_rebases_sibling(self):
        from datetime import date
        today = date.today().isoformat()
        plat = self._platform("demo", status="active", last_verified="2026-10-26")
        (self.platforms / "demo.yaml").write_text(
            yaml.safe_dump(plat, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        old_hash = review_candidates._platform_hash(plat)
        cand1 = {
            "candidate_type": "platform_update",
            "platform_slug": "demo",
            "source_url": "https://example.com/pricing",
            "source_hash": "a" * 64,
            "platform_hash": old_hash,
            "captured_at": f"{today}T01:00:00+00:00",
            "current": {"intro": "Demo API"},
            "proposed": {"intro": "Changed"},
        }
        cand2 = {
            "candidate_type": "platform_update",
            "platform_slug": "demo",
            "source_url": "https://example.com/docs",
            "source_hash": "b" * 64,
            "platform_hash": old_hash,
            "captured_at": f"{today}T02:00:00+00:00",
            "current": {"intro": "Demo API"},
            "proposed": {"intro": "Changed 2"},
        }
        (self.candidates / "update-demo-aaaa.yaml").write_text(
            yaml.safe_dump(cand1, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        (self.candidates / "update-demo-bbbb.yaml").write_text(
            yaml.safe_dump(cand2, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )

        with patch.object(review_candidates.subprocess, "run") as run_mock:
            self.assertTrue(review_candidates.reject_many("update-demo-aaaa"))

        run_mock.assert_called_once()
        updated = yaml.safe_load((self.platforms / "demo.yaml").read_text(encoding="utf-8"))
        self.assertEqual(updated["last_verified"], today)
        self.assertEqual(updated["last_checked"], today)
        self.assertEqual(updated["evidence"][0]["checked_at"], today)

        sibling = yaml.safe_load((self.candidates / "update-demo-bbbb.yaml").read_text(encoding="utf-8"))
        self.assertEqual(sibling["platform_hash"], review_candidates._platform_hash(updated))

    def test_rejecting_update_on_unverified_platform_does_not_stamp_last_verified(self):
        plat = self._platform("unv", status="unverified", last_verified=None)
        (self.platforms / "unv.yaml").write_text(
            yaml.safe_dump(plat, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        cand = {
            "candidate_type": "platform_update",
            "platform_slug": "unv",
            "source_url": "https://example.com/pricing",
            "source_hash": "c" * 64,
            "platform_hash": review_candidates._platform_hash(plat),
            "current": {"intro": "Demo API"},
            "proposed": {"intro": "Changed"},
        }
        (self.candidates / "update-unv-cccc.yaml").write_text(
            yaml.safe_dump(cand, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )

        with patch.object(review_candidates.subprocess, "run") as run_mock:
            self.assertTrue(review_candidates.reject_candidate("update-unv-cccc"))

        run_mock.assert_not_called()
        after = yaml.safe_load((self.platforms / "unv.yaml").read_text(encoding="utf-8"))
        self.assertIsNone(after["last_verified"])
        self.assertEqual(after["status"], "unverified")

    def test_approving_new_active_platform_stamps_last_verified(self):
        from datetime import date
        today = date.today().isoformat()
        proposed = self._platform("fresh", status="active", last_verified=None)
        (self.candidates / "fresh.yaml").write_text(
            yaml.safe_dump(
                {"candidate_type": "new_platform", "platform_slug": "fresh", "proposed": proposed},
                allow_unicode=True,
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        with patch.object(review_candidates.subprocess, "run"):
            self.assertTrue(review_candidates.approve_candidate("fresh"))

        saved = yaml.safe_load((self.platforms / "fresh.yaml").read_text(encoding="utf-8"))
        self.assertEqual(saved["last_verified"], today)
        self.assertEqual(saved["last_checked"], today)

    def test_approving_new_unverified_platform_keeps_last_verified_null(self):
        proposed = self._platform("stub", status="unverified", last_verified=None)
        (self.candidates / "stub.yaml").write_text(
            yaml.safe_dump(
                {"candidate_type": "new_platform", "platform_slug": "stub", "proposed": proposed},
                allow_unicode=True,
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        with patch.object(review_candidates.subprocess, "run"):
            self.assertTrue(review_candidates.approve_candidate("stub"))

        saved = yaml.safe_load((self.platforms / "stub.yaml").read_text(encoding="utf-8"))
        self.assertIsNone(saved["last_verified"])


if __name__ == "__main__":
    unittest.main()
