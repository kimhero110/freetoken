# -*- coding: utf-8 -*-
import json
import re
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

import yaml

try:
    from .check_article_freshness import find_stale_articles
    from .platform_schema import validate_platform
    from .tier1_autonomy import normalize_verification
except ImportError:
    from check_article_freshness import find_stale_articles
    from platform_schema import validate_platform
    from tier1_autonomy import normalize_verification

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CONTENT_DIR = ROOT / "content" / "articles"
SITE_DATA_DIR = ROOT / "site" / "src" / "data"
PUBLIC_DIR = ROOT / "site" / "public"

DATA_DIR.mkdir(parents=True, exist_ok=True)
SITE_DATA_DIR.mkdir(parents=True, exist_ok=True)
PUBLIC_DIR.mkdir(parents=True, exist_ok=True)

ARTICLE_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_frontmatter(content: str):
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content
    fm_raw = parts[1].strip()
    body = parts[2].strip()
    metadata = {}
    for line in fm_raw.split("\n"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            key, val = line.split(":", 1)
            key = key.strip()
            val = val.strip()
            if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                val = val[1:-1]
            elif val.startswith("[") and val.endswith("]"):
                items = [item.strip().strip('"').strip("'") for item in val[1:-1].split(",") if item.strip()]
                val = items
            elif val.lower() == "true":
                val = True
            elif val.lower() == "false":
                val = False
            metadata[key] = val
    return metadata, body


def estimate_reading_time(text: str) -> str:
    cn_chars = len(re.findall(r'[\u4e00-\u9fa5]', text))
    en_words = len(re.findall(r'\b[a-zA-Z]+\b', text))
    total_words = cn_chars + en_words
    mins = max(1, round(total_words / 350))
    return f"{mins} 分钟"


def compile_platforms():
    platforms_dir = DATA_DIR / "platforms"
    platforms = []
    seen_slugs = set()
    if platforms_dir.exists():
        for yf in sorted(platforms_dir.glob("*.yaml")):
            data = yaml.safe_load(yf.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("schema_version") != 2:
                raise ValueError(f"{yf.name}: schema_version must be 2")
            slug = data.get("slug")
            if slug in seen_slugs:
                raise ValueError(f"{yf.name}: duplicate slug {slug!r}")
            errors = validate_platform(data, yf.stem)
            if errors:
                raise ValueError(f"{yf.name}: {'; '.join(errors)}")
            compiled = dict(data)
            compiled["verification_parsed"] = normalize_verification(data.get("verification"))
            seen_slugs.add(slug)
            platforms.append(compiled)
                
    p_json = json.dumps(platforms, ensure_ascii=False, indent=2) + "\n"
    (DATA_DIR / "platforms.json").write_text(p_json, encoding="utf-8")
    (SITE_DATA_DIR / "platforms.json").write_text(p_json, encoding="utf-8")
    print(f"[DATA] Platforms compiled: {len(platforms)} platforms -> platforms.json")
    return platforms


def validate_article_meta(slug: str, meta: dict, source: str) -> list[str]:
    """文章元数据严格校验：slug、日期、字段类型与长度。"""
    errors = []
    if not isinstance(slug, str) or not ARTICLE_SLUG_RE.fullmatch(slug) or not 1 <= len(slug) <= 100:
        errors.append(f"{source}: slug 只能包含小写字母、数字与连字符，且不超过 100 字符: {slug!r}")
    title = meta.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > 200:
        errors.append(f"{source}: title 必须为非空字符串且不超过 200 字符")
    date_value = str(meta.get("date") or "2026-09-02")
    updated_value = str(meta.get("updated") or date_value)
    for key, value in (("date", date_value), ("updated", updated_value)):
        if not DATE_RE.fullmatch(value):
            errors.append(f"{source}: {key} 必须为 YYYY-MM-DD 格式: {value!r}")
        else:
            try:
                datetime.strptime(value, "%Y-%m-%d")
            except ValueError:
                errors.append(f"{source}: {key} 不是有效日期: {value!r}")
    for key, limit in (
        ("title_en", 200), ("author", 100), ("category", 50),
        ("cover", 200), ("summary", 600), ("summary_en", 600),
        ("reading_time", 30),
    ):
        value = meta.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or len(value) > limit:
            errors.append(f"{source}: {key} 必须为字符串且不超过 {limit} 字符")
    source_url = meta.get("source_url")
    if source_url is not None and (
        not isinstance(source_url, str)
        or not re.fullmatch(r"https://\S{3,200}", source_url)
    ):
        errors.append(f"{source}: source_url 必须为 HTTPS 链接（<=200 字符）")
    tags = meta.get("tags")
    if tags is not None and (
        not isinstance(tags, list)
        or len(tags) > 12
        or any(not isinstance(tag, str) or not tag.strip() or len(tag) > 40 for tag in tags)
    ):
        errors.append(f"{source}: tags 必须为字符串列表，最多 12 项，每项不超过 40 字符")
    related = meta.get("related_platforms")
    if related is not None and (
        not isinstance(related, list)
        or len(related) > 20
        or any(not isinstance(item, str) or not ARTICLE_SLUG_RE.fullmatch(item) for item in related)
    ):
        errors.append(f"{source}: related_platforms 必须为合法平台 slug 列表，最多 20 项")
    return errors


def compile_articles():
    articles = []
    errors = []
    seen_slugs = {}
    if CONTENT_DIR.exists():
        for af in sorted(CONTENT_DIR.glob("*.md")):
            content = af.read_text(encoding="utf-8")
            meta, body = parse_frontmatter(content)
            slug = meta.get("slug", af.stem)
            title = meta.get("title", af.stem)
            date_str = str(meta.get("date", "2026-09-02"))
            reading_time = meta.get("reading_time") or estimate_reading_time(body)
            errors.extend(validate_article_meta(slug, meta, af.name))
            if isinstance(slug, str) and slug in seen_slugs:
                errors.append(f"{af.name}: slug 重复 {slug!r}（已见于 {seen_slugs[slug]}）")
            else:
                seen_slugs[slug] = af.name
            en_file = CONTENT_DIR / "en" / f"{slug}.md"
            content_en = ""
            summary_en = meta.get("summary_en", "")
            title_en = meta.get("title_en", title)
            if en_file.is_file():
                en_meta, en_body = parse_frontmatter(en_file.read_text(encoding="utf-8"))
                content_en = en_body
                if not summary_en and isinstance(en_meta.get("summary_en"), str):
                    summary_en = en_meta["summary_en"]
                if title_en == title and isinstance(en_meta.get("title_en"), str):
                    title_en = en_meta["title_en"]
            item = {
                "slug": slug,
                "title": title,
                "title_en": title_en,
                "date": date_str,
                "updated": str(meta.get("updated", date_str)),
                "author": meta.get("author", "FreeToken Lab"),
                "category": meta.get("category", "实战指南"),
                "tags": meta.get("tags", ["AI算力"]),
                "related_platforms": meta.get("related_platforms", []),
                "cover": meta.get("cover", "/images/hero-mascot.webp"),
                "summary": meta.get("summary", ""),
                "summary_en": summary_en,
                "reading_time": reading_time,
                "featured": meta.get("featured", False),
                "source_url": meta.get("source_url"),
                "content_md": body,
                "content_en": content_en,
            }
            articles.append(item)

    if errors:
        raise ValueError("文章元数据校验失败:\n- " + "\n- ".join(errors))

    articles.sort(key=lambda x: x["date"], reverse=True)
    a_json = json.dumps(articles, ensure_ascii=False, indent=2)
    (DATA_DIR / "articles.json").write_text(a_json, encoding="utf-8")
    (SITE_DATA_DIR / "articles.json").write_text(a_json, encoding="utf-8")
    print(f"[DATA] Articles compiled: {len(articles)} articles -> articles.json")
    return articles


SITE_ORIGIN = "https://freetokens.info"

CATEGORY_SLUGS = {
    "海外主流": "overseas-mainstream",
    "国内主流": "china-mainstream",
    "海外探索": "overseas-emerging",
    "大厂云服务": "cloud-giants",
    "大厂基座": "foundation-labs",
    "搜索与工具": "search-and-tools",
    "聚合路由": "aggregators",
    "多模态生图": "multimodal-image",
    "区块链水龙头": "web3-faucets",
}

CURATED_COLLECTION_PATHS = (
    "/free-llm-no-credit-card/",
    "/china-free-llm-api/",
    "/free-openai-compatible-api/",
)


def _valid_iso_date(value) -> str | None:
    if not isinstance(value, str):
        return None
    val = value.strip()
    if DATE_RE.fullmatch(val):
        return val
    return None


def _max_date(dates) -> str | None:
    valid = [d for d in (_valid_iso_date(x) for x in dates) if d]
    return max(valid) if valid else None


def _bilingual_url_entries(zh_path: str, en_path: str, lastmod: str | None = None) -> list[str]:
    zh_url = escape(f"{SITE_ORIGIN}{zh_path}")
    en_url = escape(f"{SITE_ORIGIN}{en_path}")
    lm = f"<lastmod>{escape(lastmod)}</lastmod>" if lastmod else ""
    alternates = (
        f'<xhtml:link rel="alternate" hreflang="zh-CN" href="{zh_url}"/>'
        f'<xhtml:link rel="alternate" hreflang="en" href="{en_url}"/>'
        f'<xhtml:link rel="alternate" hreflang="x-default" href="{zh_url}"/>'
    )
    return [
        f"  <url><loc>{zh_url}</loc>{lm}{alternates}</url>",
        f"  <url><loc>{en_url}</loc>{lm}{alternates}</url>",
    ]


def generate_sitemap(platforms, articles):
    latest_platform_date = _max_date(p.get("last_verified") for p in platforms)
    latest_article_date = _max_date(a.get("updated") or a.get("date") for a in articles)
    latest_site_date = _max_date([latest_platform_date, latest_article_date])

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">',
    ]

    for zh_path, en_path, lm in (
        ("/", "/en/", latest_site_date),
        ("/cost/", "/en/cost/", latest_site_date),
        ("/articles/", "/en/articles/", latest_article_date),
        ("/guide/", "/en/guide/", latest_platform_date),
        ("/about/", "/en/about/", latest_site_date),
    ):
        lines.extend(_bilingual_url_entries(zh_path, en_path, lm))

    for path in CURATED_COLLECTION_PATHS:
        lines.extend(_bilingual_url_entries(path, f"/en{path}", latest_platform_date))

    present_categories = {p.get("category") for p in platforms if p.get("category")}
    for cat_name, cat_slug in CATEGORY_SLUGS.items():
        if cat_name in present_categories:
            cat_lastmod = _max_date(
                p.get("last_verified") for p in platforms if p.get("category") == cat_name
            )
            lines.extend(
                _bilingual_url_entries(
                    f"/category/{cat_slug}/", f"/en/category/{cat_slug}/", cat_lastmod
                )
            )

    for a in articles:
        a_lm = _valid_iso_date(a.get("updated")) or _valid_iso_date(a.get("date"))
        if a.get("content_en"):
            lines.extend(
                _bilingual_url_entries(
                    f"/article/{a['slug']}/", f"/en/article/{a['slug']}/", a_lm
                )
            )
        else:
            loc = escape(f"{SITE_ORIGIN}/article/{a['slug']}/")
            lm_tag = f"<lastmod>{escape(a_lm)}</lastmod>" if a_lm else ""
            lines.append(f"  <url><loc>{loc}</loc>{lm_tag}</url>")

    for p in platforms:
        p_lm = _valid_iso_date(p.get("last_verified"))
        lines.extend(
            _bilingual_url_entries(
                f"/platform/{p['slug']}/", f"/en/platform/{p['slug']}/", p_lm
            )
        )

    lines.append("</urlset>")
    xml_content = "\n".join(lines) + "\n"
    (PUBLIC_DIR / "sitemap.xml").write_text(xml_content, encoding="utf-8")
    print(f"[DATA] Sitemap generated: {len(lines)-3} URLs indexed -> sitemap.xml")


def _rfc822_date(iso_date: str | None) -> str:
    val = _valid_iso_date(iso_date) or "2026-09-02"
    dt = datetime.strptime(val, "%Y-%m-%d")
    return dt.strftime("%a, %d %b %Y 00:00:00 GMT")


def generate_rss(articles):
    latest_date = _max_date(a.get("updated") or a.get("date") for a in articles)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        "  <channel>",
        "    <title>FreeToken · 免费 Token 情报局</title>",
        f"    <link>{SITE_ORIGIN}/</link>",
        "    <description>全球主流大模型与云平台免费 API 配额、风控避坑与 Agent 降本实战专栏。</description>",
        "    <language>zh-CN</language>",
        f"    <lastBuildDate>{_rfc822_date(latest_date)}</lastBuildDate>",
        f'    <atom:link href="{SITE_ORIGIN}/rss.xml" rel="self" type="application/rss+xml"/>',
    ]
    for a in articles:
        link = f"{SITE_ORIGIN}/article/{a['slug']}/"
        lines.extend([
            "    <item>",
            f"      <title>{escape(a['title'])}</title>",
            f"      <link>{escape(link)}</link>",
            f'      <guid isPermaLink="true">{escape(link)}</guid>',
            f"      <pubDate>{_rfc822_date(a.get('date'))}</pubDate>",
            f"      <description>{escape(a.get('summary') or a['title'])}</description>",
            "    </item>",
        ])
    lines.extend(["  </channel>", "</rss>"])
    (PUBLIC_DIR / "rss.xml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[DATA] RSS feed generated: {len(articles)} items -> rss.xml")


def generate_llms_txt(platforms, articles):
    active_platforms = [p for p in platforms if p.get("status") == "active"]
    no_card = [
        p for p in active_platforms if (p.get("requirements") or {}).get("card") == "not_required"
    ]

    summary_lines = [
        "# FreeToken (freetokens.info)",
        "",
        f"> Verified directory of free LLM & AI API tiers across {len(platforms)} global providers ({len(active_platforms)} operational, {len(no_card)} no credit card required), with transparent rate limits and safe 10-second integration snippets.",
        "",
        "## Key Pages",
        f"- [Main Directory (ZH)]({SITE_ORIGIN}/): Full interactive directory of free LLM API quotas.",
        f"- [Main Directory (EN)]({SITE_ORIGIN}/en/): English directory of global free LLM API tiers.",
        f"- [No Credit Card Free LLM APIs]({SITE_ORIGIN}/en/free-llm-no-credit-card/): Free tiers requiring no credit card.",
        f"- [China-Accessible Free LLM APIs]({SITE_ORIGIN}/en/china-free-llm-api/): Free LLM APIs directly accessible in Mainland China.",
        f"- [OpenAI-Compatible Free APIs]({SITE_ORIGIN}/en/free-openai-compatible-api/): Drop-in OpenAI Chat Completions compatible free tiers.",
        f"- [10s Integration Code Generator]({SITE_ORIGIN}/en/guide/): Evidence-checked cURL, Python, and Node.js snippets.",
        f"- [Full Machine-Readable Catalog]({SITE_ORIGIN}/llms-full.txt): Complete structured breakdown of all {len(platforms)} providers.",
        "",
        "## In-Depth Technical Playbooks",
    ]
    for a in articles:
        a_url = f"{SITE_ORIGIN}/en/article/{a['slug']}/" if a.get("content_en") else f"{SITE_ORIGIN}/article/{a['slug']}/"
        summary_lines.append(f"- [{a.get('title_en') or a['title']}]({a_url}): {a.get('summary_en') or a.get('summary') or ''}")

    summary_lines.extend(["", "## Operational Free LLM API Providers"])
    for p in active_platforms:
        q = p.get("free_quota") or {}
        quota_str = f"{q.get('amount', '')} {q.get('unit', '')}".strip()
        req = p.get("requirements") or {}
        card_str = "no card" if req.get("card") == "not_required" else ("card required" if req.get("card") == "required" else "card unverified")
        name = p.get("name_en") or p.get("name")
        summary_lines.append(
            f"- [{name}]({SITE_ORIGIN}/en/platform/{p['slug']}/): {quota_str} ({card_str}) — {p.get('intro_en') or p.get('intro') or ''}"
        )

    (PUBLIC_DIR / "llms.txt").write_text("\n".join(summary_lines) + "\n", encoding="utf-8")

    full_lines = [
        "# FreeToken Full Provider Index",
        "",
        f"Total providers: {len(platforms)} | Operational: {len(active_platforms)}",
        f"Canonical site: {SITE_ORIGIN}/",
        "",
    ]
    for p in platforms:
        q = p.get("free_quota") or {}
        req = p.get("requirements") or {}
        ops = (p.get("capabilities") or {}).get("operations") or []
        protocols = sorted({op.get("protocol") for op in ops if op.get("protocol")})
        name = p.get("name_en") or p.get("name")
        full_lines.extend([
            f"## {name} ({p['slug']})",
            f"- URL (EN): {SITE_ORIGIN}/en/platform/{p['slug']}/",
            f"- URL (ZH): {SITE_ORIGIN}/platform/{p['slug']}/",
            f"- Status: {p.get('status', 'unknown')} | Category: {p.get('category', '')} | Last verified: {p.get('last_verified') or 'unverified'}",
            f"- Free Quota: {q.get('amount', '')} {q.get('unit', '')} ({q.get('reset_period') or q.get('type') or 'see docs'})",
            f"- Requirements: card={req.get('card', 'unknown')}, phone={req.get('phone', 'unknown')}, rpm={req.get('rpm', 'unknown')}, tpm={req.get('tpm', 'unknown')}",
            f"- Protocols: {', '.join(protocols) if protocols else 'see official docs'}",
            f"- Summary: {p.get('intro_en') or p.get('intro') or ''}",
            "",
        ])

    (PUBLIC_DIR / "llms-full.txt").write_text("\n".join(full_lines) + "\n", encoding="utf-8")
    print(f"[DATA] GEO files generated: llms.txt & llms-full.txt ({len(platforms)} providers)")


def compile_meta(platforms, articles):
    """Export an explicit machine-readable contract for downstream control planes."""
    workflows_dir = ROOT / ".github" / "workflows"
    cron_re = re.compile(r'^\s*-\s*cron:\s*[\'"]([^\'"]+)[\'"]', re.MULTILINE)
    workflows = {}
    if workflows_dir.exists():
        for wf in sorted(workflows_dir.glob("*.yml")):
            text = wf.read_text(encoding="utf-8")
            crons = cron_re.findall(text)
            workflows[wf.name] = {"crons": crons}

    review_wf = workflows_dir / "review-candidate.yml"
    review_supports_batch = False
    if review_wf.is_file():
        for line in review_wf.read_text(encoding="utf-8").splitlines():
            if "CANDIDATE_ID" in line and "=~" in line and "," in line:
                review_supports_batch = True
                break

    pricebook_path = DATA_DIR / "pricing" / "pricebook.json"
    pricebook_meta = {"version": None, "records_count": 0}
    if pricebook_path.is_file():
        pb = json.loads(pricebook_path.read_text(encoding="utf-8"))
        pricebook_meta = {
            "version": pb.get("version"),
            "records_count": len(pb.get("records") or []),
        }

    reviews_dir = DATA_DIR / "reviews"
    review_dates = []
    if reviews_dir.exists():
        for rf in reviews_dir.glob("*.yaml"):
            try:
                rec = yaml.safe_load(rf.read_text(encoding="utf-8")) or {}
            except (OSError, yaml.YAMLError):
                continue
            review_meta = rec.get("review") if isinstance(rec, dict) else None
            reviewed_at = review_meta.get("reviewed_at") if isinstance(review_meta, dict) else None
            if isinstance(reviewed_at, str) and len(reviewed_at) >= 10:
                review_dates.append(reviewed_at[:10])

    stale = find_stale_articles(articles, platforms)
    meta = {
        "schema_version": 1,
        "platforms_count": len(platforms),
        "active_count": sum(1 for p in platforms if p.get("status") == "active"),
        "unverified_count": sum(1 for p in platforms if p.get("status") == "unverified"),
        "latest_verified": _max_date(p.get("last_verified") for p in platforms),
        "latest_reviewed": _max_date(review_dates),
        "articles_count": len(articles),
        "stale_articles_count": len(stale),
        "stale_articles": [
            {
                "slug": s["slug"],
                "updated": s["updated"],
                "max_platform_verified": s["max_platform_verified"],
                "stale_platforms": [sp["slug"] for sp in s["stale_platforms"]],
            }
            for s in stale
        ],
        "review_supports_batch": review_supports_batch,
        "pricebook": pricebook_meta,
        "workflows": workflows,
    }
    (DATA_DIR / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"[DATA] Contract metadata generated -> data/meta.json ({len(workflows)} workflows)")
    return meta


def compile_public_api(platforms, meta):
    """Export versioned read-only JSON endpoints under `site/public/api/v1/`."""
    api_dir = PUBLIC_DIR / "api" / "v1"
    api_dir.mkdir(parents=True, exist_ok=True)
    platforms_payload = {
        "schema_version": 1,
        "count": len(platforms),
        "latest_verified": meta.get("latest_verified"),
        "platforms": platforms,
    }
    (api_dir / "platforms.json").write_text(
        json.dumps(platforms_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (api_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    pb_src = DATA_DIR / "pricing" / "pricebook.json"
    if pb_src.is_file():
        (api_dir / "pricebook.json").write_text(pb_src.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"[DATA] Public API v1 exported -> site/public/api/v1/ ({len(platforms)} platforms)")


def main():
    platforms = compile_platforms()
    articles = compile_articles()
    generate_sitemap(platforms, articles)
    generate_rss(articles)
    generate_llms_txt(platforms, articles)
    meta = compile_meta(platforms, articles)
    compile_public_api(platforms, meta)
    print("[SUCCESS] All pure data compilation complete!")


if __name__ == "__main__":
    main()
