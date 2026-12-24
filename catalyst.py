# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""消息催化页的纯技术模块：期货日线、价格分位评分、状态与价量提示。

数据：akshare ``futures_zh_daily_sina``（新浪期货连续合约日线）。
缓存：``data/catalyst/<代码>_daily.csv``、``score_<代码>.csv``、``meta_<代码>.json``；
提示落盘 ``data/catalyst/alerts.json``。日线与参数指纹命中时直接读回缓存。
参数：``config/catalyst.json``，与宽基牛熊参数完全独立。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Callable

import pandas as pd

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = PROJECT_DIR / "config" / "catalyst.json"
DATA_DIR = PROJECT_DIR / "data" / "catalyst"
DEFAULT_ALERTS_PATH = DATA_DIR / "alerts.json"
# 旧版单文件，仅用于迁移；新版按标的存到 KEYWORDS_DIR 下并随仓库分发
DEFAULT_KEYWORDS_PATH = DATA_DIR / "keywords.json"
KEYWORDS_DIR = DATA_DIR / "keywords"
DEFAULT_EVENTS_PATH = DATA_DIR / "events.json"
DEFAULT_BOTTOM_VOLUME_CACHE_PATH = DATA_DIR / "bottom_volume_pool.json"
DEFAULT_BULLISH_CANDLE_CACHE_PATH = DATA_DIR / "bullish_candle_pool.json"

DEFAULT_SYMBOLS: list[dict[str, str]] = [
    {"code": "SC0", "name": "原油连续", "source_symbol": "SC0"},
]

# 默认关键词只覆盖供需、库存、价格与宏观数据口径，不含政治/政策/地缘类词。
DEFAULT_KEYWORDS: dict[str, list[str]] = {
    "SC0": ["原油库存", "炼厂开工率", "美国产量", "美元指数", "全球需求", "成品油裂解价差"],
    "CU0": ["铜库存", "铜精矿", "冶炼厂开工", "沪铜", "铜价", "电网投资"],
    "LC0": ["碳酸锂", "锂矿", "锂盐", "动力电池", "新能源车", "储能需求"],
    "AU0": ["黄金", "金价", "黄金期货", "贵金属", "避险需求", "央行购金"],
    "AG0": ["白银", "银价", "白银期货", "贵金属", "光伏用银", "工业需求"],
}

DAILY_COLUMNS = ["date", "open", "high", "low", "close", "volume", "hold", "settle"]

# 观察库「底部放量观察」口径：
# - 近 40 个交易日（约两个月）未创 250 日新低；
# - 近 15 个交易日收阳线占比 > 55%；
# - 近 10 个交易日收阳日均成交额 > 收阴日均成交额 15% 以上；
# - 近 3 日成交额均值 > 前 3 日成交额均值。
BOTTOM_PRICE_WINDOW = 250
BOTTOMING_DAYS = 40
BOTTOM_UP_RATIO_DAYS = 15
BOTTOM_MIN_UP_RATIO = 0.55
BOTTOM_AMOUNT_DAYS = 10
BOTTOM_AMOUNT_UP_EDGE = 0.15
BOTTOM_VOLUME_COMPARE_DAYS = 3
BOTTOM_VOLUME_UNIVERSE_COLUMNS = (
    "company_id",
    "company_name",
    "weighted_score",
    "industry_l3_name",
    "rank_model_label",
)
BOTTOM_VOLUME_RESULT_COLUMNS = (
    "证券代码",
    "公司名称",
    "三级行业",
    "模型",
    "综合得分",
    "最新价",
    "筑底交易日",
    "近15日收阳占比",
    "近10日阳阴成交额比",
    "近3日较前3日放量",
    "近3日日均成交额(亿元)",
    "数据日期",
)
# 「收阳观察」口径：近 15 个交易日中收阳线（收盘价 > 开盘价）占比大于 70%。
BULLISH_CANDLE_RECENT_DAYS = 15
BULLISH_CANDLE_MIN_UP_RATIO = 0.70
BULLISH_CANDLE_UNIVERSE_COLUMNS = BOTTOM_VOLUME_UNIVERSE_COLUMNS
BULLISH_CANDLE_RESULT_COLUMNS = (
    "证券代码",
    "公司名称",
    "三级行业",
    "模型",
    "综合得分",
    "收阳线天数",
    "数据日期",
)

# 底部放量观察不纳入风险警示标的：不扫描、不展示、不写入/推送消息。
ST_NAME_PREFIXES = ("ST", "*ST", "S*ST", "SST")

# 观察库「次新观察池」口径：申万三级成份股、上市两年内、近 20 个交易日日均成交额 > 10 亿元。
RECENT_LISTING_YEARS = 2
RECENT_AMOUNT_LOOKBACK_DAYS = 20
RECENT_MIN_AVG_AMOUNT = 1e9
RECENT_LISTING_CATALOG_PATH = PROJECT_DIR / "catalog" / "sw_l3_constituents.csv"
RECENT_LISTING_FINANCING_PATH = PROJECT_DIR / "data" / "financing_dividend.csv"
RECENT_LISTING_SOURCE_COLUMNS = (
    "证券代码",
    "公司名称",
    "申万三级行业",
    "上市日期",
)
RECENT_LISTING_RESULT_COLUMNS = (
    *RECENT_LISTING_SOURCE_COLUMNS,
    "近20日日均成交额(亿元)",
    "数据日期",
)

# 规则口径变更时递增，让缓存因签名变化自动全量重建提示
RULE_VERSION = 2
_COLUMN_MAP = {
    "日期": "date",
    "开盘价": "open",
    "最高价": "high",
    "最低价": "low",
    "收盘价": "close",
    "成交量": "volume",
    "持仓量": "hold",
    "动态结算价": "settle",
}

STATE_LABELS = {
    "DEEP_BULL": "深牛",
    "BULL": "牛",
    "RANGE": "震荡",
    "BEAR": "熊",
    "DEEP_BEAR": "深熊",
    "INSUFFICIENT": "样本不足",
}


class CatalystError(RuntimeError):
    """行情采集、配置或计算失败。"""


@dataclass
class CatalystConfig:
    """消息催化页独立参数。默认窗口 250，可扩展到 1250。"""

    symbols: list[dict[str, str]] = field(
        default_factory=lambda: [dict(item) for item in DEFAULT_SYMBOLS]
    )
    window: int = 250
    bull: float = 50.0
    deep_bull: float = 80.0
    bear: float = -50.0
    deep_bear: float = -80.0
    lookback: int = 250
    no_new_days: int = 5
    big_move_pct: float = 3.0
    drawdown_pct: float = 30.0
    keep_alerts: int = 500

    def __post_init__(self) -> None:
        self.window = int(self.window)
        self.lookback = int(self.lookback)
        self.no_new_days = int(self.no_new_days)
        self.bull = float(self.bull)
        self.deep_bull = float(self.deep_bull)
        self.bear = float(self.bear)
        self.deep_bear = float(self.deep_bear)
        self.big_move_pct = float(self.big_move_pct)
        self.drawdown_pct = float(self.drawdown_pct)
        self.keep_alerts = int(self.keep_alerts)
        self._validate()

    def _validate(self) -> None:
        if self.window < 20:
            raise CatalystError("分位窗口不能小于 20 个交易日")
        if self.lookback < 20:
            raise CatalystError("高低点回看窗口不能小于 20 个交易日")
        if self.no_new_days < 1:
            raise CatalystError("不再新高/新低确认天数必须大于 0")
        if not (self.deep_bear < self.bear < self.bull < self.deep_bull):
            raise CatalystError("阈值必须满足 深熊 < 熊 < 牛 < 深牛")
        if self.big_move_pct <= 0 or self.drawdown_pct <= 0:
            raise CatalystError("大涨大跌与涨跌幅阈值必须大于 0")
        if not self.symbols:
            raise CatalystError("至少需要配置一个标的")
        codes = [str(item.get("code", "")) for item in self.symbols]
        if len(set(codes)) != len(codes) or any(not code for code in codes):
            raise CatalystError("标的代码重复或为空")

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbols": [dict(item) for item in self.symbols],
            "window": self.window,
            "bull": self.bull,
            "deep_bull": self.deep_bull,
            "bear": self.bear,
            "deep_bear": self.deep_bear,
            "lookback": self.lookback,
            "no_new_days": self.no_new_days,
            "big_move_pct": self.big_move_pct,
            "drawdown_pct": self.drawdown_pct,
            "keep_alerts": self.keep_alerts,
        }

    def symbol_by_code(self, code: str) -> dict[str, str]:
        for item in self.symbols:
            if str(item.get("code")) == code:
                return dict(item)
        raise CatalystError(f"未配置的标的：{code}")


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> CatalystConfig:
    source = Path(path)
    if not source.exists():
        config = CatalystConfig()
        save_config(config, source)
        return config
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CatalystError(f"参数文件读取失败：{exc}") from exc
    defaults = CatalystConfig().to_dict()
    defaults.update(payload)
    return CatalystConfig(**defaults)


def save_config(config: CatalystConfig, path: str | Path = DEFAULT_CONFIG_PATH) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(config.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return target


def _atomic_write_json(payload: Any, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp_name = tempfile.mkstemp(dir=str(target.parent), suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=1)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _read_json(path: str | Path, default: Any) -> Any:
    source = Path(path)
    if not source.exists():
        return default
    try:
        return json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _safe_code(code: str) -> str:
    return "".join(char if char.isalnum() else "_" for char in str(code))


def daily_path(code: str) -> Path:
    return DATA_DIR / f"{_safe_code(code)}_daily.csv"


def _normalise_daily(frame: pd.DataFrame, code: str) -> pd.DataFrame:
    data = frame.rename(columns=_COLUMN_MAP).copy()
    if "date" not in data.columns and isinstance(data.index, pd.DatetimeIndex):
        data = data.reset_index()
    missing = [column for column in DAILY_COLUMNS if column not in data.columns]
    if missing:
        raise CatalystError(f"{code} 日线字段缺失：{missing}")
    data["date"] = pd.to_datetime(data["date"], errors="coerce")
    data = data.dropna(subset=["date"])
    for column in DAILY_COLUMNS[1:]:
        data[column] = pd.to_numeric(data[column], errors="coerce")
    data = data.sort_values("date").drop_duplicates("date", keep="last")
    if data.empty:
        raise CatalystError(f"{code} 日线为空")
    return data.set_index("date")[DAILY_COLUMNS[1:]].sort_index()


def fetch_daily(source_symbol: str, code: str) -> pd.DataFrame:
    """拉取连续合约日线。返回带 DatetimeIndex 的标准列。"""
    try:
        import akshare as ak
    except ImportError as exc:  # pragma: no cover - 依赖缺失路径
        raise CatalystError("缺少 akshare，请先安装 requirements.txt") from exc
    try:
        raw = ak.futures_zh_daily_sina(symbol=source_symbol)
    except Exception as exc:
        raise CatalystError(f"{code} 日线拉取失败：{exc}") from exc
    return _normalise_daily(raw, code)


_V8_WARMUP_LOCK = Lock()
_V8_WARMUP_DONE = False


def _ensure_v8_ready() -> None:
    """启动并发扫描前先串行初始化一次 V8，避免原生层竞态崩溃。

    akshare 的新浪个股日线（``stock_zh_a_daily``）每次调用都会创建
    ``py_mini_racer.MiniRacer()`` 执行 JS 解密。多个线程同时首次初始化
    V8 时，PartitionAlloc 的 ``Check failed: !IsConfigurablePoolInitialized()``
    会直接终止整个进程（无 Python traceback）。预热一次后并发创建上下文即安全。
    """
    global _V8_WARMUP_DONE
    with _V8_WARMUP_LOCK:
        if _V8_WARMUP_DONE:
            return
        _V8_WARMUP_DONE = True
        try:
            import py_mini_racer
        except ImportError:
            return
        try:
            py_mini_racer.MiniRacer()
        except Exception:
            # 缺 DLL 或原生初始化失败时按原有路径走，由取数函数报错。
            pass


def fetch_stock_daily(symbol: str, code: str) -> pd.DataFrame:
    """拉取 A 股前复权日线；补齐期货标准列后复用同一套缓存格式。"""
    try:
        import akshare as ak
    except ImportError as exc:  # pragma: no cover - 依赖缺失路径
        raise CatalystError("缺少 akshare，请先安装 requirements.txt") from exc
    try:
        raw = ak.stock_zh_a_daily(symbol=symbol, adjust="qfq")
    except Exception as exc:
        raise CatalystError(f"{code} 股票日线拉取失败：{exc}") from exc
    data = raw.copy()
    data["hold"] = pd.NA
    data["settle"] = pd.NA
    return _normalise_daily(data, code)


def load_daily(code: str, path: str | Path | None = None) -> pd.DataFrame:
    source = Path(path) if path is not None else daily_path(code)
    if not source.exists():
        return pd.DataFrame(columns=DAILY_COLUMNS)
    try:
        frame = pd.read_csv(source, dtype={"date": str}, encoding="utf-8-sig")
    except (OSError, ValueError) as exc:
        raise CatalystError(f"{code} 本地日线读取失败：{exc}") from exc
    return _normalise_daily(frame, code)


def save_daily(code: str, frame: pd.DataFrame, path: str | Path | None = None) -> Path:
    target = Path(path) if path is not None else daily_path(code)
    target.parent.mkdir(parents=True, exist_ok=True)
    out = frame.reset_index()[["date", *DAILY_COLUMNS[1:]]]
    out.to_csv(target, index=False, encoding="utf-8-sig")
    return target


def load_or_fetch_daily(
    item: dict[str, str],
    force_refresh: bool = False,
    fetcher: Callable[[str, str], pd.DataFrame] | None = None,
) -> tuple[pd.DataFrame, str, str]:
    """返回（日线, 来源, 警告）。联网失败时回退缓存。"""
    code = str(item["code"])
    source_symbol = str(item.get("source_symbol", code))
    cached = load_daily(code)
    if not force_refresh and not cached.empty:
        return cached, "cache", ""
    kind = str(item.get("kind", "futures"))
    fetch = fetcher or (fetch_stock_daily if kind == "stock" else fetch_daily)
    try:
        fresh = fetch(source_symbol, code)
    except Exception as exc:
        if not cached.empty:
            return cached, "cache", f"{code} 联网更新失败，沿用本地缓存：{exc}"
        raise
    save_daily(code, fresh)
    return fresh, "akshare", ""


def stock_source_symbol(company_id: object) -> str:
    """把 000612.SZ / 600938.SH 转成新浪日线需要的 sz000612 / sh600938。"""
    text = str(company_id).strip().upper()
    code, _, market = text.partition(".")
    code = code.zfill(6)
    if not market:
        if code.startswith(("6", "9")):
            market = "SH"
        elif code.startswith(("0", "2", "3")):
            market = "SZ"
        elif code.startswith(("4", "8")):
            market = "BJ"
        else:
            market = "SH"
    prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(market, "sh")
    return f"{prefix}{code}"


def _bottoming_day_count(low: pd.Series, window: int) -> int:
    """距上一次创 window 日新低的交易日数，越大表示筑底越久。"""
    values = pd.to_numeric(low, errors="coerce")
    if values.empty:
        return 0
    rolling_min = values.rolling(int(window), min_periods=1).min()
    new_low = values < rolling_min.shift(1) - 1e-9
    new_low.iloc[0] = True
    last_pos = new_low[new_low.fillna(False)].index[-1]
    return int(len(values) - 1 - values.index.get_loc(last_pos))


def bottom_volume_signal(
    daily: pd.DataFrame,
    *,
    price_window: int = BOTTOM_PRICE_WINDOW,
    bottoming_days: int = BOTTOMING_DAYS,
    up_ratio_days: int = BOTTOM_UP_RATIO_DAYS,
    min_up_ratio: float = BOTTOM_MIN_UP_RATIO,
    amount_days: int = BOTTOM_AMOUNT_DAYS,
    up_edge: float = BOTTOM_AMOUNT_UP_EDGE,
    compare_days: int = BOTTOM_VOLUME_COMPARE_DAYS,
) -> dict[str, Any] | None:
    """判断长期筑底、近期收阳占优且成交额放大；不满足返回 None。

    口径：近 40 日未创 250 日新低；近 15 日收阳线占比 > 55%；
    近 10 日收阳日成交额均值 > 收阴日均值 × (1 + 15%)；
    近 3 日成交额均值 > 前 3 日成交额均值。成交额代理为收盘价 × 成交量，
    阳线按收盘价 > 开盘价、阴线按收盘价 < 开盘价判定（平盘不计入两组）。
    """
    frame = daily
    if "date" in frame.columns:
        frame = _normalise_daily(frame, "screen")
    frame = frame.dropna(subset=["open", "close", "low", "volume"])
    if len(frame) < price_window:
        return None

    bottom_days = _bottoming_day_count(frame["low"], price_window)
    if bottom_days < bottoming_days:
        return None

    close = pd.to_numeric(frame["close"], errors="coerce")
    open_ = pd.to_numeric(frame["open"], errors="coerce")
    volume = pd.to_numeric(frame["volume"], errors="coerce")
    amount = close * volume

    recent = frame.tail(up_ratio_days)
    up_ratio = float(
        (
            pd.to_numeric(recent["close"], errors="coerce")
            > pd.to_numeric(recent["open"], errors="coerce")
        ).mean()
    )
    if up_ratio <= min_up_ratio:
        return None

    recent_amount = amount.tail(amount_days)
    recent_close = close.tail(amount_days)
    recent_open = open_.tail(amount_days)
    up_amount = recent_amount[recent_close > recent_open]
    down_amount = recent_amount[recent_close < recent_open]
    if up_amount.empty or down_amount.empty:
        return None
    up_mean = float(up_amount.mean())
    down_mean = float(down_amount.mean())
    if down_mean <= 0 or up_mean <= down_mean * (1 + up_edge):
        return None
    up_vs_down = up_mean / down_mean

    recent3 = amount.tail(compare_days)
    prev3 = amount.iloc[-2 * compare_days : -compare_days]
    if len(recent3) < compare_days or len(prev3) < compare_days:
        return None
    recent3_mean = float(recent3.mean())
    prev3_mean = float(prev3.mean())
    if prev3_mean <= 0 or recent3_mean <= prev3_mean:
        return None

    last_date = frame.index[-1]
    date_text = last_date.date().isoformat() if hasattr(last_date, "date") else str(last_date)[:10]
    return {
        "最新价": float(close.iloc[-1]),
        "筑底交易日": bottom_days,
        "近15日收阳占比": up_ratio,
        "近10日阳阴成交额比": up_vs_down,
        "近3日较前3日放量": recent3_mean / prev3_mean,
        "近3日日均成交额(亿元)": recent3_mean / 1e8,
        "数据日期": date_text,
    }


def is_st_name(name: object) -> bool:
    """识别 ST / *ST / S*ST / SST 等风险警示标的名称（忽略大小写与空格）。"""
    label = str(name or "").strip().upper().replace(" ", "")
    return label.startswith(ST_NAME_PREFIXES)


def exclude_st_stocks(frame: pd.DataFrame, name_column: str) -> pd.DataFrame:
    """从候选池或结果池剔除 ST 标的；缺列或空表时原样返回。"""
    if frame is None or getattr(frame, "empty", False) or name_column not in frame.columns:
        return frame
    return frame.loc[~frame[name_column].map(is_st_name)].reset_index(drop=True)


def bullish_candle_signal(
    daily: pd.DataFrame,
    *,
    recent_days: int = BULLISH_CANDLE_RECENT_DAYS,
    min_up_ratio: float = BULLISH_CANDLE_MIN_UP_RATIO,
) -> dict[str, Any] | None:
    """近 ``recent_days`` 根 K 线中收阳线占比大于阈值时返回明细。

    阳线按收盘价 > 开盘价判定；窗口必须完整，占比严格大于阈值
    （默认 15 日、70%，即至少 11 根阳线）。
    """
    frame = daily
    if "date" in frame.columns:
        frame = _normalise_daily(frame, "screen")
    frame = frame.dropna(subset=["open", "close"])
    if len(frame) < recent_days:
        return None
    recent = frame.tail(recent_days)
    up_days = int(
        (
            pd.to_numeric(recent["close"], errors="coerce")
            > pd.to_numeric(recent["open"], errors="coerce")
        ).sum()
    )
    if up_days / recent_days <= min_up_ratio:
        return None
    last_date = frame.index[-1]
    date_text = last_date.date().isoformat() if hasattr(last_date, "date") else str(last_date)[:10]
    return {"收阳线天数": up_days, "数据日期": date_text}


def _screen_watchlist(
    watchlist: pd.DataFrame,
    *,
    daily_loader: Callable[[str], pd.DataFrame],
    evaluate: Callable[[pd.DataFrame], dict[str, Any] | None],
    result_columns: tuple[str, ...],
    sort_by: list[str],
    ascending: list[bool],
    progress: Callable[[int, int], None] | None,
    max_workers: int,
) -> tuple[pd.DataFrame, list[str]]:
    """观察库扫描通用骨架：剔除 ST、并发加载日线、统一列顺序与排序。"""
    required = {"company_id", "company_name", "weighted_score"}
    missing = required.difference(watchlist.columns)
    if missing:
        raise ValueError(f"缺少观察库字段：{', '.join(sorted(missing))}")
    watchlist = exclude_st_stocks(watchlist, "company_name")
    if watchlist.empty:
        return pd.DataFrame(columns=result_columns), []

    rows = watchlist.to_dict("records")
    total = len(rows)
    records: list[dict[str, Any]] = []
    failures: list[str] = []

    def scan(row: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        code = str(row.get("company_id") or "").strip()
        label = str(row.get("company_name") or "").strip()
        if not code:
            return None, "空证券代码"
        try:
            signal = evaluate(daily_loader(code))
        except Exception as exc:
            return None, f"{code} {label}".strip() + f"：{exc}"
        if signal is None:
            return None, ""
        score = pd.to_numeric(pd.Series([row.get("weighted_score")]), errors="coerce").iloc[0]
        return {
            "证券代码": code,
            "公司名称": label,
            "三级行业": str(row.get("industry_l3_name") or ""),
            "模型": str(row.get("rank_model_label") or ""),
            "综合得分": float(score) if pd.notna(score) else float("nan"),
            **signal,
        }, ""

    workers = max(1, int(max_workers or 1))
    if workers > 1:
        _ensure_v8_ready()
    if workers == 1:
        for index, row in enumerate(rows, start=1):
            record, error = scan(row)
            if record:
                records.append(record)
            if error:
                failures.append(error)
            if progress:
                progress(index, total)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(scan, row): row for row in rows}
            for index, future in enumerate(as_completed(futures), start=1):
                record, error = future.result()
                if record:
                    records.append(record)
                if error:
                    failures.append(error)
                if progress:
                    progress(index, total)

    if not records:
        return pd.DataFrame(columns=result_columns), sorted(failures)
    result = pd.DataFrame(records).reindex(columns=result_columns)
    return (
        result.sort_values(sort_by, ascending=ascending, na_position="last").reset_index(drop=True),
        sorted(failures),
    )


def screen_bottom_volume(
    watchlist: pd.DataFrame,
    *,
    daily_loader: Callable[[str], pd.DataFrame],
    progress: Callable[[int, int], None] | None = None,
    max_workers: int = 4,
    price_window: int = BOTTOM_PRICE_WINDOW,
    bottoming_days: int = BOTTOMING_DAYS,
    up_ratio_days: int = BOTTOM_UP_RATIO_DAYS,
    min_up_ratio: float = BOTTOM_MIN_UP_RATIO,
    amount_days: int = BOTTOM_AMOUNT_DAYS,
    up_edge: float = BOTTOM_AMOUNT_UP_EDGE,
    compare_days: int = BOTTOM_VOLUME_COMPARE_DAYS,
) -> tuple[pd.DataFrame, list[str]]:
    """遍历观察库，返回底部放量标的池与逐只失败原因。"""
    criteria = {
        "price_window": price_window,
        "bottoming_days": bottoming_days,
        "up_ratio_days": up_ratio_days,
        "min_up_ratio": min_up_ratio,
        "amount_days": amount_days,
        "up_edge": up_edge,
        "compare_days": compare_days,
    }
    return _screen_watchlist(
        watchlist,
        daily_loader=daily_loader,
        evaluate=lambda daily: bottom_volume_signal(daily, **criteria),
        result_columns=BOTTOM_VOLUME_RESULT_COLUMNS,
        sort_by=["近3日较前3日放量", "近10日阳阴成交额比", "综合得分"],
        ascending=[False, False, False],
        progress=progress,
        max_workers=max_workers,
    )


def screen_bullish_candles(
    watchlist: pd.DataFrame,
    *,
    daily_loader: Callable[[str], pd.DataFrame],
    progress: Callable[[int, int], None] | None = None,
    max_workers: int = 4,
    recent_days: int = BULLISH_CANDLE_RECENT_DAYS,
    min_up_ratio: float = BULLISH_CANDLE_MIN_UP_RATIO,
) -> tuple[pd.DataFrame, list[str]]:
    """遍历观察库，返回收阳线占比达标的标的池与逐只失败原因。"""
    return _screen_watchlist(
        watchlist,
        daily_loader=daily_loader,
        evaluate=lambda daily: bullish_candle_signal(
            daily, recent_days=recent_days, min_up_ratio=min_up_ratio
        ),
        result_columns=BULLISH_CANDLE_RESULT_COLUMNS,
        sort_by=["收阳线天数", "综合得分"],
        ascending=[False, False],
        progress=progress,
        max_workers=max_workers,
    )


BEIJING_TZ = timezone(timedelta(hours=8))


def expected_watch_daily_date(now: datetime | None = None) -> date:
    """观察库个股日线应覆盖的目标日期（北京时间口径）。

    收盘后（交易日 15:00 起）新浪日线已含当日 K 线，应要求覆盖当日；
    盘前/盘中与周末按上一工作日，避免把未收盘的实时价写进缓存或空跑联网。
    定时任务在北京时间 16:17 触发，因此盘后扫描能拿到当日日线，
    不会再出现「12 月 22 日扫描、数据日期却停在 12 月 21 日」的滞后。
    """
    beijing = (now or datetime.now(timezone.utc)).astimezone(BEIJING_TZ)
    day = beijing.date()
    if day.weekday() < 5 and beijing.hour >= 15:
        return day
    cursor = day - timedelta(days=1)
    while cursor.weekday() >= 5:
        cursor -= timedelta(days=1)
    return cursor


def observation_pool_cache_status(
    latest: object, *, now: datetime | None = None
) -> tuple[bool, str]:
    """观察池扫描缓存新鲜度：盘后须覆盖当日，盘前/周末按上一工作日。

    与 ``load_watch_daily`` 共用 ``expected_watch_daily_date``，避免
    「日线已更新到当日、但扫描缓存 as_of 仍按上一工作日判为最新」而漏扫。
    """
    expected = expected_watch_daily_date(now).isoformat()
    try:
        current = "" if latest is None or pd.isna(latest) else pd.Timestamp(latest).date().isoformat()
    except (TypeError, ValueError):
        current = str(latest or "")[:10]
    if not current:
        return True, f"本地无缓存，应至少至 {expected}"
    if current < expected:
        return True, f"本地截至 {current}，应至少至 {expected}"
    return False, f"本地截至 {current}"


# 新浪个股日线盘后分批发布，单只标的偶发滞后时需要有限次重试
WATCH_DAILY_REFRESH_ATTEMPTS = 2
WATCH_DAILY_REFRESH_PAUSE_SECONDS = 1.0
# 全量扫描前抽样探测上游是否已发布当日 K 线（约 60 秒，避免整批扫描写入前一日）
WATCH_DAILY_SOURCE_PROBES = 5
WATCH_DAILY_SOURCE_POLL_SECONDS = 6.0
WATCH_DAILY_SOURCE_ROUNDS = 10


def _frame_latest_date(frame: pd.DataFrame) -> pd.Timestamp:
    """取日线帧最后一个交易日（归一化到日）；空帧返回 NaT。"""
    if frame is None or frame.empty or len(frame.index) == 0:
        return pd.NaT
    return pd.Timestamp(frame.index[-1]).normalize()


def ensure_watch_daily_source_ready(
    codes: object,
    *,
    expected: date | None = None,
    probes: int = WATCH_DAILY_SOURCE_PROBES,
    rounds: int = WATCH_DAILY_SOURCE_ROUNDS,
    poll_seconds: float = WATCH_DAILY_SOURCE_POLL_SECONDS,
    fetcher: Callable[[str, str], pd.DataFrame] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> tuple[bool, str]:
    """全量扫描前确认上游已发布目标交易日 K 线，避免整批扫描写入前一日数据。

    新浪收盘后分批更新（实测 16:30 多数标的仍是前一日，17:00 才基本全覆盖）。
    抽样探测若干标的，过半样本覆盖 ``expected`` 即视为就绪；轮询若干轮仍未覆盖
    时返回 ``(False, 说明)``，由页面提示稍后重扫，而不是静默产出滞后标的池。
    """
    expected = expected or expected_watch_daily_date()
    expected_ts = pd.Timestamp(expected)
    sample = [str(code).strip().upper() for code in codes][: max(1, int(probes))]
    if not sample:
        return True, ""
    fetch = fetcher or fetch_stock_daily
    pause = sleep or time.sleep
    total_rounds = max(1, int(rounds))
    message = ""
    for attempt in range(total_rounds):
        ready = 0
        details: list[str] = []
        for code in sample:
            try:
                frame = fetch(stock_source_symbol(code), code)
            except Exception as exc:
                details.append(f"{code} 拉取失败：{exc}")
                continue
            latest = _frame_latest_date(frame)
            if not pd.isna(latest) and latest >= expected_ts:
                ready += 1
            else:
                details.append(
                    f"{code} 截至 {latest.date().isoformat() if not pd.isna(latest) else '空'}"
                )
        if ready * 2 >= len(sample):
            return True, f"上游抽样 {ready}/{len(sample)} 已覆盖 {expected.isoformat()}"
        message = (
            f"上游日线尚未发布 {expected.isoformat()} 的 K 线"
            f"（抽样 {ready}/{len(sample)} 覆盖：{'；'.join(details[:3])}）"
        )
        if attempt + 1 < total_rounds:
            pause(max(0.0, float(poll_seconds)))
    return False, message


def load_watch_daily(company_id: str, warnings: list[str] | None = None) -> pd.DataFrame:
    """观察库个股日线：缓存优先，缓存早于应覆盖的目标交易日时联网补齐。

    联网结果仍早于目标日期时做有限次重试；上游确实尚未发布当日 K 线时记录警告，
    避免把滞后数据静默当成当日结果写进标的池。
    """
    code = str(company_id).strip().upper()
    item = {
        "code": code.split(".")[0],
        "source_symbol": stock_source_symbol(code),
        "kind": "stock",
    }
    frame, _, warning = load_or_fetch_daily(item, force_refresh=False)
    if warning and warnings is not None:
        warnings.append(warning)
    expected = pd.Timestamp(expected_watch_daily_date())
    latest = _frame_latest_date(frame)
    if pd.isna(latest) or latest < expected:
        for attempt in range(WATCH_DAILY_REFRESH_ATTEMPTS):
            frame, _, warning = load_or_fetch_daily(item, force_refresh=True)
            if warning and warnings is not None:
                warnings.append(warning)
            latest = _frame_latest_date(frame)
            if not pd.isna(latest) and latest >= expected:
                break
            if attempt + 1 < WATCH_DAILY_REFRESH_ATTEMPTS:
                time.sleep(WATCH_DAILY_REFRESH_PAUSE_SECONDS)
        else:
            if warnings is not None:
                warnings.append(
                    f"{code} 上游日线尚未覆盖 {expected.date().isoformat()}，"
                    f"沿用 {latest.date().isoformat() if not pd.isna(latest) else '空'} 缓存"
                )
    return frame


def load_recent_listing_candidates(
    as_of: date | str | pd.Timestamp | None = None,
    catalog_path: str | Path = RECENT_LISTING_CATALOG_PATH,
    financing_path: str | Path = RECENT_LISTING_FINANCING_PATH,
) -> pd.DataFrame:
    """从申万三级成份股中选出上市日期在近两年内的公司。"""
    reference = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp(date.today())
    cutoff = reference - pd.DateOffset(years=RECENT_LISTING_YEARS)
    catalog = pd.read_csv(catalog_path, dtype={"company_id": str}, encoding="utf-8-sig")
    source_columns = ["company_id", "company_name", "industry_l3_name"]
    missing = [column for column in source_columns if column not in catalog.columns]
    if missing:
        raise ValueError(f"申万三级成份表缺少字段：{', '.join(missing)}")

    financing = pd.read_csv(financing_path, dtype={"company_id": str}, encoding="utf-8-sig")
    if "listing_date" not in financing.columns:
        raise ValueError("融资分红缓存缺少 listing_date 字段")
    listing = financing[["company_id", "listing_date"]].drop_duplicates(
        "company_id", keep="last"
    )

    merged = (
        catalog[source_columns]
        .merge(listing, on="company_id", how="left")
        .drop_duplicates("company_id", keep="first")
    )
    listing_dates = pd.to_datetime(merged["listing_date"], errors="coerce")
    mask = listing_dates.between(cutoff, reference, inclusive="both")
    selected = merged.loc[mask].copy()
    selected["上市日期"] = listing_dates.loc[mask].dt.strftime("%Y-%m-%d")
    return (
        selected.rename(
            columns={
                "company_id": "证券代码",
                "company_name": "公司名称",
                "industry_l3_name": "申万三级行业",
            }
        )
        .reindex(columns=list(RECENT_LISTING_SOURCE_COLUMNS))
        .sort_values(["上市日期", "证券代码"], ascending=[False, True])
        .reset_index(drop=True)
    )


def recent_listing_amount_signal(
    daily: pd.DataFrame | None,
    *,
    lookback: int = RECENT_AMOUNT_LOOKBACK_DAYS,
    min_amount: float = RECENT_MIN_AVG_AMOUNT,
) -> dict[str, Any] | None:
    """近 20 个交易日日均成交额代理（收盘价×成交量）是否超过阈值。"""
    if daily is None or daily.empty:
        return None
    frame = daily
    if "date" in frame.columns:
        frame = _normalise_daily(frame, "recent_listing")
    frame = frame.dropna(subset=["close", "volume"])
    if frame.empty:
        return None
    tail = frame.tail(int(lookback))
    close = pd.to_numeric(tail["close"], errors="coerce")
    volume = pd.to_numeric(tail["volume"], errors="coerce")
    average = (close * volume).mean()
    if pd.isna(average) or float(average) <= float(min_amount):
        return None
    last_date = frame.index[-1]
    date_text = (
        last_date.date().isoformat()
        if hasattr(last_date, "date")
        else str(last_date)[:10]
    )
    return {
        "近20日日均成交额(亿元)": float(average) / 1e8,
        "数据日期": date_text,
    }


def screen_recent_listings(
    candidates: pd.DataFrame,
    *,
    daily_loader: Callable[[str], pd.DataFrame],
    progress: Callable[[int, int], None] | None = None,
    max_workers: int = 4,
    lookback: int = RECENT_AMOUNT_LOOKBACK_DAYS,
    min_amount: float = RECENT_MIN_AVG_AMOUNT,
) -> tuple[pd.DataFrame, list[str]]:
    """扫描次新候选，返回命中池与逐只失败原因；空日线视为未缓存，不计失败。"""
    missing = [column for column in RECENT_LISTING_SOURCE_COLUMNS if column not in candidates.columns]
    if missing:
        raise ValueError(f"缺少次新候选字段：{', '.join(missing)}")
    if candidates.empty:
        return pd.DataFrame(columns=RECENT_LISTING_RESULT_COLUMNS), []

    criteria = {"lookback": lookback, "min_amount": min_amount}
    rows = candidates.to_dict("records")
    total = len(rows)
    records: list[dict[str, Any]] = []
    failures: list[str] = []

    def scan(row: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        code = str(row.get("证券代码") or "").strip()
        label = str(row.get("公司名称") or "").strip()
        if not code:
            return None, "空证券代码"
        try:
            signal = recent_listing_amount_signal(daily_loader(code), **criteria)
        except Exception as exc:
            return None, f"{code} {label}".strip() + f"：{exc}"
        if signal is None:
            return None, ""
        record = {column: row.get(column) for column in RECENT_LISTING_SOURCE_COLUMNS}
        record["上市日期"] = str(record.get("上市日期") or "")[:10]
        record.update(signal)
        return record, ""

    workers = max(1, int(max_workers or 1))
    if workers > 1:
        _ensure_v8_ready()
    if workers == 1:
        for index, row in enumerate(rows, start=1):
            record, error = scan(row)
            if record:
                records.append(record)
            if error:
                failures.append(error)
            if progress:
                progress(index, total)
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {executor.submit(scan, row): row for row in rows}
            for index, future in enumerate(as_completed(futures), start=1):
                record, error = future.result()
                if record:
                    records.append(record)
                if error:
                    failures.append(error)
                if progress:
                    progress(index, total)

    if not records:
        return pd.DataFrame(columns=RECENT_LISTING_RESULT_COLUMNS), sorted(failures)
    result = pd.DataFrame(records).reindex(columns=RECENT_LISTING_RESULT_COLUMNS)
    return (
        result.sort_values("近20日日均成交额(亿元)", ascending=False).reset_index(drop=True),
        sorted(failures),
    )


def _pool_data_date(pool: pd.DataFrame) -> str:
    """从标的池「数据日期」列取最新实际数据日期；空池或缺列返回空串。"""
    if pool is None or getattr(pool, "empty", False) or "数据日期" not in pool.columns:
        return ""
    dates = pd.to_datetime(pool["数据日期"], errors="coerce").dropna()
    if dates.empty:
        return ""
    return dates.max().date().isoformat()


def _save_pool_cache(
    target: Path,
    pool: pd.DataFrame,
    failures: list[str],
    *,
    scanned: int,
    as_of: str,
    columns: tuple[str, ...],
    universe: pd.DataFrame | None,
    universe_columns: tuple[str, ...],
) -> Path:
    """把日任务扫描结果与候选池清单写入缓存；页面与公众号导出直接读回。

    ``as_of`` 以标的池实际覆盖的 K 线日期（「数据日期」最大值）为准，仅在空池
    或无该列时回退到调用方传入的扫描日期，避免「扫描日写成当日、实际数据却滞后」
    导致新鲜度校验误判为最新、漏补数据。
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    column_list = list(columns)
    universe_column_list = list(universe_columns)
    universe_frame = (
        universe if universe is not None else pd.DataFrame(columns=universe_column_list)
    )
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "as_of": _pool_data_date(pool) or str(as_of),
        "scanned": int(scanned),
        "matched": int(len(pool)),
        "columns": column_list,
        "universe_columns": universe_column_list,
        "failed": [str(item) for item in failures],
        "universe": universe_frame.reindex(columns=universe_column_list).to_dict("records"),
        "pool": pool.reindex(columns=column_list).to_dict("records"),
    }
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    return target


def _load_pool_cache(
    target: Path, columns: tuple[str, ...], universe_columns: tuple[str, ...]
) -> dict[str, Any] | None:
    """读取扫描缓存；文件缺失或格式无效时返回 None，读出时统一剔除 ST。"""
    if not target.exists():
        return None
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict) or "pool" not in payload:
        return None
    result_columns = [str(item) for item in payload.get("columns", [])] or list(columns)
    records = payload.get("pool") or []
    if not isinstance(records, list):
        records = []
    # 历史缓存可能含 ST：页面、导出与日任务都从这里读，统一在读出时剔除。
    pool = exclude_st_stocks(pd.DataFrame(records).reindex(columns=result_columns), "公司名称")
    result_universe_columns = [str(item) for item in payload.get("universe_columns", [])] or list(
        universe_columns
    )
    universe_records = payload.get("universe") or []
    if not isinstance(universe_records, list):
        universe_records = []
    universe = exclude_st_stocks(
        pd.DataFrame(universe_records).reindex(columns=result_universe_columns), "company_name"
    )
    return {
        "generated_at": str(payload.get("generated_at", "")),
        "as_of": str(payload.get("as_of", "")),
        "scanned": int(payload.get("scanned", 0) or 0),
        "matched": len(pool),
        "failed": [str(item) for item in (payload.get("failed") or [])],
        "pool": pool,
        "universe": universe,
    }


def save_bottom_volume_cache(
    pool: pd.DataFrame,
    failures: list[str],
    *,
    scanned: int,
    as_of: str,
    universe: pd.DataFrame | None = None,
    path: str | Path | None = None,
) -> Path:
    """写入底部放量扫描缓存。"""
    return _save_pool_cache(
        Path(path) if path is not None else DEFAULT_BOTTOM_VOLUME_CACHE_PATH,
        pool,
        failures,
        scanned=scanned,
        as_of=as_of,
        columns=BOTTOM_VOLUME_RESULT_COLUMNS,
        universe=universe,
        universe_columns=BOTTOM_VOLUME_UNIVERSE_COLUMNS,
    )


def load_bottom_volume_cache(path: str | Path | None = None) -> dict[str, Any] | None:
    """读取底部放量扫描缓存。"""
    return _load_pool_cache(
        Path(path) if path is not None else DEFAULT_BOTTOM_VOLUME_CACHE_PATH,
        BOTTOM_VOLUME_RESULT_COLUMNS,
        BOTTOM_VOLUME_UNIVERSE_COLUMNS,
    )


def save_bullish_candle_cache(
    pool: pd.DataFrame,
    failures: list[str],
    *,
    scanned: int,
    as_of: str,
    universe: pd.DataFrame | None = None,
    path: str | Path | None = None,
) -> Path:
    """写入收阳观察扫描缓存。"""
    return _save_pool_cache(
        Path(path) if path is not None else DEFAULT_BULLISH_CANDLE_CACHE_PATH,
        pool,
        failures,
        scanned=scanned,
        as_of=as_of,
        columns=BULLISH_CANDLE_RESULT_COLUMNS,
        universe=universe,
        universe_columns=BULLISH_CANDLE_UNIVERSE_COLUMNS,
    )


def load_bullish_candle_cache(path: str | Path | None = None) -> dict[str, Any] | None:
    """读取收阳观察扫描缓存。"""
    return _load_pool_cache(
        Path(path) if path is not None else DEFAULT_BULLISH_CANDLE_CACHE_PATH,
        BULLISH_CANDLE_RESULT_COLUMNS,
        BULLISH_CANDLE_UNIVERSE_COLUMNS,
    )


def pool_cache_stamp(cache: dict[str, Any]) -> str:
    """返回缓存版本标识；页面据此判断是否需要替换会话里已有的旧结果。"""
    return f"{cache.get('as_of', '')}|{cache.get('generated_at', '')}"


def bottom_volume_cache_stamp(cache: dict[str, Any]) -> str:
    """底部放量缓存版本标识（兼容旧调用）。"""
    return pool_cache_stamp(cache)


def state_of(value: float, config: CatalystConfig) -> str:
    if pd.isna(value):
        return "INSUFFICIENT"
    if value >= config.deep_bull:
        return "DEEP_BULL"
    if value >= config.bull:
        return "BULL"
    if value <= config.deep_bear:
        return "DEEP_BEAR"
    if value <= config.bear:
        return "BEAR"
    return "RANGE"


def _true_streak(mask: pd.Series) -> pd.Series:
    values = mask.fillna(False).to_numpy(dtype=bool)
    result: list[int] = []
    count = 0
    for value in values:
        count = count + 1 if value else 0
        result.append(count)
    return pd.Series(result, index=mask.index, dtype=int)


def compute_score(daily: pd.DataFrame, config: CatalystConfig) -> pd.DataFrame:
    """滚动价格分位 → [-100, 100] 分数曲线，并计算状态与观察条件。"""
    if daily.empty:
        return pd.DataFrame(
            columns=[
                "date",
                *DAILY_COLUMNS[1:],
                "percentile",
                "score",
                "state",
                "swing_high",
                "swing_low",
                "drawdown_pct",
                "rally_pct",
                "change_pct",
                "no_new_low_streak",
                "no_new_high_streak",
                "failed_high_breakout",
                "deep_bear_watch",
                "deep_bull_watch",
            ]
        )
    frame = daily.copy().reset_index()
    close = frame["close"]
    percentile = close.rolling(window=config.window, min_periods=config.window).rank(pct=True)
    frame["percentile"] = percentile
    frame["score"] = 200.0 * percentile - 100.0
    frame["state"] = [state_of(value, config) for value in frame["score"]]

    frame["swing_high"] = close.rolling(
        window=config.lookback, min_periods=config.lookback
    ).max()
    frame["swing_low"] = close.rolling(
        window=config.lookback, min_periods=config.lookback
    ).min()
    frame["drawdown_pct"] = (frame["swing_high"] - close) / frame["swing_high"] * 100.0
    frame["rally_pct"] = (close - frame["swing_low"]) / frame["swing_low"] * 100.0
    frame["change_pct"] = close.pct_change() * 100.0

    days = config.no_new_days
    prior_low = frame["low"].rolling(days, min_periods=days).min().shift(1)
    prior_high = frame["high"].rolling(days, min_periods=days).max().shift(1)
    frame["no_new_low_streak"] = _true_streak(frame["low"] > prior_low)

    # 主成交区：期货用结算价，股票无结算价时回退收盘价。
    # 盘中创新高但主成交区与收盘都没站上前高，视为冲高回落，不打断“无新高”连续天数。
    main_zone = frame["settle"].fillna(frame["close"])
    frame["failed_high_breakout"] = (
        frame["high"].gt(prior_high)
        & main_zone.le(prior_high)
        & frame["close"].lt(prior_high)
    )
    no_new_high = frame["high"].lt(prior_high) | frame["failed_high_breakout"]
    frame["no_new_high_streak"] = _true_streak(no_new_high)

    frame["deep_bear_watch"] = (
        frame["state"].eq("DEEP_BEAR") & frame["drawdown_pct"].ge(config.drawdown_pct)
    )
    frame["deep_bull_watch"] = (
        frame["state"].eq("DEEP_BULL") & frame["rally_pct"].ge(config.drawdown_pct)
    )
    return frame.sort_values("date").reset_index(drop=True)


def _first_true(mask: pd.Series) -> pd.Series:
    """只在连续 True 的第一天返回 True，避免同一条件重复提示。"""
    values = mask.fillna(False).to_numpy(dtype=bool)
    flags = [bool(value and (index == 0 or not values[index - 1])) for index, value in enumerate(values)]
    return pd.Series(flags, index=mask.index)


def generate_alerts(scored: pd.DataFrame, code: str, config: CatalystConfig) -> list[dict[str, Any]]:
    """按价量规则生成提示。事件催化由人工判断，此处只保留确认位。"""
    if scored.empty or "state" not in scored.columns:
        return []
    frame = scored.reset_index(drop=True)
    previous = frame["state"].shift(1)
    rows: list[dict[str, Any]] = []

    def add(kind: str, side: str, level: str, message: str, index: int) -> None:
        row = frame.iloc[index]
        trade_date = pd.Timestamp(row["date"]).strftime("%Y-%m-%d")
        fingerprint = f"{code}|{trade_date}|{kind}|{side}|{level}"
        rows.append(
            {
                "id": hashlib.md5(fingerprint.encode("utf-8")).hexdigest(),
                "date": trade_date,
                "code": code,
                "kind": kind,
                "side": side,
                "level": level,
                "state": str(row["state"]),
                "score": None if pd.isna(row["score"]) else round(float(row["score"]), 2),
                "close": None if pd.isna(row["close"]) else float(row["close"]),
                "change_pct": None if pd.isna(row["change_pct"]) else round(float(row["change_pct"]), 2),
                "drawdown_pct": None if pd.isna(row["drawdown_pct"]) else round(float(row["drawdown_pct"]), 2),
                "rally_pct": None if pd.isna(row["rally_pct"]) else round(float(row["rally_pct"]), 2),
                "streak": int(row.get("no_new_low_streak", 0) or 0)
                if side == "LONG"
                else int(row.get("no_new_high_streak", 0) or 0),
                "catalyst_confirmed": False,
                "message": message,
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )

    for index in range(1, len(frame)):
        current = str(frame.iloc[index]["state"])
        before = str(previous.iloc[index])
        if before in {"RANGE", "BULL", "DEEP_BULL"} and current == "BEAR":
            add("short_entry", "SHORT", "ENTRY", f"估值由{STATE_LABELS.get(before, before)}转熊，提示做空机会", index)
        if before in {"RANGE", "BEAR", "DEEP_BEAR"} and current == "BULL":
            add("long_entry", "LONG", "ENTRY", f"估值由{STATE_LABELS.get(before, before)}转牛，提示做多机会", index)

    for kind, watch_col, side, label in (
        ("deep_bear_watch", "deep_bear_watch", "LONG", "深熊"),
        ("deep_bull_watch", "deep_bull_watch", "SHORT", "深牛"),
    ):
        flags = _first_true(frame[watch_col].fillna(False).astype(bool))
        for index in frame.index[flags]:
            if index == 0:
                continue
            row = frame.iloc[index]
            threshold = config.drawdown_pct
            detail = (
                f"进入{label}且幅度达到 {threshold:.0f}%，开始持续观察"
                f"{'底部' if side == 'LONG' else '顶部'}"
            )
            add(kind, side, "WATCH", detail, int(index))

    for side, state_ok, streak_col, watch_col, label in (
        ("LONG", "DEEP_BEAR", "no_new_low_streak", "deep_bear_watch", "未创新低"),
        ("SHORT", "DEEP_BULL", "no_new_high_streak", "deep_bull_watch", "未创新高"),
    ):
        eligible = (
            frame[watch_col].fillna(False).astype(bool)
            & frame["state"].eq(state_ok)
            & frame[streak_col].ge(config.no_new_days)
        )
        flags = _first_true(eligible)
        for index in frame.index[flags]:
            add(
                "bottom_watch" if side == "LONG" else "top_watch",
                side,
                "WATCH",
                f"{label}连续 {config.no_new_days} 个交易日，关注潜在{'见底' if side == 'LONG' else '见顶'}（人工催化待确认）",
                int(index),
            )

    failed_mask = (
        frame.get("failed_high_breakout", pd.Series(False, index=frame.index))
        .fillna(False)
        .astype(bool)
    )
    failed_reversals = (
        previous.eq("DEEP_BULL")
        & ~frame["state"].eq("DEEP_BULL")
        & failed_mask
    )
    for index in frame.index[failed_reversals]:
        add(
            "failed_breakout_reversal",
            "SHORT",
            "REVERSAL",
            "冲高回落且收盘跌回前高下方，深牛反转确认（人工催化待确认）",
            int(index),
        )

    for side, states, threshold_mask, label in (
        ("LONG", ("BEAR", "DEEP_BEAR"), frame["change_pct"] > config.big_move_pct, "大阳线"),
        ("SHORT", ("BULL", "DEEP_BULL"), frame["change_pct"] < -config.big_move_pct, "大阴线"),
    ):
        eligible = frame["state"].isin(states) & threshold_mask.fillna(False)
        flags = _first_true(eligible)
        for index in frame.index[flags]:
            add(
                "bull_reversal" if side == "LONG" else "bear_reversal",
                side,
                "REVERSAL",
                f"{label}超过 {config.big_move_pct:.0f}%，关注反转（人工催化待确认）",
                int(index),
            )

    return rows


def load_alerts(path: str | Path = DEFAULT_ALERTS_PATH) -> list[dict[str, Any]]:
    payload = _read_json(path, {"alerts": []})
    alerts = payload.get("alerts", []) if isinstance(payload, dict) else []
    return [item for item in alerts if isinstance(item, dict)]


def append_alerts(
    new_alerts: list[dict[str, Any]],
    path: str | Path = DEFAULT_ALERTS_PATH,
    keep: int = 500,
) -> list[dict[str, Any]]:
    """合并提示并去重，保留最近 keep 条。"""
    existing = load_alerts(path)
    seen = {str(item.get("id")) for item in existing}
    merged = list(existing)
    for item in new_alerts:
        if str(item.get("id")) in seen:
            continue
        merged.append(item)
        seen.add(str(item.get("id")))
    # 按标的分别保留最近 keep 条，避免某个标的生成大量提示时把其它标的挤出缓存
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in merged:
        grouped.setdefault(str(item.get("code", "")), []).append(item)
    limited: list[dict[str, Any]] = []
    limit = max(1, int(keep))
    for items in grouped.values():
        items.sort(
            key=lambda item: (
                str(item.get("created_at", "")),
                str(item.get("date", "")),
            )
        )
        limited.extend(items[-limit:])
    limited.sort(key=lambda item: str(item.get("created_at", "")))
    _atomic_write_json({"alerts": limited}, path)
    return limited


# ---- 分数曲线缓存：日线与参数指纹命中时直接读回，避免每次打开重算 ----

SCORED_COLUMNS = [
    "date",
    *DAILY_COLUMNS[1:],
    "percentile",
    "score",
    "state",
    "swing_high",
    "swing_low",
    "drawdown_pct",
    "rally_pct",
    "change_pct",
    "no_new_low_streak",
    "no_new_high_streak",
    "failed_high_breakout",
    "deep_bear_watch",
    "deep_bull_watch",
]
_SCORED_NUMERIC_COLUMNS = [
    column
    for column in SCORED_COLUMNS
    if column not in {
        "date",
        "state",
        "failed_high_breakout",
        "deep_bear_watch",
        "deep_bull_watch",
    }
]


def score_path(code: str, directory: str | Path = DATA_DIR) -> Path:
    return Path(directory) / f"score_{_safe_code(code)}.csv"


def meta_path(code: str, directory: str | Path = DATA_DIR) -> Path:
    return Path(directory) / f"meta_{_safe_code(code)}.json"


def daily_fingerprint(daily: pd.DataFrame) -> str:
    """用日线内容生成指纹；指纹不变表示日线没有更新或回补。"""
    if daily.empty:
        return ""
    frame = daily.reset_index()[["date", *DAILY_COLUMNS[1:]]].copy()
    frame["date"] = pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d")
    payload = frame.to_csv(index=False, encoding="utf-8")
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def config_signature(config: CatalystConfig) -> dict[str, Any]:
    """影响评分与提示规则的参数签名；变化时必须全量重建提示。"""
    return {
        "rule_version": RULE_VERSION,
        "window": config.window,
        "lookback": config.lookback,
        "bull": config.bull,
        "bear": config.bear,
        "deep_bull": config.deep_bull,
        "deep_bear": config.deep_bear,
        "no_new_days": config.no_new_days,
        "big_move_pct": config.big_move_pct,
        "drawdown_pct": config.drawdown_pct,
    }


def save_scored(
    code: str,
    scored: pd.DataFrame,
    directory: str | Path = DATA_DIR,
) -> Path:
    target = score_path(code, directory)
    target.parent.mkdir(parents=True, exist_ok=True)
    out = scored[[column for column in SCORED_COLUMNS if column in scored.columns]].copy()
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    out.to_csv(target, index=False, encoding="utf-8-sig")
    return target


def load_scored(code: str, directory: str | Path = DATA_DIR) -> pd.DataFrame:
    source = score_path(code, directory)
    if not source.exists():
        return pd.DataFrame(columns=SCORED_COLUMNS)
    try:
        frame = pd.read_csv(source, dtype={"date": str}, encoding="utf-8-sig")
    except (OSError, ValueError):
        return pd.DataFrame(columns=SCORED_COLUMNS)
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame = frame.dropna(subset=["date"])
    # 兼容旧版分数缓存：新增规则列缺失时按 False 处理，后续由签名变化触发全量重建
    if "failed_high_breakout" not in frame.columns:
        frame["failed_high_breakout"] = False
    for column in _SCORED_NUMERIC_COLUMNS:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    for column in ("failed_high_breakout", "deep_bear_watch", "deep_bull_watch"):
        if column in frame.columns:
            frame[column] = frame[column].astype(bool)
    return frame[SCORED_COLUMNS].sort_values("date").reset_index(drop=True)


def clear_alerts_for_code(
    code: str,
    path: str | Path = DEFAULT_ALERTS_PATH,
) -> list[dict[str, Any]]:
    """参数变化或历史修正时移除该标的旧提示，避免旧阈值提示残留。"""
    kept = [item for item in load_alerts(path) if str(item.get("code")) != str(code)]
    _atomic_write_json({"alerts": kept}, path)
    return kept


# ---- 事件关键词与人工事件记录（本地存储，不联网、不检索、不解读） ----


def keywords_path(code: str, directory: str | Path = KEYWORDS_DIR) -> Path:
    """返回某标的的独立关键词文件路径。"""
    return Path(directory) / f"{_safe_code(code)}.json"


def load_keywords(code: str, directory: str | Path = KEYWORDS_DIR) -> list[str]:
    payload = _read_json(
        keywords_path(code, directory), {"code": str(code), "keywords": []}
    )
    raw = payload.get("keywords", []) if isinstance(payload, dict) else []
    if not isinstance(raw, list):
        return []
    return [str(word).strip() for word in raw if str(word).strip()]


def parse_keywords(text: str) -> list[str]:
    """把顿号或换行分隔的文本整理为去重关键词，最多 50 个、每个不超过 40 字。"""
    result: list[str] = []
    seen: set[str] = set()
    for line in str(text).replace("、", "\n").splitlines():
        word = line.strip()[:40]
        if not word or word in seen:
            continue
        seen.add(word)
        result.append(word)
        if len(result) >= 50:
            break
    return result


def save_keywords_for(
    code: str,
    keywords: list[str] | str,
    directory: str | Path = KEYWORDS_DIR,
) -> list[str]:
    normalized = parse_keywords(
        "\n".join(str(word) for word in keywords)
        if not isinstance(keywords, str)
        else keywords
    )
    _atomic_write_json(
        {"code": str(code), "keywords": normalized},
        keywords_path(code, directory),
    )
    return normalized


def keywords_for(code: str, directory: str | Path = KEYWORDS_DIR) -> list[str]:
    """读取标的独立关键词文件；首次使用时迁移旧单文件或写入中性默认值。"""
    code = str(code)
    if keywords_path(code, directory).exists():
        return load_keywords(code, directory)

    legacy = _read_json(DEFAULT_KEYWORDS_PATH, {"keywords": {}})
    raw = legacy.get("keywords", {}) if isinstance(legacy, dict) else {}
    if isinstance(raw, dict) and isinstance(raw.get(code), list):
        migrated = parse_keywords("\n".join(str(word) for word in raw[code]))
        if migrated:
            return save_keywords_for(code, migrated, directory)

    return save_keywords_for(code, DEFAULT_KEYWORDS.get(code, []), directory)


def load_events(path: str | Path = DEFAULT_EVENTS_PATH) -> list[dict[str, Any]]:
    payload = _read_json(path, {"events": []})
    events = payload.get("events", []) if isinstance(payload, dict) else []
    return [item for item in events if isinstance(item, dict)]


def add_event(
    record: dict[str, Any],
    path: str | Path = DEFAULT_EVENTS_PATH,
    keep: int = 200,
) -> list[dict[str, Any]]:
    """保存一条人工事件记录；系统只存储，不判断、不解读。"""
    code = str(record.get("code", "")).strip()
    title = str(record.get("title", "")).strip()
    if not code or not title:
        raise CatalystError("事件必须包含标的与标题/摘要")
    try:
        trade_date = pd.Timestamp(record.get("date")).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        raise CatalystError("事件日期无效") from None
    direction = str(record.get("direction", "中性"))
    if direction not in {"利多", "利空", "中性"}:
        raise CatalystError("事件方向只能是 利多、利空 或 中性")

    fingerprint = f"{code}|{trade_date}|{title}|{direction}"
    event_id = hashlib.md5(fingerprint.encode("utf-8")).hexdigest()
    events = load_events(path)
    if any(str(item.get("id")) == event_id for item in events):
        return events

    item: dict[str, Any] = {
        "id": event_id,
        "code": code,
        "date": trade_date,
        "title": title[:300],
        "link": str(record.get("link", "")).strip()[:500],
        "direction": direction,
        "catalyst_confirmed": bool(record.get("catalyst_confirmed", False)),
        "note": str(record.get("note", "")).strip()[:500],
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    events.append(item)
    events.sort(key=lambda entry: str(entry.get("date", "")))
    events = events[-max(1, int(keep)) :]
    _atomic_write_json({"events": events}, path)
    return events


def events_for(code: str, path: str | Path = DEFAULT_EVENTS_PATH) -> list[dict[str, Any]]:
    return [item for item in load_events(path) if item.get("code") == str(code)]


def delete_event(event_id: str, path: str | Path = DEFAULT_EVENTS_PATH) -> bool:
    events = load_events(path)
    kept = [item for item in events if str(item.get("id")) != str(event_id)]
    if len(kept) == len(events):
        return False
    _atomic_write_json({"events": kept}, path)
    return True


def fetch_finance_news(
    limit: int = 10,
    fetcher: Callable[[], pd.DataFrame] | None = None,
    keyword_json_path: str | Path = "", # 相对路径，根目录
) -> list[dict[str, Any]]:
    """手动拉取财经快讯，可按关键词 JSON 过滤标题与摘要。

    只取 akshare ``stock_info_global_em`` 的原始字段；不调用 AI、不做摘要、
    不做情绪或事件判断。关键词只用于本地文本匹配，且仅在手动点击按钮时生效。
    """
    if fetcher is None:
        try:
            import akshare as ak
        except ImportError as exc:  # pragma: no cover - 依赖缺失路径
            raise CatalystError("缺少 akshare，请先安装 requirements.txt") from exc
        fetcher = ak.stock_info_global_em
    try:
        raw = fetcher()
    except Exception as exc:
        raise CatalystError(f"财经快讯拉取失败：{exc}") from exc

    # ========== 新增：读取json关键词逻辑 ==========
    # 空路径表示不读文件；Path("") 会变成当前目录，必须排除
    keywords: list[str] = []
    json_path = Path(keyword_json_path) if str(keyword_json_path).strip() else None
    if json_path is not None and json_path.is_file():
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            keywords = data.get("keywords", []) or []
    # ============================================

    required = {"标题", "摘要", "发布时间", "链接"}
    if raw.empty:
        return []
    if not required.issubset(set(raw.columns)):
        raise CatalystError(f"财经快讯字段不符：{list(raw.columns)[:8]}")

    frame = raw.rename(
        columns={"发布时间": "time", "标题": "title", "摘要": "summary", "链接": "link"}
    ).copy()
    frame["time"] = pd.to_datetime(frame["time"], errors="coerce")
    frame = frame.dropna(subset=["time"])

    # ========== 手写新增关键词过滤逻辑 ==========
    if keywords is not None and len(keywords) > 0:
        # 拼接标题+摘要，转为小写，关键词也小写，实现大小写不敏感匹配
        text_series = frame["title"].str.lower() + " " + frame["summary"].str.lower()
        # 构造匹配条件：任意关键词命中
        mask = pd.Series([False]*len(frame))
        for kw in keywords:
            mask = mask | text_series.str.contains(kw.lower(), na=False)
        frame = frame[mask]
    # ========================================
    frame = frame.sort_values("time", ascending=False)
    frame = frame.head(max(1, int(limit)))
    return [
        {
            "time": pd.Timestamp(row["time"]).strftime("%Y-%m-%d %H:%M:%S"),
            "title": str(row["title"]).strip(),
            "summary": str(row["summary"]).strip(),
            "link": str(row["link"]).strip(),
        }
        for _, row in frame.iterrows()
    ]


def build_symbol_report(
    item: dict[str, str],
    config: CatalystConfig,
    force_refresh: bool = False,
    fetcher: Callable[[str, str], pd.DataFrame] | None = None,
    persist_alerts: bool = True,
    cache_dir: str | Path | None = None,
    alerts_path: str | Path | None = None,
) -> dict[str, Any]:
    """单个标的的完整报告，优先复用分数与提示缓存。"""
    code = str(item["code"])
    directory = Path(cache_dir) if cache_dir is not None else DATA_DIR
    alert_file = Path(alerts_path) if alerts_path is not None else DEFAULT_ALERTS_PATH

    daily, source, warning = load_or_fetch_daily(
        item, force_refresh=force_refresh, fetcher=fetcher
    )
    fingerprint = daily_fingerprint(daily)
    signature = config_signature(config)
    s_path = score_path(code, directory)
    m_path = meta_path(code, directory)
    meta = _read_json(m_path, {})

    scored: pd.DataFrame
    new_alerts: list[dict[str, Any]] = []
    cache_hit = bool(
        meta.get("daily_fingerprint") == fingerprint
        and meta.get("config_signature") == signature
        and s_path.exists()
    )
    if cache_hit:
        scored = load_scored(code, directory)
        if scored.empty:
            cache_hit = False

    if cache_hit:
        pass
    else:
        scored = compute_score(daily, config)
        cached = load_scored(code, directory)
        params_changed = meta.get("config_signature") != signature
        if params_changed:
            clear_alerts_for_code(code, alert_file)

        if cached.empty or params_changed:
            new_alerts = generate_alerts(scored, code, config)
        else:
            last_date = cached["date"].max()
            new_scored = scored.loc[scored["date"] > last_date]
            if new_scored.empty:
                # 指纹变化但没有新日期，说明历史数据被修正，重建该标的全部提示
                clear_alerts_for_code(code, alert_file)
                new_alerts = generate_alerts(scored, code, config)
            else:
                tail_rows = max(
                    int(config.window), int(config.lookback), int(config.no_new_days)
                ) + 10
                context = pd.concat(
                    [cached.tail(tail_rows), new_scored], ignore_index=True
                )
                generated = generate_alerts(context, code, config)
                new_dates = set(new_scored["date"].dt.strftime("%Y-%m-%d"))
                new_alerts = [item for item in generated if item["date"] in new_dates]

        save_scored(code, scored, directory)
        if persist_alerts and new_alerts:
            append_alerts(new_alerts, alert_file, keep=config.keep_alerts)
        _atomic_write_json(
            {
                "daily_fingerprint": fingerprint,
                "config_signature": signature,
                "last_date": (
                    pd.Timestamp(scored["date"].max()).strftime("%Y-%m-%d")
                    if not scored.empty
                    else ""
                ),
                "rows": len(scored),
                "alerts": len(load_alerts(alert_file)),
            },
            m_path,
        )

    latest: dict[str, Any] = {}
    if not scored.empty:
        row = scored.iloc[-1]
        latest = {
            "code": code,
            "name": str(item.get("name", code)),
            "date": pd.Timestamp(row["date"]).strftime("%Y-%m-%d"),
            "close": None if pd.isna(row["close"]) else float(row["close"]),
            "score": None if pd.isna(row["score"]) else round(float(row["score"]), 2),
            "percentile": None if pd.isna(row["percentile"]) else round(float(row["percentile"]), 4),
            "state": str(row["state"]),
            "drawdown_pct": None if pd.isna(row["drawdown_pct"]) else round(float(row["drawdown_pct"]), 2),
            "rally_pct": None if pd.isna(row["rally_pct"]) else round(float(row["rally_pct"]), 2),
            "change_pct": None if pd.isna(row["change_pct"]) else round(float(row["change_pct"]), 2),
            "deep_bear_watch": bool(row["deep_bear_watch"]),
            "deep_bull_watch": bool(row["deep_bull_watch"]),
            "no_new_low_streak": int(row["no_new_low_streak"]),
            "no_new_high_streak": int(row["no_new_high_streak"]),
            "source": source,
            "warning": warning,
        }
    return {
        "code": code,
        "name": str(item.get("name", code)),
        "daily": daily,
        "scored": scored,
        "alerts": new_alerts,
        "latest": latest,
        "source": source,
        "warning": warning,
        "cache_hit": cache_hit,
    }
