#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tier 1 guarded promoter for verified low-risk platform_update candidates.

A `platform_update` candidate qualifies for Tier 1 auto-promotion ONLY when:
1. `candidate_type == "platform_update"` and `status == "pending_review"`
2. `platform_hash` matches canonical `data/platforms/<slug>.yaml`
3. `tier1_autonomy.classify_update_tier(entry, proposed)` == `"tier1_guarded"`
   (blocks deletions, `expired`, top-15 quota zeroing, and null-wipes)
4. `evidence_grounded is True` with at least one >=8-char quote
5. Extracted deterministically (`declarative_rule`), OR renews an unchanged canonical
   quota, OR meets `tier1_autonomy.has_quorum(..., min_agree=2)` across independent
   observations
6. Batch size passes `tier1_autonomy.apply_circuit_breaker(..., max_batch=5)`

Promotion delegates to `review_candidates.approve_candidate()` so all schema,
hash, compile, build, and rollback invariants remain strictly enforced.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts import review_candidates, tier1_autonomy  # noqa: E402


def _quota_core(quota: Any) -> dict[str, Any]:
    if not isinstance(quota, dict):
        return {}
    return {
        "amount": quota.get("amount"),
        "unit": quota.get("unit"),
        "type": quota.get("type"),
    }


def _collect_agreeing_observations(
    slug: str,
    candidate_stem: str,
    proposed: dict,
    candidates_dir: Path,
    reviews_dir: Path,
) -> list[dict]:
    observations: list[dict] = [{"free_quota": _quota_core(proposed.get("free_quota"))}]
    seen_hashes: set[str] = set()

    for sibling in sorted(candidates_dir.glob(f"update-{slug}-*.yaml")):
        if sibling.stem == candidate_stem:
            continue
        try:
            doc = yaml.safe_load(sibling.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        if (
            isinstance(doc, dict)
            and doc.get("candidate_type") == "platform_update"
            and doc.get("platform_slug") == slug
            and doc.get("evidence_grounded") is True
            and isinstance(doc.get("proposed"), dict)
        ):
            sh = str(doc.get("source_hash") or sibling.stem)
            if sh not in seen_hashes:
                seen_hashes.add(sh)
                observations.append({"free_quota": _quota_core(doc["proposed"].get("free_quota"))})

    if reviews_dir.exists():
        for rev in sorted(reviews_dir.glob(f"update-{slug}-*-approved.yaml")):
            try:
                doc = yaml.safe_load(rev.read_text(encoding="utf-8")) or {}
            except Exception:
                continue
            if (
                isinstance(doc, dict)
                and doc.get("candidate_type") == "platform_update"
                and doc.get("platform_slug") == slug
                and isinstance(doc.get("proposed"), dict)
            ):
                sh = str(doc.get("source_hash") or rev.stem)
                if sh not in seen_hashes:
                    seen_hashes.add(sh)
                    observations.append({"free_quota": _quota_core(doc["proposed"].get("free_quota"))})

    return observations


def evaluate_tier1_candidates(
    candidates_dir: Path | None = None,
    platforms_dir: Path | None = None,
    reviews_dir: Path | None = None,
    *,
    max_batch: int = tier1_autonomy.DEFAULT_MAX_BATCH,
) -> dict[str, Any]:
    c_dir = candidates_dir or review_candidates.CANDIDATES_DIR
    p_dir = platforms_dir or review_candidates.PLATFORMS_DIR
    r_dir = reviews_dir or review_candidates.REVIEWS_DIR

    best_by_slug: dict[str, tuple[str, str]] = {}
    skipped: dict[str, str] = {}

    if not c_dir.exists():
        return {
            "eligible": [],
            "approved_for_run": [],
            "held_by_breaker": [],
            "circuit_breaker_tripped": False,
            "skipped": skipped,
        }

    for path in sorted(c_dir.glob("update-*.yaml")):
        cid = path.stem
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception:
            skipped[cid] = "invalid_yaml"
            continue
        if not isinstance(data, dict) or data.get("candidate_type") != "platform_update":
            skipped[cid] = "not_platform_update"
            continue
        if data.get("status") != "pending_review":
            skipped[cid] = "not_pending_review"
            continue

        slug = str(data.get("platform_slug") or "").strip()
        dest_yaml = p_dir / f"{slug}.yaml"
        if not slug or not dest_yaml.is_file():
            skipped[cid] = "missing_canonical_platform"
            continue

        canonical = yaml.safe_load(dest_yaml.read_text(encoding="utf-8")) or {}
        if not isinstance(canonical, dict) or canonical.get("status") == "expired":
            skipped[cid] = "canonical_expired_or_invalid"
            continue
        if review_candidates._platform_hash(canonical) != data.get("platform_hash"):
            skipped[cid] = "platform_hash_drifted"
            continue

        proposed = data.get("proposed")
        if not isinstance(proposed, dict):
            skipped[cid] = "missing_proposed"
            continue

        entry_with_slug = {**canonical, "slug": slug}
        tier, reason = tier1_autonomy.classify_update_tier(entry_with_slug, proposed)
        if tier != "tier1_guarded":
            skipped[cid] = f"escalated:{reason}"
            continue

        quotes = data.get("evidence_quotes")
        if data.get("evidence_grounded") is not True or not (
            isinstance(quotes, list)
            and any(isinstance(q, str) and len(q.strip()) >= tier1_autonomy.MIN_QUOTE_CHARS for q in quotes)
        ):
            skipped[cid] = "unverified_evidence_grounding"
            continue

        extractor = data.get("extractor") if isinstance(data.get("extractor"), dict) else {}
        is_declarative = extractor.get("type") == "declarative_rule"
        same_canonical_quota = _quota_core(canonical.get("free_quota")) == _quota_core(proposed.get("free_quota"))
        if not (is_declarative or same_canonical_quota):
            obs = _collect_agreeing_observations(slug, cid, proposed, c_dir, r_dir)
            if not tier1_autonomy.has_quorum(obs, min_agree=2):
                skipped[cid] = "awaiting_quorum"
                continue

        captured_at = str(data.get("captured_at") or "")
        prev = best_by_slug.get(slug)
        if prev is None or captured_at >= prev[0]:
            if prev is not None:
                skipped[prev[1]] = "superseded_same_slug"
            best_by_slug[slug] = (captured_at, cid)
        else:
            skipped[cid] = "superseded_same_slug"

    eligible = [best_by_slug[s][1] for s in sorted(best_by_slug)]
    breaker = tier1_autonomy.apply_circuit_breaker(eligible, max_batch=max_batch)
    return {
        "eligible": eligible,
        "approved_for_run": breaker["approved"],
        "held_by_breaker": breaker["held"],
        "circuit_breaker_tripped": breaker["tripped"],
        "circuit_breaker_reason": breaker["reason"],
        "skipped": skipped,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Promote eligible Tier 1 guarded platform_update candidates")
    parser.add_argument("--dry-run", action="store_true", help="Evaluate candidates without applying approvals")
    parser.add_argument("--max-batch", type=int, default=tier1_autonomy.DEFAULT_MAX_BATCH)
    args = parser.parse_args()

    plan = evaluate_tier1_candidates(max_batch=args.max_batch)
    if args.dry_run or plan["circuit_breaker_tripped"]:
        print(json.dumps({**plan, "promoted": [], "failed": []}, ensure_ascii=False))
        return 0

    promoted: list[str] = []
    failed: list[str] = []
    for cid in plan["approved_for_run"]:
        try:
            if review_candidates.approve_candidate(cid):
                promoted.append(cid)
            else:
                failed.append(cid)
        except Exception as exc:
            print(f"[ERROR] Tier 1 promotion failed for {cid}: {exc}", file=sys.stderr)
            failed.append(cid)

    print(json.dumps({**plan, "promoted": promoted, "failed": failed}, ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
