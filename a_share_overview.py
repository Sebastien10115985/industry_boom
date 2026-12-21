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
DAILY_AMOUNT_CACHE_PATH = Path(__file__).resolve().parent / "data" / "a_share_daily_amount.csv"
DAILY_AMOUNT_COLUMNS = ["date", "amount_yi"]


class AShareOverviewError(RuntimeError):
    """A股换手率取数失败。"""


def fetch_a_share_turnover() -> pd.DataFrame:
    """抓取沪深两市当日总成交额与总市值，返回单行 DataFrame。"""
    try:
        import akshare as ak
    except ImportError as exc:  # pragma: no cover - 依赖缺失时由调用方提示
        raise AShareOverviewError("缺少 akshare，请先安装 requirements.txt") from exc

    # 沪市：成交金额、市价总值（亿元）
    sse = ak.stock_sse_deal_daily().set_index("单日情况")["股票"]
    sh_amount = float(sse["成交金额"])
    sh_cap = float(sse["市价总值"])

    # 深市：证券类别为「股票」的合计行（成交金额、总市值单位元 → 亿元）
    sz = ak.stock_szse_summary()
    stock_rows = sz[sz["证券类别"] == "股票"]
    if stock_rows.empty:
        raise AShareOverviewError("深交所概况未返回「股票」合计行")
    stock_row = stock_rows.iloc[0]
    sz_amount = float(stock_row["成交金额"]) / 1e8
    sz_cap = float(stock_row["总市值"]) / 1e8

    amount = sh_amount + sz_amount
    cap = sh_cap + sz_cap
    if cap <= 0:
        raise AShareOverviewError("A股总市值为 0，无法计算换手率")
    rate = amount / cap * 100
    today = date.today().isoformat()
    return pd.DataFrame(
        [
            {
                "date": today,
                "amount_yi": round(amount, 2),
                "market_cap_yi": round(cap, 2),
                "turnover_rate": round(rate, 4),
                "retrieved_at": today,
            }
        ],
        columns=COLUMNS,
    )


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


def fetch_a_share_daily_amount(years: int = 1) -> pd.DataFrame:
    """抓取沪深两市每日成交额（上证综指 + 深证综指成交额之和，亿元）。

    数据源为东方财富指数历史行情（``stock_zh_index_daily_em``），返回最近 ``years`` 年
    的日频成交额序列。
    """
    try:
        import akshare as ak
    except ImportError as exc:  # pragma: no cover - 依赖缺失时由调用方提示
        raise AShareOverviewError("缺少 akshare，请先安装 requirements.txt") from exc

    sh = ak.stock_zh_index_daily_em(symbol="sh000001")
    sz = ak.stock_zh_index_daily_em(symbol="sz399106")
    sh = sh[["date", "amount"]].rename(columns={"amount": "sh_amount"})
    sz = sz[["date", "amount"]].rename(columns={"amount": "sz_amount"})
    merged = pd.merge(sh, sz, on="date", how="inner")
    merged["date"] = pd.to_datetime(merged["date"])
    merged["amount_yi"] = (
        pd.to_numeric(merged["sh_amount"], errors="coerce")
        + pd.to_numeric(merged["sz_amount"], errors="coerce")
    ) / 1e8
    cutoff = pd.Timestamp(date.today()) - pd.DateOffset(years=years)
    merged = merged[merged["date"] >= cutoff]
    result = merged[["date", "amount_yi"]].sort_values("date").reset_index(drop=True)
    result["date"] = result["date"].dt.strftime("%Y-%m-%d")
    result["amount_yi"] = result["amount_yi"].round(2)
    return result


def load_cached_daily_amount() -> pd.DataFrame:
    """读日成交额缓存；无缓存返回空 DataFrame。"""
    if not DAILY_AMOUNT_CACHE_PATH.exists():
        return pd.DataFrame(columns=DAILY_AMOUNT_COLUMNS)
    frame = pd.read_csv(DAILY_AMOUNT_CACHE_PATH, encoding="utf-8-sig")
    for column in DAILY_AMOUNT_COLUMNS:
        if column not in frame.columns:
            frame[column] = pd.NA
    frame["amount_yi"] = pd.to_numeric(frame["amount_yi"], errors="coerce")
    return frame[DAILY_AMOUNT_COLUMNS].dropna(subset=["date"]).reset_index(drop=True)


def save_daily_amount(frame: pd.DataFrame) -> None:
    """写日成交额缓存。"""
    if frame.empty:
        return
    DAILY_AMOUNT_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    frame[DAILY_AMOUNT_COLUMNS].to_csv(DAILY_AMOUNT_CACHE_PATH, index=False, encoding="utf-8-sig")
