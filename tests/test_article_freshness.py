import unittest

from scripts import check_article_freshness as caf
from scripts import compile_data


class ArticleFreshnessTests(unittest.TestCase):
    def test_detects_stale_articles_from_explicit_and_inline_links(self):
        platforms = [
            {
                "slug": "deepseek",
                "name": "DeepSeek",
                "status": "active",
                "last_verified": "2026-11-15",
                "free_quota": {"type": "限时赠送", "amount": "500 万", "unit": "Tokens"},
            },
            {
                "slug": "groq",
                "name": "Groq",
                "status": "active",
                "last_verified": "2026-08-01",
                "free_quota": {"type": "永久免费", "amount": "30 RPM", "unit": "Requests"},
            },
        ]
        articles = [
            {
                "slug": "guide-one",
                "title": "指南一",
                "updated": "2026-09-02",
                "related_platforms": ["deepseek"],
                "content_md": "正文内容",
            },
            {
                "slug": "guide-two",
                "title": "指南二",
                "updated": "2026-09-02",
                "related_platforms": [],
                "content_md": "推荐查看 [DeepSeek](/platform/deepseek/) 和 [Groq](/platform/groq/)",
            },
            {
                "slug": "guide-fresh",
                "title": "最新指南",
                "updated": "2026-12-01",
                "related_platforms": ["deepseek", "groq"],
                "content_md": "已同步最新额度",
            },
        ]

        stale = caf.find_stale_articles(articles, platforms)
        self.assertEqual([s["slug"] for s in stale], ["guide-one", "guide-two"])
        self.assertEqual(stale[0]["stale_platforms"][0]["slug"], "deepseek")
        self.assertEqual(stale[0]["max_platform_verified"], "2026-11-15")
        self.assertEqual([p["slug"] for p in stale[1]["stale_platforms"]], ["deepseek"])

    def test_validate_article_meta_enforces_related_platforms_contract(self):
        ok_errs = compile_data.validate_article_meta(
            "demo-post",
            {"title": "Demo", "date": "2026-09-01", "related_platforms": ["deepseek", "groq"]},
            "demo.md",
        )
        self.assertEqual(ok_errs, [])

        bad_errs = compile_data.validate_article_meta(
            "demo-post",
            {"title": "Demo", "date": "2026-09-01", "related_platforms": ["Invalid_Slug!"]},
            "demo.md",
        )
        self.assertTrue(any("related_platforms" in e for e in bad_errs))


if __name__ == "__main__":
    unittest.main()
