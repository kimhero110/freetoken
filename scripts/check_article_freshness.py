#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Evergreen content freshness detector for FreeToken articles.

Compares each article's `updated` date against the `last_verified` date of its
referenced platforms (`related_platforms` frontmatter or `/platform/<slug>/`
deep-links in markdown body). Emits structured `needs_refresh` signals so
downstream control planes can open targeted refresh PRs.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
PLATFORM_LINK_RE = re.compile(r"/platform/([a-z0-9]+(?:-[a-z0-9]+)*)/?")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def extract_related_platforms(article: dict[str, Any], known_slugs: set[str]) -> list[str]:
    """Resolve referenced platform slugs from explicit metadata or `/platform/<slug>/` links."""
    explicit = article.get("related_platforms")
    found: list[str] = []
    if isinstance(explicit, list):
        for item in explicit:
            slug = str(item or "").strip()
            if slug and slug in known_slugs and slug not in found:
                found.append(slug)
    body = str(article.get("content_md") or "")
    for match in PLATFORM_LINK_RE.finditer(body):
        slug = match.group(1)
        if slug in known_slugs and slug not in found:
            found.append(slug)
    return found


def find_stale_articles(
    articles: list[dict[str, Any]],
    platforms: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return articles whose referenced platforms have newer verified facts than `article.updated`."""
    platform_by_slug = {
        str(p.get("slug")): p for p in platforms if isinstance(p, dict) and p.get("slug")
    }
    known_slugs = set(platform_by_slug)
    stale: list[dict[str, Any]] = []

    for art in articles:
        if not isinstance(art, dict) or not art.get("slug"):
            continue
        art_updated = str(art.get("updated") or art.get("date") or "").strip()
        if not DATE_RE.fullmatch(art_updated):
            continue

        refs = extract_related_platforms(art, known_slugs)
        if not refs:
            continue

        stale_platforms: list[dict[str, Any]] = []
        max_verified = art_updated
        for slug in refs:
            p = platform_by_slug.get(slug)
            if not p:
                continue
            p_verified = str(p.get("last_verified") or "").strip()
            if not DATE_RE.fullmatch(p_verified):
                continue
            if p_verified > art_updated:
                if p_verified > max_verified:
                    max_verified = p_verified
                q = p.get("free_quota") if isinstance(p.get("free_quota"), dict) else {}
                stale_platforms.append({
                    "slug": slug,
                    "name": p.get("name") or slug,
                    "status": p.get("status") or "unknown",
                    "last_verified": p_verified,
                    "free_quota": {
                        "type": q.get("type"),
                        "amount": q.get("amount"),
                        "unit": q.get("unit"),
                        "reset_period": q.get("reset_period"),
                    },
                })

        if stale_platforms:
            stale.append({
                "slug": art["slug"],
                "title": art.get("title") or art["slug"],
                "updated": art_updated,
                "max_platform_verified": max_verified,
                "stale_platforms": stale_platforms,
            })

    return stale


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect evergreen articles needing fact refresh")
    parser.add_argument("--articles", type=Path, default=DATA_DIR / "articles.json")
    parser.add_argument("--platforms", type=Path, default=DATA_DIR / "platforms.json")
    args = parser.parse_args()

    articles = json.loads(args.articles.read_text(encoding="utf-8")) if args.articles.is_file() else []
    platforms = json.loads(args.platforms.read_text(encoding="utf-8")) if args.platforms.is_file() else []
    stale = find_stale_articles(articles, platforms)
    print(json.dumps({"stale_count": len(stale), "stale_articles": stale}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
