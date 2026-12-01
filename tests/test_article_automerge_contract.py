import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ArticleAutoMergeContractTests(unittest.TestCase):
    def setUp(self):
        self.workflow = (ROOT / ".github" / "workflows" / "auto-merge-articles.yml").read_text(encoding="utf-8")

    def test_only_same_repo_auto_article_branches_can_trigger(self):
        self.assertIn("startsWith(github.head_ref, 'auto/article-')", self.workflow)
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", self.workflow)

    def test_enforces_path_allowlist_and_full_validation_gates(self):
        self.assertIn("content/articles/*.md", self.workflow)
        self.assertIn("python scripts/compile_data.py", self.workflow)
        self.assertIn("python -m unittest tests.test_compile_data -v", self.workflow)
        self.assertIn("node --test site/tests/markdown.test.mjs", self.workflow)
        self.assertIn("npm --prefix site run build", self.workflow)
        self.assertIn("gh pr merge \"$PR_NUMBER\" --auto --merge --delete-branch", self.workflow)


if __name__ == "__main__":
    unittest.main()
