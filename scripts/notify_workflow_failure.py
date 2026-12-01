# -*- coding: utf-8 -*-
"""Unified GitHub Actions workflow failure/cancellation Feishu notifier.

Uses only Python standard library (via scripts/feishu_notifier.py) so it can
still deliver alerts even when dependency installation or setup-python fails.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.feishu_notifier import send_feishu_card  # noqa: E402


def build_failure_card(
    *,
    workflow: str,
    job: str,
    status: str,
    event: str,
    repo: str,
    run_id: str,
    run_attempt: str = "1",
    server_url: str = "https://github.com",
    reason: str = "",
) -> dict:
    """Build a red Feishu interactive card for a failed or cancelled workflow."""
    safe_workflow = (workflow or "unknown-workflow").strip()[:120]
    safe_job = (job or "unknown-job").strip()[:80]
    safe_status = (status or "failure").strip().lower()
    safe_event = (event or "unknown").strip()[:40]
    safe_repo = (repo or "kimhero110/freetoken").strip()
    safe_run_id = (run_id or "").strip()
    safe_attempt = (run_attempt or "1").strip()
    base = (server_url or "https://github.com").rstrip("/")
    run_url = f"{base}/{safe_repo}/actions/runs/{safe_run_id}" if safe_run_id else f"{base}/{safe_repo}/actions"

    status_label = "超时或被取消 (cancelled)" if safe_status == "cancelled" else f"执行失败 ({safe_status})"
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    lines = [
        f"**工作流**: `{safe_workflow}`",
        f"**任务 Job**: `{safe_job}`",
        f"**状态**: {status_label}",
        f"**触发方式**: `{safe_event}` · 第 {safe_attempt} 次尝试",
        f"**仓库**: `{safe_repo}`",
        f"**时间**: {now_utc}",
    ]
    if reason:
        lines.append(f"**摘要**: {reason.strip()[:300]}")

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "red",
                "title": {
                    "tag": "plain_text",
                    "content": f"🚨 FreeToken 自动化异常：{safe_workflow}",
                },
            },
            "elements": [
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": "\n".join(lines),
                    },
                },
                {
                    "tag": "action",
                    "actions": [
                        {
                            "tag": "button",
                            "text": {
                                "tag": "plain_text",
                                "content": "🔍 查看失败日志",
                            },
                            "type": "danger",
                            "url": run_url,
                        }
                    ],
                },
            ],
        },
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Send Feishu alert on GitHub Actions workflow failure.")
    parser.add_argument("--status", default=os.environ.get("JOB_STATUS", "failure"))
    parser.add_argument("--workflow", default=os.environ.get("GITHUB_WORKFLOW", ""))
    parser.add_argument("--job", default=os.environ.get("GITHUB_JOB", ""))
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", ""))
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "kimhero110/freetoken"))
    parser.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""))
    parser.add_argument("--run-attempt", default=os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
    parser.add_argument("--server-url", default=os.environ.get("GITHUB_SERVER_URL", "https://github.com"))
    parser.add_argument("--reason", default=os.environ.get("FAILURE_REASON", ""))
    args = parser.parse_args(argv)

    card = build_failure_card(
        workflow=args.workflow,
        job=args.job,
        status=args.status,
        event=args.event,
        repo=args.repo,
        run_id=args.run_id,
        run_attempt=args.run_attempt,
        server_url=args.server_url,
        reason=args.reason,
    )
    ok = send_feishu_card(card)
    if not ok:
        print("[WARN] Workflow failure alert was not delivered (webhook missing or API error).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
