#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tier 1 guarded autonomy primitives: evidence grounding, quorum, circuit breaker,
stale aging detection, and structured verification normalization.
"""

from __future__ import annotations

import json
import re
from typing import Any

TOP_PLATFORMS: frozenset[str] = frozenset({
    "deepseek",
    "google-ai-studio",
    "groq",
    "openrouter",
    "siliconflow",
    "aliyun-bailian",
    "moonshot-kimi",
    "zhipu-ai",
    "volcengine",
    "baidu-qianfan",
    "tencent-hunyuan",
    "github-models",
    "cloudflare-workers-ai",
    "mistral-ai",
    "huggingface-inference",
})

MIN_QUOTE_CHARS = 8
DEFAULT_MAX_BATCH = 5
DEFAULT_STALE_DAYS = 7


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


def verify_evidence_grounding(source_text: str, quotes: list[str] | tuple[str, ...]) -> tuple[bool, list[str]]:
    """Verify every LLM-cited evidence quote is an actual substring of source_text."""
    if not quotes:
        return False, ["no_evidence_quotes"]
    haystack = _norm_ws(source_text)
    if not haystack:
        return False, ["empty_source_text"]

    failures: list[str] = []
    for idx, q in enumerate(quotes):
        needle = _norm_ws(str(q or ""))
        if len(needle) < MIN_QUOTE_CHARS:
            failures.append(f"quote_{idx}_too_short")
        elif needle not in haystack:
            failures.append(f"quote_{idx}_not_in_source")
    return not failures, failures


def _is_zero_or_null_quota(quota: Any) -> bool:
    if not isinstance(quota, dict):
        return True
    amount = quota.get("amount")
    return amount is None or str(amount).strip() in ("", "0", "无免费额度")


def classify_update_tier(
    entry: dict,
    proposed: dict,
    *,
    top_platforms: frozenset[str] = TOP_PLATFORMS,
) -> tuple[str, str]:
    """Classify a platform update into `tier1_guarded` or `tier2_manual`."""
    slug = str(entry.get("slug") or "")
    if proposed.get("status") == "expired" or proposed.get("deleted") is True:
        return "tier2_manual", "status_expired_or_deleted"

    current_quota = entry.get("free_quota")
    proposed_quota = proposed.get("free_quota")
    had_real_quota = not _is_zero_or_null_quota(current_quota)
    becomes_zero = _is_zero_or_null_quota(proposed_quota)

    if had_real_quota and becomes_zero:
        if slug in top_platforms:
            return "tier2_manual", "top_platform_quota_zeroed"
        if isinstance(proposed_quota, dict) and all(
            proposed_quota.get(k) is None for k in ("amount", "unit", "type")
        ):
            return "tier2_manual", "null_wipe_of_real_quota"

    return "tier1_guarded", "eligible_for_guarded_automerge"


def has_quorum(observations: list[dict], min_agree: int = 2) -> bool:
    """Require at least `min_agree` observations agreeing on normalized free_quota."""
    if len(observations) < min_agree:
        return False
    counts: dict[str, int] = {}
    for obs in observations:
        key = json.dumps(obs.get("free_quota"), ensure_ascii=False, sort_keys=True, default=str)
        counts[key] = counts.get(key, 0) + 1
        if counts[key] >= min_agree:
            return True
    return False


def apply_circuit_breaker(candidates: list[Any], max_batch: int = DEFAULT_MAX_BATCH) -> dict:
    """Trip the circuit breaker if a single run attempts to mutate too many platforms."""
    if len(candidates) > max_batch:
        return {
            "tripped": True,
            "reason": f"batch_size_{len(candidates)}_exceeds_limit_{max_batch}",
            "approved": [],
            "held": list(candidates),
        }
    return {
        "tripped": False,
        "reason": "within_limit",
        "approved": list(candidates),
        "held": [],
    }


def find_stale_platforms(failure_days_by_slug: dict[str, int], threshold_days: int = DEFAULT_STALE_DAYS) -> list[str]:
    """Return sorted platform slugs whose sources failed continuously for >= threshold_days."""
    return sorted(
        slug for slug, days in failure_days_by_slug.items()
        if isinstance(days, int) and days >= threshold_days
    )


def normalize_verification(raw: str | None) -> dict[str, Any]:
    """Normalize legacy free-text `verification` strings into structured attributes."""
    text = (raw or "").strip()
    lower = text.lower()
    if not text:
        return {
            "auth_methods": [],
            "requires_phone": None,
            "requires_card": None,
            "requires_kyc": None,
        }

    methods: list[str] = []
    if "无需注册" in text or "免注册" in text:
        methods.append("none")
    if "邮箱" in text or "email" in lower:
        methods.append("email")
    if "github" in lower:
        methods.append("github")
    if "google" in lower:
        methods.append("google")
    if "手机" in text:
        methods.append("phone")
    if "钱包" in text:
        methods.append("wallet")
    if any(k in text for k in ("阿里云", "腾讯云", "百度", "火山引擎", "魔搭", "淘宝", "讯飞")):
        methods.append("vendor_account")

    requires_phone = True if "手机" in text else (False if "无需注册" in text else None)
    requires_card = True if ("绑卡" in text or "绑定卡" in text) else (False if "无需注册" in text else None)
    requires_kyc = True if "实名" in text else (False if "无需注册" in text else None)

    return {
        "auth_methods": sorted(set(methods)),
        "requires_phone": requires_phone,
        "requires_card": requires_card,
        "requires_kyc": requires_kyc,
    }
