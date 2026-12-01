# -*- coding: utf-8 -*-
"""Conservative Auto-Heal engine with strict blast-radius caps and circuit breakers.

Permitted low-risk automated heal actions:
1. Cancel zombie workflow runs stuck in `in_progress` / `queued` >= 45 minutes
   (never cancels `waiting` / `action_required` human approval gates).
   Circuit breaker: >= 2 auto-cancels for the same workflow within 24h stops
   auto-healing and sends a P0 red Feishu alert.
2. Auto-merge green orphan `auto/*` PRs open >= 30 minutes whose check runs
   have all completed cleanly (`success` / `skipped` / `neutral`, >= 1 success),
   capped at 3 merges per run.

Global kill switch: set AUTO_HEAL_ENABLED=off (or 0/false) to disable all writes.
"""
from __future__ import annotations

import json
import os
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from .check_status import default_repo, github_json, stamp
from .fleet_monitor import FLEET_WORKFLOWS, ZOMBIE_RUN_SECONDS, _fleet_card

HEAL_STATE_KEY = "auto_heal"
ORPHAN_PR_HEAL_SECONDS = 30 * 60
CIRCUIT_BREAKER_WINDOW_SECONDS = 24 * 3600
CIRCUIT_BREAKER_MAX_CANCELS = 2
MAX_PR_MERGES_PER_RUN = 3
_GREEN_CONCLUSIONS = {"success", "skipped", "neutral"}


def auto_heal_enabled() -> bool:
    raw = os.environ.get("AUTO_HEAL_ENABLED", "on").strip().lower()
    if raw in {"off", "0", "false", "no"}:
        return False
    return True


def _github_write(url: str, *, method: str, token: str, payload: dict | None = None, opener=None) -> tuple[int, dict]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "FreeToken-AutoHeal/1",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = Request(url, data=data, headers=headers, method=method)
    open_fn = opener or urlopen
    try:
        with open_fn(req, timeout=20) as resp:
            status = getattr(resp, "status", None) or resp.getcode() or 200
            raw = resp.read(65536)
    except HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read(65536)
        except Exception:
            raw = b""
    body = {}
    if raw:
        try:
            parsed = json.loads(raw.decode("utf-8", "replace"))
            if isinstance(parsed, dict):
                body = parsed
        except ValueError:
            body = {}
    return status, body


def _heal_book(state: dict) -> dict:
    book = state["history"].get(HEAL_STATE_KEY)
    if not isinstance(book, dict):
        book = {}
        state["history"][HEAL_STATE_KEY] = book
    if not isinstance(book.get("cancels"), dict):
        book["cancels"] = {}
    if not isinstance(book.get("tripped"), dict):
        book["tripped"] = {}
    return book


def _all_checks_green(repo_name: str, head_sha: str, *, token: str, opener=None) -> bool:
    if not head_sha:
        return False
    try:
        payload = github_json(
            f"https://api.github.com/repos/{repo_name}/commits/{head_sha}/check-runs?per_page=50",
            token=token,
            opener=opener,
        )
    except Exception:
        return False
    runs = payload.get("check_runs") if isinstance(payload, dict) else None
    if not isinstance(runs, list) or not runs:
        return False
    has_success = False
    for check in runs:
        if not isinstance(check, dict):
            return False
        if check.get("status") != "completed":
            return False
        conclusion = check.get("conclusion")
        if conclusion not in _GREEN_CONCLUSIONS:
            return False
        if conclusion == "success":
            has_success = True
    return has_success


def heal_zombie_runs(
    repo_name: str,
    store,
    *,
    token: str,
    now: float,
    opener=None,
) -> tuple[list[str], list[str]]:
    """Cancel stuck in_progress/queued runs >= 45m, subject to 24h circuit breaker.

    Returns (healed_descriptions, breaker_trip_descriptions).
    """
    healed: list[str] = []
    trips: list[str] = []

    for workflow in FLEET_WORKFLOWS:
        try:
            payload = github_json(
                f"https://api.github.com/repos/{repo_name}/actions/workflows/{workflow}/runs?per_page=10",
                token=token,
                opener=opener,
            )
        except Exception:
            continue
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        if not isinstance(runs, list):
            continue

        for run in runs:
            if not isinstance(run, dict):
                continue
            # Deliberately exclude waiting / action_required (human approval gates).
            if run.get("status") not in ("in_progress", "queued"):
                continue
            try:
                created_ts = stamp(run.get("created_at"))
            except (TypeError, ValueError):
                continue
            age = now - created_ts
            if age < ZOMBIE_RUN_SECONDS:
                continue
            run_id = run.get("id")
            if not run_id:
                continue

            def _check_breaker(state):
                book = _heal_book(state)
                recent = [
                    float(ts)
                    for ts in (book["cancels"].get(workflow) or [])
                    if now - float(ts) < CIRCUIT_BREAKER_WINDOW_SECONDS
                ]
                book["cancels"][workflow] = recent
                if len(recent) >= CIRCUIT_BREAKER_MAX_CANCELS:
                    last_trip = float(book["tripped"].get(workflow) or 0.0)
                    if now - last_trip >= CIRCUIT_BREAKER_WINDOW_SECONDS:
                        book["tripped"][workflow] = now
                        return "trip_alert"
                    return "trip_silent"
                return "allow"

            decision = store.update(_check_breaker)
            if decision == "trip_alert":
                trips.append(
                    f"`{workflow}` 24h 内已连续自动取消 ≥{CIRCUIT_BREAKER_MAX_CANCELS} 次，触发自愈熔断（运行 #{run_id} 已卡 {int(age // 60)} 分钟，请人工排查）"
                )
                continue
            if decision == "trip_silent":
                continue

            status, _ = _github_write(
                f"https://api.github.com/repos/{repo_name}/actions/runs/{run_id}/cancel",
                method="POST",
                token=token,
                opener=opener,
            )
            if status in (200, 202, 204):
                def _record_cancel(state):
                    book = _heal_book(state)
                    recent = [
                        float(ts)
                        for ts in (book["cancels"].get(workflow) or [])
                        if now - float(ts) < CIRCUIT_BREAKER_WINDOW_SECONDS
                    ]
                    recent.append(now)
                    book["cancels"][workflow] = recent
                    return None

                store.update(_record_cancel)
                healed.append(f"已取消僵尸运行 `{workflow}` #{run_id}（卡在 `{run.get('status')}` {int(age // 60)} 分钟）")
            else:
                trips.append(f"取消僵尸运行 `{workflow}` #{run_id} 失败（HTTP {status}）")

    return healed, trips


def heal_orphan_prs(
    repo_name: str,
    *,
    token: str,
    now: float,
    opener=None,
) -> tuple[list[str], list[str]]:
    """Auto-merge up to MAX_PR_MERGES_PER_RUN green orphan auto/* PRs open >= 30m."""
    healed: list[str] = []
    errors: list[str] = []

    try:
        prs = github_json(
            f"https://api.github.com/repos/{repo_name}/pulls?state=open&per_page=30",
            token=token,
            opener=opener,
        )
    except Exception:
        return healed, errors
    if not isinstance(prs, list):
        return healed, errors

    merged_count = 0
    for pr in prs:
        if merged_count >= MAX_PR_MERGES_PER_RUN:
            break
        if not isinstance(pr, dict) or pr.get("draft"):
            continue
        head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
        head_ref = str(head.get("ref") or "")
        head_sha = str(head.get("sha") or "")
        if not head_ref.startswith("auto/"):
            continue
        try:
            created_ts = stamp(pr.get("created_at"))
        except (TypeError, ValueError):
            continue
        if now - created_ts < ORPHAN_PR_HEAL_SECONDS:
            continue

        number = pr.get("number")
        if not number:
            continue

        # Fetch full PR detail to verify mergeable state
        try:
            detail = github_json(
                f"https://api.github.com/repos/{repo_name}/pulls/{number}",
                token=token,
                opener=opener,
            )
        except Exception:
            continue
        if not isinstance(detail, dict) or detail.get("mergeable") is not True:
            continue
        if not _all_checks_green(repo_name, head_sha, token=token, opener=opener):
            continue

        status, body = _github_write(
            f"https://api.github.com/repos/{repo_name}/pulls/{number}/merge",
            method="PUT",
            token=token,
            payload={"merge_method": "merge"},
            opener=opener,
        )
        if status in (200, 201):
            merged_count += 1
            # Best-effort branch cleanup
            _github_write(
                f"https://api.github.com/repos/{repo_name}/git/refs/heads/{quote(head_ref, safe='/')}",
                method="DELETE",
                token=token,
                opener=opener,
            )
            healed.append(f"已自动补合并 CI 全绿的孤儿 PR #{number}（`{head_ref}`）")
        else:
            msg = str(body.get("message") or f"HTTP {status}")[:120]
            errors.append(f"自动补合并孤儿 PR #{number}（`{head_ref}`）失败：{msg}")

    return healed, errors


def run_auto_heal(
    repo_name: str,
    store,
    send,
    *,
    token: str = "",
    now: float | None = None,
    opener=None,
    enabled: bool | None = None,
) -> dict:
    """Execute conservative auto-heal pass and emit audit/circuit-breaker Feishu cards."""
    if enabled is None:
        enabled = auto_heal_enabled()
    if not enabled:
        print("AUTO_HEAL off")
        return {"healed": [], "trips": []}

    now_ts = time.time() if now is None else float(now)
    repo = repo_name or default_repo()
    if not token:
        print("AUTO_HEAL skipped (missing token)")
        return {"healed": [], "trips": []}

    z_healed, z_trips = heal_zombie_runs(repo, store, token=token, now=now_ts, opener=opener)
    p_healed, p_errors = heal_orphan_prs(repo, token=token, now=now_ts, opener=opener)
    healed = z_healed + p_healed
    trips = z_trips + p_errors

    if healed:
        card = _fleet_card(
            f"🔧 FreeToken 保守自愈已执行（{len(healed)}）",
            "blue",
            [f"- {line}" for line in healed[:8]],
            f"https://github.com/{repo}/actions",
            "📋 查看 Actions 面板",
        )
        try:
            send(card)
        except Exception:
            pass
        print(f"AUTO_HEAL executed count={len(healed)}")

    if trips:
        card = _fleet_card(
            f"🚨 FreeToken 自愈熔断或失败（{len(trips)}）",
            "red",
            [f"- {line}" for line in trips[:8]] + ["\n> 已停止自动重试，请人工核查根因。"],
            f"https://github.com/{repo}/actions",
            "🔍 立即排查",
        )
        try:
            send(card)
        except Exception:
            pass
        print(f"AUTO_HEAL tripped count={len(trips)}")

    if not healed and not trips:
        print("AUTO_HEAL idle")

    return {"healed": healed, "trips": trips}
