#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tier 0 deterministic promoter for verified live capability probe candidates.

A capability probe candidate qualifies for Tier 0 auto-promotion ONLY when:
- candidate_type == "capability_probe"
- decision == "promote_live"
- protocol_valid is True
- observed_status_code == 200

Promotion delegates to `review_candidates.approve_candidate()` so all schema,
hash, config-hash, compile, and rollback invariants remain strictly enforced.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import review_candidates  # noqa: E402


def eligible_live_probe_ids(candidates_dir: Path | None = None) -> list[str]:
    directory = candidates_dir or review_candidates.CANDIDATES_DIR
    eligible: list[str] = []
    if not directory.exists():
        return eligible
    for path in sorted(directory.glob("probe-*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if (
            isinstance(data, dict)
            and data.get("candidate_type") == "capability_probe"
            and data.get("decision") == "promote_live"
            and data.get("protocol_valid") is True
            and data.get("observed_status_code") == 200
        ):
            eligible.append(path.stem)
    return eligible


def main() -> int:
    parser = argparse.ArgumentParser(description="Promote eligible Tier 0 live probe candidates")
    parser.add_argument("--dry-run", action="store_true", help="List eligible probe IDs without applying")
    args = parser.parse_args()

    ids = eligible_live_probe_ids()
    if args.dry_run:
        print(json.dumps({"eligible": ids, "promoted": []}, ensure_ascii=False))
        return 0

    promoted: list[str] = []
    failed: list[str] = []
    for cid in ids:
        if review_candidates.approve_candidate(cid):
            promoted.append(cid)
        else:
            failed.append(cid)
    print(json.dumps({"eligible": ids, "promoted": promoted, "failed": failed}, ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
