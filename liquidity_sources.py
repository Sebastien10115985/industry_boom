# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""流动性指标数据抓取与本地缓存。

每个指标一个 CSV（date,value,source_url,retrieved_at），落在 data/liquidity/ 下；
数据源登记在 SOURCE_REGISTRY，页面据此展示来源、链接与最近更新时间。

自动抓取源：
- DR007：中国货币网（全国银行间同业拆借中心）回购定盘利率 FDR007，即 DR007 的定盘价
- 十年期国债收益率：中债国债收益率曲线（中央结算公司），每日估值
- 两融余额：沪深两融余额（东方财富数据中心汇总）
- M1/M2：M2 余额及货币供应量同比（东方财富数据中心，口径同央行月度统计）
- 社融存量与存量同比：央行「调查统计司-统计数据-社会融资规模」年度栏目，
  逐月解析《社会融资规模存量统计表》（htm 附件），与央行公众号月度报告同源。
- PSL：央行「中央银行各项工具操作情况」月度表的抵押补充贷款行，
  以及「抵押补充贷款工作信息」历史公告；余额在官方月度公告停更后按净投放推算。
- 财政部六税种：从《财政收支情况》正文「主要税收收入项目」解析国内增值税、
  国内消费税、企业所得税、个人所得税、证券交易印花税、契税的累计金额（亿元）
  与累计同比（%），仅作原始观察，不参与流动性指数合成。
"""

from __future__ import annotations

import re
import time
from datetime import date, timedelta
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import pandas as pd
import requests

PROJECT_DIR = Path(__file__).resolve().parent
LIQUIDITY_DATA_DIR = PROJECT_DIR / "data" / "liquidity"
DEFAULT_HISTORY_YEARS = 3
DEFAULT_FISCAL_TAX_YEARS = 5  # 财政部四税种从 2022 年起保留
REQUEST_TIMEOUT = 30
REQUEST_RETRIES = 3
REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}
EASTMONEY_UT = "b2884a393a59ad64002292a3e90d46a5"

CHINAMONEY_FRR_URL = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/FrrHis"
CHINAMONEY_PAGE_URL = "https://www.chinamoney.com.cn/chinese/bkfrr/"
CHINABOND_YIELD_URL = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/historyQuery"
CHINABOND_PAGE_URL = "https://yield.chinabond.com.cn/cbweb-mn/yc/searchYc?locale=zh_CN"
EASTMONEY_API_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
# 央行调查统计司「统计数据」总栏目（社会融资规模、货币供应量按年份归档于此；
# 旧的 135146 社融专题页在 2026-11 改版后已 404，仅作展示链接使用，抓取走 PBC_STATS_INDEX_URL）
PBC_SOCIAL_FINANCE_PAGE_URL = "http://www.pbc.gov.cn/diaochatongjisi/116219/116319/index.html"
PBC_HTTPS_BASE = "https://www.pbc.gov.cn"
PBC_TOOLS_INDEX_URL = f"{PBC_HTTPS_BASE}/zhengcehuobisi/125207/125213/5727710/index.html"
PBC_PSL_WORK_INDEX_URL = (
    f"{PBC_HTTPS_BASE}/zhengcehuobisi/125207/125213/125437/2161446/2161457/index.html"
)
MOF_FISCAL_INDEX_URL = "https://gks.mof.gov.cn/tongjishuju/"
DEFAULT_MOF_FISCAL_PAGES = 7  # 覆盖 2022 年以来的《财政收支情况》
NBS_RELEASE_INDEX_URL = "https://www.stats.gov.cn/sj/zxfb/"  # 统计局「最新发布」栏目，通缩指数抓取用

# 财政部《财政收支情况》「主要税收收入项目」：指标 ID → 正文项目名
# 证券交易印花税对应股市交易活跃度，契税对应房市交易活跃度
FISCAL_TAX_SPECS: dict[str, str] = {
    "fiscal_vat_yoy": "国内增值税",
    "fiscal_cit_yoy": "企业所得税",
    "fiscal_consumption_tax_yoy": "国内消费税",
    "fiscal_iit_yoy": "个人所得税",
    "fiscal_stock_stamp_duty_yoy": "证券交易印花税",
    "fiscal_deed_tax_yoy": "契税",
}
FISCAL_TAX_METRICS: tuple[str, ...] = tuple(FISCAL_TAX_SPECS)

# 数据源登记：页面上展示，也是数据留存清单
SOURCE_REGISTRY: dict[str, dict[str, str]] = {
    "dr007": {
        "label": "银行间存款7天回购利率DR007",
        "frequency": "周频（日度取每周最后交易日）",
        "provider": "中国货币网·全国银行间同业拆借中心",
        "url": CHINAMONEY_PAGE_URL,
        "mode": "自动",
    },
    "bond_10y": {
        "label": "十年期国债收益率",
        "frequency": "周频（日度取每周最后交易日）",
        "provider": "中债国债收益率曲线（中央结算公司）",
        "url": CHINABOND_PAGE_URL,
        "mode": "自动",
    },
    "margin_balance": {
        "label": "两融余额",
        "frequency": "周频（日度余额取每周最后交易日）",
        "provider": "沪深交易所融资融券余额（东方财富数据中心汇总）",
        "url": "https://data.eastmoney.com/rgrz/",
        "mode": "自动",
    },
    "m1_m2_gap": {
        "label": "M1-M2同比剪刀差",
        "frequency": "月频",
        "provider": "央行货币供应量统计（东方财富数据中心转载）",
        "url": PBC_SOCIAL_FINANCE_PAGE_URL,
        "mode": "自动",
    },
    "m2_balance": {
        "label": "M2 余额",
        "frequency": "月频",
        "provider": "央行货币供应量统计（东方财富数据中心转载）",
        "url": PBC_SOCIAL_FINANCE_PAGE_URL,
        "mode": "自动",
    },
    "m2_yoy": {
        "label": "M2 同比增速",
        "frequency": "月频",
        "provider": "央行货币供应量统计（东方财富数据中心转载）",
        "url": PBC_SOCIAL_FINANCE_PAGE_URL,
        "mode": "自动",
    },
    "social_financing_stock": {
        "label": "社会融资规模存量",
        "frequency": "月频",
        "provider": "央行《社会融资规模存量统计表》（调查统计司统计数据栏目）",
        "url": PBC_SOCIAL_FINANCE_PAGE_URL,
        "mode": "自动",
    },
    "social_financing_yoy": {
        "label": "社融存量同比",
        "frequency": "月频",
        "provider": "央行《社会融资规模存量统计表》（调查统计司统计数据栏目）",
        "url": PBC_SOCIAL_FINANCE_PAGE_URL,
        "mode": "自动",
    },
    "psl_balance": {
        "label": "PSL抵押补充贷款余额",
        "frequency": "月频",
        "provider": "央行《抵押补充贷款工作信息》与月度工具操作表（停更后余额推算）",
        "url": PBC_PSL_WORK_INDEX_URL,
        "mode": "自动",
    },
    "psl_net": {
        "label": "PSL净新增/净偿还",
        "frequency": "月频",
        "provider": "央行《中央银行各项工具流动性投放情况》",
        "url": PBC_TOOLS_INDEX_URL,
        "mode": "自动",
    },
    "fiscal_vat_yoy": {
        "label": "国内增值税累计同比",
        "frequency": "月频（财政部月度累计，次月中下旬发布）",
        "provider": "财政部《财政收支情况》·国内增值税",
        "url": MOF_FISCAL_INDEX_URL,
        "mode": "自动",
        "release_day": "20",
    },
    "fiscal_cit_yoy": {
        "label": "企业所得税累计同比",
        "frequency": "月频（财政部月度累计，次月中下旬发布）",
        "provider": "财政部《财政收支情况》·企业所得税",
        "url": MOF_FISCAL_INDEX_URL,
        "mode": "自动",
        "release_day": "20",
    },
    "fiscal_consumption_tax_yoy": {
        "label": "国内消费税累计同比",
        "frequency": "月频（财政部月度累计，次月中下旬发布）",
        "provider": "财政部《财政收支情况》·国内消费税",
        "url": MOF_FISCAL_INDEX_URL,
        "mode": "自动",
        "release_day": "20",
    },
    "fiscal_iit_yoy": {
        "label": "个人所得税累计同比",
        "frequency": "月频（财政部月度累计，次月中下旬发布）",
        "provider": "财政部《财政收支情况》·个人所得税",
        "url": MOF_FISCAL_INDEX_URL,
        "mode": "自动",
        "release_day": "20",
    },
    "fiscal_stock_stamp_duty_yoy": {
        "label": "证券交易印花税累计同比",
        "frequency": "月频（财政部月度累计，次月中下旬发布）",
        "provider": "财政部《财政收支情况》·证券交易印花税",
        "url": MOF_FISCAL_INDEX_URL,
        "mode": "自动",
        "release_day": "20",
    },
    "fiscal_deed_tax_yoy": {
        "label": "契税累计同比",
        "frequency": "月频（财政部月度累计，次月中下旬发布）",
        "provider": "财政部《财政收支情况》·契税",
        "url": MOF_FISCAL_INDEX_URL,
        "mode": "自动",
        "release_day": "20",
    },
}

METRIC_LABELS = {
    "dr007": "银行间存款7天回购利率DR007",
    "bond_10y": "十年期国债收益率",
    "margin_balance": "两融余额",
    "margin_balance_yoy": "两融余额同比",
    "m1_m2_gap": "M1-M2同比剪刀差",
    "m2_balance": "M2余额",
    "m2_yoy": "M2同比增速",
    "social_financing_stock": "社会融资规模存量",
    "social_financing_yoy": "社融存量同比",
    "psl_balance_yoy": "PSL余额同比",
    "psl_balance": "PSL抵押补充贷款余额",
    "psl_net": "PSL净新增/净偿还",
    "fiscal_vat_yoy": "国内增值税累计同比",
    "fiscal_cit_yoy": "企业所得税累计同比",
    "fiscal_consumption_tax_yoy": "国内消费税累计同比",
    "fiscal_iit_yoy": "个人所得税累计同比",
    "fiscal_stock_stamp_duty_yoy": "证券交易印花税累计同比",
    "fiscal_deed_tax_yoy": "契税累计同比",
}

MANUAL_IMPORT_NOTE = (
    "社融存量与存量同比已改为自动抓取：从央行「调查统计司-统计数据-社会融资规模」"
    "年度栏目逐月解析《社会融资规模存量统计表》，无需手动导入。"
    "若央行页面改版导致抓取失败，可临时把数值写入 "
    "data/liquidity/social_financing_yoy.csv（列：date,value,source_url,retrieved_at）应急。"
)

PBC_BASE = "http://www.pbc.gov.cn"
PBC_STATS_INDEX_URL = f"{PBC_BASE}/diaochatongjisi/116219/116319/index.html"
DEFAULT_PBC_YEARS = 5  # 抓最近 5 年的社融存量表，覆盖 36 个月 Z 窗口


def _cached_path(metric_id: str) -> Path:
    return Path(LIQUIDITY_DATA_DIR) / f"{metric_id}.csv"


def load_cached_metric(metric_id: str) -> pd.DataFrame:
    """读单个指标缓存；列固定为 date,value,source_url,retrieved_at。"""
    source = _cached_path(metric_id)
    if not source.exists() or source.stat().st_size == 0:
        return pd.DataFrame(columns=["date", "value", "source_url", "retrieved_at"])
    frame = pd.read_csv(source, encoding="utf-8-sig")
    for column in ("date", "value", "source_url", "retrieved_at"):
        if column not in frame.columns:
            frame[column] = pd.NA
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame["value"] = pd.to_numeric(frame["value"], errors="coerce")
    return frame.dropna(subset=["date"]).reset_index(drop=True)


def save_metric(metric_id: str, frame: pd.DataFrame, *, retrieved_at: str | None = None) -> int:
    """合并写入缓存（按日期去重，新抓取覆盖旧行）；返回缓存总行数。"""
    if frame.empty:
        return len(load_cached_metric(metric_id))
    target = _cached_path(metric_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = load_cached_metric(metric_id)
    merged = frame.copy() if existing.empty else pd.concat([existing, frame], ignore_index=True)
    if "retrieved_at" not in merged.columns:
        merged["retrieved_at"] = pd.NA
    stamp = retrieved_at or pd.Timestamp.now().strftime("%Y-%m-%d")
    merged["retrieved_at"] = merged["retrieved_at"].replace("", pd.NA).fillna(stamp)
    merged = merged.sort_values(["date", "retrieved_at"]).drop_duplicates("date", keep="last")
    merged = merged.sort_values("date").reset_index(drop=True)
    merged["date"] = pd.to_datetime(merged["date"]).dt.strftime("%Y-%m-%d")
    merged.to_csv(target, index=False, encoding="utf-8-sig")
    return len(merged)


_DECODE_MARKERS = ("中国", "人民", "银行", "统计", "数据", "融资", "存量", "货币")


def _decode_best(raw: bytes) -> str:
    """在 utf-8 与 gb18030 之间择优选解码结果。

    央行站点既有 UTF-8 页面（栏目页），也有 GB18030 页面（附件表），
    个别页面还夹带非法字节导致严格解码失败；用常见中文词命中数打分，
    比统计汉字个数更可靠（GB18030 错解会产出同样落在汉字区的生僻字）。
    """

    def score(text: str) -> int:
        return sum(text.count(marker) for marker in _DECODE_MARKERS)

    best_text, best_score = "", -1
    for encoding in ("utf-8", "gb18030"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            text = raw.decode(encoding, errors="ignore")
        current = score(text)
        if current > best_score:
            best_text, best_score = text, current
    return best_text


def _request_json(url: str, *, params: dict | None = None, method: str = "GET") -> dict:
    last_error: Exception | None = None
    for attempt in range(REQUEST_RETRIES):
        try:
            response = requests.request(
                method,
                url,
                params=params,
                headers=REQUEST_HEADERS,
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            return response.json()
        except Exception as exc:  # noqa: BLE001 - 网络异常统一重试
            last_error = exc
            time.sleep(2 + attempt * 3)
    raise ConnectionError(f"请求失败 {url}：{last_error}")


def _request_text(url: str, *, params: dict | None = None) -> str:
    """取网页文本，自动处理 GB18030 / UTF-8 混合编码。"""
    last_error: Exception | None = None
    for attempt in range(REQUEST_RETRIES):
        try:
            response = requests.get(
                url,
                params=params,
                headers=REQUEST_HEADERS,
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            return _decode_best(response.content)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            time.sleep(2 + attempt * 3)
    raise ConnectionError(f"请求失败 {url}：{last_error}")


class _TableRowsParser(HTMLParser):
    """提取 HTML 表格的 tr/td 文本，避免引入额外解析依赖。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None


def _html_text(html: str) -> str:
    """把页面 HTML 压成单行纯文本，便于正则抽取公告正文。"""
    cleaned = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", cleaned)).split())


def _pbc_number(token: str) -> float:
    """央行表格数值：'-' 表示零，空串按零处理。"""
    cleaned = re.sub(r"\s+", "", token.strip()).replace(",", "")
    if not cleaned or cleaned in {"-", "--", "—", "－"}:
        return 0.0
    matched = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    return float(matched.group()) if matched else 0.0


def _month_end_date(year: int | str, month: int | str) -> pd.Timestamp:
    """把央行公告标题中的年月转换成该月最后一个自然日。"""
    return pd.Timestamp(year=int(year), month=int(month), day=1) + pd.offsets.MonthEnd(0)


def _pagination_next(page_url: str, html: str) -> str | None:
    """从央行栏目页的“下一页”链接中提取下一页地址。"""
    matched = re.search(
        r'<a[^>]*tagname="([^"]+\.html)"[^>]*>\s*下一页\s*</a>', html
    )
    return urljoin(page_url, matched.group(1)) if matched else None


def _collect_article_links(
    index_url: str, title_re: re.Pattern[str], max_pages: int = 10
) -> list[tuple[int, int, str]]:
    """按标题正则抓取央行栏目分页，返回 [(年, 月, 文章链接)]。"""
    links: list[tuple[int, int, str]] = []
    seen_links: set[str] = set()
    seen_pages: set[str] = set()
    page_url: str | None = index_url
    for _ in range(max(1, max_pages)):
        if not page_url or page_url in seen_pages:
            break
        seen_pages.add(page_url)
        html = _request_text(page_url)
        for matched in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>([^<]*)</a>', html):
            title = unescape(matched.group(2)).strip()
            title_match = title_re.search(title)
            if not title_match:
                continue
            href = urljoin(page_url, matched.group(1))
            if href in seen_links:
                continue
            seen_links.add(href)
            year, month = title_match.groups()
            links.append((int(year), int(month), href))
        page_url = _pagination_next(page_url, html)
        time.sleep(0.2)
    return sorted(links, key=lambda item: (item[0], item[1]))


def parse_psl_tool_page(html: str, year: int, month: int, source_url: str) -> dict[str, object]:
    """解析月度工具操作表中的 PSL 投放、回笼与净投放。"""
    parser = _TableRowsParser()
    parser.feed(html)
    for row in parser.rows:
        for index, cell in enumerate(row):
            if "抵押补充贷款" not in cell:
                continue
            values = row[index + 1 : index + 4]
            if len(values) < 3:
                continue
            injection, withdrawal, net = (_pbc_number(value) for value in values)
            if net == 0 and (injection or withdrawal):
                net = injection - withdrawal
            return {
                "date": _month_end_date(year, month),
                "value": net,
                "injection": injection,
                "withdrawal": withdrawal,
                "source_url": source_url,
            }
    raise ValueError("月度工具操作表中未找到抵押补充贷款（PSL）行")


def parse_psl_work_page(html: str, year: int, month: int, source_url: str) -> dict[str, object]:
    """解析历史 PSL 开展情况公告中的期末余额与净增加/净归还。"""
    plain = _html_text(html)
    balance = re.search(
        r"抵押补充贷款余额[^。]{0,30}?([\d,]+(?:\s*\.\s*\d+)?)\s*亿元", plain
    )
    if not balance:
        raise ValueError("PSL 公告中未找到期末余额")
    net_match = re.search(
        r"净(新增|增加|归还)\s*抵押补充贷款(?:共)?\s*([\d,]+(?:\s*\.\s*\d+)?)\s*亿元",
        plain,
    )
    if net_match:
        amount = _pbc_number(net_match.group(2))
        net = -amount if net_match.group(1) == "归还" else amount
    else:
        net = None  # 早期公告只给余额，净额由余额差补齐
    return {
        "date": _month_end_date(year, month),
        "value": _pbc_number(balance.group(1)),
        "net": net,
        "source_url": source_url,
        "balance_type": "官方",
    }


def fill_psl_net_from_balance(records: list[dict[str, object]]) -> list[dict[str, object]]:
    """历史公告未写净额时，用相邻月末余额差补齐净增加/净归还。"""
    frame = pd.DataFrame(records).sort_values("date")
    if frame.empty:
        return []
    announced = pd.to_numeric(frame.get("net"), errors="coerce")
    derived = pd.to_numeric(frame["value"], errors="coerce").diff()
    frame["net"] = announced.fillna(derived).fillna(0.0)
    return frame.to_dict("records")


def fetch_psl_work_records(max_pages: int = 10) -> list[dict[str, object]]:
    """抓取央行历史《抵押补充贷款开展情况》公告的余额与净变动。"""
    links = _collect_article_links(
        PBC_PSL_WORK_INDEX_URL,
        re.compile(r"(\d{4})年(\d{1,2})月抵押补充贷款开展情况"),
        max_pages=max_pages,
    )
    records: list[dict[str, object]] = []
    for year, month, url in links:
        try:
            records.append(parse_psl_work_page(_request_text(url), year, month, url))
        except ValueError:
            continue
        time.sleep(0.2)
    if not records:
        raise RuntimeError("未能从央行 PSL 工作信息公告解析出余额")
    return fill_psl_net_from_balance(records)


def _fetch_psl_tool_records(max_pages: int = 10) -> list[dict[str, object]]:
    """抓取央行月度工具操作表中的 PSL 投放、回笼与净投放。"""
    links = _collect_article_links(
        PBC_TOOLS_INDEX_URL,
        re.compile(r"(\d{4})年(\d{1,2})月中央银行各项工具流动性投放情况"),
        max_pages=max_pages,
    )
    records: list[dict[str, object]] = []
    for year, month, url in links:
        try:
            records.append(parse_psl_tool_page(_request_text(url), year, month, url))
        except ValueError:
            continue
        time.sleep(0.2)
    if not records:
        raise RuntimeError("未能从央行月度工具操作表解析出 PSL 数据")
    return records


def build_psl_net_frame(
    work_records: list[dict[str, object]], tool_records: list[dict[str, object]]
) -> pd.DataFrame:
    """合并历史公告净变动与月度工具表净投放；重叠月份以月度工具表为准。"""
    historical = pd.DataFrame(
        [
            {
                "date": record["date"],
                "value": record["net"],
                "injection": float("nan"),
                "withdrawal": float("nan"),
                "source_url": record["source_url"],
            }
            for record in work_records
        ]
    )
    table = pd.DataFrame(tool_records)[["date", "value", "injection", "withdrawal", "source_url"]]
    combined = pd.concat([historical, table], ignore_index=True)
    combined["date"] = pd.to_datetime(combined["date"])
    return (
        combined.sort_values("date")
        .drop_duplicates("date", keep="last")
        .reset_index(drop=True)
    )


def fetch_psl_net(
    max_pages: int = 10, work_records: list[dict[str, object]] | None = None
) -> pd.DataFrame:
    """抓取 PSL 净新增/净偿还：历史公告 + 月度工具操作表。"""
    if work_records is None:
        work_records = fetch_psl_work_records(max_pages=max_pages)
    tool_records = _fetch_psl_tool_records(max_pages=max_pages)
    return build_psl_net_frame(work_records, tool_records)


def fetch_psl_balance(
    net_frame: pd.DataFrame | None = None,
    max_pages: int = 10,
    work_records: list[dict[str, object]] | None = None,
) -> pd.DataFrame:
    """拼接官方 PSL 余额与按其净投放推算的后续余额。"""
    if work_records is None:
        work_records = fetch_psl_work_records(max_pages=max_pages)
    official = (
        pd.DataFrame(work_records)[["date", "value", "source_url", "balance_type"]]
        .sort_values("date")
        .drop_duplicates("date", keep="last")
    )
    if net_frame is None or net_frame.empty:
        return official
    anchor = official.iloc[-1]
    balance = float(anchor["value"])
    estimated: list[dict[str, object]] = []
    later = net_frame[pd.to_datetime(net_frame["date"]) > anchor["date"]].sort_values("date")
    for _, row in later.iterrows():
        balance += float(row["value"])
        estimated.append(
            {
                "date": row["date"],
                "value": balance,
                "source_url": row["source_url"],
                "balance_type": "推算",
            }
        )
    if not estimated:
        return official
    return pd.concat([official, pd.DataFrame(estimated)], ignore_index=True).sort_values("date")


def _month_starts(start: date, end: date) -> list[tuple[date, date]]:
    """按自然月切分 [start, end]，返回 [(月首, 月末)]。"""
    months: list[tuple[date, date]] = []
    cursor = date(start.year, start.month, 1)
    while cursor <= end:
        if cursor.month == 12:
            nxt = date(cursor.year + 1, 1, 1)
        else:
            nxt = date(cursor.year, cursor.month + 1, 1)
        months.append((cursor, min(nxt - timedelta(days=1), end)))
        cursor = nxt
    return months


def _period_chunks(start: date, end: date, days: int) -> list[tuple[date, date]]:
    """把 [start, end] 切成不超过 days 天的区间（中债接口对区间长度有限制）。"""
    chunks: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=days - 1), end)
        chunks.append((cursor, chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return chunks


def fetch_dr007(years: int = DEFAULT_HISTORY_YEARS) -> pd.DataFrame:
    """中国货币网回购定盘利率：FDR007（DR007 的定盘价），单位 %。"""
    end = date.today()
    start = end - timedelta(days=int(years * 365.25) + 10)
    rows: list[dict] = []
    for month_start, month_end in _month_starts(start, end):
        if month_start > end:
            break
        data = _request_json(
            CHINAMONEY_FRR_URL,
            params={
                "lang": "CN",
                "startDate": month_start.isoformat(),
                "endDate": month_end.isoformat(),
            },
            method="POST",
        )
        for record in data.get("records") or []:
            value_map = record.get("frValueMap") or {}
            raw = value_map.get("FDR007")
            if raw in (None, ""):
                continue
            rows.append(
                {
                    "date": pd.to_datetime(value_map.get("date"), errors="coerce"),
                    "value": pd.to_numeric(raw, errors="coerce"),
                }
            )
        time.sleep(0.3)
    frame = pd.DataFrame(rows).dropna()
    frame["source_url"] = CHINAMONEY_PAGE_URL
    return frame[["date", "value", "source_url"]]


def _parse_chinabond_table(html: str) -> pd.DataFrame:
    """解析中债 historyQuery 返回的 HTML 表格，取「中债国债收益率曲线」的 10 年值。"""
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
    ten_year_index = next(i for i, cell in enumerate(header) if cell.strip().startswith("10年"))
    records: list[dict] = []
    for cells in data_rows:
        raw = cells[ten_year_index].strip() if ten_year_index < len(cells) else ""
        value = pd.to_numeric(raw, errors="coerce")
        day = pd.to_datetime(cells[date_index], errors="coerce")
        if pd.isna(value) or pd.isna(day):
            continue
        records.append({"date": day, "value": value})
    frame = pd.DataFrame(records).dropna()
    frame["source_url"] = CHINABOND_PAGE_URL
    return frame[["date", "value", "source_url"]]


def fetch_bond_10y(years: int = DEFAULT_HISTORY_YEARS) -> pd.DataFrame:
    """中债国债收益率曲线 10 年期到期收益率，单位 %。接口对区间长度有限制，分段拉取。"""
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
        frames.append(_parse_chinabond_table(html.replace("&nbsp", "")))
        time.sleep(0.4)
    if not frames:
        return pd.DataFrame(columns=["date", "value", "source_url"])
    frame = pd.concat(frames, ignore_index=True).drop_duplicates("date")
    return frame.sort_values("date").reset_index(drop=True)


def fetch_margin_balance(years: int = DEFAULT_HISTORY_YEARS) -> pd.DataFrame:
    """沪深两融余额（融资融券余额合计），单位亿元，日度。"""
    end = date.today()
    start = end - timedelta(days=int(years * 365.25) + 10)
    rows: list[dict] = []
    page = 1
    while True:
        data = _request_json(
            EASTMONEY_API_URL,
            params={
                "reportName": "RPTA_WEB_MARGIN_DAILYTRADE",
                "columns": "ALL",
                "pageSize": 500,
                "pageNumber": page,
                "sortColumns": "STATISTICS_DATE",
                "sortTypes": "-1",
                "filter": f"(STATISTICS_DATE>='{start.isoformat()}')",
                "ut": EASTMONEY_UT,
                "source": "WEB",
                "client": "WEB",
            },
        )
        result = data.get("result") or {}
        batch = result.get("data") or []
        if not batch:
            break
        for row in batch:
            raw = row.get("MARGIN_BALANCE")
            if raw in (None, ""):
                continue
            rows.append(
                {
                    "date": pd.to_datetime(row.get("STATISTICS_DATE"), errors="coerce"),
                    "value": pd.to_numeric(raw, errors="coerce"),
                }
            )
        total_pages = int(result.get("pages") or 1)
        if page >= total_pages:
            break
        page += 1
        time.sleep(0.3)
    frame = pd.DataFrame(rows).dropna().drop_duplicates("date")
    frame["source_url"] = SOURCE_REGISTRY["margin_balance"]["url"]
    return frame.sort_values("date").reset_index(drop=True)


def fetch_money_supply() -> pd.DataFrame:
    """央行口径 M2 余额（亿元）、M2/M1 同比增速（%）。"""
    data = _request_json(
        EASTMONEY_API_URL,
        params={
            "reportName": "RPT_ECONOMY_CURRENCY_SUPPLY",
            "columns": "REPORT_DATE,BASIC_CURRENCY,BASIC_CURRENCY_SAME,CURRENCY_SAME",
            "pageSize": 200,
            "pageNumber": 1,
            "sortColumns": "REPORT_DATE",
            "sortTypes": "-1",
            "ut": EASTMONEY_UT,
            "source": "WEB",
            "client": "WEB",
        },
    )
    rows: list[dict] = []
    for row in (data.get("result") or {}).get("data") or []:
        m2_balance = pd.to_numeric(row.get("BASIC_CURRENCY"), errors="coerce")
        m2_yoy = pd.to_numeric(row.get("BASIC_CURRENCY_SAME"), errors="coerce")
        m1_yoy = pd.to_numeric(row.get("CURRENCY_SAME"), errors="coerce")
        day = pd.to_datetime(row.get("REPORT_DATE"), errors="coerce")
        if pd.isna(day) or pd.isna(m2_yoy):
            continue
        month_end = day + pd.offsets.MonthEnd(0)
        rows.append(
            {
                "date": month_end,
                "m2_balance": m2_balance,
                "m2_yoy": m2_yoy,
                "m1_yoy": m1_yoy,
            }
        )
    frame = pd.DataFrame(rows).dropna(subset=["m2_yoy"]).drop_duplicates("date")
    return frame.sort_values("date").reset_index(drop=True)


def _pbc_social_financing_archives(years: int = DEFAULT_PBC_YEARS) -> list[tuple[int, str]]:
    """解析央行「统计数据」栏目，返回 [(年份, 社融栏目地址)]，按年份降序截取。"""
    page = _request_text(PBC_STATS_INDEX_URL)
    pattern = re.compile(r"<a[^>]+href='([^']+)'[^>]*>([^<]+)</a>")
    found: list[tuple[int, str]] = []
    current_year: int | None = None
    for href, text in pattern.findall(page):
        label = text.strip()
        match = re.match(r"(\d{4})年统计数据", label)
        if match:
            current_year = int(match.group(1))
            continue
        if label == "社会融资规模" and current_year is not None:
            found.append((current_year, href))
    # 去重（同一年份可能多次出现），保留首次出现的地址
    unique: dict[int, str] = {}
    for year, href in found:
        unique.setdefault(year, href)
    ordered = sorted(unique.items(), reverse=True)
    return ordered[:years]


def _pbc_stock_table_url(archive_url: str) -> str | None:
    """从社融栏目页中取「社会融资规模存量统计表」的 HTML 附件地址。"""
    page = _request_text(archive_url)
    anchor = page.find("社会融资规模存量统计表")
    segment = page[anchor:] if anchor >= 0 else page
    match = re.search(r'href="([^"]+\.htm)"', segment, flags=re.I)
    if match:
        return match.group(1)
    # 兜底：栏目页固定两个 htm 附件（增量在前、存量在后）
    links = re.findall(r'href="([^"]+\.htm)"', page, flags=re.I)
    return links[-1] if links else None


def parse_afre_stock_table(html: str) -> list[tuple[float, float]]:
    """解析《社会融资规模存量统计表》：返回 [(存量万亿元, 同比%)]，按 1 月起逐月。"""
    row = re.search(r"<tr[^>]*>(?:(?!</tr>).)*AFRE\(stock\).*?</tr>", html, flags=re.S)
    if not row:
        return []
    cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row.group(0), flags=re.S)
    texts = [re.sub(r"<[^>]+>", "", cell).replace("&nbsp;", " ").strip() for cell in cells]
    start = next((index for index, text in enumerate(texts) if "AFRE(stock)" in text), -1) + 1
    if start <= 0:
        return []
    values = texts[start:]
    series: list[tuple[float, float]] = []
    for index in range(0, len(values) - 1, 2):
        stock, yoy = values[index], values[index + 1]
        if not stock or not yoy:
            break  # 未发布月份留空，其后的月份同样未发布
        try:
            series.append((float(stock), float(yoy)))
        except ValueError:
            break
    return series


def fetch_social_financing(
    years: int = DEFAULT_PBC_YEARS,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """抓取社融存量（万亿元）与存量同比（%），返回 (存量, 同比) 两个 DataFrame。"""
    stock_rows: list[dict] = []
    yoy_rows: list[dict] = []
    for year, archive in _pbc_social_financing_archives(years):
        table_url = _pbc_stock_table_url(f"{PBC_BASE}{archive}" if archive.startswith("/") else archive)
        if not table_url:
            continue
        source_url = f"{PBC_BASE}{table_url}" if table_url.startswith("/") else table_url
        series = parse_afre_stock_table(_request_text(source_url))
        for month, (stock, yoy) in enumerate(series, start=1):
            day = pd.Timestamp(year=year, month=month, day=1) + pd.offsets.MonthEnd(0)
            stock_rows.append({"date": day, "value": stock, "source_url": source_url})
            yoy_rows.append({"date": day, "value": yoy, "source_url": source_url})
        time.sleep(0.3)
    stock_frame = pd.DataFrame(stock_rows).drop_duplicates("date").sort_values("date")
    yoy_frame = pd.DataFrame(yoy_rows).drop_duplicates("date").sort_values("date")
    return stock_frame.reset_index(drop=True), yoy_frame.reset_index(drop=True)


def _html_to_text(html: str) -> str:
    """去掉标签、脚本与多余空白，得到可用于正则抽取的纯文本。"""
    text = re.sub(
        r"<\s*(script|style)[^>]*>.*?<\s*/\s*\1\s*>", " ", html, flags=re.I | re.S
    )
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", unescape(text)).strip()


def parse_mof_fiscal_period(title: str) -> pd.Timestamp | None:
    """把财政部《财政收支情况》标题映射为累计截止月末。

    支持 1-N 月、一季度/上半年/前三季度、单月与全年标题。
    """

    text = _html_to_text(title)
    year_match = re.search(r"(20\d{2})年", text)
    if not year_match:
        return None
    year = int(year_match.group(1))

    month: int | None = None
    range_match = re.search(r"1\s*[-—–至~]\s*(\d{1,2})\s*月", text)
    if range_match:
        month = int(range_match.group(1))
    elif "前三季度" in text:
        month = 9
    elif "上半年" in text:
        month = 6
    elif "一季度" in text or "第一季度" in text:
        month = 3
    elif "二季度" in text or "第二季度" in text:
        month = 6
    elif "三季度" in text or "第三季度" in text:
        month = 9
    elif "四季度" in text or "第四季度" in text or "全年" in text:
        month = 12
    elif re.search(r"^\d{4}年财政收支情况$", text):
        month = 12
    else:
        single_match = re.search(r"(\d{1,2})月", text)
        if single_match:
            month = int(single_match.group(1))

    if month is None or not 1 <= month <= 12:
        return None
    return pd.Timestamp(year=year, month=month, day=1) + pd.offsets.MonthEnd(0)


def parse_mof_fiscal_links(
    html: str, base_url: str = MOF_FISCAL_INDEX_URL
) -> list[tuple[pd.Timestamp, str, str]]:
    """解析财政部统计数据栏目页，返回 [(月末, 文章地址, 标题)]。"""
    anchors = re.findall(
        r"<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", html, flags=re.I | re.S
    )
    links: dict[pd.Timestamp, tuple[pd.Timestamp, str, str]] = {}
    for href, label in anchors:
        title = _html_to_text(label).strip()
        if "财政收支情况" not in title:
            continue
        target = unescape(href.strip())
        if target.lower().endswith(".pdf"):
            continue
        period = parse_mof_fiscal_period(title)
        if period is None:
            continue
        links.setdefault(
            period, (period, urljoin(base_url, target), title)
        )
    return [links[key] for key in sorted(links)]


def parse_fiscal_tax_observation(html: str, tax_name: str) -> dict[str, float | None]:
    """从《财政收支情况》正文抽取指定税种的累计金额（亿元）与同比（%）。"""
    text = _html_to_text(html)
    # 财政部部分正文用标签把数字拆开，如“下降 1 4.9 %”，先合并被空格切断的数字
    text = re.sub(r"(?<=\d)\s+(?=\d)", "", text)
    text = re.sub(r"(?<=\d)\s+([.,])\s*(?=\d)", r"\1", text)
    amount_pattern = re.escape(tax_name) + r"[^。；;]{0,24}?([\d,]+(?:\.\d+)?)\s*亿元"
    match = re.search(
        amount_pattern + r"[^。；;]{0,12}?(?:同比)?\s*(增长|下降)\s*(\d+(?:\.\d+)?)\s*%",
        text,
    )
    if match:
        yoy = float(match.group(3))
        return {
            "amount_yi": float(match.group(1).replace(",", "")),
            "yoy": -yoy if match.group(2) == "下降" else yoy,
        }
    flat = re.search(amount_pattern + r"[^。；;]{0,12}?(?:同比)?\s*持平", text)
    if flat:
        return {"amount_yi": float(flat.group(1).replace(",", "")), "yoy": 0.0}
    return {"amount_yi": None, "yoy": None}


def parse_fiscal_vat_observation(html: str) -> dict[str, float | None]:
    """兼容旧调用：抽取国内增值税累计金额与同比。"""
    return parse_fiscal_tax_observation(html, FISCAL_TAX_SPECS["fiscal_vat_yoy"])


def parse_fiscal_vat_yoy(html: str) -> float | None:
    """兼容旧调用：仅返回国内增值税累计同比（%）。"""
    return parse_fiscal_vat_observation(html)["yoy"]


def _mof_fiscal_page_url(page: int) -> str:
    return MOF_FISCAL_INDEX_URL if page <= 0 else f"{MOF_FISCAL_INDEX_URL}index_{page}.htm"


def fetch_fiscal_taxes(
    pages: int = DEFAULT_MOF_FISCAL_PAGES, years: int = DEFAULT_FISCAL_TAX_YEARS
) -> dict[str, pd.DataFrame]:
    """一次抓取财政部文章，解析四个税种的累计金额与同比 DataFrame。"""
    if pages < 1:
        raise ValueError("pages 至少为 1")

    discovered: dict[pd.Timestamp, tuple[pd.Timestamp, str, str]] = {}
    for page in range(pages):
        page_url = _mof_fiscal_page_url(page)
        try:
            page_html = _request_text(page_url)
        except ConnectionError:
            if page == 0:
                raise
            break
        links = parse_mof_fiscal_links(page_html, page_url)
        if not links:
            if page == 0:
                raise ValueError(f"财政部栏目页未解析到财政收支情况文章：{page_url}")
            break
        for period, article_url, title in links:
            discovered.setdefault(period, (period, article_url, title))

    empty_columns = ["date", "value", "amount_yi", "source_url"]
    if not discovered:
        return {metric_id: pd.DataFrame(columns=empty_columns) for metric_id in FISCAL_TAX_SPECS}

    latest_year = max(period.year for period in discovered)
    cutoff_year = latest_year - years + 1
    articles: dict[pd.Timestamp, tuple[str, str]] = {}
    for period, article_url, _ in sorted(discovered.values(), key=lambda row: row[0], reverse=True):
        if period.year < cutoff_year:
            continue
        try:
            articles[period] = (article_url, _request_text(article_url))
        except ConnectionError:
            continue
        time.sleep(0.2)

    frames: dict[str, pd.DataFrame] = {}
    for metric_id, tax_name in FISCAL_TAX_SPECS.items():
        rows: list[dict] = []
        for period, (article_url, html) in articles.items():
            observation = parse_fiscal_tax_observation(html, tax_name)
            if observation["yoy"] is None:
                continue
            rows.append(
                {
                    "date": period,
                    "value": observation["yoy"],
                    "amount_yi": observation["amount_yi"],
                    "source_url": article_url,
                }
            )
        frame = pd.DataFrame(rows, columns=empty_columns)
        frames[metric_id] = (
            frame.drop_duplicates("date").sort_values("date").reset_index(drop=True)
        )
    return frames


def fetch_fiscal_vat_yoy(
    pages: int = DEFAULT_MOF_FISCAL_PAGES, years: int = DEFAULT_FISCAL_TAX_YEARS
) -> pd.DataFrame:
    """兼容旧调用：仅返回国内增值税 DataFrame。"""
    return fetch_fiscal_taxes(pages, years)["fiscal_vat_yoy"]


def update_liquidity_cache(progress=None) -> dict[str, int]:
    """抓取全部自动源并合并入本地缓存；返回各指标缓存后的总行数。"""

    def report(step: int, total: int, message: str) -> None:
        if progress is not None:
            progress(step, total, message)

    jobs = [
        ("dr007", lambda: fetch_dr007()),
        ("bond_10y", lambda: fetch_bond_10y()),
        ("margin_balance", lambda: fetch_margin_balance()),
        ("psl_net", lambda: fetch_psl_net(work_records=psl_work_records)),
    ]
    total = len(jobs) + 4
    psl_work_records: list[dict[str, object]] | None = None
    try:
        psl_work_records = fetch_psl_work_records()
    except Exception as exc:  # noqa: BLE001 - 单项失败不影响其它指标
        report(0, total, f"PSL 历史公告读取失败：{exc}")
    counts: dict[str, int] = {}
    fetched: dict[str, pd.DataFrame] = {}
    for index, (metric_id, fetcher) in enumerate(jobs, start=1):
        report(index - 1, total, f"正在更新 {METRIC_LABELS[metric_id]}")
        try:
            frame = fetcher()
            fetched[metric_id] = frame
            save_metric(metric_id, frame)
        except Exception as exc:  # noqa: BLE001 - 单项失败不影响其它指标
            report(index, total, f"{METRIC_LABELS[metric_id]} 更新失败：{exc}")
        counts[metric_id] = len(load_cached_metric(metric_id))

    report(len(jobs), total, "正在更新财政部六税种累计金额与同比")
    try:
        fiscal_frames = fetch_fiscal_taxes()
        for metric_id in FISCAL_TAX_METRICS:
            save_metric(metric_id, fiscal_frames[metric_id])
    except Exception as exc:  # noqa: BLE001 - 单项失败不影响其它指标
        report(len(jobs) + 1, total, f"财政部税种数据更新失败：{exc}")
    for metric_id in FISCAL_TAX_METRICS:
        counts[metric_id] = len(load_cached_metric(metric_id))

    report(len(jobs) + 1, total, "正在更新 M1/M2 与剪刀差")
    try:
        supply = fetch_money_supply()
        save_metric(
            "m2_balance",
            supply.rename(columns={"m2_balance": "value"})[["date", "value"]]
            .dropna(subset=["value"])
            .assign(source_url=PBC_SOCIAL_FINANCE_PAGE_URL),
        )
        save_metric(
            "m2_yoy",
            supply.rename(columns={"m2_yoy": "value"})[["date", "value"]]
            .assign(source_url=PBC_SOCIAL_FINANCE_PAGE_URL),
        )
        gap = supply.assign(value=supply["m1_yoy"] - supply["m2_yoy"])
        gap = gap.dropna(subset=["value"])[["date", "value"]]
        save_metric("m1_m2_gap", gap.assign(source_url=PBC_SOCIAL_FINANCE_PAGE_URL))
    except Exception as exc:  # noqa: BLE001
        report(len(jobs) + 2, total, f"M1/M2 更新失败：{exc}")
    counts["m2_balance"] = len(load_cached_metric("m2_balance"))
    counts["m2_yoy"] = len(load_cached_metric("m2_yoy"))
    counts["m1_m2_gap"] = len(load_cached_metric("m1_m2_gap"))

    report(len(jobs) + 2, total, "正在更新 PSL 余额")
    try:
        save_metric(
            "psl_balance",
            fetch_psl_balance(net_frame=fetched.get("psl_net"), work_records=psl_work_records),
        )
    except Exception as exc:  # noqa: BLE001
        report(len(jobs) + 3, total, f"PSL 余额更新失败：{exc}")
    counts["psl_balance"] = len(load_cached_metric("psl_balance"))

    report(total, total, "正在更新社融存量与同比")
    try:
        stock_frame, yoy_frame = fetch_social_financing()
        save_metric("social_financing_stock", stock_frame)
        save_metric("social_financing_yoy", yoy_frame)
    except Exception as exc:  # noqa: BLE001
        report(total, total, f"社融数据更新失败：{exc}")
    counts["social_financing_stock"] = len(load_cached_metric("social_financing_stock"))
    counts["social_financing_yoy"] = len(load_cached_metric("social_financing_yoy"))

    # 通缩指数新增指标（独立模块，逐源异常自行消化）
    report(total, total, "正在更新通缩指数相关指标")
    try:
        from deflation_sources import update_deflation_cache

        counts.update(update_deflation_cache(progress=progress))
    except Exception as exc:  # noqa: BLE001 - 不影响流动性主流程
        report(total, total, f"通缩指数数据更新失败：{exc}")

    # 央行公开市场操作（7天期逆回购 / MLF，仅页面参考，不参与指数合成）
    report(total, total, "正在更新公开市场操作（7天期逆回购 / MLF）")
    try:
        from open_market_ops import update_open_market_cache

        counts.update(update_open_market_cache(progress=progress))
    except Exception as exc:  # noqa: BLE001 - 不影响流动性主流程
        report(total, total, f"公开市场操作数据更新失败：{exc}")

    report(total, total, "流动性数据更新完成")
    return counts


def load_all_metrics() -> dict[str, pd.Series]:
    """读全部指标缓存，返回 {metric_id: 以日期为索引的 Series}。

    兼容旧版命名：两融余额曾存于 margin_balance_yoy.csv（内容是水平值）。
    """
    result: dict[str, pd.Series] = {}
    for metric_id in SOURCE_REGISTRY:
        frame = load_cached_metric(metric_id)
        if frame.empty and metric_id == "margin_balance":
            frame = load_cached_metric("margin_balance_yoy")
        if frame.empty:
            continue
        series = frame.set_index("date")["value"].sort_index()
        series = series[~series.index.duplicated(keep="last")]
        result[metric_id] = series
    return result
