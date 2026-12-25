# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""交易日收盘后的后台数据刷新入口。

由系统定时任务（如 Windows 任务计划程序 / cron）在 16:00 后调用：
    python daily_refresh.py

默认跳过周六、周日；法定节假日由各数据源更新函数按“无新数据”处理。
逐源校验缓存是否已到应有周期，只对陈旧数据调用既有更新函数；单个源失败不影响其它源。
申万三级行业成份股每日固化一次，结果写入 catalog/ 并随本地提交分发。
结果写入 data/daily_refresh_status.json，便于页面或人工核对。
若配置 DINGTALK_WEBHOOKS 或 WECOM_WEBHOOKS，收阳放量命中时向已配置的钉钉群和企业微信群各推送一条消息。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pandas as pd
import requests

PROJECT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_DIR))

from a_share_overview import (  # noqa: E402
    fetch_a_share_turnover,
    load_cached_daily_turnover,
    save_turnover,
    update_daily_turnover_cache,
)
from cffex_provider import load_if_daily  # noqa: E402
from cffex_provider import update_if_daily  # noqa: E402
from catalyst import build_symbol_report, load_config as load_catalyst_config  # noqa: E402
from catalyst import load_bottom_volume_cache, load_daily, load_watch_daily  # noqa: E402
from catalyst import load_bullish_candle_cache  # noqa: E402
from catalyst import (  # noqa: E402
    exclude_st_stocks,
    observation_pool_cache_status,
    save_bottom_volume_cache,
    save_bullish_candle_cache,
    screen_bottom_volume,
    screen_bullish_candles,
)
from customs_provider import load_customs, update_customs_cn_first  # noqa: E402
from data_io import normalize_input  # noqa: E402
from disclosure_pipeline import DEFAULT_DATA_PATH, load_online_financials  # noqa: E402
from industry_pipeline import load_all_industry_financials  # noqa: E402
from liquidity_sources import (  # noqa: E402
    METRIC_LABELS,
    SOURCE_REGISTRY,
    load_cached_metric,
    update_liquidity_cache,
)
from nbs_provider import load_history, update_history  # noqa: E402
from ranking import prepare_growth_metrics, score_snapshot, select_snapshot  # noqa: E402
from regime_provider import compute_or_cached_report, load_cached_report  # noqa: E402
from wechat_export import (  # noqa: E402
    customs_cache_status,
    daily_cache_status,
    monthly_cache_status,
    refresh_stale_sources,
)

STATUS_PATH = PROJECT_DIR / "data" / "daily_refresh_status.json"
SW_CONSTITUENTS_TOOL = PROJECT_DIR / "tools" / "freeze_sw_constituents.py"
SW_RESEARCH_TOOL = PROJECT_DIR / "tools" / "merge_swresearch_constituents.py"
SW_CONSTITUENTS_MODULE = PROJECT_DIR / "sw_constituents.py"
# 全量固化 335 个三级行业，单次限制 8 分钟，避免拖垮整轮日刷新
SW_CONSTITUENTS_TIMEOUT_SECONDS = 480
SW_CONSTITUENTS_SLEEP = 0.3
WEBHOOK_CONFIG_PATH = PROJECT_DIR / "data" / "notify_webhooks.json"
FORCE_NONCE_PATH = PROJECT_DIR / "data" / "daily_refresh_force_nonces.json"
FORCE_NONCE_CLAIM_DIR = PROJECT_DIR / "data" / "daily_refresh_force_nonce_claims"
FORCE_NONCE_TTL_DAYS = 7
BEIJING_TZ = timezone(timedelta(hours=8))

# 消息催化页实际展示的日线标的；与 app.py 的 CATALYST_SCORE_GROUPS 保持一致
CATALYST_SYMBOLS: tuple[dict[str, str], ...] = (
    {"code": "SC0", "name": "原油连续", "source_symbol": "SC0", "kind": "futures"},
    {"code": "601857", "name": "中国石油", "source_symbol": "sh601857", "kind": "stock"},
    {"code": "600938", "name": "中国海油", "source_symbol": "sh600938", "kind": "stock"},
    {"code": "CU0", "name": "沪铜", "source_symbol": "CU0", "kind": "futures"},
    {"code": "601899", "name": "紫金矿业", "source_symbol": "sh601899", "kind": "stock"},
    {"code": "603993", "name": "洛阳钼业", "source_symbol": "sh603993", "kind": "stock"},
    {"code": "LC0", "name": "碳酸锂期货", "source_symbol": "LC0", "kind": "futures"},
    {"code": "300750", "name": "宁德时代", "source_symbol": "sz300750", "kind": "stock"},
    {"code": "300274", "name": "阳光电源", "source_symbol": "sz300274", "kind": "stock"},
    {"code": "AU0", "name": "黄金期货", "source_symbol": "AU0", "kind": "futures"},
    {"code": "AG0", "name": "白银期货", "source_symbol": "AG0", "kind": "futures"},
    {"code": "600547", "name": "山东黄金", "source_symbol": "sh600547", "kind": "stock"},
    {"code": "600531", "name": "豫光金铅", "source_symbol": "sh600531", "kind": "stock"},
)

# 与观察库页面默认值保持一致，收阳放量扫描使用全部 in_watchlist 标的
WATCHLIST_TOP_N = 20
WATCHLIST_MIN_COVERAGE = 0.60

# 群机器人通知配置：钉钉使用关键词安全方式，企业微信使用 Webhook 自带 key
# 多个群用逗号、分号或换行分隔；敏感信息只通过环境变量提供，不入库
NOTIFY_ENABLED_ENV = "NOTIFY_ENABLED"
NOTIFY_MAX_ITEMS_ENV = "NOTIFY_MAX_ITEMS"
DINGTALK_ENABLED_ENV = "DINGTALK_ENABLED"
DINGTALK_WEBHOOK_ENV = "DINGTALK_WEBHOOK"
DINGTALK_WEBHOOKS_ENV = "DINGTALK_WEBHOOKS"
DINGTALK_KEYWORD_ENV = "DINGTALK_KEYWORD"
DINGTALK_MAX_ITEMS_ENV = "DINGTALK_MAX_ITEMS"
WECOM_ENABLED_ENV = "WECOM_ENABLED"
WECOM_WEBHOOKS_ENV = "WECOM_WEBHOOKS"
DEFAULT_DINGTALK_KEYWORD = "收阳放量标的"
DEFAULT_NOTIFY_MAX_ITEMS = 20
WEBHOOK_KIND_LABELS = {
    "dingtalk": "钉钉群机器人",
    "wecom": "企业微信群机器人",
    "serverchan": "Server酱",
}


def _write_status(results: list[dict[str, str]], started_at: str, skipped: bool = False) -> None:
    payload: dict[str, Any] = {
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "skipped": skipped,
        "results": results,
    }
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATUS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def beijing_today() -> date:
    """返回北京时间当天日期；北京无夏令时，固定 UTC+8。"""
    return datetime.now(BEIJING_TZ).date()


def daily_refresh_completed_on(day: date | None = None) -> bool:
    """判断指定北京时间日期是否已有一次成功完成的日刷新记录。"""
    target = day or beijing_today()
    if not STATUS_PATH.exists():
        return False
    try:
        payload = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(payload, dict) or payload.get("skipped"):
        return False
    finished = str(payload.get("finished_at") or "").strip()
    if not finished:
        return False
    try:
        stamp = datetime.fromisoformat(finished)
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(BEIJING_TZ).date() == target


def _load_force_nonces() -> dict[str, str]:
    if not FORCE_NONCE_PATH.exists():
        return {}
    try:
        payload = json.loads(FORCE_NONCE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}
    return {str(key): str(value) for key, value in payload.items() if str(key).strip()}


def force_request_consumed(nonce: str) -> bool:
    """判断一次性强制刷新请求是否已执行过。"""
    key = str(nonce or "").strip()
    return bool(key and key in _load_force_nonces())


def mark_force_request(nonce: str) -> None:
    """记录一次性强制刷新请求，并清理过期记录。"""
    key = str(nonce or "").strip()
    if not key:
        return
    store = _load_force_nonces()
    now = datetime.now(timezone.utc)
    store[key] = now.isoformat(timespec="seconds")
    cutoff = now - timedelta(days=FORCE_NONCE_TTL_DAYS)
    kept: dict[str, str] = {}
    for stored_key, stored_at in store.items():
        try:
            stamp = datetime.fromisoformat(stored_at)
        except ValueError:
            continue
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        if stamp >= cutoff:
            kept[stored_key] = stored_at
    FORCE_NONCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    FORCE_NONCE_PATH.write_text(
        json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _nonce_claim_path(nonce: str) -> Path:
    digest = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    return FORCE_NONCE_CLAIM_DIR / f"{digest[:32]}.claim"


def _cleanup_force_nonce_claims(now: datetime) -> None:
    cutoff = now - timedelta(days=FORCE_NONCE_TTL_DAYS)
    for path in FORCE_NONCE_CLAIM_DIR.glob("*.claim"):
        try:
            stamp = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        except OSError:
            continue
        if stamp < cutoff:
            try:
                path.unlink()
            except OSError:
                pass


def claim_force_request(nonce: str) -> bool:
    """原子占位：同一 nonce 只允许一个会话执行刷新，并发 rerun 直接跳过。"""
    key = str(nonce or "").strip()
    if not key:
        return False
    FORCE_NONCE_CLAIM_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    _cleanup_force_nonce_claims(now)
    claim = _nonce_claim_path(key)
    try:
        handle = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except OSError:
        return False
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fp:
            fp.write(now.isoformat(timespec="seconds"))
    except Exception:
        try:
            claim.unlink()
        except OSError:
            pass
        return False
    mark_force_request(key)
    return True


def _build_bottom_volume_source() -> pd.DataFrame:
    """仅在缓存缺失时用本地财报缓存重建一次候选池，返回全部 in_watchlist 标的。"""
    raw_data = load_online_financials(DEFAULT_DATA_PATH)
    if raw_data.empty:
        raw_data = load_all_industry_financials()
    if raw_data.empty:
        raise ValueError("本地没有正式定期报告数据，无法构造收阳放量候选池")
    normalized = normalize_input(raw_data)
    valid_dates = normalized["announcement_date"].dropna()
    if valid_dates.empty:
        raise ValueError("本地财报缓存没有有效公告日期")
    as_of = valid_dates.max().date()
    known = normalized[normalized["announcement_date"].le(pd.Timestamp(as_of))]
    periods = sorted(known["report_period"].dropna().dt.normalize().unique(), reverse=True)
    if not periods:
        raise ValueError("本地财报缓存没有有效报告期")
    prepared = prepare_growth_metrics(normalized, as_of)
    snapshot = select_snapshot(prepared, as_of, pd.Timestamp(periods[0]))
    ranking = score_snapshot(
        snapshot, top_n=WATCHLIST_TOP_N, minimum_coverage=WATCHLIST_MIN_COVERAGE
    )
    return ranking[ranking["in_watchlist"]].copy()


def _config_value(name: str, default: str = "") -> str:
    """读取配置：环境变量优先，其次 Streamlit Secrets。"""
    raw = os.getenv(name)
    if raw is not None and raw.strip():
        return raw.strip()
    try:
        from streamlit import secrets
    except Exception:
        return default
    try:
        value = secrets.get(name, default)
    except Exception:
        return default
    return str(value).strip() if value is not None else default


def _env_flag(name: str, default: bool = True) -> bool:
    raw = _config_value(name)
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = _config_value(name)
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def _split_webhooks(value: str) -> list[str]:
    result: list[str] = []
    for part in value.replace("\n", ",").replace(";", ",").split(","):
        item = part.strip()
        if item and item not in result:
            result.append(item)
    return result


def classify_webhook(url: str) -> str:
    value = str(url or "").strip().lower()
    parsed = urlparse(value)
    host = parsed.hostname or ""
    path = parsed.path or ""
    if host == "oapi.dingtalk.com" and path.startswith("/robot/send"):
        return "dingtalk"
    if host == "qyapi.weixin.qq.com" and path.startswith("/cgi-bin/webhook/send"):
        return "wecom"
    if host in {"sctapi.ftqq.com", "sc.ftqq.com"} and path.endswith(".send"):
        return "serverchan"
    if host.endswith(".push.ft07.com") and path.endswith(".send"):
        return "serverchan"
    return "unknown"


def mask_webhook(url: str) -> str:
    text = str(url or "")
    if "access_token=" in text:
        return text.split("access_token=", 1)[0] + "access_token=***"
    if "key=" in text:
        return text.split("key=", 1)[0] + "key=***"
    if text.endswith(".send") or ".send?" in text:
        head, _, _ = text.rpartition("/")
        return f"{head}/***.send"
    return text if len(text) <= 40 else f"{text[:40]}..."


def _load_webhook_store() -> dict[str, Any]:
    if not WEBHOOK_CONFIG_PATH.exists():
        return {"version": 1, "configs": []}
    try:
        payload = json.loads(WEBHOOK_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "configs": []}
    raw_configs = payload.get("configs") if isinstance(payload, dict) else None
    if not isinstance(raw_configs, list):
        return {"version": 1, "configs": []}
    configs: list[dict[str, Any]] = []
    for item in raw_configs:
        if not isinstance(item, dict):
            continue
        webhook = str(item.get("webhook") or "").strip()
        kind = str(item.get("kind") or classify_webhook(webhook))
        if not webhook or kind not in WEBHOOK_KIND_LABELS:
            continue
        configs.append(
            {
                "id": str(item.get("id") or uuid.uuid4().hex[:12]),
                "owner": str(item.get("owner") or ""),
                "kind": kind,
                "webhook": webhook,
                "keyword": str(item.get("keyword") or DEFAULT_DINGTALK_KEYWORD),
                "enabled": bool(item.get("enabled", True)),
                "note": str(item.get("note") or ""),
                "created_at": str(item.get("created_at") or ""),
            }
        )
    return {"version": 1, "configs": configs}


def _save_webhook_store(store: dict[str, Any]) -> None:
    WEBHOOK_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    WEBHOOK_CONFIG_PATH.write_text(
        json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def list_webhook_configs(owner: str | None = None, *, is_admin: bool = False) -> list[dict[str, Any]]:
    configs = _load_webhook_store()["configs"]
    if is_admin:
        return configs
    if not owner:
        return []
    return [item for item in configs if item["owner"] == owner]


def add_webhook_config(
    owner: str, webhook_url: str, *, note: str = ""
) -> dict[str, Any]:
    owner = str(owner or "").strip()
    if not owner:
        raise ValueError("未识别用户身份，请刷新页面后重试。")
    url = str(webhook_url or "").strip()
    kind = classify_webhook(url)
    if kind not in WEBHOOK_KIND_LABELS:
        raise ValueError("请输入有效的 Server酱、企业微信或钉钉机器人 Webhook URL。")
    store = _load_webhook_store()
    if any(item["webhook"] == url for item in store["configs"]):
        raise ValueError("该 Webhook 已配置。")
    record = {
        "id": uuid.uuid4().hex[:12],
        "owner": owner,
        "kind": kind,
        "webhook": url,
        "keyword": DEFAULT_DINGTALK_KEYWORD,
        "enabled": True,
        "note": str(note or "").strip(),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    store["configs"].append(record)
    _save_webhook_store(store)
    return record


def delete_webhook_config(
    config_id: str, owner: str | None = None, *, is_admin: bool = False
) -> bool:
    store = _load_webhook_store()
    kept: list[dict[str, Any]] = []
    deleted = False
    for item in store["configs"]:
        if item["id"] == config_id and (is_admin or item["owner"] == owner):
            deleted = True
            continue
        kept.append(item)
    if deleted:
        store["configs"] = kept
        _save_webhook_store(store)
    return deleted


def _notification_targets() -> list[dict[str, Any]]:
    """读取全部群机器人目标；钉钉与企业微信均支持多个 Webhook。"""
    if not _env_flag(NOTIFY_ENABLED_ENV, True):
        return []
    max_items = _env_int(
        NOTIFY_MAX_ITEMS_ENV, _env_int(DINGTALK_MAX_ITEMS_ENV, DEFAULT_NOTIFY_MAX_ITEMS)
    )
    keyword = _config_value(DINGTALK_KEYWORD_ENV, DEFAULT_DINGTALK_KEYWORD) or DEFAULT_DINGTALK_KEYWORD
    targets: list[dict[str, Any]] = []
    if _env_flag(DINGTALK_ENABLED_ENV, True):
        dingtalk_webhooks = _split_webhooks(
            _config_value(DINGTALK_WEBHOOKS_ENV) or _config_value(DINGTALK_WEBHOOK_ENV)
        )
        targets.extend(
            {
                "kind": "dingtalk",
                "webhook": webhook,
                "keyword": keyword,
                "max_items": max_items,
            }
            for webhook in dingtalk_webhooks
        )
    if _env_flag(WECOM_ENABLED_ENV, True):
        targets.extend(
            {
                "kind": "wecom",
                "webhook": webhook,
                "keyword": keyword,
                "max_items": max_items,
            }
            for webhook in _split_webhooks(_config_value(WECOM_WEBHOOKS_ENV))
        )
    seen = {str(target["webhook"]) for target in targets}
    for record in _load_webhook_store()["configs"]:
        webhook = str(record["webhook"])
        if not record.get("enabled", True) or webhook in seen:
            continue
        targets.append(
            {
                "kind": record["kind"],
                "webhook": webhook,
                "keyword": str(record.get("keyword") or DEFAULT_DINGTALK_KEYWORD),
                "max_items": max_items,
            }
        )
        seen.add(webhook)
    return targets


def runtime_webhook_configs() -> list[dict[str, Any]]:
    """返回来自环境变量 / Streamlit Secrets 的只读通知配置。

    这类配置不写入本地文件，云端应用重启后仍会保留；页面只展示脱敏地址。
    """
    if not _env_flag(NOTIFY_ENABLED_ENV, True):
        return []
    max_items = _env_int(
        NOTIFY_MAX_ITEMS_ENV, _env_int(DINGTALK_MAX_ITEMS_ENV, DEFAULT_NOTIFY_MAX_ITEMS)
    )
    keyword = _config_value(DINGTALK_KEYWORD_ENV, DEFAULT_DINGTALK_KEYWORD) or DEFAULT_DINGTALK_KEYWORD
    configs: list[dict[str, Any]] = []
    if _env_flag(DINGTALK_ENABLED_ENV, True):
        for webhook in _split_webhooks(
            _config_value(DINGTALK_WEBHOOKS_ENV) or _config_value(DINGTALK_WEBHOOK_ENV)
        ):
            configs.append(
                {
                    "kind": "dingtalk",
                    "webhook": webhook,
                    "keyword": keyword,
                    "max_items": max_items,
                    "source": "环境变量 / Secrets",
                }
            )
    if _env_flag(WECOM_ENABLED_ENV, True):
        for webhook in _split_webhooks(_config_value(WECOM_WEBHOOKS_ENV)):
            configs.append(
                {
                    "kind": "wecom",
                    "webhook": webhook,
                    "keyword": keyword,
                    "max_items": max_items,
                    "source": "环境变量 / Secrets",
                }
            )
    return configs


def build_bullish_candle_section(
    cache: dict[str, Any] | None, *, max_items: int = DEFAULT_NOTIFY_MAX_ITEMS
) -> str:
    """收阳观察小节，追加到同一条通知消息中。"""
    if cache is None:
        return "\n\n收阳观察：暂无扫描结果。"
    pool = exclude_st_stocks(cache["pool"], "公司名称")
    as_of = str(cache.get("as_of", ""))
    header = f"收阳观察（{as_of}）"
    if pool.empty:
        return f"\n\n{header}：本次无符合条件标的。"
    lines = ["", f"{header}：命中 {len(pool)} 只。"]
    for _, row in pool.head(max_items).iterrows():
        code = str(row.get("证券代码", "") or "").strip()
        name = str(row.get("公司名称", "") or "").strip()
        days = row.get("收阳线天数")
        detail = f"｜收阳线 {int(days)}/15" if pd.notna(days) else ""
        lines.append(f"- {code} {name}{detail}")
    if len(pool) > max_items:
        lines.append(f"（仅展示前 {max_items} 只）")
    return "\n".join(lines)


def build_bottom_volume_message(
    pool: pd.DataFrame,
    as_of: date,
    *,
    scanned: int,
    keyword: str = DEFAULT_DINGTALK_KEYWORD,
    max_items: int = DEFAULT_NOTIFY_MAX_ITEMS,
) -> str:
    """把命中标的拼成一条 markdown 消息，标题保留机器人配置的关键词。"""
    pool = exclude_st_stocks(pool, "公司名称")
    title = keyword or DEFAULT_DINGTALK_KEYWORD
    lines = [
        f"### {title}｜{as_of.isoformat()}",
        "",
        f"收阳放量标的：命中 {len(pool)} 只（扫描 {scanned} 只）。",
        "",
    ]
    for _, row in pool.head(max_items).iterrows():
        code = str(row.get("证券代码", "") or "").strip()
        name = str(row.get("公司名称", "") or "").strip()
        parts: list[str] = []
        score = row.get("综合得分")
        if pd.notna(score):
            parts.append(f"综合得分 {float(score):.2f}")
        up_ratio = row.get("近15日收阳占比")
        if pd.notna(up_ratio):
            parts.append(f"近15日收阳 {float(up_ratio):.1%}")
        up_vs_down = row.get("近10日阳阴成交额比")
        if pd.notna(up_vs_down):
            parts.append(f"阳阴成交额比 {float(up_vs_down):.2f}")
        volume_gain = row.get("近3日较前3日放量")
        if pd.notna(volume_gain):
            parts.append(f"近3日放量 {float(volume_gain):.2f}")
        detail = "｜".join(parts)
        lines.append(f"- {code} {name}" + (f"｜{detail}" if detail else ""))
    if len(pool) > max_items:
        lines.extend(
            [
                "",
                f"仅展示前 {max_items} 只，完整结果见 data/catalyst/bottom_volume_pool.json。",
            ]
        )
    # 两条观察结果合并为一条消息发送给订阅者。
    return "\n".join(lines) + build_bullish_candle_section(
        load_bullish_candle_cache(), max_items=max_items
    )


def build_bottom_volume_text(
    pool: pd.DataFrame,
    as_of: date,
    *,
    scanned: int,
    keyword: str = DEFAULT_DINGTALK_KEYWORD,
    max_items: int = DEFAULT_NOTIFY_MAX_ITEMS,
) -> str:
    """企业微信文本消息：去掉 markdown 标题符号，其余口径与钉钉一致。"""
    return build_bottom_volume_message(
        pool,
        as_of,
        scanned=scanned,
        keyword=keyword,
        max_items=max_items,
    ).replace("### ", "", 1)


def _post_notification(
    target: dict[str, Any], payload: dict[str, Any], *, form: bool = False
) -> bool:
    webhook = str(target["webhook"])
    try:
        body_kwargs = {"data" if form else "json": payload}
        response = requests.post(webhook, timeout=10, **body_kwargs)
        response.raise_for_status()
        body = response.json() if response.content else {}
        code = body.get("errcode", body.get("code")) if isinstance(body, dict) else None
        if code not in (0, None):
            message = body.get("errmsg") or body.get("message") or ""
            print(f"[{target['kind']}推送失败] errcode={code} errmsg={message}")
            return False
    except Exception as exc:
        detail = str(exc).replace(webhook, "***")
        print(f"[{target['kind']}推送失败] {type(exc).__name__}: {detail}")
        return False
    return True


def notify_bottom_volume(pool: pd.DataFrame, as_of: date, scanned: int) -> bool:
    """命中标的时向所有已配置群各发一条消息；失败不影响其它群和日任务。"""
    # 两块观察都无命中时不推送；仅收阳观察命中时仍发这一条合并消息。
    pool = exclude_st_stocks(pool, "公司名称")
    bullish_cache = load_bullish_candle_cache()
    bullish_pool = (
        exclude_st_stocks(bullish_cache["pool"], "公司名称") if bullish_cache else pd.DataFrame()
    )
    if pool.empty and bullish_pool.empty:
        return False
    targets = _notification_targets()
    if not targets:
        return False
    sent_any = False
    for target in targets:
        kind = target["kind"]
        keyword = str(target["keyword"])
        if kind == "dingtalk":
            payload: dict[str, Any] = {
                "msgtype": "markdown",
                "markdown": {
                    "title": f"收阳放量标的｜{as_of.isoformat()}",
                    "text": build_bottom_volume_message(
                        pool,
                        as_of,
                        scanned=scanned,
                        keyword=keyword,
                        max_items=target["max_items"],
                    ),
                },
            }
        elif kind == "wecom":
            payload = {
                "msgtype": "text",
                "text": {
                    "content": build_bottom_volume_text(
                        pool,
                        as_of,
                        scanned=scanned,
                        keyword=keyword,
                        max_items=target["max_items"],
                    )
                },
            }
        else:
            payload = {
                "title": f"收阳放量标的｜{as_of.isoformat()}",
                "desp": build_bottom_volume_message(
                    pool,
                    as_of,
                    scanned=scanned,
                    keyword=keyword,
                    max_items=target["max_items"],
                ),
            }
        if _post_notification(target, payload, form=(kind == "serverchan")):
            sent_any = True
    return sent_any


def refresh_bottom_volume(today: date) -> None:
    """复用已缓存的候选池刷新日线并扫描；仅首次运行时重建观察库排名。"""
    cached = load_bottom_volume_cache()
    source = cached["universe"] if cached is not None else pd.DataFrame()
    if source.empty:
        source = _build_bottom_volume_source()
    source = exclude_st_stocks(source, "company_name")
    if source.empty:
        raise ValueError("收阳放量候选池为空，跳过扫描")
    warnings: list[str] = []
    pool, failed = screen_bottom_volume(
        source,
        daily_loader=lambda code: load_watch_daily(code, warnings),
        max_workers=4,
    )
    failures = sorted(set(failed + warnings))
    save_bottom_volume_cache(
        pool,
        failures,
        scanned=len(source),
        as_of=today.isoformat(),
        universe=source,
    )
    notify_bottom_volume(pool, today, len(source))


def _bullish_candle_source() -> pd.DataFrame:
    """收阳观察与收阳放量共用观察库候选池；优先复用已有缓存避免重建排名。"""
    for cached in (load_bullish_candle_cache(), load_bottom_volume_cache()):
        if cached is not None and not cached["universe"].empty:
            return exclude_st_stocks(cached["universe"], "company_name")
    return exclude_st_stocks(_build_bottom_volume_source(), "company_name")


def refresh_bullish_candles(today: date) -> None:
    """盘后扫描收阳观察标的；结果写入缓存，由收阳放量那条消息合并推送。"""
    source = _bullish_candle_source()
    if source.empty:
        raise ValueError("收阳观察候选池为空，跳过扫描")
    warnings: list[str] = []
    pool, failed = screen_bullish_candles(
        source,
        daily_loader=lambda code: load_watch_daily(code, warnings),
        max_workers=4,
    )
    failures = sorted(set(failed + warnings))
    save_bullish_candle_cache(
        pool,
        failures,
        scanned=len(source),
        as_of=today.isoformat(),
        universe=source,
    )


def _sw_snapshot_date() -> str:
    """读固化模块文件取快照日期；文件被重写后 sys.modules 中的旧值不可信。"""
    try:
        text = SW_CONSTITUENTS_MODULE.read_text(encoding="utf-8")
    except OSError:
        return ""
    match = re.search(r'^SNAPSHOT_DATE\s*=\s*"(\d{4}-\d{2}-\d{2})"', text, re.M)
    return match.group(1) if match else ""


def sw_constituents_check(*, today: date) -> tuple[bool, str]:
    """每日固化一次：快照日期早于当日即需更新，同日重跑不会重复抓取。"""
    snapshot = _sw_snapshot_date()
    if snapshot < today.isoformat():
        return True, f"快照 {snapshot or '缺失'}，当日 {today.isoformat()} 尚未固化"
    return False, f"快照 {snapshot}，当日已固化"


def refresh_sw_constituents() -> None:
    """全量固化申万三级行业成份股，再并回申万研究官网的补充归属。

    结果写入 `catalog/sw_l3_constituents.csv` 与 `sw_constituents.py`，随本地提交分发；
    云端实例重置后以部署仓库为准，此处不回写远端。
    """
    for tool, args in (
        (SW_CONSTITUENTS_TOOL, ["--all", "--sleep", str(SW_CONSTITUENTS_SLEEP)]),
        (SW_RESEARCH_TOOL, ["--snapshot", date.today().isoformat()]),
    ):
        subprocess.run(
            [sys.executable, str(tool), *args],
            cwd=PROJECT_DIR,
            check=True,
            timeout=SW_CONSTITUENTS_TIMEOUT_SECONDS,
        )


def _build_sources(today: date, config: Any) -> list[dict[str, Any]]:
    def regime_check() -> tuple[bool, str]:
        report = load_cached_report() or {}
        latest = report.get("latest") or {}
        return daily_cache_status(latest.get("date"), today=today)

    def if_check() -> tuple[bool, str]:
        frame = load_if_daily()
        latest = frame["date"].max() if not frame.empty else None
        return daily_cache_status(latest, today=today)

    def nbs_check() -> tuple[bool, str]:
        frame = load_history()
        latest = frame["month"].max() if not frame.empty else None
        return monthly_cache_status(latest, release_day=15, today=today)

    def customs_check() -> tuple[bool, str]:
        return customs_cache_status(load_customs(), release_day=18, today=today)

    def liquidity_check() -> tuple[bool, str]:
        stale_notes: list[str] = []
        fresh_count = 0
        for metric_id, spec in SOURCE_REGISTRY.items():
            frame = load_cached_metric(metric_id)
            latest = frame["date"].max() if not frame.empty else None
            if str(spec.get("frequency", "")).startswith("月"):
                stale, note = monthly_cache_status(
                    latest, release_day=int(spec.get("release_day", 10)), today=today
                )
            else:
                stale, note = daily_cache_status(latest, today=today)
            label = METRIC_LABELS.get(metric_id, metric_id)
            if stale:
                stale_notes.append(f"{label}：{note}")
            else:
                fresh_count += 1
        if stale_notes:
            return True, "、".join(stale_notes)
        return False, f"{fresh_count} 项流动性指标均已覆盖最新周期"

    def catalyst_check() -> tuple[bool, str]:
        stale_notes: list[str] = []
        for item in CATALYST_SYMBOLS:
            frame = load_daily(str(item["code"]))
            latest = frame.index.max() if not frame.empty else None
            stale, note = daily_cache_status(latest, today=today)
            if stale:
                stale_notes.append(f"{item['name']}：{note}")
        if stale_notes:
            return True, "、".join(stale_notes)
        return False, f"{len(CATALYST_SYMBOLS)} 个催化标的日线均已覆盖最近工作日"

    def bottom_volume_check() -> tuple[bool, str]:
        cached = load_bottom_volume_cache()
        if cached is None:
            return True, "本地无收阳放量扫描缓存"
        return observation_pool_cache_status(cached.get("as_of"))

    def bullish_candle_check() -> tuple[bool, str]:
        cached = load_bullish_candle_cache()
        if cached is None:
            return True, "本地无收阳观察扫描缓存"
        return observation_pool_cache_status(cached.get("as_of"))

    def refresh_catalyst() -> None:
        for item in CATALYST_SYMBOLS:
            build_symbol_report(item, config, force_refresh=True)

    def a_share_turnover_check() -> tuple[bool, str]:
        daily = load_cached_daily_turnover()
        latest = daily["date"].max() if not daily.empty else None
        if not latest or latest < today.isoformat():
            return True, f"本地截至 {latest or '无缓存'}，应更新至 {today.isoformat()}"
        return False, f"本地截至 {latest}"

    def refresh_a_share_turnover() -> None:
        update_daily_turnover_cache()
        save_turnover(fetch_a_share_turnover())

    return [
        {
            "name": "五宽基指数日线与牛熊估算",
            "check": regime_check,
            "update": lambda: compute_or_cached_report(force_refresh=True),
        },
        {
            "name": "中金所 IF 主力连续日线",
            "check": if_check,
            "update": lambda: update_if_daily(months=3),
        },
        {
            "name": "国家统计局月度景气数据",
            "check": nbs_check,
            "update": lambda: update_history(months=6),
        },
        {
            "name": "海关总署重点出口商品量值",
            "check": customs_check,
            "update": lambda: update_customs_cn_first(months=13),
        },
        {
            "name": "流动性指标（DR007/国债/两融/M1M2/社融）",
            "check": liquidity_check,
            "update": lambda: update_liquidity_cache(),
        },
        {
            "name": "消息催化标的日线",
            "check": catalyst_check,
            "update": refresh_catalyst,
        },
        {
            "name": "A股每日换手率",
            "check": a_share_turnover_check,
            "update": refresh_a_share_turnover,
        },
        # 先扫描收阳观察，保证后面的合并消息能读到当天的这块结果。
        {
            "name": "收阳观察扫描",
            "check": bullish_candle_check,
            "update": lambda: refresh_bullish_candles(today),
        },
        {
            "name": "收阳放量观察扫描",
            "check": bottom_volume_check,
            "update": lambda: refresh_bottom_volume(today),
        },
        # 放在最后：全量固化耗时较长，失败或超时不影响前面的常规数据源。
        {
            "name": "申万三级行业成份股（每日）",
            "check": lambda: sw_constituents_check(today=today),
            "update": refresh_sw_constituents,
        },
    ]


def main(force: bool = False, force_sources: bool | None = None) -> int:
    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    today = date.today()
    if not force and today.weekday() >= 5:
        message = f"{today.isoformat()} 为非工作日，跳过刷新（如需强制执行请加 --force）。"
        print(message)
        _write_status([{"name": "调度", "status": "skipped", "detail": message}], started_at, True)
        return 0

    if force_sources is None:
        # 兼容命令行与旧调用：--force 仍表示强制刷新全部数据源
        force_sources = force
    config = load_catalyst_config()
    results = refresh_stale_sources(_build_sources(today, config), force=force_sources)
    _write_status(results, started_at)

    for item in results:
        print(f"[{item['status']}] {item['name']}：{item['detail']}")
    failed = [item for item in results if item["status"] == "failed"]
    print(f"刷新完成：{len(results)} 个数据源，失败 {len(failed)} 个；状态文件 {STATUS_PATH}")
    return 1 if failed else 0


# ---- 云端常驻实例的内嵌定时调度 ----
# 部署在 ModelScope 等常驻容器时，无需 GitHub/本地机器「按门铃」：进程内起一个守护线程，
# 按北京时间在指定小时窗口内每小时错峰触发一次 main()。refresh_stale_sources 幂等
# （只刷新过期源），main() 周末自动跳过，因此每小时触发是安全的，不会重复抓取新鲜数据。
# 注意：Streamlit Cloud 无人访问会休眠，休眠时线程暂停、定时刷新不可靠，应以常驻部署为主。
# 只刷新容器内缓存，不回写 git；容器重置后以部署仓库为准。
SCHEDULER_ENABLED_ENV = "ENABLE_INTERNAL_SCHEDULER"
SCHEDULER_HOURS_ENV = "REFRESH_SCHEDULE_HOURS"
SCHEDULER_MINUTE_ENV = "REFRESH_SCHEDULE_MINUTE"
SCHEDULER_RUN_ON_START_ENV = "SCHEDULER_RUN_ON_START"
DEFAULT_SCHEDULE_HOURS = "9-17"  # 覆盖国内交易与盘后时段；要全天可设为 0-23
DEFAULT_SCHEDULE_MINUTE = 17  # 错峰到每小时第 17 分，避开整点高负载

_scheduler_lock = threading.Lock()
_scheduler_started = False
_refresh_run_lock = threading.Lock()


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _running_under_tests() -> bool:
    """unittest/pytest 运行时不启动真实调度线程，避免测试意外联网刷新、污染数据。"""
    return "pytest" in sys.modules or "unittest" in sys.modules


def _parse_schedule_hours(raw: str) -> list[int]:
    """解析小时窗口，支持 '9-17' 区间或 '9,10,16' 列表；非法输入回退默认 9-17。"""
    hours: set[int] = set()
    for part in str(raw).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                start_s, end_s = part.split("-", 1)
                start, end = int(start_s), int(end_s)
                if 0 <= start <= end <= 23:
                    hours.update(range(start, end + 1))
            elif 0 <= int(part) <= 23:
                hours.add(int(part))
        except ValueError:
            continue
    return sorted(hours) if hours else list(range(9, 18))


def _seconds_until_next_run(now: datetime, hours: list[int], minute: int) -> float:
    """距下一个触发点的秒数；候选取今天与明天窗口内每小时的第 minute 分。"""
    candidates: list[datetime] = []
    for day_offset in (0, 1):
        day = (now + timedelta(days=day_offset)).date()
        for hour in hours:
            candidates.append(
                datetime(day.year, day.month, day.day, hour, minute, tzinfo=now.tzinfo)
            )
    for candidate in sorted(candidates):
        if candidate > now:
            return max((candidate - now).total_seconds(), 1.0)
    return 3600.0  # 一天内必有候选，此行为兜底


def _run_refresh_safely() -> None:
    """串行执行一轮刷新；已有刷新在进行则跳过，异常只记录不中断调度线程。"""
    if not _refresh_run_lock.acquire(blocking=False):
        return
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - 守护线程不能让异常退出
        print(f"内嵌定时刷新失败：{exc}", flush=True)
    finally:
        _refresh_run_lock.release()


def _scheduler_loop(hours: list[int], minute: int, run_on_start: bool) -> None:
    if run_on_start:
        _run_refresh_safely()
    while True:
        try:
            delay = _seconds_until_next_run(datetime.now(BEIJING_TZ), hours, minute)
        except Exception:  # noqa: BLE001
            delay = 3600.0
        time.sleep(delay)
        _run_refresh_safely()


def start_background_scheduler() -> bool:
    """在常驻部署实例上启动内嵌定时刷新线程（进程内单例，可安全重复调用）。

    默认启用；设 ENABLE_INTERNAL_SCHEDULER=0 关闭（本地/测试建议关闭）。
    小时窗口 REFRESH_SCHEDULE_HOURS 默认 9-17，错峰分钟 REFRESH_SCHEDULE_MINUTE 默认 17；
    SCHEDULER_RUN_ON_START=1 时启动后立即先补一轮（云端冷启动建议开启，本地/测试勿开）。
    """
    global _scheduler_started
    if _running_under_tests():
        return False
    if not _env_flag(SCHEDULER_ENABLED_ENV, True):
        return False
    with _scheduler_lock:
        if _scheduler_started:
            return True
        _scheduler_started = True
    hours = _parse_schedule_hours(os.getenv(SCHEDULER_HOURS_ENV, DEFAULT_SCHEDULE_HOURS))
    try:
        minute = int(os.getenv(SCHEDULER_MINUTE_ENV, str(DEFAULT_SCHEDULE_MINUTE)))
        minute = min(max(minute, 0), 59)
    except ValueError:
        minute = DEFAULT_SCHEDULE_MINUTE
    run_on_start = _env_flag(SCHEDULER_RUN_ON_START_ENV, False)
    thread = threading.Thread(
        target=_scheduler_loop,
        args=(hours, minute, run_on_start),
        name="daily-refresh-scheduler",
        daemon=True,
    )
    thread.start()
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="交易日收盘后后台刷新项目数据")
    parser.add_argument(
        "--force", action="store_true", help="忽略周末判断，强制执行全部数据源校验"
    )
    args = parser.parse_args()
    raise SystemExit(main(force=args.force))
