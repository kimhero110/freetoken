#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Submit updated URLs from sitemap.xml to IndexNow (Bing / ChatGPT Search / Yandex)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

HOST = "freetokens.info"
INDEXNOW_ENDPOINT = "https://api.indexnow.org/indexnow"
SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def load_sitemap_urls(sitemap_path: Path, limit: int = 10000) -> list[str]:
    tree = ET.parse(sitemap_path)
    root = tree.getroot()
    urls = []
    for loc in root.findall("sm:url/sm:loc", SITEMAP_NS):
        if loc.text and loc.text.startswith(f"https://{HOST}/"):
            urls.append(loc.text.strip())
    return urls[:limit]


def submit_indexnow(key: str, urls: list[str], key_location: str | None = None, dry_run: bool = False) -> int:
    payload = {
        "host": HOST,
        "key": key,
        "keyLocation": key_location or f"https://{HOST}/{key}.txt",
        "urlList": urls,
    }
    if dry_run:
        print(f"[IndexNow] Dry run: would submit {len(urls)} URLs to {INDEXNOW_ENDPOINT}")
        return 0

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        INDEXNOW_ENDPOINT,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            print(f"[IndexNow] Submitted {len(urls)} URLs -> HTTP {resp.status}")
            return 0
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        print(f"[IndexNow] Warning: HTTP {exc.code}: {body}", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"[IndexNow] Warning: network error: {exc}", file=sys.stderr)
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Submit sitemap URLs to IndexNow.")
    parser.add_argument(
        "--sitemap",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "site" / "public" / "sitemap.xml",
        help="Path to sitemap.xml",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print submission summary without network call")
    args = parser.parse_args()

    key = os.environ.get("INDEXNOW_KEY", "").strip()
    if not key:
        print("[IndexNow] Skipped: INDEXNOW_KEY environment variable is not set.")
        return 0

    if not args.sitemap.is_file():
        print(f"[IndexNow] Skipped: sitemap not found at {args.sitemap}", file=sys.stderr)
        return 0

    urls = load_sitemap_urls(args.sitemap)
    if not urls:
        print("[IndexNow] Skipped: no URLs found in sitemap.")
        return 0

    key_location = os.environ.get("INDEXNOW_KEY_LOCATION", "").strip() or None
    return submit_indexnow(key=key, urls=urls, key_location=key_location, dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
