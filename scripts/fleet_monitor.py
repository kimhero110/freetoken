# -*- coding: utf-8 -*-
"""Full-fleet workflow, orphan PR, and external publisher health watchdog.

Complements check_external_monitor.py (which watches update.yml / ledger) by
covering ALL production workflows, stuck/zombie runs, stale auto/* orphan PRs,
and external /healthz probing of freetoken-wechat-publisher.

Alerts are deduplicated in automation-state (history.fleet_monitor_alerts):
- New P0 incidents send a red Feishu card once (with bounded retries).
- Previously alerted incidents that clear send a green recovery card.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .check_status import default_repo, github_json, stamp

FLEET_ALERT_KEY = "fleet_monitor_alerts"
FLEET_WORKFLOWS = (
    "publish.yml",
    "review-candidate.yml",
    "sync-pricebook.yml",
    "tier0-auto-promote.yml",
    "verify-unverified.yml",
    "probe-capabilities.yml",
    "auto-merge-articles.yml",
    "update.yml",
    "discover.yml",
)
# Workflows already paged by check_external_monitor.py for execution failures.
_LEGACY_EXECUTION_WORKFLOWS = {"update.yml"}

ZOMBIE_RUN_SECONDS = 45 * 60
ORPHAN_PR_SECONDS = 60 * 60
RECENT_FAILURE_WINDOW_SECONDS = 72 * 3600
PUBLISHER_HEARTBEAT_MAX_AGE_SECONDS = 15 * 60
_RETRY_SECONDS = 900
_MAX_ATTEMPTS = 4
_MAX_HEALTH_BYTES = 65536


def probe_publisher_health(url: str, *, opener=None, max_heartbeat_age: int = PUBLISHER_HEARTBEAT_MAX_AGE_SECONDS):
    """Probe publisher /healthz. Returns (ok: bool, immediate: bool, detail: str).

    `immediate=True` when the server explicitly responds 503 / ok=false (no
    hysteresis needed). Transient network errors set `immediate=False` so a
    2-observation streak prevents false pages on brief blips.
    """
    target = (url or "").strip()
    if not target:
        return True, False, "disabled"
    req = Request(
        target,
        headers={
            "Accept": "application/json",
            "User-Agent": "FreeToken-Fleet-Watchdog/1",
            "Cache-Control": "no-cache",
        },
    )
    open_fn = opener or urlopen
    status = 0
    raw = b""
    final_url = ""
    try:
        with open_fn(req, timeout=10) as resp:
            status = getattr(resp, "status", None) or resp.getcode() or 200
            geturl = getattr(resp, "geturl", None)
            final_url = str(geturl() or "") if callable(geturl) else ""
            raw = resp.read(_MAX_HEALTH_BYTES + 1)
    except HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read(_MAX_HEALTH_BYTES + 1)
        except Exception:
            raw = b""
    except Exception as exc:
        return False, False, f"publisher /healthz 不可达（{type(exc).__name__}）: {target}"

    if len(raw) > _MAX_HEALTH_BYTES:
        return False, False, f"publisher /healthz 响应过大: {target}"

    payload = None
    if raw:
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            payload = None

    if status == 401:
        return True, False, "auth_gated_401"

    if status == 200 and payload is None and final_url and final_url != target:
        from urllib.parse import urlsplit
        target_host = urlsplit(target).netloc.lower()
        final_parts = urlsplit(final_url)
        if final_parts.netloc.lower() != target_host and any(
            token in final_parts.path.lower() for token in ("/authorize", "/oauth2", "/login")
        ):
            return True, False, "auth_gated_redirect"

    if status != 200:
        reasons = payload.get("degraded_reasons") if isinstance(payload, dict) else None
        extra = f" ({', '.join(str(r) for r in reasons[:4])})" if isinstance(reasons, list) and reasons else ""
        return False, status == 503, f"publisher /healthz 返回 HTTP {status}{extra}: {target}"

    if not isinstance(payload, dict) or payload.get("ok") is not True:
        reasons = payload.get("degraded_reasons") if isinstance(payload, dict) else None
        extra = f" ({', '.join(str(r) for r in reasons[:4])})" if isinstance(reasons, list) and reasons else ""
        return False, True, f"publisher /healthz 报告不健康{extra}: {target}"

    problems = []
    for field, label in (
        ("writer_heartbeat_age_s", "写稿线程心跳"),
        ("monitor_heartbeat_age_s", "监控线程心跳"),
    ):
        age = payload.get(field)
        if isinstance(age, (int, float)) and not isinstance(age, bool) and age > max_heartbeat_age:
            problems.append(f"{label}超时 {int(age)}s")

    expected_bots = payload.get("bots_expected")
    alive_bots = payload.get("bots_alive")
    if (
        isinstance(expected_bots, int)
        and isinstance(alive_bots, int)
        and expected_bots > 0
        and alive_bots == 0
    ):
        problems.append(f"飞书机器人子进程全部离线 (0/{expected_bots})")

    if problems:
        return False, True, "publisher 内部健康降级：" + "；".join(problems)

    return True, False, "ok"


def collect_fleet_incidents(
    repo_name: str,
    *,
    token: str = "",
    now: float | None = None,
    opener=None,
    publisher_health_url: str = "",
) -> list[dict]:
    """Collect active fleet incidents across all workflows, orphan PRs, and publisher health."""
    now_ts = time.time() if now is None else float(now)
    incidents: list[dict] = []

    for workflow in FLEET_WORKFLOWS:
        url = f"https://api.github.com/repos/{repo_name}/actions/workflows/{workflow}/runs?per_page=10"
        try:
            payload = github_json(url, token=token, opener=opener)
        except Exception:
            continue
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        if not isinstance(runs, list):
            continue

        # 1. Stuck / zombie runs (in_progress / queued / waiting > 45m)
        for run in runs:
            if not isinstance(run, dict):
                continue
            status = run.get("status")
            if status not in ("in_progress", "queued", "waiting", "pending", "action_required"):
                continue
            try:
                created_ts = stamp(run.get("created_at"))
            except (TypeError, ValueError):
                continue
            age = now_ts - created_ts
            if age >= ZOMBIE_RUN_SECONDS:
                run_id = run.get("id", "unknown")
                run_url = run.get("html_url") or f"https://github.com/{repo_name}/actions/workflows/{workflow}"
                incidents.append(
                    {
                        "key": f"fleet:stuck:{workflow}:{run_id}",
                        "summary": f"{workflow} 运行 #{run_id} 处于 `{status}` 已持续 {int(age // 60)} 分钟",
                        "url": run_url,
                        "immediate": True,
                    }
                )

        # 2. Latest completed run failure on main (excluding update.yml handled by legacy monitor)
        if workflow not in _LEGACY_EXECUTION_WORKFLOWS:
            completed = [
                r
                for r in runs
                if isinstance(r, dict)
                and r.get("status") == "completed"
                and (r.get("head_branch") in (None, "", "main") or workflow == "auto-merge-articles.yml")
            ]
            if completed:
                try:
                    newest = max(completed, key=lambda r: stamp(r.get("created_at")))
                    newest_ts = stamp(newest.get("created_at"))
                except (TypeError, ValueError):
                    newest = None
                    newest_ts = 0.0
                if (
                    newest
                    and now_ts - newest_ts <= RECENT_FAILURE_WINDOW_SECONDS
                    and newest.get("conclusion") in ("failure", "timed_out", "startup_failure")
                ):
                    run_url = newest.get("html_url") or f"https://github.com/{repo_name}/actions/workflows/{workflow}"
                    incidents.append(
                        {
                            "key": f"fleet:failed:{workflow}",
                            "summary": f"{workflow} 最近一次运行结果异常：`{newest.get('conclusion')}`",
                            "url": run_url,
                            "immediate": True,
                        }
                    )

    # 3. Orphan auto/* PRs stuck open > 60m
    try:
        prs = github_json(
            f"https://api.github.com/repos/{repo_name}/pulls?state=open&per_page=30",
            token=token,
            opener=opener,
        )
    except Exception:
        prs = []
    if isinstance(prs, list):
        for pr in prs:
            if not isinstance(pr, dict):
                continue
            head_ref = ((pr.get("head") or {}).get("ref") or "") if isinstance(pr.get("head"), dict) else ""
            if not head_ref.startswith("auto/"):
                continue
            try:
                created_ts = stamp(pr.get("created_at"))
            except (TypeError, ValueError):
                continue
            age = now_ts - created_ts
            if age >= ORPHAN_PR_SECONDS:
                number = pr.get("number")
                title = (pr.get("title") or head_ref)[:80]
                pr_url = pr.get("html_url") or f"https://github.com/{repo_name}/pull/{number}"
                incidents.append(
                    {
                        "key": f"fleet:orphan_pr:{number}",
                        "summary": f"自动 PR #{number}（`{head_ref}`）滞留未合并已超 {int(age // 60)} 分钟：{title}",
                        "url": pr_url,
                        "immediate": True,
                    }
                )

    # 4. External publisher /healthz watchdog
    if publisher_health_url:
        ok, immediate, detail = probe_publisher_health(publisher_health_url, opener=opener)
        if not ok:
            incidents.append(
                {
                    "key": "fleet:publisher:health",
                    "summary": detail,
                    "url": publisher_health_url,
                    "immediate": immediate,
                }
            )

    return incidents


def _fleet_card(title: str, template: str, lines: list[str], action_url: str, action_label: str) -> dict:
    elements = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": "\n".join(lines)[:1500],
            },
        }
    ]
    if action_url:
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": action_label},
                        "type": "danger" if template == "red" else "primary",
                        "url": action_url,
                    }
                ],
            }
        )
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": template,
                "title": {"tag": "plain_text", "content": title},
            },
            "elements": elements,
        },
    }


def _fleet_book(state: dict) -> dict:
    book = state["history"].get(FLEET_ALERT_KEY)
    if not isinstance(book, dict):
        book = {}
        state["history"][FLEET_ALERT_KEY] = book
    if not isinstance(book.get("open"), dict):
        book["open"] = {}
    return book


def notify_fleet_incidents(store, incidents: list[dict], send, *, now: float | None = None, repo_name: str = "") -> int:
    """Send deduplicated P0 red cards for new fleet incidents and green recovery cards when cleared."""
    now_ts = time.time() if now is None else float(now)
    repo = repo_name or default_repo()
    by_key = {item["key"]: item for item in (incidents or []) if isinstance(item, dict) and item.get("key")}
    owner = uuid.uuid4().hex

    def reserve(state):
        book = _fleet_book(state)
        open_map = book["open"]
        recovered = []
        for key in list(open_map):
            if key not in by_key:
                prev = open_map.pop(key, None)
                if isinstance(prev, dict) and prev.get("accepted"):
                    recovered.append(
                        {
                            "key": key,
                            "summary": prev.get("summary") or key,
                            "duration_min": max(1, int((now_ts - float(prev.get("since", now_ts))) // 60)),
                        }
                    )

        due = []
        for key in sorted(by_key):
            item = by_key[key]
            record = open_map.get(key)
            if not isinstance(record, dict):
                record = {
                    "accepted": False,
                    "attempts": 0,
                    "next": now_ts,
                    "since": now_ts,
                    "streak": 0,
                    "event": uuid.uuid4().hex,
                }
                open_map[key] = record
            record["streak"] = int(record.get("streak", 0)) + 1
            record["summary"] = item.get("summary", key)[:240]
            record["url"] = item.get("url", "")
            # Non-immediate probes (e.g. transient network hiccup) require streak >= 2.
            if not item.get("immediate", True) and record["streak"] < 2:
                continue
            if record.get("accepted") or record.get("attempts", 0) >= _MAX_ATTEMPTS or record.get("next", 0) > now_ts:
                continue
            record.update(owner=owner, attempts=record.get("attempts", 0) + 1, next=now_ts + _RETRY_SECONDS)
            due.append(item)

        if not due and not recovered:
            return None
        return {"due": due, "recovered": recovered}

    claimed = store.update(reserve)
    if not claimed:
        print("FLEET_ALERT idle")
        return 0

    exit_code = 0
    due_items = claimed.get("due") or []
    recovered_items = claimed.get("recovered") or []

    if due_items:
        lines = [f"- **{item['key']}**: {item['summary']}" for item in due_items[:8]]
        if len(due_items) > 8:
            lines.append(f"- （其余 {len(due_items) - 8} 项未展开）")
        lines.append("\n> 同编号故障在恢复前不会重复刷屏，恢复后将自动发送绿色恢复卡片。")
        first_url = due_items[0].get("url") or f"https://github.com/{repo}/actions"
        card = _fleet_card(
            f"🚨 FreeToken 巡检发现新异常（{len(due_items)}）",
            "red",
            lines,
            first_url,
            "🔍 查看异常详情",
        )
        try:
            accepted = bool(send(card))
        except Exception:
            accepted = False

        def finish(state):
            book = state["history"].get(FLEET_ALERT_KEY)
            if not isinstance(book, dict) or not isinstance(book.get("open"), dict):
                return None
            for item in due_items:
                rec = book["open"].get(item["key"])
                if isinstance(rec, dict) and rec.get("owner") == owner:
                    rec["accepted"] = accepted
            return None

        store.update(finish)
        print("FLEET_ALERT sent" if accepted else "FLEET_ALERT retry")
        if not accepted:
            exit_code = 1

    if recovered_items:
        lines = [
            f"- **{item['key']}**: 已恢复（持续约 {item['duration_min']} 分钟）"
            for item in recovered_items[:8]
        ]
        if len(recovered_items) > 8:
            lines.append(f"- （其余 {len(recovered_items) - 8} 项已恢复）")
        card = _fleet_card(
            f"✅ FreeToken 巡检故障已恢复（{len(recovered_items)}）",
            "green",
            lines,
            f"https://github.com/{repo}/actions",
            "📋 查看 Actions 面板",
        )
        try:
            ok = bool(send(card))
        except Exception:
            ok = False
        print("FLEET_RECOVERY sent" if ok else "FLEET_RECOVERY failed")
        if not ok:
            exit_code = 1

    return exit_code
