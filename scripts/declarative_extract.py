#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Declarative-first extraction layer (zero-Token deterministic rules before LLM fallback).

Supports `json_path` and `regex` rules with pluggable field transforms. When a
rule fails to match (e.g. upstream page layout drifted), returns `(None, reason)`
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


def _apply_transform(value: Any, transform: str | None) -> Any:
    if transform is None or value is None:
        return value
    if transform == "strip":
        return str(value).strip()
    if transform == "int":
        return int(str(value).strip())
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


def load_rules(path: Path | None = None) -> dict[str, dict]:
    target = path or DEFAULT_RULES_PATH
    if not target.is_file():
        return {}
    loaded = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    rules = loaded.get("rules") if isinstance(loaded, dict) else {}
    return rules if isinstance(rules, dict) else {}


def apply_rule(rule: dict, content: str) -> tuple[dict[str, Any] | None, str]:
    """Apply one declarative rule to raw text/JSON content.

    Returns `(extracted_fields, "matched")` on success, or `(None, reason)` when
    the rule did not match and should fall back to LLM extraction.
    """
    if not isinstance(rule, dict):
        return None, "invalid_rule"
    rtype = rule.get("type")
    fields = rule.get("fields")
    if not isinstance(fields, dict) or not fields:
        return None, "no_fields"

    extracted: dict[str, Any] = {}
    if rtype == "json_path":
        try:
            payload = json.loads(content)
        except Exception:
            return None, "invalid_json"
        for name, spec in fields.items():
            raw = _resolve_json_path(payload, str(spec.get("path") or ""))
            val = _apply_transform(raw, spec.get("transform"))
            if val is None:
                return None, f"missing_field:{name}"
            extracted[name] = val
        return extracted, "matched"

    if rtype == "regex":
        for name, spec in fields.items():
            pattern = spec.get("pattern")
            if not pattern:
                return None, f"missing_pattern:{name}"
            match = re.search(str(pattern), content or "", re.IGNORECASE | re.MULTILINE)
            if not match:
                return None, f"regex_miss:{name}"
            group = int(spec.get("group", 1))
            val = _apply_transform(match.group(group), spec.get("transform"))
            if val is None or val == "":
                return None, f"empty_match:{name}"
            extracted[name] = val
        return extracted, "matched"

    return None, f"unsupported_rule_type:{rtype}"
