# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""A股沪深两市总换手率（交易所官方概况 + 本地缓存）。

换手率 = 当日沪深两市总成交额 ÷ A股总市值。
沪市取自上交所每日成交概况（成交金额、市价总值），深市取自深交所每日概况
（成交金额、总市值），均为交易所官网数据，不使用第三方行情快照。

缓存文件：``data/a_share_turnover.csv``，列 ``date / amount_yi / market_cap_yi /
turnover_rate / retrieved_at``；每次更新覆盖为最新一个交易日快照。
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pandas as pd

DEFAULT_CACHE_PATH = Path(__file__).resolve().parent / "data" / "a_share_turnover.csv"
COLUMNS = ["date", "amount_yi", "market_cap_yi", "turnover_rate", "retrieved_at"]
HISTORY_CACHE_PATH = Path(__file__).resolve().parent / "data" / "a_share_turnover_history.csv"
HISTORY_COLUMNS = ["date", "turnover_rate", "monthly_amount_yi", "market_cap_yi"]
DAILY_TURNOVER_CACHE_PATH = Path(__file__).resolve().parent / "data" / "a_share_daily_turnover.csv"
DAILY_TURNOVER_COLUMNS = ["date", "turnover_rate", "amount_yi", "market_cap_yi"]
# 日换手率序列的起点；之后每日增量追加，不再截断到近一个月。
DAILY_TURNOVER_START = "2026-06-01"


class AShareOverviewError(RuntimeError):
    """A股换手率取数失败。"""


def _exchange_day_summary(ak: object, day: pd.Timestamp) -> tuple[float, float] | None:
    """取某交易日的沪深合计（总成交额亿元, 总市值亿元）；失败或未发布返回 None。"""
    day_code = day.strftime("%Y%m%d")
    try:
        sse = ak.stock_sse_deal_daily(date=day_code).set_index("单日情况")["股票"]
        sh_amount = float(sse["成交金额"])  # 亿元
        sh_cap = float(sse["市价总值"])  # 亿元
        szse = ak.stock_szse_summary(date=day_code)
        stock_rows = szse[szse["证券类别"] == "股票"]
        if stock_rows.empty:
            return None
        row = stock_rows.iloc[0]
        sz_amount = float(row["成交金额"]) / 1e8  # 元 -> 亿元
        sz_cap = float(row["总市值"]) / 1e8  # 元 -> 亿元
    except Exception:
        return None
    amount = sh_amount + sz_amount
    cap = sh_cap + sz_cap
    if cap <= 0:
        return None
    return amount, cap


def _latest_trade_dates(days: int) -> pd.DatetimeIndex:
    """返回截至今日最近约 ``days`` 个自然日对应的交易日序列（升序）。"""
    import akshare as ak

    calendar = ak.tool_trade_date_hist_sina()
    trade_dates = pd.to_datetime(calendar["trade_date"]).sort_values().reset_index(drop=True)
    today = pd.Timestamp(date.today()).normalize()
    return trade_dates[trade_dates <= today].tail(_approx_trading_days(days))


def _trade_dates_from(start: str) -> pd.DatetimeIndex:
    """返回从 ``start``（含）到今日的交易日序列（升序）。"""
    import akshare as ak

    calendar = ak.tool_trade_date_hist_sina()
    trade_dates = pd.to_datetime(calendar["trade_date"]).sort_values().reset_index(drop=True)
    today = pd.Timestamp(date.today()).normalize()
    start_ts = pd.Timestamp(start).normalize()
    return trade_dates[(trade_dates >= start_ts) & (trade_dates <= today)]


def fetch_a_share_turnover() -> pd.DataFrame:
    """抓取沪深两市最近一个交易日总成交额与总市值，返回单行 DataFrame。"""
    try:
        import akshare as ak
    except ImportError as exc:  # pragma: no cover - 依赖缺失时由调用方提示
        raise AShareOverviewError("缺少 akshare，请先安装 requirements.txt") from exc

    for day in reversed(_latest_trade_dates(7).to_list()):
        summary = _exchange_day_summary(ak, day)
        if summary is None:
            continue
        amount, cap = summary
        day_text = day.strftime("%Y-%m-%d")
        retrieved = date.today().isoformat()
        return pd.DataFrame(
            [
                {
                    "date": day_text,
                    "amount_yi": round(amount, 2),
                    "market_cap_yi": round(cap, 2),
                    "turnover_rate": round(amount / cap * 100, 4),
                    "retrieved_at": retrieved,
                }
            ],
            columns=COLUMNS,
        )
    raise AShareOverviewError("未能取到沪深交易所最近交易日的成交概况")


def load_cached_turnover() -> pd.DataFrame:
    """读本地缓存；无缓存返回空 DataFrame。"""
    if not DEFAULT_CACHE_PATH.exists():
        return pd.DataFrame(columns=COLUMNS)
    frame = pd.read_csv(DEFAULT_CACHE_PATH, encoding="utf-8-sig")
    for column in COLUMNS:
        if column not in frame.columns:
            frame[column] = pd.NA
    frame["amount_yi"] = pd.to_numeric(frame["amount_yi"], errors="coerce")
    frame["market_cap_yi"] = pd.to_numeric(frame["market_cap_yi"], errors="coerce")
    frame["turnover_rate"] = pd.to_numeric(frame["turnover_rate"], errors="coerce")
    return frame[COLUMNS].dropna(subset=["date"]).reset_index(drop=True)


def save_turnover(frame: pd.DataFrame) -> None:
    """写本地缓存（覆盖为最新一行快照）。"""
    if frame.empty:
        return
    DEFAULT_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    frame[COLUMNS].to_csv(DEFAULT_CACHE_PATH, index=False, encoding="utf-8-sig")


def fetch_a_share_turnover_history(start_year: int = 2014) -> pd.DataFrame:
    """抓取沪深两市 2014 年以来「月均日换手率」历史。

    月均日换手率 = 月成交额 ÷ 当月交易日数 ÷ 月末总市值，量级与「当日换手率」一致
    （约 1%~3%）。月度市值与成交额取自东财宏观月度库（非 push2 快照），交易日数用
    上证指数日线按月计数（新浪，非东财限流接口）。
    """
    try:
        import akshare as ak
    except ImportError as exc:  # pragma: no cover - 依赖缺失时由调用方提示
        raise AShareOverviewError("缺少 akshare，请先安装 requirements.txt") from exc

    monthly = ak.macro_china_stock_market_cap()
    dates: list[pd.Timestamp] = []
    for text in monthly["数据日期"]:
        match = re.match(r"(\d{4})年(\d{1,2})月份", str(text))
        if not match:
            dates.append(pd.NaT)
            continue
        dates.append(
            pd.Timestamp(int(match.group(1)), int(match.group(2)), 1) + pd.offsets.MonthEnd(0)
        )
    monthly["date"] = dates
    monthly["amount_yi"] = (
        pd.to_numeric(monthly["成交金额-上海"], errors="coerce")
        + pd.to_numeric(monthly["成交金额-深圳"], errors="coerce")
    )
    monthly["cap_yi"] = (
        pd.to_numeric(monthly["市价总值-上海"], errors="coerce")
        + pd.to_numeric(monthly["市价总值-深圳"], errors="coerce")
    )
    monthly = monthly.dropna(subset=["date", "amount_yi", "cap_yi"])
    monthly = monthly[monthly["date"] >= pd.Timestamp(f"{start_year}-01-01")].copy()

    sse = ak.stock_zh_index_daily(symbol="sh000001")
    sse_dates = pd.to_datetime(sse["date"])
    trade_days = sse_dates.groupby(sse_dates.dt.to_period("M")).size()

    records: list[dict] = []
    for _, row in monthly.iterrows():
        period = row["date"].to_period("M")
        days = int(trade_days.get(period, 21))
        rate = (row["amount_yi"] / days) / row["cap_yi"] * 100
        records.append(
            {
                "date": row["date"].date().isoformat(),
                "turnover_rate": round(float(rate), 4),
                "monthly_amount_yi": round(float(row["amount_yi"]), 2),
                "market_cap_yi": round(float(row["cap_yi"]), 2),
            }
        )
    return pd.DataFrame(records, columns=HISTORY_COLUMNS).sort_values("date").reset_index(drop=True)


def load_cached_turnover_history() -> pd.DataFrame:
    """读历史缓存；无缓存返回空 DataFrame。"""
    if not HISTORY_CACHE_PATH.exists():
        return pd.DataFrame(columns=HISTORY_COLUMNS)
    frame = pd.read_csv(HISTORY_CACHE_PATH, encoding="utf-8-sig")
    for column in HISTORY_COLUMNS:
        if column not in frame.columns:
            frame[column] = pd.NA
    for column in ("turnover_rate", "monthly_amount_yi", "market_cap_yi"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame[HISTORY_COLUMNS].dropna(subset=["date"]).reset_index(drop=True)


def save_turnover_history(frame: pd.DataFrame) -> None:
    """写历史缓存。"""
    if frame.empty:
        return
    HISTORY_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    frame[HISTORY_COLUMNS].to_csv(HISTORY_CACHE_PATH, index=False, encoding="utf-8-sig")


def _approx_trading_days(days: int) -> int:
    """约 ``days`` 个自然日对应的交易日数（5/7 折算，下限 5）。"""
    return max(5, round(days * 5 / 7))


def fetch_a_share_daily_turnover(start: str = DAILY_TURNOVER_START) -> pd.DataFrame:
    """抓取自 ``start``（含）以来每个交易日的换手率 = 当日沪深两市总成交额 ÷ 总市值。

    沪市取上交所每日成交概况（``stock_sse_deal_daily``，成交金额、市价总值），
    深市取深交所每日概况（``stock_szse_summary``，成交金额、总市值），两者均支持
    历史日期，属交易所官方数据。交易日由新浪交易日历 ``tool_trade_date_hist_sina``
    给出；单个交易日取数失败时跳过，不影响整体。
    """
    try:
        import akshare as ak
    except ImportError as exc:  # pragma: no cover - 依赖缺失时由调用方提示
        raise AShareOverviewError("缺少 akshare，请先安装 requirements.txt") from exc

    trade_dates = _trade_dates_from(start)

    records: list[dict[str, float | str]] = []
    for day in trade_dates:
        summary = _exchange_day_summary(ak, day)
        if summary is None:
            continue
        amount, cap = summary
        records.append(
            {
                "date": day.strftime("%Y-%m-%d"),
                "turnover_rate": round(amount / cap * 100, 4),
                "amount_yi": round(amount, 2),
                "market_cap_yi": round(cap, 2),
            }
        )
    return pd.DataFrame(records, columns=DAILY_TURNOVER_COLUMNS)


def load_cached_daily_turnover() -> pd.DataFrame:
    """读日换手率缓存；无缓存返回空 DataFrame。"""
    if not DAILY_TURNOVER_CACHE_PATH.exists():
        return pd.DataFrame(columns=DAILY_TURNOVER_COLUMNS)
    frame = pd.read_csv(DAILY_TURNOVER_CACHE_PATH, encoding="utf-8-sig")
    for column in DAILY_TURNOVER_COLUMNS:
        if column not in frame.columns:
            frame[column] = pd.NA
    for column in ("turnover_rate", "amount_yi", "market_cap_yi"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame[DAILY_TURNOVER_COLUMNS].dropna(subset=["date"]).reset_index(drop=True)


def save_daily_turnover(frame: pd.DataFrame) -> None:
    """把日换手率合并进缓存（按日期去重、新值覆盖旧值、持续追加）。"""
    if frame is None or getattr(frame, "empty", True):
        return
    incoming = frame[DAILY_TURNOVER_COLUMNS].copy()
    existing = load_cached_daily_turnover()
    merged = (
        pd.concat([existing, incoming], ignore_index=True)
        .drop_duplicates(subset=["date"], keep="last")
        .sort_values("date")
        .reset_index(drop=True)
    )
    DAILY_TURNOVER_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    merged[DAILY_TURNOVER_COLUMNS].to_csv(
        DAILY_TURNOVER_CACHE_PATH, index=False, encoding="utf-8-sig"
    )


def update_daily_turnover_cache(start: str = DAILY_TURNOVER_START) -> pd.DataFrame:
    """增量更新日换手率：从缓存最后一日之后（首次为 ``start``）拉到今日并合并。"""
    existing = load_cached_daily_turnover()
    if existing.empty:
        fetch_start = start
    else:
        last = pd.to_datetime(existing["date"]).max()
        fetch_start = (last + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    frame = fetch_a_share_daily_turnover(start=fetch_start)
    if not frame.empty:
        save_daily_turnover(frame)
    return load_cached_daily_turnover()
