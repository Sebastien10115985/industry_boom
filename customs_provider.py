# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""海关总署月度公报「重点出口商品量值表」抓取与解析。
金额单位：亿元人民币；同比：累计金额比上年同期（±%）。"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import pandas as pd
import requests

EN_BASE = "http://english.customs.gov.cn"
MONTHLY_BULLETIN_URL = f"{EN_BASE}/statics/report/preliminary.html"

DEFAULT_CUSTOMS_PATH = Path(__file__).parent / "data" / "prosperity" / "customs_monthly.csv"

CUSTOMS_COLUMNS = (
    "month",
    "commodity_cn",
    "commodity_en",
    "export_month_amount_yi",
    "export_cum_amount_yi",
    "export_cum_yoy_pct",
    "source_url",
    "fetched_at",
)

#: 重点跟踪的出口商品：（中文名， 英文行名匹配关键词，不区分大小写）
#: 机电产品、电工器材、电子元件、高新技术产品等为各分项的汇总项，不单独跟踪。
#: 顺序与 CUSTOMS_GROUPS 分组展示顺序一致。
CUSTOMS_EXPORT_ITEMS: tuple[tuple[str, str], ...] = (
    # 电子信息
    ("自动数据处理设备", "automatic data processing"),
    ("集成电路", "integrated circuit"),
    ("手机", "mobile phones"),
    ("光电技术", "opto-electronic"),
    ("印刷电路", "printed circuit"),
    # 电工器材与电力设备
    ("蓄电池", "storage batter"),
    ("电气控制装置", "electric control"),
    ("变压器", "transformer"),
    ("电线及电缆", "wire and cable"),
    ("太阳能电池", "solar"),
    # 汽车与交通装备
    ("汽车", "motor vehicles"),
    ("摩托车", "motorcycle"),
    ("汽车零配件", "parts and accessories of veh"),
    ("船舶", "ships"),
    # 通用机械与有色
    ("通用机械设备", "general machines"),
    ("铝材", "unwrought aluminium"),
    ("稀土", "rare-earth"),
    # 家电与医疗健康
    ("家用电器", "electric appliances of house"),
    ("医疗仪器及器械", "medical or surgical"),
    ("生命科学技术", "life science"),
    # 跨行业综合项
    ("高新技术产品", "hi-tech products"),
)

#: 重点商品展示分组：同类相邻；明细表组间按此顺序、组内按当月出口额从大到小。
CUSTOMS_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("电子信息", (
        "自动数据处理设备", "集成电路", "手机", "光电技术", "印刷电路",
    )),
    ("电工器材与电力设备", (
        "蓄电池", "电气控制装置", "变压器", "电线及电缆", "太阳能电池",
    )),
    ("汽车与交通装备", (
        "汽车", "摩托车", "汽车零配件", "船舶",
    )),
    ("通用机械与有色", (
        "通用机械设备", "铝材", "稀土",
    )),
    ("家电与医疗健康", (
        "家用电器", "医疗仪器及器械", "生命科学技术",
    )),
    ("综合项", (
        "高新技术产品",
    )),
)

#: 重点商品 → Wind 行业映射，格式「一级/二级/三级」。
#: 高新技术产品、生命科学技术、光电技术为跨行业综合项，列出覆盖范围避免误导；
#: 医疗仪器及器械按 HS 9018-9020、9022 部分、9402 部分归入医药生物-医疗器械。
WIND_INDUSTRY_MAP: dict[str, str] = {
    "稀土": "有色金属/稀有金属/稀土",
    "铝材": "有色金属/铝/铝",
    "高新技术产品": "综合项：覆盖电子、医药生物、机械设备、国防军工、汽车等",
    "医疗仪器及器械": "医药生物/医疗器械/医疗器械",
    "生命科学技术": "综合项：覆盖医药生物（医疗器械、生物制品等）",
    "通用机械设备": "机械设备/通用设备/通用机械",
    "自动数据处理设备": "电子/计算机硬件/计算机设备",
    "集成电路": "电子/半导体/集成电路",
    "手机": "电子/通信设备/手机终端",
    "光电技术": "综合项：覆盖电子（光学元件、显示、光通信等）",
    "印刷电路": "电子/元件/PCB",
    "家用电器": "家电/白电/家电整机",
    "蓄电池": "电力设备/电池/锂电池",
    "电气控制装置": "电力设备/电网设备/配电设备",
    "变压器": "电力设备/电网设备/输变电设备",
    "电线及电缆": "电力设备/电网设备/线缆部件及其他",
    "太阳能电池": "电力设备/光伏设备/光伏电池组件",
    "汽车": "汽车/乘用车/乘用车整车",
    "摩托车": "汽车/摩托车及其他/摩托车",
    "汽车零配件": "汽车/汽车零部件/汽车零部件",
    "船舶": "机械设备/船舶制造/船舶制造",
}

_MONTH_EN_TO_NUM = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
}


class CustomsError(Exception):
    """海关数据抓取或解析失败。"""


def _get(url: str, timeout: int = 60) -> str:
    try:
        resp = requests.get(url, headers=_HEADERS, timeout=timeout)
    except requests.RequestException as exc:
        raise CustomsError(f"请求海关网站失败：{url}（{exc}）") from exc
    if resp.status_code != 200:
        raise CustomsError(f"海关网站返回 {resp.status_code}：{url}")
    resp.encoding = resp.apparent_encoding or "utf-8"
    return resp.text


def _strip_html(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", " ", fragment)
    text = text.replace("&nbsp;", " ").replace("&#160;", " ").replace("&amp;", "&")
    return re.sub(r"\s+", " ", text).strip()


def _numeric(text: str) -> float:
    value = str(text).replace(",", "").replace("\u00a0", "").strip()
    if not value or value in {"-", "—", "…"} or value.startswith("（"):
        return float("nan")
    try:
        return float(value)
    except ValueError:
        return float("nan")


def find_major_exports_links(html: str) -> dict[str, str]:
    """从月度公报列表页解析“(5) Major Exports (in CNY)”各月份文章链接。

    返回 {月份链接文本(如 "Oct."), 文章绝对 URL}；未发布的月份无链接。
    """
    idx = html.find("(5) China's Major Exports by Quantity and Value (in CNY)")
    if idx < 0:
        raise CustomsError("列表页中未找到重点出口商品量值表栏目")
    segment = html[idx:]
    end = segment.find("(5) China's Major Exports by Quantity and Value (in USD)")
    if end > 0:
        segment = segment[:end]
    pattern = re.compile(
        r"href=(?:\"|')?(http://english\.customs\.gov\.cn/Statics/[a-f0-9-]+\.html)"
        r"[^>]*>\s*(?:<[^>]+>\s*)*((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.)",
        re.I,
    )
    links: dict[str, str] = {}
    for url, month in pattern.findall(segment):
        links[month.rstrip(".")] = url
    if not links:
        raise CustomsError("列表页中未解析到重点出口商品量值表的月份链接")
    return links


def month_from_exports_title(title: str) -> str:
    """从文章标题“(5) ..., Oct 2026 (in CNY)”解析统计月份，返回 YYYY-MM。"""
    match = re.search(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w*\.?\s+(\d{4})\b", title)
    if not match:
        raise CustomsError(f"无法从标题解析月份：{title[:80]}")
    month_num = _MONTH_EN_TO_NUM[match.group(1).lower()[:3]]
    return f"{int(match.group(2)):04d}-{month_num:02d}"


def parse_major_exports(html: str) -> tuple[str, dict[str, tuple[float, float, float]]]:
    """解析重点出口商品量值表文章页。

    返回 (月份 YYYY-MM, {商品英文行名: (当月金额, 累计金额, 累计金额同比%)}）。
    """
    heading = re.search(r"\(5\)\s*China's Major Exports[^<]*", html)
    if not heading:
        raise CustomsError("文章页中未找到重点出口商品量值表标题")
    month = month_from_exports_title(_strip_html(heading.group(0)))
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I)
    items: dict[str, tuple[float, float, float]] = {}
    for row in rows:
        cells = [_strip_html(cell) for cell in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S | re.I)]
        if len(cells) < 10 or cells[0] in {"", "Commodity"}:
            continue
        if cells[0].startswith("Quantity"):
            continue
        if any(keyword in cells[0].lower() for keyword in ("note:", "scope of commodit")):
            continue
        name = cells[0].rstrip("*").strip()
        month_value = _numeric(cells[3])
        cum_value = _numeric(cells[5])
        cum_yoy = _numeric(cells[9])
        items[name] = (month_value, cum_value, cum_yoy)
    if not items:
        raise CustomsError("重点出口商品量值表中未解析到数据行")
    return month, items


def match_tracked_items(
    items: dict[str, tuple[float, float, float]],
    strict: bool = False,
) -> dict[str, tuple[str, float, float, float]]:
    """将英文商品行名映射为中文重点跟踪商品，返回 {中文名: (英文名, 当月金额, 累计金额, 累计同比)}。

    strict=True 时任一重点商品缺失即抛错；否则跳过缺失项（由调用方提示）。
    """
    matched: dict[str, tuple[str, float, float, float]] = {}
    lowered = {name.lower(): values for name, values in items.items()}
    missing: list[str] = []
    for cn_name, keyword in CUSTOMS_EXPORT_ITEMS:
        for en_name, values in lowered.items():
            if keyword in en_name:
                matched[cn_name] = (en_name, *values)
                break
        else:
            missing.append(cn_name)
    if missing and strict:
        raise CustomsError(f"量值表中未找到重点商品：{'、'.join(missing)}")
    return matched


def merge_customs(existing: pd.DataFrame, incoming: pd.DataFrame) -> pd.DataFrame:
    """按月份与商品合并，新数据覆盖旧数据。"""
    columns = list(CUSTOMS_COLUMNS)

    def align(frame: pd.DataFrame) -> pd.DataFrame:
        prepared = frame.copy()
        for column in columns:
            if column not in prepared.columns:
                prepared[column] = pd.NA
        return prepared[columns]

    frames = [align(frame) for frame in (existing, incoming) if frame is not None and not frame.empty]
    if not frames:
        return pd.DataFrame(columns=columns)
    combined = pd.concat(frames, ignore_index=True)
    for column in ("export_month_amount_yi", "export_cum_amount_yi", "export_cum_yoy_pct"):
        combined[column] = pd.to_numeric(combined[column], errors="coerce")
    combined = combined.groupby(["month", "commodity_cn"], as_index=False, sort=False).agg(
        lambda series: series.dropna().iloc[-1] if series.notna().any() else pd.NA
    )
    return combined.sort_values(["month", "commodity_cn"]).reset_index(drop=True)


def load_customs(path: str | Path = DEFAULT_CUSTOMS_PATH) -> pd.DataFrame:
    source = Path(path)
    if not source.exists() or source.stat().st_size == 0:
        return pd.DataFrame(columns=list(CUSTOMS_COLUMNS))
    frame = pd.read_csv(source, encoding="utf-8-sig")
    for column in CUSTOMS_COLUMNS:
        if column not in frame.columns:
            frame[column] = pd.NA
    return frame[list(CUSTOMS_COLUMNS)].sort_values(["month", "commodity_cn"]).reset_index(drop=True)


def save_customs(frame: pd.DataFrame, path: str | Path = DEFAULT_CUSTOMS_PATH) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(target, index=False, encoding="utf-8-sig")
    return target


def update_customs(
    months: int = 12,
    path: str | Path = DEFAULT_CUSTOMS_PATH,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    """抓取近 months 期重点出口商品量值表并合并入本地库，返回合并后的完整数据。

    优先使用传入 session（便于外部上传 HTML 解析复用），否则新建请求。
    """
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    getter = (session.get if session is not None else _get)
    if session is not None:
        session.headers.update(_HEADERS)

    def fetch_text(url: str) -> str:
        if session is None:
            return _get(url)
        resp = getter(url, timeout=60)
        if resp.status_code != 200:
            raise CustomsError(f"海关网站返回 {resp.status_code}：{url}")
        resp.encoding = resp.apparent_encoding or "utf-8"
        return resp.text

    listing = fetch_text(MONTHLY_BULLETIN_URL)
    links = find_major_exports_links(listing)
    # 按日历月份顺序取最近 months 期（未发布的月份在列表中无链接）
    ordered_months = [name for name in ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec") if name in links]
    targets = ordered_months[-months:]

    records: list[dict[str, object]] = []
    for month_name in targets:
        url = links[month_name]
        month, items = parse_major_exports(fetch_text(url))
        matched = match_tracked_items(items)
        for cn_name, (en_name, month_value, cum_value, cum_yoy) in matched.items():
            records.append(
                {
                    "month": month,
                    "commodity_cn": cn_name,
                    "commodity_en": en_name,
                    "export_month_amount_yi": month_value,
                    "export_cum_amount_yi": cum_value,
                    "export_cum_yoy_pct": cum_yoy,
                    "source_url": url,
                    "fetched_at": fetched_at,
                }
            )
    if not records:
        raise CustomsError("未能从海关月度公报解析出重点出口商品数据")
    merged = merge_customs(load_customs(path), pd.DataFrame(records))
    save_customs(merged, path)
    return merged


def update_customs_cn_first(
    months: int = 13,
    path: str | Path = DEFAULT_CUSTOMS_PATH,
    *,
    session: requests.Session | None = None,
    today: date | None = None,
) -> pd.DataFrame:
    """更新海关缓存：中文站年度栏目正式月报优先，失败回退英文站月度公报。

    中文站按 18 日发布规则定位最新应发布月，从年度栏目自动发现正式月报附件并整月
    替换；WAF 挑战、附件缺失、月份不符等任何中文站失败都回退到 ``update_customs``，
    保证导出前补更和定时刷新不会因中文站反爬而中断。返回合并后的完整数据。
    """
    try:
        from tools.import_customs_html_dir import import_auto, resolve_auto_month

        target_month = resolve_auto_month(today=today)
        return import_auto(target_month, True, path, session=session)
    except Exception as exc:  # noqa: BLE001 - 中文站任何失败都要回退英文站
        print(f"中文站海关月报更新失败（{exc}），回退英文站月度公报")
        return update_customs(months=months, path=path, session=session)


def import_customs_article(html: str, path: str | Path = DEFAULT_CUSTOMS_PATH) -> pd.DataFrame:
    """导入用户上传的重点出口商品量值表文章 HTML（中文站另存或英文站页面均可）。"""
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    month, items = parse_major_exports(html)
    matched = match_tracked_items(items)
    records = [
        {
            "month": month,
            "commodity_cn": cn_name,
            "commodity_en": en_name,
            "export_month_amount_yi": month_value,
            "export_cum_amount_yi": cum_value,
            "export_cum_yoy_pct": cum_yoy,
            "source_url": "",
            "fetched_at": fetched_at,
        }
        for cn_name, (en_name, month_value, cum_value, cum_yoy) in matched.items()
    ]
    merged = merge_customs(load_customs(path), pd.DataFrame(records))
    save_customs(merged, path)
    return merged
