# -*- coding: utf-8 -*-
"""CI static gate enforcing FreeToken workflow reliability invariants.

Fails non-zero if any workflow in .github/workflows/*.yml violates:
1. Every job explicitly sets `timeout-minutes` in [1, 60].
2. Every workflow declares `concurrency` with `group` and `cancel-in-progress`.
3. Every job mounts `./.github/actions/notify-failure` with `failure()` in `if`.
4. No workflow uses brittle bare `gh pr checks ... --watch` without `--auto`.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS_DIR = ROOT / ".github" / "workflows"


def lint_workflow_file(path: Path) -> list[str]:
    errors: list[str] = []
    text = path.read_text(encoding="utf-8")
    try:
        data = yaml.load(text, Loader=yaml.BaseLoader)
    except Exception as exc:
        return [f"{path.name}: invalid YAML ({exc})"]
    if not isinstance(data, dict):
        return [f"{path.name}: top-level YAML must be a mapping"]

    concurrency = data.get("concurrency")
    if not isinstance(concurrency, dict) or not concurrency.get("group") or "cancel-in-progress" not in concurrency:
        errors.append(f"{path.name}: missing concurrency.group or concurrency.cancel-in-progress")

    jobs = data.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        errors.append(f"{path.name}: no jobs defined")
        return errors

    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            errors.append(f"{path.name}:{job_name}: job must be a mapping")
            continue

        raw_timeout = job.get("timeout-minutes")
        if raw_timeout is None:
            errors.append(f"{path.name}:{job_name}: missing timeout-minutes")
        else:
            try:
                t_val = int(raw_timeout)
            except (TypeError, ValueError):
                errors.append(f"{path.name}:{job_name}: non-integer timeout-minutes={raw_timeout!r}")
            else:
                if not 1 <= t_val <= 60:
                    errors.append(f"{path.name}:{job_name}: timeout-minutes={t_val} out of allowed range [1, 60]")

        steps = job.get("steps") or []
        has_notify = False
        for step in steps:
            if not isinstance(step, dict):
                continue
            if step.get("uses") == "./.github/actions/notify-failure":
                cond = str(step.get("if") or "")
                if "failure()" in cond:
                    has_notify = True
            run_script = str(step.get("run") or "")
            if re.search(r"gh\s+pr\s+checks\b.*--watch", run_script) and "--auto" not in run_script:
                errors.append(
                    f"{path.name}:{job_name}: brittle `gh pr checks --watch` without `--auto` merge protection"
                )
        if not has_notify:
            errors.append(
                f"{path.name}:{job_name}: missing `./.github/actions/notify-failure` step with `failure()` condition"
            )

    return errors


def lint_directory(workflows_dir: Path = WORKFLOWS_DIR) -> list[str]:
    errors: list[str] = []
    files = sorted(workflows_dir.glob("*.yml")) + sorted(workflows_dir.glob("*.yaml"))
    if not files:
        return [f"{workflows_dir}: no workflow files found"]
    for wf in files:
        errors.extend(lint_workflow_file(wf))
    return errors


def main() -> int:
    errors = lint_directory()
    if errors:
        print("WORKFLOW LINT FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print("WORKFLOW LINT PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
