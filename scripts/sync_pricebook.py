#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tier 0 deterministic OpenRouter pricebook sync with strict numeric guardrails.

Fetches OpenRouter's public `/api/v1/models` catalog (no API key required),
selects curated mainstream models, applies sanity and anomaly guardrails,
preserves hand-verified records (e.g. official peak/offpeak schedules), and
writes identical copies to `data/pricing/pricebook.json` and `studio/pricebook.json`.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRIMARY_PRICEBOOK = ROOT / "data" / "pricing" / "pricebook.json"
STUDIO_PRICEBOOK = ROOT / "studio" / "pricebook.json"
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

MAX_PRICE_PER_MILLION = Decimal("500")
MAX_SINGLE_STEP_RATIO = Decimal("5")
QUANT = Decimal("0.000001")

# Curated mainstream OpenRouter model IDs -> normalized FreeToken platform slug.
CURATED_MODELS: dict[str, str] = {
    "openai/gpt-4o": "openai",
    "openai/gpt-4o-mini": "openai",
    "openai/gpt-4.1": "openai",
    "openai/gpt-4.1-mini": "openai",
    "openai/gpt-5": "openai",
    "openai/gpt-5-mini": "openai",
    "openai/o3-mini": "openai",
    "anthropic/claude-sonnet-4": "anthropic",
    "anthropic/claude-3.7-sonnet": "anthropic",
    "anthropic/claude-3.5-haiku": "anthropic",
    "google/gemini-2.5-pro": "google-ai-studio",
    "google/gemini-2.5-flash": "google-ai-studio",
    "google/gemini-2.0-flash-001": "google-ai-studio",
    "deepseek/deepseek-chat": "deepseek",
    "deepseek/deepseek-r1": "deepseek",
    "qwen/qwen-2.5-72b-instruct": "aliyun-bailian",
    "qwen/qwen3-235b-a22b": "aliyun-bailian",
    "qwen/qwen3-32b": "aliyun-bailian",
    "z-ai/glm-4.5": "zhipu-ai",
    "moonshotai/kimi-k2": "moonshot-kimi",
    "meta-llama/llama-3.3-70b-instruct": "meta-llama",
    "meta-llama/llama-4-maverick": "meta-llama",
    "mistralai/mistral-large-2411": "mistral-ai",
    "mistralai/mistral-small-3.1-24b-instruct": "mistral-ai",
    "x-ai/grok-3": "xai-grok",
    "x-ai/grok-3-mini": "xai-grok",
}


def shanghai_today() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")


def _parse_per_million(raw: object) -> Decimal | None:
    if raw is None or raw == "":
        return None
    try:
        per_token = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return None
    if not per_token.is_finite() or per_token < 0:
        return None
    per_m = (per_token * Decimal("1000000")).quantize(QUANT, rounding=ROUND_HALF_UP)
    if per_m > MAX_PRICE_PER_MILLION:
        return None
    return per_m


def _format_decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    normalized = format(value.normalize(), "f")
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")
    return normalized or "0"


def _bump_version(current_version: str, today: str) -> str:
    if current_version.startswith(f"{today}."):
        try:
            seq = int(current_version.split(".", 1)[1]) + 1
            return f"{today}.{seq}"
        except ValueError:
            pass
    return f"{today}.1"


def _within_anomaly_guardrail(old_val: str | None, new_val: Decimal) -> bool:
    if old_val is None:
        return True
    try:
        old_d = Decimal(str(old_val))
    except (InvalidOperation, ValueError):
        return True
    if old_d <= 0 or new_val <= 0:
        return True
    ratio = new_val / old_d if new_val >= old_d else old_d / new_val
    return ratio <= MAX_SINGLE_STEP_RATIO


def build_synced_pricebook(
    existing_book: dict,
    openrouter_payload: dict,
    *,
    today: str | None = None,
    force: bool = False,
) -> tuple[dict, dict]:
    """Merge validated OpenRouter pricing records into existing pricebook."""
    checked_at = today or shanghai_today()
    raw_models = openrouter_payload.get("data")
    if not isinstance(raw_models, list):
        raise ValueError("OpenRouter payload missing 'data' list")

    by_id = {
        str(m.get("id")): m
        for m in raw_models
        if isinstance(m, dict) and isinstance(m.get("id"), str)
    }

    existing_records = existing_book.get("records") if isinstance(existing_book.get("records"), list) else []
    existing_by_key = {
        f"{r['platform']}:{r['model']}": r
        for r in existing_records
        if isinstance(r, dict) and r.get("platform") and r.get("model")
    }

    # Preserve all hand-verified non-OpenRouter records untouched (e.g. official peak/offpeak).
    merged: dict[str, dict] = {}
    for key, rec in existing_by_key.items():
        if rec.get("source") != OPENROUTER_MODELS_URL:
            merged[key] = rec

    added = 0
    updated = 0
    skipped_anomaly = 0

    for or_id, platform in CURATED_MODELS.items():
        item = by_id.get(or_id)
        if not item:
            continue
        pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else {}
        inp = _parse_per_million(pricing.get("prompt"))
        out = _parse_per_million(pricing.get("completion"))
        if inp is None or out is None or inp <= 0 or out <= 0:
            continue

        cached = _parse_per_million(pricing.get("input_cache_read"))
        if cached is not None and cached > inp:
            cached = None

        model_name = or_id.split("/", 1)[1] if "/" in or_id else or_id
        key = f"{platform}:{model_name}"
        if key in merged:
            # Never clobber an official hand-verified record with aggregator pricing.
            continue

        prev = existing_by_key.get(key)
        if prev and not force:
            prev_peak = prev.get("peak") if isinstance(prev.get("peak"), dict) else {}
            if not (
                _within_anomaly_guardrail(prev_peak.get("input"), inp)
                and _within_anomaly_guardrail(prev_peak.get("output"), out)
            ):
                merged[key] = prev
                skipped_anomaly += 1
                continue

        rates = {
            "input": _format_decimal(inp),
            "cached": _format_decimal(cached),
            "output": _format_decimal(out),
        }
        record = {
            "platform": platform,
            "model": model_name,
            "revision": str(item.get("name") or or_id)[:120],
            "currency": "USD",
            "source": OPENROUTER_MODELS_URL,
            "checked_at": checked_at,
            "evidence": "documented",
            "peak": dict(rates),
            "offpeak": dict(rates),
        }
        merged[key] = record
        if prev:
            if prev.get("peak") != record["peak"] or prev.get("offpeak") != record["offpeak"]:
                updated += 1
        else:
            added += 1

    ordered_records = [merged[k] for k in sorted(merged.keys())]
    changed = (
        len(ordered_records) != len(existing_records)
        or any(
            {k: v for k, v in a.items() if k != "checked_at"}
            != {k: v for k, v in b.items() if k != "checked_at"}
            for a, b in zip(ordered_records, existing_records)
        )
    )
    version = (
        _bump_version(str(existing_book.get("version") or ""), checked_at)
        if changed
        else str(existing_book.get("version") or f"{checked_at}.1")
    )
    new_book = {
        "version": version,
        "unit": "per_million_tokens",
        "records": ordered_records,
    }
    stats = {
        "total": len(ordered_records),
        "added": added,
        "updated": updated,
        "skipped_anomaly": skipped_anomaly,
        "changed": changed,
        "version": version,
    }
    return new_book, stats


def fetch_openrouter_models() -> dict:
    sys.path.insert(0, str(ROOT / "scripts"))
    from safe_http import pinned_public_https_request

    resp = pinned_public_https_request(
        OPENROUTER_MODELS_URL,
        headers={"User-Agent": "FreeTokenPriceSync/1.0", "Accept": "application/json"},
        connect_timeout=10,
        read_timeout=30,
        max_response_bytes=2 * 1024 * 1024,
        allowed_content_types=("application/json",),
    )
    if resp.status != 200:
        raise RuntimeError(f"OpenRouter models API returned HTTP {resp.status}")
    return json.loads(resp.body.decode("utf-8"))


def write_pricebook_copies(book: dict) -> None:
    rendered = json.dumps(book, ensure_ascii=False, indent=2) + "\n"
    for target in (PRIMARY_PRICEBOOK, STUDIO_PRICEBOOK):
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(rendered, encoding="utf-8")
        tmp.replace(target)


def main() -> int:
    parser = argparse.ArgumentParser(description="Tier 0 deterministic OpenRouter pricebook sync")
    parser.add_argument("--input-json", type=Path, help="Optional local OpenRouter JSON fixture")
    parser.add_argument("--dry-run", action="store_true", help="Compute sync without writing files")
    parser.add_argument("--force", action="store_true", help="Bypass single-step price anomaly guardrail")
    args = parser.parse_args()

    existing = json.loads(PRIMARY_PRICEBOOK.read_text(encoding="utf-8"))
    payload = (
        json.loads(args.input_json.read_text(encoding="utf-8"))
        if args.input_json
        else fetch_openrouter_models()
    )
    new_book, stats = build_synced_pricebook(existing, payload, force=args.force)
    if not args.dry_run and stats["changed"]:
        write_pricebook_copies(new_book)
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
