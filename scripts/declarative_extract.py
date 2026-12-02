#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Declarative-first extraction layer (zero-Token deterministic rules before LLM fallback).

Supports `json_path` and `regex` rules with pluggable field transforms, URL-scoped
matching, substring evidence quote extraction, and `quota_mapping` construction.
When a rule fails to match (e.g. upstream page layout drifted), returns `(None, reason)`
so the caller cleanly falls back to guarded LLM extraction.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RULES_PATH = ROOT / "config" / "extraction-rules.yaml"
MIN_EVIDENCE_CHARS = 8


def _apply_transform(value: Any, transform: str | None) -> Any:
    if transform is None or value is None:
        return value
    if transform == "strip":
        return str(value).strip()
    if transform == "int":
        return int(str(value).strip())
    if transform == "comma_int":
        return int(str(value).replace(",", "").replace("_", "").strip())
    if transform == "float":
        return float(str(value).replace(",", "").strip())
    if transform == "list_len":
        return len(value) if isinstance(value, list) else None
    if transform == "lower":
        return str(value).strip().lower()
    raise ValueError(f"unsupported transform: {transform}")


def _resolve_json_path(payload: Any, path: str) -> Any:
    cur = payload
    for part in (path or "").split("."):
        if not part:
            continue
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def load_rules(path: Path | None = None) -> dict[str, Any]:
    target = path or DEFAULT_RULES_PATH
    if not target.is_file():
        return {}
    loaded = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    rules = loaded.get("rules") if isinstance(loaded, dict) else {}
    return rules if isinstance(rules, dict) else {}


def _url_matches(rule: dict, source_url: str | None) -> bool:
    if not source_url:
        return True
    allowed: list[str] = []
    single = rule.get("source_url")
    if isinstance(single, str) and single.strip():
        allowed.append(single.strip())
    many = rule.get("source_urls")
    if isinstance(many, list):
        allowed.extend(str(u).strip() for u in many if isinstance(u, str) and u.strip())
    if not allowed:
        return True
    norm_target = source_url.rstrip("/")
    return any(u.rstrip("/") == norm_target for u in allowed)


def find_rule(rules: dict[str, Any], slug: str, source_url: str | None = None) -> dict | None:
    """Return the matching rule dict for `(slug, source_url)`, or None."""
    entry = (rules or {}).get(slug)
    if isinstance(entry, dict):
        return entry if _url_matches(entry, source_url) else None
    if isinstance(entry, list):
        for candidate in entry:
            if isinstance(candidate, dict) and _url_matches(candidate, source_url):
                return candidate
    return None


def _expand_substring_quote(content: str, start: int, end: int) -> str:
    """Ensure a matched span is at least MIN_EVIDENCE_CHARS by taking its enclosing line/window."""
    snippet = content[start:end].strip()
    if len(snippet) >= MIN_EVIDENCE_CHARS:
        return snippet[:240]
    line_start = content.rfind("\n", 0, start)
    line_start = 0 if line_start == -1 else line_start + 1
    line_end = content.find("\n", end)
    line_end = len(content) if line_end == -1 else line_end
    line = content[line_start:line_end].strip()
    if len(line) >= MIN_EVIDENCE_CHARS:
        return line[:240]
    win_start = max(0, start - 32)
    win_end = min(len(content), end + 64)
    return content[win_start:win_end].strip()[:240]


def apply_rule_with_evidence(rule: dict, content: str) -> tuple[dict[str, Any] | None, list[str], str]:
    """Apply one declarative rule and collect exact substring evidence quotes."""
    if not isinstance(rule, dict):
        return None, [], "invalid_rule"
    rtype = rule.get("type")
    fields = rule.get("fields")
    if not isinstance(fields, dict) or not fields:
        return None, [], "no_fields"

    extracted: dict[str, Any] = {}
    quotes: list[str] = []

    if rtype == "json_path":
        try:
            payload = json.loads(content)
        except Exception:
            return None, [], "invalid_json"
        for name, spec in fields.items():
            raw = _resolve_json_path(payload, str(spec.get("path") or ""))
            val = _apply_transform(raw, spec.get("transform"))
            if val is None:
                return None, [], f"missing_field:{name}"
            extracted[name] = val
            ev_pat = spec.get("evidence_pattern")
            if isinstance(ev_pat, str) and ev_pat:
                m = re.search(ev_pat, content or "")
                if m:
                    q = _expand_substring_quote(content, m.start(), m.end())
                    if len(q) >= MIN_EVIDENCE_CHARS and q not in quotes:
                        quotes.append(q)
        if not quotes and isinstance(content, str) and len(content.strip()) >= MIN_EVIDENCE_CHARS:
            # Deterministic substring anchor from the raw JSON payload itself.
            sample = content.strip()[:120]
            quotes.append(sample)
        return extracted, quotes, "matched"

    if rtype == "regex":
        text = content or ""
        for name, spec in fields.items():
            pattern = spec.get("pattern")
            if not pattern:
                return None, [], f"missing_pattern:{name}"
            match = re.search(str(pattern), text, re.IGNORECASE | re.MULTILINE)
            if not match:
                return None, [], f"regex_miss:{name}"
            group = int(spec.get("group", 1))
            val = _apply_transform(match.group(group), spec.get("transform"))
            if val is None or val == "":
                return None, [], f"empty_match:{name}"
            extracted[name] = val
            q = _expand_substring_quote(text, match.start(), match.end())
            if len(q) >= MIN_EVIDENCE_CHARS and q not in quotes:
                quotes.append(q)
        return extracted, quotes, "matched"

    return None, [], f"unsupported_rule_type:{rtype}"


def apply_rule(rule: dict, content: str) -> tuple[dict[str, Any] | None, str]:
    """Apply one declarative rule to raw text/JSON content.

    Returns `(extracted_fields, "matched")` on success, or `(None, reason)` when
    the rule did not match and should fall back to LLM extraction.
    """
    extracted, _, status = apply_rule_with_evidence(rule, content)
    return extracted, status


def _render_mapping_value(spec: Any, fields: dict[str, Any]) -> Any:
    if isinstance(spec, str) and spec.startswith("$"):
        ref = spec[1:]
        return fields.get(ref)
    if isinstance(spec, str):
        try:
            return spec.format(**fields)
        except KeyError:
            return spec
    if isinstance(spec, list):
        out = []
        for item in spec:
            rendered = _render_mapping_value(item, fields)
            if rendered is not None and str(rendered).strip():
                out.append(str(rendered).strip())
        return out
    return spec


def build_proposed_from_rule(
    rule: dict,
    content: str,
    *,
    fallback_intro: str = "",
) -> tuple[dict[str, Any] | None, list[str], str]:
    """Run declarative rule and map matched fields into `extract.py` proposed schema."""
    mapping = rule.get("quota_mapping")
    if not isinstance(mapping, dict):
        return None, [], "no_quota_mapping"

    fields, quotes, status = apply_rule_with_evidence(rule, content)
    if fields is None:
        return None, [], status

    amount = _render_mapping_value(mapping.get("amount"), fields)
    unit = _render_mapping_value(mapping.get("unit"), fields)
    qtype = _render_mapping_value(mapping.get("type"), fields)
    conditions = _render_mapping_value(mapping.get("conditions", []), fields)
    intro_raw = _render_mapping_value(mapping.get("intro"), fields)
    intro = str(intro_raw or fallback_intro or "").strip()[:200]
    if not intro:
        return None, [], "missing_intro"

    proposed: dict[str, Any] = {
        "free_quota": {
            "amount": amount,
            "unit": str(unit)[:40] if unit is not None else None,
            "type": qtype,
            "conditions": conditions if isinstance(conditions, list) else [],
        },
        "intro": intro,
    }
    if quotes:
        proposed["evidence_quotes"] = quotes[:5]
    return proposed, quotes[:5], "matched"
