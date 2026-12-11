# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""交易日收盘后的后台数据刷新入口。

由系统定时任务（如 Windows 任务计划程序 / cron）在 16:00 后调用：
    python daily_refresh.py

默认跳过周六、周日；法定节假日由各数据源更新函数按“无新数据”处理。
逐源校验缓存是否已到应有周期，只对陈旧数据调用既有更新函数；单个源失败不影响其它源。
结果写入 data/daily_refresh_status.json，便于页面或人工核对。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

PROJECT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_DIR))

from cffex_provider import load_if_daily  # noqa: E402
from cffex_provider import update_if_daily  # noqa: E402
from catalyst import build_symbol_report, load_config as load_catalyst_config  # noqa: E402
from catalyst import load_bottom_volume_cache, load_daily, load_watch_daily  # noqa: E402
from catalyst import save_bottom_volume_cache, screen_bottom_volume  # noqa: E402
from customs_provider import load_customs, update_customs  # noqa: E402
from data_io import normalize_input  # noqa: E402
from disclosure_pipeline import DEFAULT_DATA_PATH, load_online_financials  # noqa: E402
from industry_pipeline import load_all_industry_financials  # noqa: E402
from liquidity_sources import (  # noqa: E402
    METRIC_LABELS,
    SOURCE_REGISTRY,
    load_cached_metric,
    update_liquidity_cache,
)
from market_cap_provider import load_market_caps, sync_market_caps  # noqa: E402
from nbs_provider import load_history, update_history  # noqa: E402
from ranking import prepare_growth_metrics, score_snapshot, select_snapshot  # noqa: E402
from regime_provider import compute_or_cached_report, load_cached_report  # noqa: E402
from wechat_export import daily_cache_status, monthly_cache_status, refresh_stale_sources  # noqa: E402

STATUS_PATH = PROJECT_DIR / "data" / "daily_refresh_status.json"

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

# 与观察库页面默认值保持一致，底部放量扫描使用全部 in_watchlist 标的
WATCHLIST_TOP_N = 20
WATCHLIST_MIN_COVERAGE = 0.60


def _write_status(results: list[dict[str, str]], started_at: str, skipped: bool = False) -> None:
    payload: dict[str, Any] = {
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "skipped": skipped,
        "results": results,
    }
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATUS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _build_bottom_volume_source() -> pd.DataFrame:
    """仅在缓存缺失时用本地财报缓存重建一次候选池，返回全部 in_watchlist 标的。"""
    raw_data = load_online_financials(DEFAULT_DATA_PATH)
    if raw_data.empty:
        raw_data = load_all_industry_financials()
    if raw_data.empty:
        raise ValueError("本地没有正式定期报告数据，无法构造底部放量候选池")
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


def refresh_bottom_volume(today: date) -> None:
    """复用已缓存的候选池刷新日线并扫描；仅首次运行时重建观察库排名。"""
    cached = load_bottom_volume_cache()
    source = cached["universe"] if cached is not None else pd.DataFrame()
    if source.empty:
        source = _build_bottom_volume_source()
    if source.empty:
        raise ValueError("底部放量候选池为空，跳过扫描")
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
        frame = load_customs()
        latest = frame["month"].max() if not frame.empty else None
        return monthly_cache_status(latest, release_day=18, today=today)

    def liquidity_check() -> tuple[bool, str]:
        stale_notes: list[str] = []
        fresh_count = 0
        for metric_id, spec in SOURCE_REGISTRY.items():
            frame = load_cached_metric(metric_id)
            latest = frame["date"].max() if not frame.empty else None
            if str(spec.get("frequency", "")).startswith("月"):
                stale, note = monthly_cache_status(latest, release_day=10, today=today)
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

    def market_cap_check() -> tuple[bool, str]:
        frame = load_market_caps()
        latest = pd.to_datetime(frame["quote_date"], errors="coerce").max()
        return daily_cache_status(latest, today=today)

    def bottom_volume_check() -> tuple[bool, str]:
        cached = load_bottom_volume_cache()
        if cached is None:
            return True, "本地无底部放量扫描缓存"
        return daily_cache_status(cached.get("as_of"), today=today)

    def refresh_catalyst() -> None:
        for item in CATALYST_SYMBOLS:
            build_symbol_report(item, config, force_refresh=True)

    def refresh_market_caps() -> None:
        frame = load_all_industry_financials()
        if frame.empty or "company_id" not in frame.columns:
            return
        codes = [str(value).strip() for value in frame["company_id"].dropna().tolist()]
        sync_market_caps(codes, refresh=True)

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
            "update": lambda: update_customs(months=13),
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
            "name": "个股市值行情",
            "check": market_cap_check,
            "update": refresh_market_caps,
        },
        {
            "name": "底部放量观察扫描",
            "check": bottom_volume_check,
            "update": lambda: refresh_bottom_volume(today),
        },
    ]


def main(force: bool = False) -> int:
    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    today = date.today()
    if not force and today.weekday() >= 5:
        message = f"{today.isoformat()} 为非工作日，跳过刷新（如需强制执行请加 --force）。"
        print(message)
        _write_status([{"name": "调度", "status": "skipped", "detail": message}], started_at, True)
        return 0

    config = load_catalyst_config()
    results = refresh_stale_sources(_build_sources(today, config))
    _write_status(results, started_at)

    for item in results:
        print(f"[{item['status']}] {item['name']}：{item['detail']}")
    failed = [item for item in results if item["status"] == "failed"]
    print(f"刷新完成：{len(results)} 个数据源，失败 {len(failed)} 个；状态文件 {STATUS_PATH}")
    return 1 if failed else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="交易日收盘后后台刷新项目数据")
    parser.add_argument(
        "--force", action="store_true", help="忽略周末判断，强制执行全部数据源校验"
    )
    args = parser.parse_args()
    raise SystemExit(main(force=args.force))
