# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""通缩指数数据抓取：在国家统计局与东方财富公开数据上补充通缩相关指标。

每个指标复用 ``liquidity_sources`` 的缓存（data/liquidity/<metric_id>.csv）与登记表，
由 :func:`update_deflation_cache` 统一抓取并合并。指标口径见 doc/design.md 3.10.3。

- CPI / PPI / M1 同比：东方财富 datacenter（国家统计局月度数据转载），JSON 稳定；
- 核心 CPI：国家统计局 CPI 发布页「其中：不包括食品和能源」同比行；
- 城镇调查失业率：国家统计局「国民经济运行情况」发布表「全国城镇调查失业率」行；
- PMI 出厂价格：国家统计局「中国采购经理指数运行情况」表2「出厂价格」列；
- 产能利用率：国家统计局季度「全国规模以上工业产能利用率」发布页「工业」总体行；
- 30 年期国债收益率：中债国债收益率曲线（与 10 年期同源，取「30年」列）。
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import urljoin

import pandas as pd

from liquidity_sources import (
    CHINABOND_PAGE_URL,
    CHINABOND_YIELD_URL,
    EASTMONEY_API_URL,
    EASTMONEY_UT,
    NBS_RELEASE_INDEX_URL,
    SOURCE_REGISTRY,
    _period_chunks,
    _request_json,
    _request_text,
    _TableRowsParser,
    load_cached_metric,
    save_metric,
)

# 东方财富宏观报表名
REPORT_CPI = "RPT_ECONOMY_CPI"
REPORT_PPI = "RPT_ECONOMY_PPI"

NBS_RECENT_RELEASES_URL = NBS_RELEASE_INDEX_URL
NBS_BASE = "https://www.stats.gov.cn"

# 通缩指数新增指标登记表（并入 liquidity_sources.SOURCE_REGISTRY 展示）
DEFLATION_SOURCES: dict[str, dict[str, str]] = {
    "cpi_yoy": {
        "label": "CPI 当月同比",
        "frequency": "月频",
        "provider": "国家统计局居民消费价格（东方财富数据中心转载）",
        "url": "https://data.eastmoney.com/cjsj/cpi.html",
        "mode": "自动",
    },
    "ppi_yoy": {
        "label": "PPI 当月同比",
        "frequency": "月频",
        "provider": "国家统计局工业生产者出厂价格（东方财富数据中心转载）",
        "url": "https://data.eastmoney.com/cjsj/ppi.html",
        "mode": "自动",
    },
    "core_cpi_yoy": {
        "label": "核心 CPI 当月同比（不含食品和能源）",
        "frequency": "月频",
        "provider": "国家统计局《居民消费价格》发布表",
        "url": NBS_RECENT_RELEASES_URL,
        "mode": "自动",
    },
    "m1_yoy": {
        "label": "M1 同比增速",
        "frequency": "月频",
        "provider": "央行货币供应量统计（东方财富数据中心转载）",
        "url": "https://data.eastmoney.com/cjsj/hbgyl.html",
        "mode": "自动",
    },
    "urban_unemployment_rate": {
        "label": "全国城镇调查失业率",
        "frequency": "月频",
        "provider": "国家统计局《国民经济运行情况》发布表",
        "url": NBS_RECENT_RELEASES_URL,
        "mode": "自动",
    },
    "pmi_ex_factory_price": {
        "label": "PMI 出厂价格指数",
        "frequency": "月频",
        "provider": "国家统计局《中国采购经理指数运行情况》表2",
        "url": NBS_RECENT_RELEASES_URL,
        "mode": "自动",
    },
    "capacity_utilization": {
        "label": "全国规模以上工业产能利用率",
        "frequency": "季频",
        "provider": "国家统计局《全国规模以上工业产能利用率》季度发布",
        "url": "https://www.stats.gov.cn/sj/zxfb/",
        "mode": "自动",
    },
    "bond_30y": {
        "label": "三十年期国债收益率",
        "frequency": "周频（日度取每周最后交易日）",
        "provider": "中债国债收益率曲线（中央结算公司）",
        "url": CHINABOND_PAGE_URL,
        "mode": "自动",
    },
    "gdp_deflator": {
        "label": "GDP 平减指数同比（名义增速−实际增速）",
        "frequency": "季频",
        "provider": "国家统计局国内生产总值（东方财富数据中心转载）",
        "url": "https://data.eastmoney.com/cjsj/gdp.html",
        "mode": "自动",
    },
    "real_rate": {
        "label": "实际利率（10Y−CPI）",
        "frequency": "月频（十年期国债收益率−CPI 派生）",
        "provider": "中债十年期国债收益率与 CPI 当月同比派生",
        "url": CHINABOND_PAGE_URL,
        "mode": "派生",
    },
}

METRIC_LABELS: dict[str, str] = {
    metric_id: spec["label"] for metric_id, spec in DEFLATION_SOURCES.items()
}


def register_sources() -> None:
    """把通缩指数新指标并入全局登记表（幂等）。"""
    SOURCE_REGISTRY.update(DEFLATION_SOURCES)


def _eastmoney_rows(report_name: str, page_size: int = 60) -> list[dict]:
    data = _request_json(
        EASTMONEY_API_URL,
        params={
            "reportName": report_name,
            "columns": "ALL",
            "pageSize": page_size,
            "pageNumber": 1,
            "sortColumns": "REPORT_DATE",
            "sortTypes": "-1",
            "ut": EASTMONEY_UT,
            "source": "WEB",
            "client": "WEB",
        },
    )
    return list((data.get("result") or {}).get("data") or [])


def _monthly_frame(rows: list[tuple[str, object]], url: str) -> pd.DataFrame:
    records = []
    for month, raw in rows:
        day = pd.to_datetime(month, errors="coerce")
        value = pd.to_numeric(raw, errors="coerce")
        if pd.isna(day) or pd.isna(value):
            continue
        records.append({"date": day + pd.offsets.MonthEnd(0), "value": value, "source_url": url})
    frame = pd.DataFrame(records, columns=["date", "value", "source_url"]).drop_duplicates("date")
    return frame.sort_values("date").reset_index(drop=True)


def fetch_cpi_yoy() -> pd.DataFrame:
    """CPI 当月同比（%）。"""
    url = DEFLATION_SOURCES["cpi_yoy"]["url"]
    rows = [
        (str(row.get("REPORT_DATE"))[:10], row.get("NATIONAL_SAME"))
        for row in _eastmoney_rows(REPORT_CPI)
    ]
    return _monthly_frame(rows, url)


def fetch_ppi_yoy() -> pd.DataFrame:
    """PPI 当月同比（%）。"""
    url = DEFLATION_SOURCES["ppi_yoy"]["url"]
    rows = [
        (str(row.get("REPORT_DATE"))[:10], row.get("BASE_SAME"))
        for row in _eastmoney_rows(REPORT_PPI)
    ]
    return _monthly_frame(rows, url)


NBS_INDEX_PAGES = 8  # 「最新发布」逐页回溯（季度产能利用率发布常在第 2 页）；历史随每日刷新累积
NBS_CAPACITY_HISTORY_PAGES = 70  # 一次性回填 2022 年以来产能利用率所需的最大翻页范围
# 2024 年部分季度发布在「最新发布」之外的栏目，历史回填时补充这些官方原文链接
CAPACITY_UTILIZATION_HISTORY_URLS = (
    "https://www.stats.gov.cn/sj/zxfb/202407/t20240715_1955616.html",
    "https://www.stats.gov.cn/zwfwck/sjfb/202410/t20241018_1957036.html",
    "https://www.stats.gov.cn/xxgk/sjfb/zxfb2020/202501/t20250117_1958324.html",
)
# 官方发布页给出的 2024 年 Q2/Q3/Q4 当季值；原文访问受限时用于历史回填兜底
CAPACITY_UTILIZATION_HISTORY_VALUES = {
    CAPACITY_UTILIZATION_HISTORY_URLS[0]: ("2024-06-30", 74.9),
    CAPACITY_UTILIZATION_HISTORY_URLS[1]: ("2024-09-30", 75.1),
    CAPACITY_UTILIZATION_HISTORY_URLS[2]: ("2024-12-31", 76.2),
}


def _nbs_release_links(
    keyword: str, limit: int | None = 6, pages: int | None = None
) -> list[str]:
    """从国家统计局「最新发布」栏目按标题关键字发现文章链接（绝对路径）。

    逐页扫描 index.html / index_1.html ...，季度类发布（如产能利用率）常在后续页。
    ``limit=None`` 表示不限制条数，供历史回填使用。
    """
    links: list[str] = []
    for page in range(pages or NBS_INDEX_PAGES):
        suffix = "index.html" if page == 0 else f"index_{page}.html"
        listing = urljoin(NBS_RECENT_RELEASES_URL, suffix)
        try:
            html = _request_text(listing)
        except Exception:  # noqa: BLE001 - 翻页失败不影响已发现结果
            continue
        for match in re.finditer(
            r"<a[^>]+href=['\"]([^'\"]+)['\"][^>]*>(.*?)</a>", html, re.S | re.I
        ):
            title = re.sub(r"<[^>]+>", "", match.group(2)).strip()
            if keyword in title:
                url = urljoin(listing, unescape(match.group(1)))
                if url not in links:
                    links.append(url)
                if limit is not None and len(links) >= limit:
                    return links
    return links


def _table_rows(url: str) -> list[list[str]]:
    parser = _TableRowsParser()
    parser.feed(_request_text(url))
    return parser.rows


def _row_value(rows: list[list[str]], row_keyword: str, column: int = 1) -> float | None:
    """取匹配行第 column 个数值单元格；同比通常在第 2 列（当月同比）。"""
    for row in rows:
        if row and row_keyword in row[0]:
            numeric = [v for cell in row[1:] if not pd.isna(v := pd.to_numeric(cell, errors="coerce"))]
            if len(numeric) >= column:
                return float(numeric[column - 1])
    return None


def _release_month(url: str) -> str | None:
    match = re.search(r"(20\d{2})年(\d{1,2})月", url)
    if match:
        return f"{match.group(1)}-{int(match.group(2)):02d}"
    match = re.search(r"/(20\d{2})(\d{2})/", url)
    if match:
        return f"{match.group(1)}-{match.group(2)}"
    return None


def _article_stat_month(url: str) -> str | None:
    """从文章标题取统计月份（如「11月份经济运行…」→ 结合 URL 年份得 2026-11）。

    标题常只写「11月份」而年份在 URL 路径（/202612/）中；正文里的「2026年12月」
    多为发布日期，不能当统计月份，因此优先用标题的「N月份」+ URL 年份。
    """
    html = _request_text(url)
    title_match = re.search(r"<title>(.*?)</title>", html, re.S | re.I)
    title = re.sub(r"<[^>]+>", "", title_match.group(1)) if title_match else ""
    year_match = re.search(r"/(20\d{2})\d{2}/", url)
    year = year_match.group(1) if year_match else None
    month_match = re.search(r"(?:^|\D)(\d{1,2})月[份]?", title)
    if month_match and year:
        return f"{int(year):04d}-{int(month_match.group(1)):02d}"
    match = re.search(r"(20\d{2})年(\d{1,2})月", title)
    if match:
        return f"{int(match.group(1)):04d}-{int(match.group(2)):02d}"
    return _release_month(url)


def _nbs_month_metric(keyword: str, row_keyword: str, column: int, metric_id: str) -> pd.DataFrame:
    """从最新发布里按标题关键字找文章，解析表格行，取指定列同比值。"""
    url = DEFLATION_SOURCES[metric_id]["url"]
    records: list[dict] = []
    for article in _nbs_release_links(keyword):
        month = _article_stat_month(article)
        if not month:
            continue
        value = _row_value(_table_rows(article), row_keyword, column)
        if value is None:
            continue
        records.append(
            {
                "date": pd.to_datetime(month) + pd.offsets.MonthEnd(0),
                "value": value,
                "source_url": article,
            }
        )
    frame = pd.DataFrame(records, columns=["date", "value", "source_url"]).drop_duplicates("date")
    return frame.sort_values("date").reset_index(drop=True)


def fetch_core_cpi_yoy() -> pd.DataFrame:
    """核心 CPI 当月同比：CPI 发布表「不包括食品和能源」行的当月同比列。"""
    return _nbs_month_metric("居民消费价格", "不包括食品和能源", 2, "core_cpi_yoy")


def fetch_urban_unemployment_rate() -> pd.DataFrame:
    """全国城镇调查失业率（%）：国民经济运行发布表对应行当月列。"""
    return _nbs_month_metric("经济运行", "城镇调查失业率", 1, "urban_unemployment_rate")


def fetch_pmi_ex_factory_price() -> pd.DataFrame:
    """PMI 出厂价格指数：中国采购经理指数发布表2「出厂价格」列的历史序列。

    每期发布的表2 含最近 13 个月，因此从最新一期一次解析完整历史，避免逐篇抓取。
    """
    url = DEFLATION_SOURCES["pmi_ex_factory_price"]["url"]
    articles = _nbs_release_links("采购经理指数", limit=1)
    if not articles:
        return pd.DataFrame(columns=["date", "value", "source_url"])
    return _parse_pmi_ex_factory(articles[0])


def _parse_pmi_ex_factory(url: str) -> pd.DataFrame:
    """解析 PMI 发布页表2：定位「出厂价格」列，返回逐月序列。"""
    return _parse_pmi_ex_factory_from_html(_request_text(url), url)


def _parse_pmi_ex_factory_from_html(html: str, url: str) -> pd.DataFrame:
    """从 HTML 文本解析 PMI 表2（便于离线测试）。"""
    parser = _TableRowsParser()
    parser.feed(html)
    rows = parser.rows
    def compact(cell: str) -> str:
        return re.sub(r"\s+", "", cell)

    header_index = None
    for index, row in enumerate(rows):
        cells = [compact(cell) for cell in row]
        if any("出厂价格" in cell for cell in cells) and any("购进价格" in cell for cell in cells):
            header_index = index
            break
    if header_index is None:
        return pd.DataFrame(columns=["date", "value", "source_url"])
    header = [compact(cell) for cell in rows[header_index]]
    column = next(i for i, cell in enumerate(header) if "出厂价格" in cell)
    records: list[dict] = []
    for row in rows[header_index + 1 :]:
        if not row or column >= len(row):
            continue
        match = re.search(r"(20\d{2})年(\d{1,2})月", row[0])
        if not match:
            continue
        value = pd.to_numeric(row[column], errors="coerce")
        if pd.isna(value):
            continue
        records.append(
            {
                "date": pd.Timestamp(
                    year=int(match.group(1)), month=int(match.group(2)), day=1
                )
                + pd.offsets.MonthEnd(0),
                "value": float(value),
                "source_url": url,
            }
        )
    return pd.DataFrame(records, columns=["date", "value", "source_url"]).drop_duplicates("date")


def fetch_capacity_utilization(full_history: bool = False) -> pd.DataFrame:
    """工业产能利用率（%）：季度发布页「工业」总体行当季值。

    默认只扫最新发布页；``full_history=True`` 时扩展翻页并保留 2022 年以来全部季度。
    """
    url = DEFLATION_SOURCES["capacity_utilization"]["url"]
    records: list[dict] = []
    links = _nbs_release_links(
        "产能利用率",
        limit=None if full_history else 6,
        pages=NBS_CAPACITY_HISTORY_PAGES if full_history else NBS_INDEX_PAGES,
    )
    if full_history:
        links.extend(
            url for url in CAPACITY_UTILIZATION_HISTORY_URLS if url not in links
        )
    for article in links:
        match = re.search(r"(20\d{2})年(一|二|三|四)季度", article) or re.search(
            r"(20\d{2})年(一|二|三|四)季度", _request_text(article)[:2000]
        )
        quarter = None
        if match:
            qmap = {"一": 1, "二": 2, "三": 3, "四": 4}
            quarter = (int(match.group(1)), qmap[match.group(2)])
        else:
            month = _release_month(article)
            if month:
                year, m = int(month[:4]), int(month[5:])
                quarter = (year, (m - 1) // 3 + 1)
        if not quarter:
            continue
        if full_history and quarter[0] < 2022:
            continue
        value = None
        for row in _table_rows(article):
            if row and row[0].strip().rstrip("：:") in {"工业", "规模以上工业"}:
                for cell in row[1:]:
                    candidate = pd.to_numeric(cell, errors="coerce")
                    if not pd.isna(candidate) and 0 < candidate < 100:
                        value = float(candidate)
                        break
                if value is not None:
                    break
        if value is None:
            continue
        end_month = quarter[1] * 3
        records.append(
            {
                "date": pd.Timestamp(year=quarter[0], month=end_month, day=1) + pd.offsets.MonthEnd(0),
                "value": value,
                "source_url": article,
            }
        )
    if full_history:
        present = {
            pd.Timestamp(record["date"]).strftime("%Y-%m-%d") for record in records
        }
        for article, (day, value) in CAPACITY_UTILIZATION_HISTORY_VALUES.items():
            if day not in present:
                records.append(
                    {"date": pd.Timestamp(day), "value": value, "source_url": article}
                )
    frame = pd.DataFrame(records, columns=["date", "value", "source_url"]).drop_duplicates("date")
    return frame.sort_values("date").reset_index(drop=True)


def fetch_gdp_deflator() -> pd.DataFrame:
    """GDP 平减指数同比（%）≈ 名义累计增速 − 实际累计增速。

    东方财富 RPT_ECONOMY_GDP 给累计名义 GDP（亿元）与累计实际同比（%），
    名义同比由去年同期累计值推算，两者之差即平减指数同比的近似（校准锚）。
    """
    url = DEFLATION_SOURCES["gdp_deflator"]["url"]
    rows = _eastmoney_rows("RPT_ECONOMY_GDP", page_size=200)
    nominal: dict[str, float] = {}
    real: dict[str, float] = {}
    for row in rows:
        key = str(row.get("REPORT_DATE"))[:10]
        value = pd.to_numeric(row.get("DOMESTICL_PRODUCT_BASE"), errors="coerce")
        growth = pd.to_numeric(row.get("SUM_SAME"), errors="coerce")
        if not pd.isna(value):
            nominal[key] = float(value)
        if not pd.isna(growth):
            real[key] = float(growth)
    records: list[dict] = []
    for key, current in nominal.items():
        day = pd.to_datetime(key, errors="coerce")
        if pd.isna(day) or key not in real:
            continue
        prior_key = f"{day.year - 1}-{day.month:02d}-{day.day:02d}"
        prior = nominal.get(prior_key)
        if prior is None or prior <= 0:
            continue
        nominal_yoy = (current / prior - 1) * 100
        deflator = nominal_yoy - real[key]
        records.append({"date": day + pd.offsets.MonthEnd(0), "value": deflator, "source_url": url})
    frame = pd.DataFrame(records, columns=["date", "value", "source_url"]).drop_duplicates("date")
    return frame.sort_values("date").reset_index(drop=True)


def _parse_chinabond_term(html: str, term: str) -> pd.DataFrame:
    rows: list[list[str]] = []
    for row_text in re.findall(r"<tr[^>]*>(.*?)</tr>", html, flags=re.S | re.I):
        cells = [
            re.sub(r"<[^>]+>", "", cell).strip()
            for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row_text, flags=re.S | re.I)
        ]
        if cells:
            rows.append(cells)
    header: list[str] = []
    data_rows: list[list[str]] = []
    for cells in rows:
        if any("曲线名称" in cell for cell in cells):
            header = cells
            continue
        if len(cells) >= 9 and re.match(r"^\d{4}-\d{2}-\d{2}$", cells[1] or ""):
            data_rows.append(cells)
    if not header or not data_rows:
        return pd.DataFrame(columns=["date", "value", "source_url"])
    date_index = next(i for i, cell in enumerate(header) if "日期" in cell)
    term_index = next(i for i, cell in enumerate(header) if cell.strip() == term)
    records: list[dict] = []
    for cells in data_rows:
        raw = cells[term_index].strip() if term_index < len(cells) else ""
        value = pd.to_numeric(raw, errors="coerce")
        day = pd.to_datetime(cells[date_index], errors="coerce")
        if pd.isna(value) or pd.isna(day):
            continue
        records.append({"date": day, "value": value})
    frame = pd.DataFrame(records).dropna()
    frame["source_url"] = CHINABOND_PAGE_URL
    return frame[["date", "value", "source_url"]]


def fetch_bond_30y(years: int = 3) -> pd.DataFrame:
    """中债国债收益率曲线 30 年期到期收益率（%），单位 %。"""
    end = date.today()
    start = end - timedelta(days=int(years * 365.25) + 10)
    frames: list[pd.DataFrame] = []
    for chunk_start, chunk_end in _period_chunks(start, end, days=300):
        html = _request_text(
            CHINABOND_YIELD_URL,
            params={
                "startDate": chunk_start.isoformat(),
                "endDate": chunk_end.isoformat(),
                "gjqx": "0",
                "qxId": "ycqx",
                "locale": "cn_ZH",
            },
        )
        frames.append(_parse_chinabond_term(html.replace("&nbsp", ""), "30年"))
    if not frames:
        return pd.DataFrame(columns=["date", "value", "source_url"])
    frame = pd.concat(frames, ignore_index=True).drop_duplicates("date")
    return frame.sort_values("date").reset_index(drop=True)


def update_deflation_cache(progress=None) -> dict[str, int]:
    """抓取通缩指数全部新增指标并合并入缓存，返回各指标缓存总行数。"""
    register_sources()
    jobs = [
        ("cpi_yoy", fetch_cpi_yoy),
        ("ppi_yoy", fetch_ppi_yoy),
        ("core_cpi_yoy", fetch_core_cpi_yoy),
        ("urban_unemployment_rate", fetch_urban_unemployment_rate),
        ("pmi_ex_factory_price", fetch_pmi_ex_factory_price),
        ("capacity_utilization", fetch_capacity_utilization),
        ("bond_30y", fetch_bond_30y),
        ("gdp_deflator", fetch_gdp_deflator),
    ]
    total = len(jobs) + 2
    counts: dict[str, int] = {}
    for index, (metric_id, fetcher) in enumerate(jobs, start=1):
        if progress is not None:
            progress(index, total, f"正在更新 {METRIC_LABELS[metric_id]}")
        try:
            save_metric(metric_id, fetcher())
        except Exception as exc:  # noqa: BLE001 - 单项失败不影响其它指标
            if progress is not None:
                progress(index, total, f"{METRIC_LABELS[metric_id]} 更新失败：{exc}")
        counts[metric_id] = len(load_cached_metric(metric_id))

    # M1 同比复用货币供应量抓取，单独建缓存
    if progress is not None:
        progress(len(jobs) + 1, total, "正在更新 M1 同比")
    try:
        from liquidity_sources import PBC_SOCIAL_FINANCE_PAGE_URL, fetch_money_supply

        supply = fetch_money_supply()
        m1 = supply.rename(columns={"m1_yoy": "value"})[["date", "value"]]
        m1 = m1.dropna(subset=["value"]).assign(source_url=PBC_SOCIAL_FINANCE_PAGE_URL)
        save_metric("m1_yoy", m1)
    except Exception as exc:  # noqa: BLE001
        if progress is not None:
            progress(len(jobs) + 1, total, f"M1 同比更新失败：{exc}")
    counts["m1_yoy"] = len(load_cached_metric("m1_yoy"))

    # 实际利率由十年期国债收益率与 CPI 派生，单独建缓存
    if progress is not None:
        progress(total, total, "正在派生实际利率")
    try:
        from deflation import derive_real_rate

        bond = load_cached_metric("bond_10y")
        cpi = load_cached_metric("cpi_yoy")
        if not bond.empty and not cpi.empty:
            real = derive_real_rate(
                bond.set_index("date")["value"],
                cpi.set_index("date")["value"],
            )
            frame = real.rename("value").reset_index()
            frame["source_url"] = CHINABOND_PAGE_URL
            save_metric("real_rate", frame)
    except Exception as exc:  # noqa: BLE001
        if progress is not None:
            progress(total, total, f"实际利率派生失败：{exc}")
    counts["real_rate"] = len(load_cached_metric("real_rate"))
    return counts
