# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""央行公开市场操作：7 天期逆回购与 MLF 的利率、金额抓取与缓存。

政策背景：央行已明确 7 天期逆回购操作利率为主要政策利率，淡化 MLF 等的政策
利率属性；7 天期逆回购改为择机启用（税期、月末、缴准、政府债缴款、跨季等
流动性压力时点），MLF 基本每月 25 日前后常态化开展，且自 2025 年起采用
「固定数量、利率招标、多重价位中标」，不再公布统一中标利率。

数据来源（均为中国人民银行官网）：
- 7 天期逆回购：货币政策司 > 公开市场业务 > 公开市场业务交易公告，
  逐条解析操作表格中「7 天」行的操作利率与中标量（金额）。
- MLF：货币政策司 > 中央银行贷款 > 中期借贷便利 > 中期借贷便利工作信息，
  逐条解析招标公告正文中的操作日期与操作金额（亿元）。

缓存落在 data/liquidity/ 下，与流动性指标分开存放，不进入 SOURCE_REGISTRY，
因此不参与指数合成，也不进入公众号文章导出。
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any, Callable

import altair as alt
import pandas as pd

from liquidity_sources import (
    LIQUIDITY_DATA_DIR,
    REQUEST_HEADERS,
    _decode_best,
    _html_text,
    _request_text,
    _TableRowsParser,
)

PBC_BASE = "http://www.pbc.gov.cn"
# 公开市场业务交易公告（每日，含 7 天期逆回购操作利率与中标量）
OMO_TRADE_COLUMN = f"{PBC_BASE}/zhengcehuobisi/125207/125213/125431/125475/"
# 中期借贷便利工作信息（每月招标公告，含 MLF 操作金额）
MLF_NOTICE_COLUMN = f"{PBC_BASE}/zhengcehuobisi/125207/125213/125437/125446/125873/"
OMO_7D_URL = OMO_TRADE_COLUMN
MLF_URL = MLF_NOTICE_COLUMN

OMO_7D_FILE = "omo_7d.csv"
MLF_FILE = "mlf.csv"
OPEN_MARKET_COLUMNS = ("date", "amount_yi", "rate_pct", "source_url", "retrieved_at")

# 首次抓取覆盖栏目全部历史页（约 17 页 × 20 条），后续增量只抓到缓存最新日期为止
DEFAULT_MAX_PAGES = 20
FETCH_WORKERS = 6

OMO_7D_NOTE = (
    "单位：金额为亿元（左轴柱状），利率为 %（右轴折线）。"
    "央行已明确 7 天期逆回购操作利率为主要政策利率；自 2026 年 11 月起改为择机启用，"
    "主要在税期、月末、缴准、政府债缴款、跨季等流动性压力较高的时点开展，"
    "无操作日不连线。数据来自央行《公开市场业务交易公告》逐条解析。"
)
MLF_NOTE = (
    "单位：金额为亿元（左轴柱状），利率为 %（右轴折线）。"
    "MLF 基本每月 25 日前后常态化操作；自 2025 年起改为「固定数量、利率招标、"
    "多重价位中标」，不再公布统一中标利率，故 2025 年后利率曲线为空、仅展示金额。"
    "数据来自央行《中期借贷便利招标公告》逐条解析。"
)


def _cached_path(name: str) -> Path:
    return Path(LIQUIDITY_DATA_DIR) / name


def load_open_market_metric(name: str) -> pd.DataFrame:
    """读单个公开市场操作缓存；列固定为 date, amount_yi, rate_pct, source_url, retrieved_at。"""
    source = _cached_path(name)
    if not source.exists() or source.stat().st_size == 0:
        return pd.DataFrame(columns=OPEN_MARKET_COLUMNS)
    frame = pd.read_csv(source, encoding="utf-8-sig")
    for column in OPEN_MARKET_COLUMNS:
        if column not in frame.columns:
            frame[column] = pd.NA
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame["amount_yi"] = pd.to_numeric(frame["amount_yi"], errors="coerce")
    frame["rate_pct"] = pd.to_numeric(frame["rate_pct"], errors="coerce")
    return frame.dropna(subset=["date"]).reset_index(drop=True)


def save_open_market_metric(name: str, frame: pd.DataFrame) -> int:
    """按日期合并写入缓存：新抓取覆盖旧行；利率新值为空时保留旧值。"""
    existing = load_open_market_metric(name)
    merged = frame.copy() if existing.empty else pd.concat([existing, frame], ignore_index=True)
    for column in OPEN_MARKET_COLUMNS:
        if column not in merged.columns:
            merged[column] = pd.NA
    merged["date"] = pd.to_datetime(merged["date"]).dt.strftime("%Y-%m-%d")
    merged = merged.sort_values(["date", "retrieved_at"]).drop_duplicates("date", keep="last")
    # 同一日期若新抓取利率为空、旧记录有利率，保留旧利率（避免覆盖历史利率）
    if not existing.empty and "rate_pct" in merged.columns:
        old_rates = existing.assign(date=existing["date"].dt.strftime("%Y-%m-%d")).set_index("date")["rate_pct"]
        merged["rate_pct"] = merged.apply(
            lambda row: row["rate_pct"]
            if pd.notna(row["rate_pct"])
            else old_rates.get(row["date"], float("nan")),
            axis=1,
        )
    merged = merged.sort_values("date").reset_index(drop=True)
    target = _cached_path(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    merged[list(OPEN_MARKET_COLUMNS)].to_csv(target, index=False, encoding="utf-8-sig")
    return len(merged)


def _notice_date(html: str) -> str:
    """从公告页正文的「文章来源：YYYY-MM-DD」取发布日期。"""
    text = _html_text(html)
    matched = re.search(r"文章来源[：:]\s*(20\d{2}-\d{2}-\d{2})", text)
    return matched.group(1) if matched else ""


def _column_links(html: str, base: str) -> list[tuple[str, str]]:
    """提取栏目页中的公告链接与标题，按页面顺序（新到旧）。"""
    return re.findall(r'href="(/[^"]*?/20\d{14,}/index\.html)"[^>]*>([^<]*)<', html)


def _column_pages(base: str, max_pages: int) -> list[str]:
    """生成栏目页的分页 URL 序列（首页 + 17081-2.html 起的连续页）。

    央行栏目首页只给出「下一页」(17081-2.html) 和「尾页」链接，故按连续页号生成。
    """
    return [base + "index.html"] + [
        base + f"17081-{number}.html" for number in range(2, max_pages + 1)
    ]


def parse_omo_7d_notice(html: str, url: str = "") -> dict[str, Any] | None:
    """解析一篇《公开市场业务交易公告》，返回 7 天期逆回购的利率与金额。

    只取「7 天」行且有实际操作（中标量 > 0）的记录；无 7 天行或 0 亿元视为
    当日未开展 7 天期逆回购，返回 None。
    """
    parser = _TableRowsParser()
    parser.feed(html)
    day = _notice_date(html)
    if not day:
        return None
    for index, row in enumerate(parser.rows):
        if len(row) < 3:
            continue
        if not row[0].replace(" ", "").startswith("7天"):
            continue
        header = " ".join(parser.rows[index - 1]) if index > 0 else ""
        if "期限" not in header and "中标量" not in header and "操作利率" not in header:
            continue
        amount = re.search(r"([\d,]+(?:\.\d+)?)\s*亿元", " ".join(row))
        if not amount or float(amount.group(1).replace(",", "")) <= 0:
            return None
        rate_match = re.search(r"(\d+(?:\.\d+)?)\s*%", " ".join(row))
        return {
            "date": day,
            "amount_yi": float(amount.group(1).replace(",", "")),
            "rate_pct": float(rate_match.group(1)) if rate_match else float("nan"),
            "source_url": url or OMO_7D_URL,
            "retrieved_at": date.today().isoformat(),
        }
    return None


def parse_mlf_notice(html: str, url: str = "") -> dict[str, Any] | None:
    """解析一篇《中期借贷便利招标公告》，返回操作日期与操作金额（亿元）。"""
    text = _html_text(html)
    matched = re.search(
        r"(\d{4})年(\d{1,2})月(\d{1,2})日[^。]{0,80}?开展\s*([\d,]+)\s*亿元\s*MLF操作",
        text,
    )
    if not matched:
        return None
    year, month, day, amount = matched.groups()
    rate_match = re.search(r"中标利率\s*([\d.]+)\s*%", text)
    return {
        "date": f"{int(year):04d}-{int(month):02d}-{int(day):02d}",
        "amount_yi": float(amount.replace(",", "")),
        "rate_pct": float(rate_match.group(1)) if rate_match else float("nan"),
        "source_url": url or MLF_URL,
        "retrieved_at": date.today().isoformat(),
    }


def _collect_records(
    column_url: str,
    max_pages: int,
    stop_before: str,
    parser: Callable[[str, str], dict[str, Any] | None],
    progress: Callable[[int, int, str], None] | None = None,
) -> list[dict[str, Any]]:
    """从栏目逐页收集公告链接，按日期倒序增量抓取并解析。"""
    index_html = _request_text(column_url + "index.html")
    page_urls = _column_pages(column_url, max_pages)
    stamp = stop_before.replace("-", "")
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    for page_url in page_urls:
        try:
            html = index_html if page_url.endswith("index.html") else _request_text(page_url)
        except Exception:  # noqa: BLE001 - 栏目实际页数不足时（如 MLF 仅 1 页），到尾即止
            break
        page_links = _column_links(html, column_url)
        if not page_links:
            break
        for href, title in page_links:
            day = re.search(r"/(20\d{12})/", href)
            if stamp and day and day.group(1)[:8] <= stamp:
                continue
            url = PBC_BASE + href if href.startswith("/") else href
            if url not in seen:
                seen.add(url)
                items.append((url, title))
        # 栏目按日期倒序：本页最旧链接已早于缓存最新日期则无需继续翻页
        if stamp:
            last_day = re.search(r"/(20\d{12})/", page_links[-1][0])
            if last_day and last_day.group(1)[:8] <= stamp:
                break

    def fetch(item: tuple[str, str]) -> dict[str, Any] | None:
        url, _ = item
        try:
            return parser(_request_text(url), url)
        except Exception:  # noqa: BLE001 - 单条公告失败不影响其它公告
            return None

    records: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
        for index, record in enumerate(pool.map(fetch, items), start=1):
            if record is not None:
                records.append(record)
            if progress is not None:
                progress(index, len(items), f"正在解析央行公开市场操作公告 {index}/{len(items)}")
    return records


def _latest_cached_date(name: str) -> str:
    frame = load_open_market_metric(name)
    if frame.empty:
        return ""
    return str(frame["date"].max().date())


def fetch_omo_7d(
    max_pages: int = DEFAULT_MAX_PAGES,
    *,
    stop_before: str = "",
    progress: Callable[[int, int, str], None] | None = None,
) -> pd.DataFrame:
    """抓取 7 天期逆回购操作利率与金额。"""
    records = _collect_records(OMO_TRADE_COLUMN, max_pages, stop_before, parse_omo_7d_notice, progress)
    return pd.DataFrame(records, columns=OPEN_MARKET_COLUMNS)


def fetch_mlf(
    max_pages: int = 3,
    *,
    stop_before: str = "",
    progress: Callable[[int, int, str], None] | None = None,
) -> pd.DataFrame:
    """抓取 MLF 操作金额（及历史利率，若有）。"""
    records = _collect_records(MLF_NOTICE_COLUMN, max_pages, stop_before, parse_mlf_notice, progress)
    return pd.DataFrame(records, columns=OPEN_MARKET_COLUMNS)


def build_open_market_chart(
    frame: pd.DataFrame,
    *,
    title: str,
    amount_name: str = "操作金额",
    rate_name: str = "操作利率",
    height: int = 320,
) -> alt.Chart | None:
    """公开市场操作图表：金额柱状图（左轴，亿元）+ 利率折线（右轴，%）。"""
    if frame is None or frame.empty:
        return None
    data = frame.copy()
    data["date"] = pd.to_datetime(data["date"], errors="coerce")
    data["amount_yi"] = pd.to_numeric(data["amount_yi"], errors="coerce")
    data["rate_pct"] = pd.to_numeric(data["rate_pct"], errors="coerce")
    data = data.dropna(subset=["date"]).sort_values("date")
    if data.empty:
        return None
    x_axis = alt.Axis(title="日期", labelAngle=-30, labelFontSize=11, titleFontSize=12, tickCount=8)
    base = alt.Chart(data).encode(
        x=alt.X("date:T", axis=x_axis),
        tooltip=[
            alt.Tooltip("date:T", title="日期", format="%Y-%m-%d"),
            alt.Tooltip("amount_yi:Q", title=f"{amount_name}（亿元）", format=",.0f"),
            alt.Tooltip("rate_pct:Q", title=f"{rate_name}（%）", format=".2f"),
        ],
    )
    bars = base.mark_bar(color="#93c5fd", opacity=0.85).encode(
        y=alt.Y(
            "amount_yi:Q",
            title=f"{amount_name}（亿元）",
            axis=alt.Axis(orient="left", titleColor="#2563eb", labelColor="#2563eb", tickCount=6),
        )
    )
    has_rate = data["rate_pct"].notna().any()
    layers: list[alt.LayerSpec] = [bars]
    if has_rate:
        line = base.mark_line(color="#dc2626", strokeWidth=2.5, point=alt.OverlayMarkDef(size=30)).encode(
            y=alt.Y(
                "rate_pct:Q",
                title=f"{rate_name}（%）",
                axis=alt.Axis(orient="right", titleColor="#dc2626", labelColor="#dc2626", tickCount=6),
            )
        )
        layers.append(line)
    chart = (
        alt.layer(*layers)
        .resolve_scale(y="independent")
        .properties(width="container", height=height, title=title)
        .configure_view(stroke=None)
    )
    return chart


def update_open_market_cache(progress: Callable[[int, int, str], None] | None = None) -> dict[str, int]:
    """增量抓取 7 天期逆回购与 MLF 并合并入本地缓存；返回各缓存总行数。"""
    counts: dict[str, int] = {}
    for name, fetcher in (
        (OMO_7D_FILE, lambda: fetch_omo_7d(stop_before=_latest_cached_date(OMO_7D_FILE), progress=progress)),
        (MLF_FILE, lambda: fetch_mlf(stop_before=_latest_cached_date(MLF_FILE), progress=progress)),
    ):
        try:
            frame = fetcher()
            save_open_market_metric(name, frame)
        except Exception as exc:  # noqa: BLE001 - 单项失败不影响其它指标
            if progress is not None:
                progress(1, 1, f"{name} 更新失败：{exc}")
        counts[name] = len(load_open_market_metric(name))
    return counts
