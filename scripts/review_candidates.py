# -*- coding: utf-8 -*-
"""
FreeToken Candidate Platform Review & Decision Terminal
---------------------------------------------------------
- Review pending radar discoveries in data/candidates/
- One-click approve -> move to data/platforms -> recompile -> build
- Approval pushes to main; CI then triggers the verified production publish
  workflow, which announces the release after dual-node verification
- Rejections archive the candidate and record the reviewed source version
- Rejecting a candidate whose rejected archive already exists is idempotent:
  the same payload is removed as a duplicate, and a changed payload is archived
  beside the original record instead of raising. Rejecting an id whose pending
  file is already gone is the same no-op when a matching rejected archive exists.
"""

import sys
import os
import argparse
import hashlib
import json
import re
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
import requests
import yaml
import subprocess
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
CANDIDATES_DIR = ROOT / "data" / "candidates"
PLATFORMS_DIR = ROOT / "data" / "platforms"
CANDIDATES_DIR.mkdir(parents=True, exist_ok=True)
PLATFORMS_DIR.mkdir(parents=True, exist_ok=True)
HASHES_FILE = ROOT / ".cache" / "hashes.json"
REVIEWS_DIR = ROOT / "data" / "reviews"
LOCK_FILE = ROOT / ".cache" / "candidate-review.lock"
GENERATED_FILES = (
    ROOT / "data" / "platforms.json",
    ROOT / "site" / "src" / "data" / "platforms.json",
    ROOT / "site" / "public" / "sitemap.xml",
)
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
NO_FREE_QUOTA_AMOUNT = "无免费额度"
NO_FREE_QUOTA_TYPE = "无免费层"
NO_FREE_QUOTA_DETAILS = "官方页面当前未提供免费额度，按量计费。"
NO_FREE_QUOTA_DETAILS_EN = "No free quota currently offered (pay-as-you-go)."
CAPABILITY_PROBE_KEYS = {
    "candidate_type", "candidate_version", "platform_slug", "platform_hash", "operation_id",
    "tool", "promotion_target", "client", "client_version", "probe_config_hash",
    "endpoint_url", "endpoint_hash", "model", "observed_status_code", "latency_ms",
    "protocol_valid", "decision", "checked_at", "evidence_url", "review",
}

sys.path.append(str(ROOT / "scripts"))
try:
    from platform_schema import (
        DEFAULT_REVIEW_INTERVAL_DAYS,
        compute_next_review_at,
        validate_platform,
        validate_quota,
    )
    from probe_config import load_probe_config, probe_config_hash
    from safe_http import get_public_text
except ImportError:
    from scripts.platform_schema import (
        DEFAULT_REVIEW_INTERVAL_DAYS,
        compute_next_review_at,
        validate_platform,
        validate_quota,
    )
    from scripts.probe_config import load_probe_config, probe_config_hash
    from scripts.safe_http import get_public_text


@contextmanager
def _approval_lock():
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("a+b") as lock:
        lock.seek(0)
        if lock.read(1) == b"":
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            lock.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _source_hash(url: str) -> str:
    user_agent = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 FreeTokenBot/1.0"
    )
    body = get_public_text(url, headers={"User-Agent": user_agent}, timeout=20)
    soup = BeautifulSoup(body, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text(separator="\n", strip=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _platform_hash(platform: dict) -> str:
    canonical = json.dumps(platform, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _without_review(data: dict) -> dict:
    if not isinstance(data, dict):
        return {}
    return {key: value for key, value in data.items() if key != "review"}


def _canonical_payload(data: dict) -> str:
    """Stable identity of a candidate, ignoring who reviewed it and when."""
    return json.dumps(
        _without_review(data),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _payload_token(data: dict) -> str:
    return hashlib.sha256(_canonical_payload(data).encode("utf-8")).hexdigest()[:12]


def _same_payload(left: dict, right: dict) -> bool:
    return _canonical_payload(left) == _canonical_payload(right)


def _load_mapping(path: Path) -> dict:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def _approved_archive_path(stem: str) -> Path | None:
    """Review file that records a prior approval of this exact candidate id."""
    if not REVIEWS_DIR.exists():
        return None
    primary = (REVIEWS_DIR / f"{stem}-approved.yaml").resolve()
    if primary.parent != REVIEWS_DIR.resolve():
        raise ValueError("候选路径越界")
    return primary if primary.is_file() else None


def _rejected_archive_paths(stem: str) -> list[Path]:
    """Review files that record a rejection of this exact candidate id."""
    if not REVIEWS_DIR.exists():
        return []
    primary = REVIEWS_DIR / f"{stem}-rejected.yaml"
    paths = [primary] if primary.is_file() else []
    pattern = re.compile(rf"^{re.escape(stem)}-rejected-[a-f0-9]{{12}}(?:-\d+)?\.yaml$")
    for path in sorted(REVIEWS_DIR.glob(f"{stem}-rejected-*.yaml")):
        if path.is_file() and pattern.fullmatch(path.name):
            paths.append(path)
    return paths


def _matching_rejected_archive(stem: str, data: dict) -> Path | None:
    for path in _rejected_archive_paths(stem):
        if _same_payload(_load_mapping(path), data):
            return path
    return None


def _unique_rejected_destination(stem: str, data: dict) -> Path:
    token = _payload_token(data)
    path = REVIEWS_DIR / f"{stem}-rejected-{token}.yaml"
    if not path.exists() or _same_payload(_load_mapping(path), data):
        return path
    for index in range(2, 100):
        alternate = REVIEWS_DIR / f"{stem}-rejected-{token}-{index}.yaml"
        if not alternate.exists() or _same_payload(_load_mapping(alternate), data):
            return alternate
    raise ValueError(f"审核记录已存在: {stem}-rejected.yaml")


def _archive_candidate(target_file: Path, decision: str) -> str:
    """Move a reviewed candidate into data/reviews.

    Returns "archived" when a new review file is written, or "already_rejected"
    when an equivalent rejection already exists and the duplicate pending file
    was removed.

    Radar republishes a rejected discovery under the same filename. Raising here
    aborts the whole reject batch, which is how every October review run died
    on the first ``*-rejected.yaml``. An identical payload keeps the original
    audit record. A changed payload is stored beside it. An existing approval
    is still refused, so a repeat approve cannot overwrite that record.
    """
    REVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    destination = REVIEWS_DIR / f"{target_file.stem}-{decision}.yaml"
    if destination.exists():
        if decision != "rejected":
            raise ValueError(f"审核记录已存在: {destination.name}")
        incoming = _load_mapping(target_file)
        if _matching_rejected_archive(target_file.stem, incoming) is not None:
            target_file.unlink()
            return "already_rejected"
        destination = _unique_rejected_destination(target_file.stem, incoming)
        if destination.exists() and _same_payload(_load_mapping(destination), incoming):
            target_file.unlink()
            return "already_rejected"
    target_file.replace(destination)
    return "archived"


def _persist_candidate_data(target_file: Path, data: dict) -> None:
    temporary = target_file.with_suffix(target_file.suffix + ".tmp")
    if target_file.suffix == ".json":
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        temporary.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    temporary.replace(target_file)


def _mark_candidate_reviewed(target_file: Path, data: dict, decision: str) -> None:
    review = {
        "decision": decision,
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "reviewer": os.environ.get("GITHUB_ACTOR") or os.environ.get("USER") or os.environ.get("USERNAME") or "local-user",
    }
    # feishu 注解只是标注：权威身份永远是 github.actor（不可经 dispatch 输入伪造）
    approver_via = os.environ.get("FEISHU_APPROVER_VIA", "").strip()
    approver_id = os.environ.get("FEISHU_APPROVER_ID", "").strip()
    if approver_via and re.fullmatch(r"[\w-]{1,32}", approver_via):
        review["annotation_via"] = approver_via
        if approver_id and re.fullmatch(r"[\w-]{1,64}", approver_id):
            review["annotation_id"] = approver_id
    data["review"] = review
    _persist_candidate_data(target_file, data)


def list_candidates():
    candidates = sorted(CANDIDATES_DIR.glob("*.yaml")) + sorted(CANDIDATES_DIR.glob("*.json"))
    if not candidates:
        print("[INFO] 目前没有待审候选源 (No pending candidates in data/candidates/).")
        return []

    print("\n" + "=" * 60)
    print(f"📋 【待审候选列表】 共 {len(candidates)} 条待决策候选")
    print("=" * 60)
    data_list = []
    for f in candidates:
        try:
            if f.suffix == ".yaml":
                d = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
            else:
                d = json.loads(f.read_text(encoding="utf-8"))
            if d.get("candidate_type") == "capability_probe":
                slug = d.get("platform_slug", "-")
                tool = d.get("tool", "-")
                decision = d.get("decision", "-")
                checked = str(d.get("checked_at", ""))[:10]
                print(f"  • [{f.stem}] probe {slug}/{tool} -> {decision} ({checked})")
            else:
                proposed = d.get("proposed") if isinstance(d.get("proposed"), dict) else {}
                slug = d.get("platform_slug") or proposed.get("slug") or f.stem
                name = d.get("name") or proposed.get("name") or slug
                url = d.get("source_url") or proposed.get("website") or ""
                score = d.get("score", "-")
                print(f"  • [{f.stem:<28}] {name:<20} | 得分: {score} | 来源: {url}")
            data_list.append((f, d))
        except Exception as e:
            print(f"  • [ERROR] 无法读取 {f.name}: {e}")
    print("=" * 60 + "\n")
    return data_list


def _safe_slug(value: str) -> str:
    if not SLUG_RE.fullmatch(value or ""):
        raise ValueError(f"非法 slug: {value!r}")
    return value


def _candidate_file(candidate_id: str) -> Path | None:
    if len(candidate_id or "") > 200 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", candidate_id or ""):
        raise ValueError("候选 ID 只能包含小写字母、数字和连字符")
    for suffix in (".yaml", ".json"):
        path = (CANDIDATES_DIR / f"{candidate_id}{suffix}").resolve()
        if path.parent != CANDIDATES_DIR.resolve():
            raise ValueError("候选路径越界")
        if path.exists():
            return path
    return None


def _apply_update_candidate(data: dict) -> tuple[Path, str]:
    final_slug = _safe_slug(data.get("platform_slug", ""))
    source_url = data.get("source_url")
    source_hash = data.get("source_hash")
    platform_hash = data.get("platform_hash")
    proposed = data.get("proposed")
    if not isinstance(source_url, str) or not source_url.startswith("https://"):
        raise ValueError("更新候选必须包含 HTTPS 来源")
    if not isinstance(source_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", source_hash):
        raise ValueError("更新候选来源哈希无效")
    if not isinstance(platform_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", platform_hash):
        raise ValueError("更新候选平台哈希无效")
    if not isinstance(proposed, dict):
        raise ValueError("更新候选缺少 proposed 数据")

    dest_yaml = PLATFORMS_DIR / f"{final_slug}.yaml"
    if not dest_yaml.exists():
        raise ValueError(f"正式平台不存在: {final_slug}")
    platform = yaml.safe_load(dest_yaml.read_text(encoding="utf-8")) or {}
    if _platform_hash(platform) != platform_hash:
        raise ValueError("正式数据已在候选生成后变更，请重新提取候选")
    authorized_sources = set(platform.get("source_urls", [])) | {
        item.get("url") for item in platform.get("evidence", []) if isinstance(item, dict)
    }
    if source_url not in authorized_sources:
        raise ValueError("候选来源已不再被该平台授权")
    current = data.get("current")
    if not isinstance(current, dict) or any(platform.get(key) != value for key, value in current.items()):
        raise ValueError("正式数据已在候选生成后变更，请重新提取候选")
    try:
        live_source_hash = _source_hash(source_url)
    except requests.RequestException:
        live_source_hash = None
    drifted = None if live_source_hash is None else (live_source_hash != source_hash)
    review_meta = data.setdefault("review", {})
    if isinstance(review_meta, dict):
        review_meta["approved_source_hash"] = source_hash
        review_meta["live_source_hash"] = live_source_hash
        review_meta["source_hash_drifted"] = drifted
    if drifted:
        print(
            f"[WARN] 来源页面实时哈希已变化 ({source_hash[:12]} -> {live_source_hash[:12]})，"
            "记录审计字段后按人工已核验结论通过"
        )
    quota = proposed.get("free_quota")
    quota_errors = validate_quota(quota, "proposed.free_quota")
    if quota_errors:
        raise ValueError("; ".join(quota_errors))
    if quota.get("amount") is not None:
        platform.setdefault("free_quota", {}).update(
            {key: value for key, value in quota.items() if value is not None}
        )
    else:
        conditions = quota.get("conditions") if isinstance(quota.get("conditions"), list) else []
        platform["free_quota"] = {
            "type": (quota.get("type") or "").strip() or NO_FREE_QUOTA_TYPE,
            "amount": NO_FREE_QUOTA_AMOUNT,
            "unit": None,
            "reset_period": None,
            "details": (quota.get("details") or "").strip() or NO_FREE_QUOTA_DETAILS,
            "details_en": (quota.get("details_en") or "").strip() or NO_FREE_QUOTA_DETAILS_EN,
            "conditions": conditions,
        }
        platform["status"] = "active"
    if isinstance(proposed.get("intro"), str) and proposed["intro"].strip():
        platform["intro"] = proposed["intro"].strip()
    today = date.today().isoformat()
    platform["last_checked"] = today
    platform["last_verified"] = today
    platform["next_review_at"] = compute_next_review_at(
        today, platform.get("review_interval_days", DEFAULT_REVIEW_INTERVAL_DAYS)
    )
    for evidence in platform.get("evidence", []):
        if evidence.get("url") == source_url:
            evidence.update({
                "checked_at": date.today().isoformat(),
                "source_hash": source_hash,
                "captured_at": data.get("captured_at"),
            })
    errors = validate_platform(platform, final_slug)
    if errors:
        raise ValueError("; ".join(errors))
    dest_yaml.write_text(
        yaml.safe_dump(platform, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    HASHES_FILE.parent.mkdir(exist_ok=True)
    hashes = json.loads(HASHES_FILE.read_text(encoding="utf-8")) if HASHES_FILE.exists() else {}
    hashes[source_url] = source_hash
    HASHES_FILE.write_text(
        json.dumps(hashes, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return dest_yaml, final_slug


def _validate_capability_probe(data: dict) -> tuple[Path, dict, dict]:
    unknown = set(data) - CAPABILITY_PROBE_KEYS
    missing = CAPABILITY_PROBE_KEYS - {"review"} - set(data)
    if unknown or missing:
        raise ValueError("能力探测候选字段无效")
    if data.get("candidate_version") != 2 or isinstance(data.get("candidate_version"), bool):
        raise ValueError("能力探测候选版本无效")
    slug = _safe_slug(data.get("platform_slug", ""))
    if data.get("operation_id") != "chat_completions":
        raise ValueError("能力探测操作无效")
    config = load_probe_config()
    tool = data.get("tool")
    tool_config = config["tools"].get(tool)
    if not tool_config or data.get("promotion_target") != tool_config["promotion_target"]:
        raise ValueError("能力探测工具无效")
    if data.get("client") != tool_config["client"] or data.get("client_version") != tool_config["client_version"]:
        raise ValueError("能力探测客户端版本无效")
    for field in ("platform_hash", "endpoint_hash", "probe_config_hash"):
        if not isinstance(data.get(field), str) or not re.fullmatch(r"[a-f0-9]{64}", data[field]):
            raise ValueError("能力探测哈希无效")
    status_code = data.get("observed_status_code")
    if status_code is not None and (isinstance(status_code, bool) or not isinstance(status_code, int) or not 100 <= status_code <= 599):
        raise ValueError("能力探测状态码无效")
    latency = data.get("latency_ms")
    if isinstance(latency, bool) or not isinstance(latency, int) or not 0 <= latency <= 120000:
        raise ValueError("能力探测延迟无效")
    if not isinstance(data.get("protocol_valid"), bool) or data.get("decision") not in {"live", "failed"}:
        raise ValueError("能力探测结果无效")
    try:
        checked_at = datetime.fromisoformat(data.get("checked_at", ""))
    except (TypeError, ValueError) as exc:
        raise ValueError("能力探测时间无效") from exc
    if checked_at.tzinfo is None or checked_at.utcoffset().total_seconds() != 0:
        raise ValueError("能力探测时间必须为 UTC")
    age = datetime.now(timezone.utc) - checked_at
    if age.total_seconds() < -300 or age.days > 7:
        raise ValueError("能力探测已过期，请重新探测")
    evidence_url = data.get("evidence_url")
    if not isinstance(evidence_url, str) or not re.fullmatch(
        r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/runs/[0-9]+", evidence_url
    ):
        raise ValueError("能力探测证据 URL 无效")

    path = PLATFORMS_DIR / f"{slug}.yaml"
    if not path.exists():
        raise ValueError(f"正式平台不存在: {slug}")
    platform = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if _platform_hash(platform) != data["platform_hash"]:
        raise ValueError("正式数据已在能力探测后变更，请重新探测")
    operations = [item for item in platform.get("capabilities", {}).get("operations", []) if item.get("id") == data["operation_id"]]
    if len(operations) != 1:
        raise ValueError("正式操作已变更，请重新探测")
    operation = operations[0]
    endpoint = operation.get("endpoint_url")
    if endpoint != data.get("endpoint_url") or hashlib.sha256(endpoint.encode("utf-8")).hexdigest() != data["endpoint_hash"]:
        raise ValueError("正式端点已变更，请重新探测")
    if data.get("model") not in operation.get("models", []):
        raise ValueError("正式模型已变更，请重新探测")
    if operation.get("protocol") != "openai":
        raise ValueError("正式协议已变更，请重新探测")
    provider_config = config["providers"].get(slug)
    if not provider_config or (
        provider_config.get("endpoint_url") != endpoint
        or provider_config.get("model") != data["model"]
        or provider_config.get("api_key_env") != operation.get("auth", {}).get("env_var")
    ):
        raise ValueError("能力探测不在固定提供商配置中")
    if data["probe_config_hash"] != probe_config_hash(slug, operation, data["model"]):
        raise ValueError("能力探测配置已变更，请重新探测")
    return path, platform, operation


def _apply_capability_probe(data: dict) -> tuple[Path, str]:
    path, platform, operation = _validate_capability_probe(data)
    if data["decision"] != "live" or not data["protocol_valid"] or not 200 <= (data["observed_status_code"] or 0) < 300:
        raise ValueError("失败的能力探测只能拒绝并归档，不能应用到正式数据")
    operation["verification"] = {
        "status": "live",
        "checked_at": data["checked_at"][:10],
        "evidence_url": data["evidence_url"],
    }
    tools = platform["capabilities"]["tools"]
    tools[data["promotion_target"]] = "live"
    errors = validate_platform(platform, data["platform_slug"])
    if errors:
        raise ValueError("; ".join(errors))
    path.write_text(yaml.safe_dump(platform, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path, data["platform_slug"]


def _rebase_sibling_probe_candidates(
    final_slug: str,
    old_platform_hash: str,
    updated_platform: dict,
    *,
    exclude: Path,
) -> dict[Path, bytes]:
    """Keep sibling pending capability probes reviewable when canonical metadata advances."""
    new_platform_hash = _platform_hash(updated_platform)
    if new_platform_hash == old_platform_hash or not CANDIDATES_DIR.exists():
        return {}
    backups: dict[Path, bytes] = {}
    operations = updated_platform.get("capabilities", {}).get("operations", [])
    for sibling in sorted(CANDIDATES_DIR.glob("*.yaml")):
        if sibling.resolve() == exclude.resolve():
            continue
        try:
            sibling_data = yaml.safe_load(sibling.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(sibling_data, dict) or "review" in sibling_data:
            continue
        if sibling_data.get("candidate_type") != "capability_probe":
            continue
        if sibling_data.get("platform_slug") != final_slug:
            continue
        if sibling_data.get("platform_hash") != old_platform_hash:
            continue
        matched_ops = [op for op in operations if isinstance(op, dict) and op.get("id") == sibling_data.get("operation_id")]
        if len(matched_ops) != 1:
            continue
        operation = matched_ops[0]
        endpoint = operation.get("endpoint_url")
        model = sibling_data.get("model")
        if (
            not isinstance(endpoint, str)
            or endpoint != sibling_data.get("endpoint_url")
            or model not in operation.get("models", [])
            or operation.get("protocol") != "openai"
            or sibling_data.get("probe_config_hash") != probe_config_hash(final_slug, operation, model)
        ):
            continue
        backups[sibling] = sibling.read_bytes()
        sibling_data["platform_hash"] = new_platform_hash
        _persist_candidate_data(sibling, sibling_data)
    return backups


def _rebase_sibling_update_candidates(
    final_slug: str,
    old_platform_hash: str,
    updated_platform: dict,
    *,
    exclude: Path | None = None,
) -> dict[Path, bytes]:
    """Keep sibling pending platform_update candidates reviewable when only verification metadata advances."""
    new_platform_hash = _platform_hash(updated_platform)
    if new_platform_hash == old_platform_hash or not CANDIDATES_DIR.exists():
        return {}
    backups: dict[Path, bytes] = {}
    exclude_resolved = exclude.resolve() if exclude is not None else None
    for sibling in sorted(CANDIDATES_DIR.glob("*.yaml")):
        if exclude_resolved is not None and sibling.resolve() == exclude_resolved:
            continue
        try:
            sibling_data = yaml.safe_load(sibling.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(sibling_data, dict) or "review" in sibling_data:
            continue
        if sibling_data.get("candidate_type") != "platform_update":
            continue
        if sibling_data.get("platform_slug") != final_slug:
            continue
        if sibling_data.get("platform_hash") != old_platform_hash:
            continue
        current = sibling_data.get("current")
        if not isinstance(current, dict) or any(updated_platform.get(k) != v for k, v in current.items()):
            continue
        backups[sibling] = sibling.read_bytes()
        sibling_data["platform_hash"] = new_platform_hash
        _persist_candidate_data(sibling, sibling_data)
    return backups


def approve_candidate(candidate_id: str):
    with _approval_lock():
        return _approve_candidate_locked(candidate_id)


def _approve_candidate_locked(candidate_id: str):
    target_file = _candidate_file(candidate_id)

    if not target_file:
        if _approved_archive_path(candidate_id) is not None:
            print(f"[SKIP] 批准记录已存在，候选源已不在队列: {candidate_id}")
            return True
        print(f"[ERROR] 未找到代号为 '{candidate_id}' 的待审候选源。请使用 --list 查看待审列表。")
        return False

    if target_file.suffix == ".yaml":
        data = yaml.safe_load(target_file.read_text(encoding="utf-8")) or {}
    else:
        data = json.loads(target_file.read_text(encoding="utf-8"))

    approved_archive = _approved_archive_path(target_file.stem)
    if approved_archive is not None and _same_payload(_load_mapping(approved_archive), data):
        target_file.unlink()
        print(f"[SKIP] 批准记录已存在，已移除重复候选: {target_file.name}")
        return True

    if data.get("candidate_type") == "source_note":
        raise ValueError("来源备注不能直接更新正式数据；核实并授权来源后重新提交，或拒绝归档此备注")
    if data.get("candidate_type") in {"platform_update", "capability_probe"}:
        final_slug = _safe_slug(data.get("platform_slug", ""))
    else:
        proposed = data.get("proposed")
        if not isinstance(proposed, dict):
            raise ValueError("新平台候选缺少 proposed 数据")
        final_slug = _safe_slug(data.get("platform_slug", ""))
    dest_yaml = PLATFORMS_DIR / f"{final_slug}.yaml"
    dest_backup = dest_yaml.read_bytes() if dest_yaml.exists() else None
    old_platform_hash = (
        _platform_hash(yaml.safe_load(dest_backup.decode("utf-8")) or {})
        if dest_backup is not None
        else None
    )
    hashes_backup = HASHES_FILE.read_bytes() if HASHES_FILE.exists() else None
    generated_backups = {path: path.read_bytes() if path.exists() else None for path in GENERATED_FILES}
    candidate_backup = target_file.read_bytes()
    sibling_backups: dict[Path, bytes] = {}

    try:
        _mark_candidate_reviewed(target_file, data, "approved")
        if data.get("candidate_type") == "platform_update":
            _apply_update_candidate(data)
            _persist_candidate_data(target_file, data)
            if old_platform_hash is not None:
                updated_platform = yaml.safe_load(dest_yaml.read_text(encoding="utf-8")) or {}
                sibling_backups = _rebase_sibling_probe_candidates(
                    final_slug, old_platform_hash, updated_platform, exclude=target_file
                )
        elif data.get("candidate_type") == "capability_probe":
            _apply_capability_probe(data)
            if old_platform_hash is not None:
                updated_platform = yaml.safe_load(dest_yaml.read_text(encoding="utf-8")) or {}
                sibling_backups = _rebase_sibling_probe_candidates(
                    final_slug, old_platform_hash, updated_platform, exclude=target_file
                )
        else:
            if dest_backup is not None:
                raise ValueError(f"正式平台已存在，拒绝覆盖: {final_slug}")
            if proposed.get("status") != "unverified":
                today = date.today().isoformat()
                proposed["last_checked"] = today
                if not proposed.get("last_verified"):
                    proposed["last_verified"] = today
                if not proposed.get("next_review_at"):
                    proposed["next_review_at"] = compute_next_review_at(
                        proposed["last_verified"],
                        proposed.get("review_interval_days", DEFAULT_REVIEW_INTERVAL_DAYS),
                    )
            errors = validate_platform(proposed, final_slug)
            if errors:
                raise ValueError("; ".join(errors))
            dest_yaml.write_text(yaml.safe_dump(proposed, allow_unicode=True, sort_keys=False), encoding="utf-8")

        print("[1/2] 重新生成聚合数据 (compile_data.py)...")
        subprocess.run([sys.executable, str(ROOT / "scripts" / "compile_data.py")], check=True)

        print("[2/2] 构建静态网页 (npm run build)...")
        site_dir = ROOT / "site"
        npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
        subprocess.run([npm_cmd, "run", "build"], cwd=site_dir, check=True)
        _archive_candidate(target_file, "approved")
    except Exception:
        if dest_backup is None:
            dest_yaml.unlink(missing_ok=True)
        else:
            dest_yaml.write_bytes(dest_backup)
        if hashes_backup is None:
            HASHES_FILE.unlink(missing_ok=True)
        else:
            HASHES_FILE.write_bytes(hashes_backup)
        for path, backup in generated_backups.items():
            if backup is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(backup)
        for sibling_path, sibling_backup in sibling_backups.items():
            sibling_path.write_bytes(sibling_backup)
        if target_file.exists():
            target_file.write_bytes(candidate_backup)
        raise

    print(f"[OK] 审核通过并完成构建: data/platforms/{final_slug}.yaml")

    print(f"\n平台【{data.get('name', final_slug)}】已批准并通过本地构建，等待发布。\n")
    return True


def _record_reviewed_source_hash(data: dict) -> None:
    """记录已人工审核过的来源版本，避免同一来源反复进入候选队列。"""
    if data.get("candidate_type") != "platform_update":
        return
    source_url = data.get("source_url")
    source_hash = data.get("source_hash")
    if not isinstance(source_url, str) or not source_url.startswith("https://"):
        return
    if not isinstance(source_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", source_hash):
        return
    HASHES_FILE.parent.mkdir(parents=True, exist_ok=True)
    hashes = json.loads(HASHES_FILE.read_text(encoding="utf-8")) if HASHES_FILE.exists() else {}
    hashes[source_url] = source_hash
    HASHES_FILE.write_text(
        json.dumps(hashes, ensure_ascii=False, indent=2), encoding="utf-8"
    )


_DEFER_REJECT_COMPILE = False
_REJECT_NEEDS_COMPILE = False


def _refresh_verified_on_update_reject(data: dict, *, exclude: Path | None = None) -> bool:
    """When a human rejects a platform_update on an already-verified platform,
    the existing canonical record has been re-verified as still accurate.
    Refresh its last_verified/last_checked dates and rebase sibling pending
    candidates so their platform_hash stays valid. Never promote unverified
    platforms to verified on rejection.
    """
    if data.get("candidate_type") != "platform_update":
        return False
    slug = data.get("platform_slug")
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
        return False
    source_url = data.get("source_url")
    if not isinstance(source_url, str) or not source_url.startswith("https://"):
        return False
    dest_yaml = PLATFORMS_DIR / f"{slug}.yaml"
    if not dest_yaml.exists():
        return False
    platform = yaml.safe_load(dest_yaml.read_text(encoding="utf-8")) or {}
    if not isinstance(platform, dict):
        return False
    if platform.get("status") == "unverified" or not platform.get("last_verified"):
        return False
    authorized_sources = set(platform.get("source_urls", [])) | {
        item.get("url") for item in platform.get("evidence", []) if isinstance(item, dict)
    }
    if source_url not in authorized_sources:
        return False

    old_platform_hash = _platform_hash(platform)
    today = date.today().isoformat()
    platform["last_checked"] = today
    platform["last_verified"] = today
    platform["next_review_at"] = compute_next_review_at(
        today, platform.get("review_interval_days", DEFAULT_REVIEW_INTERVAL_DAYS)
    )
    source_hash = data.get("source_hash")
    for evidence in platform.get("evidence", []):
        if isinstance(evidence, dict) and evidence.get("url") == source_url:
            evidence["checked_at"] = today
            if isinstance(source_hash, str) and re.fullmatch(r"[a-f0-9]{64}", source_hash):
                evidence["source_hash"] = source_hash
            if data.get("captured_at"):
                evidence["captured_at"] = data.get("captured_at")

    if _platform_hash(platform) == old_platform_hash:
        return False
    if validate_platform(platform, slug):
        return False

    dest_yaml.write_text(
        yaml.safe_dump(platform, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    if exclude is not None:
        _rebase_sibling_probe_candidates(slug, old_platform_hash, platform, exclude=exclude)
    _rebase_sibling_update_candidates(slug, old_platform_hash, platform, exclude=exclude)
    return True


def _run_compile_data() -> None:
    print("[DATA] 重新生成聚合数据 (compile_data.py)...")
    subprocess.run([sys.executable, str(ROOT / "scripts" / "compile_data.py")], check=True)


def reject_candidate(candidate_id: str):
    global _REJECT_NEEDS_COMPILE
    refreshed = False
    with _approval_lock():
        target_file = _candidate_file(candidate_id)
        if not target_file:
            # 上一次拒绝已经把候选移出队列，审核记录还在。再拒绝同一次决定
            # 不是「找不到」。没有对应的拒绝记录，才是真的没有这条候选。
            if _rejected_archive_paths(candidate_id):
                print(f"[SKIP] 拒绝记录已存在，候选源已不在队列: {candidate_id}")
                return True
            print(f"[ERROR] 未找到候选源: {candidate_id}")
            return False
        if target_file.suffix == ".yaml":
            data = yaml.safe_load(target_file.read_text(encoding="utf-8")) or {}
        else:
            data = json.loads(target_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"候选内容无效: {target_file.name}")
        # 同一份内容已经拒绝过：清掉雷达再次送入的副本，保留原审核记录。
        if _matching_rejected_archive(target_file.stem, data) is not None:
            _record_reviewed_source_hash(data)
            target_file.unlink()
            print(f"[SKIP] 拒绝记录已存在，已移除重复候选: {target_file.name}")
            return True
        _mark_candidate_reviewed(target_file, data, "rejected")
        _record_reviewed_source_hash(data)
        outcome = _archive_candidate(target_file, "rejected")
        if outcome == "already_rejected":
            print(f"[SKIP] 拒绝记录已存在，已移除重复候选: {target_file.name}")
        else:
            refreshed = _refresh_verified_on_update_reject(data, exclude=target_file)
            print(f"[OK] 已拒绝并归档候选源: {target_file.name}")
        if refreshed:
            if _DEFER_REJECT_COMPILE:
                _REJECT_NEEDS_COMPILE = True
            else:
                _run_compile_data()
        return True


def reject_many(candidate_ids: str):
    """拒绝一批候选，逐条处理，逐条报告。

    同一份结论被重复生成是常态：营销首页天天变，来源哈希跟着变，而提取结论
    可以十几天不变。清一次积压要按十几次按钮，于是没有人清，队列继续长。

    只有拒绝支持批量。批准会改动正式数据并触发构建与发布，一次一条，人才看得住。
    """
    global _DEFER_REJECT_COMPILE, _REJECT_NEEDS_COMPILE
    ids, seen = [], set()
    for raw in candidate_ids.split(","):
        item = raw.strip()
        if item and item not in seen:
            seen.add(item)
            ids.append(item)
    if not ids:
        print("[ERROR] 没有给出候选 ID")
        return False
    failed = []
    prev_defer = _DEFER_REJECT_COMPILE
    _DEFER_REJECT_COMPILE = True
    _REJECT_NEEDS_COMPILE = False
    try:
        for item in ids:
            if not reject_candidate(item):
                failed.append(item)
        if _REJECT_NEEDS_COMPILE:
            _run_compile_data()
    finally:
        _DEFER_REJECT_COMPILE = prev_defer
        _REJECT_NEEDS_COMPILE = False
    print(f"[OK] 已拒绝 {len(ids)-len(failed)}/{len(ids)} 条")
    if failed:
        # 逐条报告而不是中途停下：前面已经归档的不会因为后面一条打错而回滚。
        print("[ERROR] 以下未能处理: " + ", ".join(failed))
    return not failed


def _is_null_wipe_update(data: dict) -> bool:
    """Return True when an update candidate wipes a real canonical free_quota to all nulls."""
    if data.get("candidate_type") != "platform_update":
        return False
    slug = data.get("platform_slug")
    if not slug or not SLUG_RE.fullmatch(str(slug)):
        return False
    proposed = data.get("proposed")
    proposed_quota = proposed.get("free_quota") if isinstance(proposed, dict) else None
    if not isinstance(proposed_quota, dict):
        return False
    if not {"amount", "unit", "type"}.issubset(proposed_quota):
        return False
    if any(proposed_quota.get(field) is not None for field in ("amount", "unit", "type")):
        return False
    platform_path = PLATFORMS_DIR / f"{slug}.yaml"
    if not platform_path.is_file():
        return False
    entry = _load_mapping(platform_path)
    current_quota = entry.get("free_quota")
    return (
        isinstance(current_quota, dict)
        and current_quota.get("amount") is not None
        and current_quota.get("amount") != NO_FREE_QUOTA_AMOUNT
    )


def prune_superseded_candidates(dry_run: bool = False) -> dict:
    """Remove older superseded duplicates and destructive null-wipe update candidates."""
    update_groups: dict[tuple[str, str], list[tuple[tuple[str, str], Path]]] = {}
    probe_groups: dict[tuple[str, str, str], list[tuple[tuple[str, str], Path]]] = {}
    null_wipes: list[Path] = []
    superseded: list[Path] = []

    for path in sorted(CANDIDATES_DIR.glob("*.yaml")):
        data = _load_mapping(path)
        ctype = data.get("candidate_type")
        if ctype == "platform_update" and data.get("status") == "pending_review":
            if _is_null_wipe_update(data):
                null_wipes.append(path)
                continue
            key = (str(data.get("platform_slug") or ""), str(data.get("source_url") or ""))
            rank = (str(data.get("captured_at") or ""), path.name)
            update_groups.setdefault(key, []).append((rank, path))
        elif ctype == "capability_probe":
            key = (
                str(data.get("platform_slug") or ""),
                str(data.get("operation_id") or ""),
                str(data.get("tool") or ""),
            )
            rank = (str(data.get("checked_at") or ""), path.name)
            probe_groups.setdefault(key, []).append((rank, path))

    for items in update_groups.values():
        if len(items) > 1:
            items.sort(key=lambda pair: pair[0], reverse=True)
            superseded.extend(path for _, path in items[1:])

    for items in probe_groups.values():
        if len(items) > 1:
            items.sort(key=lambda pair: pair[0], reverse=True)
            superseded.extend(path for _, path in items[1:])

    to_remove = sorted(set(null_wipes + superseded))
    if not dry_run:
        with _approval_lock():
            for path in to_remove:
                if path.exists():
                    path.unlink()

    remaining = len(list(CANDIDATES_DIR.glob("*.yaml"))) + len(list(CANDIDATES_DIR.glob("*.json")))
    prefix = "[DRY-RUN]" if dry_run else "[OK]"
    print(
        f"{prefix} 清理重复过期候选 {len(superseded)} 条、空值抹除噪声 {len(null_wipes)} 条，"
        f"共移除 {len(to_remove)} 条，当前剩余待审 {remaining} 条。"
    )
    return {
        "superseded": [p.name for p in superseded],
        "null_wipes": [p.name for p in null_wipes],
        "removed": [p.name for p in to_remove],
        "remaining": remaining,
    }


def main():
    parser = argparse.ArgumentParser(description="FreeToken 候选平台审核与决策终端")
    parser.add_argument("--list", action="store_true", help="列出所有待审候选平台")
    parser.add_argument("--approve", type=str, help="批准候选文件 ID（不含扩展名）")
    parser.add_argument("--reject", type=str, help="拒绝候选，可用逗号分隔一次拒绝多条")
    parser.add_argument("--prune-superseded", action="store_true", help="清理同来源过期重复候选与空值抹除噪声")
    parser.add_argument("--dry-run", action="store_true", help="仅预览清理结果，不删除文件")
    args = parser.parse_args()

    if args.list:
        list_candidates()
        return 0
    elif args.prune_superseded:
        prune_superseded_candidates(dry_run=args.dry_run)
        return 0
    elif args.approve:
        if "," in args.approve:
            print("[ERROR] 批准一次只接受一条候选：它会改动正式数据并触发构建与发布")
            return 2
        return 0 if approve_candidate(args.approve) else 1
    elif args.reject:
        return 0 if reject_many(args.reject) else 1
    else:
        candidates = list_candidates()
        if not candidates:
            return
        choice = input("请输入要批准的平台代号 (输入 q 退出): ").strip()
        if choice and choice.lower() != "q":
            return 0 if approve_candidate(choice) else 1
        return 0


if __name__ == "__main__":
    sys.exit(main())
