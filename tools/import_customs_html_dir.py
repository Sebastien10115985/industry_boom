# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""导入中文站「重点出口商品量值表」HTML/XLS，或直接下载海关 XLS 附件。

目录导入：
  python tools/import_customs_html_dir.py
  python tools/import_customs_html_dir.py --apply

附件导入（--url 可重复；支持 attachDir 直链及 Office viewer 的 src 链接）：
  python tools/import_customs_html_dir.py --url "http://www.customs.gov.cn/customs/attachDir/....xls"
  python tools/import_customs_html_dir.py --url "..." --apply

年度栏目自动发现（缺省按 18 日发布规则选择最新应发布月）：
  python tools/import_customs_html_dir.py --auto --month 2026-11
  python tools/import_customs_html_dir.py --auto --year 2026 --month 11 --apply

8 号左右的快报若只有部分商品，须显式加 --allow-partial；18 号左右取得完整月报后，
完整文件会替换同月全部旧记录，并优先于同批次的部分文件。月份只取工作表标题，
不会根据随机附件 ID 猜测。自动发现会拒绝 HTTP 错误、重定向、空页和瑞数/WAF 挑战；
如网站要求有效会话，可通过 CUSTOMS_COOKIE 和 CUSTOMS_USER_AGENT 环境变量提供。

安全：默认 dry-run，写入前备份 customs_monthly.csv；完整标准为 CUSTOMS_EXPORT_ITEMS
     当前全部商品均有有效数值。附件只接受海关白名单地址并校验 XLS/XLSX 文件头。
"""

from __future__ import annotations

import argparse
import html
import math
import os
import re
import shutil
import sys
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlsplit, urlunsplit

import requests

_TOOLS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_TOOLS_DIR.parent))
sys.path.insert(0, str(_TOOLS_DIR))

import pandas as pd

from backfill_customs_cn import CN_MATCH_RULES
from customs_provider import (
    CUSTOMS_EXPORT_ITEMS,
    DEFAULT_CUSTOMS_PATH,
    CustomsError,
    _numeric,
    _strip_html,
    load_customs,
    merge_customs,
    save_customs,
)

BACKFILL_DIR = Path(__file__).resolve().parent.parent / "data" / "customs_html_backfill"
CUSTOMS_HOSTS = {"customs.gov.cn", "www.customs.gov.cn"}
OFFICE_VIEWER_HOST = "view.officeapps.live.com"
CUSTOMS_ANNUAL_URL_TEMPLATE = (
    "http://www.customs.gov.cn/customs/302249/zfxxgk/fdzdgknr/"
    "302274/302277/{year}/index.html"
)
CUSTOMS_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
MAX_XLS_BYTES = 20 * 1024 * 1024
MAX_HTML_BYTES = 5 * 1024 * 1024


def _customs_headers(accept: str) -> dict[str, str]:
    headers = {
        "User-Agent": os.getenv("CUSTOMS_USER_AGENT", CUSTOMS_DEFAULT_USER_AGENT).strip(),
        "Accept": accept,
        "Referer": "http://www.customs.gov.cn/",
    }
    cookie = os.getenv("CUSTOMS_COOKIE", "").strip()
    if cookie:
        headers["Cookie"] = cookie
    return headers


def customs_annual_url(year: int) -> str:
    if not 2000 <= int(year) <= 2099:
        raise CustomsError(f"海关年度无效：{year}")
    return CUSTOMS_ANNUAL_URL_TEMPLATE.format(year=int(year))


def resolve_customs_xls_url(url: str) -> str:
    """返回经白名单校验的海关附件直链；Office viewer 只提取其 src 参数。"""
    candidate = str(url).strip()
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError as exc:
        raise CustomsError(f"附件 URL 无效：{url}") from exc
    host = (parsed.hostname or "").lower()
    if host == OFFICE_VIEWER_HOST:
        if parsed.scheme.lower() != "https" or parsed.path.lower() != "/op/view.aspx" or port is not None:
            raise CustomsError("Office viewer 仅支持 https://view.officeapps.live.com/op/view.aspx?src=...")
        sources = parse_qs(parsed.query, keep_blank_values=True).get("src", [])
        if len(sources) != 1 or not sources[0].strip():
            raise CustomsError("Office viewer 链接必须且只能包含一个非空 src 参数")
        candidate = sources[0].strip()
        try:
            parsed = urlsplit(candidate)
            port = parsed.port
        except ValueError as exc:
            raise CustomsError("Office viewer 的 src 不是有效 URL") from exc
        host = (parsed.hostname or "").lower()
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or host not in CUSTOMS_HOSTS
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not re.fullmatch(
            r"/customs/attachDir/\d{4}/\d{2}/[A-Za-z0-9_.-]+\.xlsx?",
            parsed.path,
            re.I,
        )
    ):
        raise CustomsError(
            "只接受 customs.gov.cn 的 /customs/attachDir/YYYY/MM/文件名.xls(x) 直链，"
            "或包含该直链 src 参数的 Office viewer 链接"
        )
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, "", ""))


def download_customs_xls(
    url: str,
    directory: str | Path = BACKFILL_DIR,
    *,
    session: requests.Session | None = None,
) -> Path:
    """下载并归档海关 XLS/XLSX；拒绝重定向、超限内容及 HTML/WAF 响应。"""
    direct_url = resolve_customs_xls_url(url)
    getter = session.get if session is not None else requests.get
    try:
        response = getter(
            direct_url,
            headers=_customs_headers(
                "application/vnd.ms-excel,"
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,"
                "application/octet-stream,*/*;q=0.8"
            ),
            timeout=60,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise CustomsError(f"下载海关附件失败：{direct_url}（{exc}）") from exc
    if response.status_code != 200:
        raise CustomsError(f"海关附件返回 HTTP {response.status_code}：{direct_url}")
    content = response.content
    if not content or len(content) > MAX_XLS_BYTES:
        raise CustomsError(f"附件为空或超过 {MAX_XLS_BYTES // 1024 // 1024} MB：{direct_url}")
    suffix = Path(urlsplit(direct_url).path).suffix.lower()
    valid_header = (
        content.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
        if suffix == ".xls"
        else content.startswith(b"PK\x03\x04")
    )
    if not valid_header:
        raise CustomsError(f"附件不是有效的 {suffix} 二进制文件（可能是 HTML/WAF 页面）：{direct_url}")
    filename = Path(unquote(urlsplit(direct_url).path)).name
    target_dir = Path(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / filename
    temporary = target.with_suffix(target.suffix + ".tmp")
    try:
        temporary.write_bytes(content)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"已下载：{direct_url} → {target}（{len(content):,} 字节）")
    return target


def month_from_file(path: Path) -> str | None:
    """从内容标题解析统计月份（YYYY-MM）；XLS 随机附件名不参与月份推断。"""
    if path.suffix.lower() in {".xls", ".xlsx"}:
        return _month_from_xls(path)
    text = path.read_text(encoding="utf-8", errors="ignore")
    title_match = re.search(r"<title>(.*?)</title>", text, re.S | re.I)
    title = _strip_html(title_match.group(1)) if title_match else ""
    match = re.search(r"(20\d{2})\s*年\s*(1[0-2]|[1-9])\s*月", title + " " + text[:3000])
    if match:
        return f"{match.group(1)}-{int(match.group(2)):02d}"
    return _month_from_stem(path)


def _month_from_stem(path: Path) -> str | None:
    match = re.search(r"(20\d{2})[-_.]?(1[0-2]|[1-9])", path.stem)
    if match:
        return f"{match.group(1)}-{int(match.group(2)):02d}"
    return None


def _is_rmb_export_sheet(name: str) -> bool:
    """识别新旧版海关人民币出口量值表 sheet 名。"""
    text = str(name)
    upper = text.upper()
    if "美元值" in text or "USD" in upper:
        return False
    return (
        "出口" in text
        and "商品" in text
        and "量值" in text
        and ("人民币值" in text or "RMB" in upper)
    )


def _load_rmb_sheet(path: Path) -> tuple[pd.DataFrame, str]:
    """读取 XLS 中出口重点商品人民币量值表 sheet，返回 (表, 期数标题文本)。"""
    with pd.ExcelFile(path, engine="xlrd" if path.suffix.lower() == ".xls" else "openpyxl") as book:
        sheet_names = list(book.sheet_names)
        sheet = next((s for s in sheet_names if _is_rmb_export_sheet(s)), None)
        if sheet is None:
            raise CustomsError(f"{path.name} 中没有人民币出口商品量值表 sheet（现有：{sheet_names}）")
        frame = book.parse(sheet, header=None)
    title = " ".join(
        " ".join(str(v) for v in frame.iloc[i].tolist())
        for i in range(min(6, len(frame)))
    )
    return frame, title


def _month_from_xls(path: Path) -> str | None:
    _, title = _load_rmb_sheet(path)
    match = re.search(r"(20\d{2})\s*年\s*(1[0-2]|[1-9])\s*月", title)
    return f"{match.group(1)}-{int(match.group(2)):02d}" if match else None


def parse_cn_xls(path: Path) -> dict[str, tuple[str, float, float, float]]:
    """解析海关月报 XLS 人民币值表：商品名按关键词匹配，取当月/累计/累计同比金额。

    版式自适应（1月单月版无累计列：累计取当月、累计同比取当月同比）；
    单位自适应：「万元人民币」÷1万转亿元，「亿元人民币」直接使用。
    """
    frame, title = _load_rmb_sheet(path)
    if "万美元" in title or "亿美元" in title:
        raise CustomsError(f"{path.name} 是美元值表；请使用人民币值表")
    unit_scale = 1.0 if "亿元人民币" in title else 10000.0

    header_row = None
    for i in range(len(frame)):
        if any("商品名称" in str(v) for v in frame.iloc[i].tolist()):
            header_row = i
            break
    if header_row is None or header_row + 1 >= len(frame):
        raise CustomsError(f"{path.name} 未找到「商品名称」表头行（可能是反爬挑战页或格式变化）")
    main = frame.iloc[header_row].tolist()
    sub = frame.iloc[header_row + 1].tolist()

    # 合并单元格：主表头向右沿用最近非空文本
    segments, last = [], ""
    for value in main:
        text = str(value).strip()
        if text and text != "nan":
            last = text
        segments.append(last)
    name_col = next((j for j, v in enumerate(main) if "商品名称" in str(v)), 1)

    month_col = cum_col = cum_yoy_col = None
    for j, cell in enumerate(sub):
        if str(cell).strip() != "金额":
            continue
        segment = segments[j]
        if re.search(r"\d{1,2}\s*月\s*$", segment) and month_col is None:
            month_col = j
        elif "累计比去年同期" in segment or ("累计" in segment and "%" in segment):
            cum_yoy_col = j
        elif "累计" in segment and cum_col is None:
            cum_col = j
    has_cum = cum_col is not None

    def num(value) -> float:
        if isinstance(value, (int, float)):
            return float(value)
        return _numeric(str(value))

    matched: dict[str, tuple[str, float, float, float]] = {}
    for i in range(header_row + 2, len(frame)):
        row = frame.iloc[i].tolist()
        if len(row) <= name_col:
            continue
        name = str(row[name_col]).strip()
        if name in {"", "nan"} or name.startswith("注"):
            continue
        needed = max(c for c in (month_col, cum_col, cum_yoy_col) if c is not None)
        if len(row) <= needed:
            continue
        for cn_name, (keywords, excludes) in CN_MATCH_RULES.items():
            if cn_name in matched:
                continue
            if any(kw in name for kw in keywords) and not any(ex in name for ex in excludes):
                matched[cn_name] = (
                    name,
                    num(row[month_col]) / unit_scale,
                    num(row[cum_col]) / unit_scale if has_cum else num(row[month_col]) / unit_scale,
                    num(row[cum_yoy_col]) if has_cum else num(row[month_col + 1]),
                )
                break
    return matched


def parse_cn_table(html: str) -> dict[str, tuple[str, float, float, float]]:
    """解析中文量值表：商品名按关键词匹配，取金额当月/累计/累计同比三列。

    列定位自适应：先找包含「当月」「累计」的表头行确定金额列位置；
    找不到表头时退回英文站同源结构（第4/6/10列）。
    单位自适应：按表头「金额单位」行换算——万元人民币 ÷1万 转亿元（与本地库一致）；
    美元值表直接报错拒绝，避免污染人民币口径。
    """
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I)
    table = [
        [_strip_html(cell) for cell in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S | re.I)]
        for row in rows
    ]
    table = [cells for cells in table if cells]

    unit_scale = 1.0
    for cells in table[:8]:
        joined = "|".join(cells)
        # 中文站既有「金额单位：万元人民币」，也有「单位：万元人民币」版式
        if "万元人民币" in joined:
            unit_scale = 10000.0
            break
        if "万美元" in joined or ("单位" in joined and "美元" in joined):
            raise CustomsError("这是美元值表；请下载「人民币值」表，避免与本地库人民币口径混淆")

    month_col, cum_col, yoy_col = 3, 5, 9
    for cells in table:
        joined = "|".join(cells)
        if ("当月" in joined or "本月" in joined) and "累计" in joined:
            for idx, cell in enumerate(cells):
                clean = cell.replace("金额", "").replace("（", "").replace("）", "").replace("(", "").replace(")", "").strip()
                if clean == "当月":
                    month_col = idx
                elif clean == "累计":
                    cum_col = idx
                elif "同比" in clean or ("累计" in joined and "同比" in cell):
                    yoy_col = idx
            break

    matched: dict[str, tuple[str, float, float, float]] = {}
    for cells in table:
        name = cells[0].rstrip("*").strip()
        if name in {"", "商品", "Commodity", "Unit", "计量单位"} or name.startswith(("注", "Quantity", "Scope")):
            continue
        if len(cells) <= max(month_col, cum_col, yoy_col):
            continue
        for cn_name, (keywords, excludes) in CN_MATCH_RULES.items():
            if cn_name in matched:
                continue
            if any(kw in name for kw in keywords) and not any(ex in name for ex in excludes):
                matched[cn_name] = (
                    name,
                    _numeric(cells[month_col]) / unit_scale,
                    _numeric(cells[cum_col]) / unit_scale,
                    _numeric(cells[yoy_col]),
                )
                break
    return matched


def _valid_matches(
    matched: dict[str, tuple[str, float, float, float]],
) -> dict[str, tuple[str, float, float, float]]:
    """只保留当月、累计、累计同比均为有限数值的商品。"""
    valid = {}
    for name, values in matched.items():
        try:
            if all(math.isfinite(float(value)) for value in values[1:]):
                valid[name] = values
        except (TypeError, ValueError):
            continue
    return valid


def _import_sources(
    sources: list[tuple[Path, str]],
    apply: bool,
    path: str | Path | None,
    allow_partial: bool,
) -> pd.DataFrame:
    """解析本地文件，仲裁同月快报/月报，并按统一安全流程写库。"""
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    parsed_files: list[dict[str, object]] = []
    skipped: list[str] = []
    for file, source_url in sources:
        month = month_from_file(file)
        if not month:
            skipped.append(f"{file.name}（无法从内容标题识别月份）")
            continue
        if file.suffix.lower() in {".xls", ".xlsx"}:
            matched = _valid_matches(parse_cn_xls(file))
        else:
            matched = _valid_matches(parse_cn_table(file.read_text(encoding="utf-8", errors="ignore")))
        missing = [cn for cn, _ in CUSTOMS_EXPORT_ITEMS if cn not in matched]
        if not matched:
            skipped.append(f"{file.name}（{month}，未匹配到有效商品数据）")
            continue
        if missing and not allow_partial:
            skipped.append(f"{file.name}（{month}，缺 {len(missing)} 项：{'/'.join(missing)}）")
            continue
        parsed_files.append(
            {"file": file, "month": month, "matched": matched, "missing": missing, "source_url": source_url}
        )
    for item in skipped:
        print("跳过：", item)

    records: list[dict[str, object]] = []
    complete_months: set[str] = set()
    months = sorted({str(item["month"]) for item in parsed_files})
    for month in months:
        candidates = [item for item in parsed_files if item["month"] == month]
        complete = [item for item in candidates if not item["missing"]]
        selected = complete or candidates
        if complete:
            complete_months.add(month)
            for item in candidates:
                if item["missing"]:
                    print(f"忽略部分文件：{Path(item['file']).name}（{month} 完整月报优先）")
        for item in selected:
            file = Path(item["file"])
            matched = item["matched"]
            missing = item["missing"]
            label = "PARTIAL" if missing else "OK"
            details = []
            if missing:
                details.append(f"导入 {len(matched)}/{len(CUSTOMS_EXPORT_ITEMS)} 项，缺：{'/'.join(missing)}")
            for name in ("稀土", "汽车"):
                if name in matched:
                    _, month_value, cum_value, cum_yoy = matched[name]
                    details.append(f"{name}={month_value:.1f}/{cum_value:.1f}/{cum_yoy:.1f}")
            print(f"{month} [{file.name}] {label}" + (f"，{'；'.join(details)}" if details else ""))
            for cn_name, (row_name, month_value, cum_value, cum_yoy) in matched.items():
                records.append(
                    {
                        "month": month,
                        "commodity_cn": cn_name,
                        "commodity_en": row_name,
                        "export_month_amount_yi": month_value,
                        "export_cum_amount_yi": cum_value,
                        "export_cum_yoy_pct": cum_yoy,
                        "source_url": item["source_url"],
                        "fetched_at": fetched_at,
                    }
                )
    if not records:
        raise CustomsError("没有任何文件成功解析出可用商品数据；部分快报须显式加 --allow-partial。")

    print(f"共 {len(records)} 条记录、{len(months)} 期：{months[0]} ~ {months[-1]}")
    target = Path(path or DEFAULT_CUSTOMS_PATH)
    existing = load_customs(target)
    if complete_months:
        existing = existing[~existing["month"].astype(str).isin(complete_months)].copy()
        print(f"完整月报整月替换：{', '.join(sorted(complete_months))}")
    merged = merge_customs(existing, pd.DataFrame(records))
    if apply:
        backup = target.with_suffix(".csv.bak")
        if target.exists():
            shutil.copy2(target, backup)
        save_customs(merged, target)
        print(f"已写入：{len(existing)} 行保留记录 + {len(records)} 条导入记录 → {len(merged)} 行")
        if backup.exists():
            print(f"原数据备份于 {backup}")
    else:
        print("dry-run 完成；确认各期数值无误后加 --apply 写入。")
    return merged


def import_dir(
    directory: str | Path,
    apply: bool,
    path: str | Path | None = None,
    allow_partial: bool = False,
) -> pd.DataFrame:
    source_dir = Path(directory)
    files = sorted(source_dir.glob("*.htm*")) + sorted(source_dir.glob("*.xls*")) if source_dir.exists() else []
    if not files:
        raise CustomsError(f"目录 {source_dir} 中没有 HTML/XLS 文件。请先把各期文章页或 XLS 表放入该目录。")
    return _import_sources([(file, "") for file in files], apply, path, allow_partial)


class _ResourceLinkParser(HTMLParser):
    """只收集 HTML 属性中的链接，不执行脚本或展开不可信资源。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name.lower() in {"href", "src"} and value and value.strip():
                self.links.append(value.strip())


def _customs_page_url(url: str, base_url: str) -> str:
    """校验年度月份文章地址；附件和 Office viewer 另行走附件白名单。"""
    candidate = urljoin(base_url, html.unescape(str(url)).strip())
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError as exc:
        raise CustomsError(f"年度栏目中的文章 URL 无效：{url}") from exc
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or (parsed.hostname or "").lower() not in CUSTOMS_HOSTS
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not parsed.path.lower().startswith(("/customs/", "/tjs/"))
        or not parsed.path.lower().endswith((".htm", ".html"))
    ):
        raise CustomsError(f"年度栏目包含非海关文章地址，已拒绝：{candidate}")
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, "", ""))


def _annual_resource_url(url: str, base_url: str) -> str:
    candidate = urljoin(base_url, html.unescape(str(url)).strip())
    try:
        return resolve_customs_xls_url(candidate)
    except CustomsError:
        return _customs_page_url(candidate, base_url)


def parse_customs_annual_links(html_text: str, year: int, base_url: str | None = None) -> dict[str, str]:
    """从固定年度栏目提取人民币出口主要/重点商品量值表的各月链接。"""
    annual_url = base_url or customs_annual_url(year)
    links: dict[str, str] = {}
    target_found = False
    rows = re.findall(r"<tr\b[^>]*>(.*?)</tr\s*>", html_text, re.S | re.I)
    for row in rows:
        row_text = re.sub(r"\s+", "", html.unescape(_strip_html(row)))
        if "出口" not in row_text or not re.search(r"(?:主要|重点)商品量值表", row_text):
            continue
        if "进口" in row_text or "贸易方式" in row_text:
            continue
        has_rmb = "人民币" in row_text or "RMB" in row_text.upper()
        has_usd = "美元" in row_text or "USD" in row_text.upper()
        if has_usd and not has_rmb:
            continue
        if has_usd and has_rmb:
            raise CustomsError("出口量值表同一行混有人民币和美元链接，无法安全区分，请显式提供 --url")
        target_found = True
        anchors = re.finditer(
            r"<a\b(?P<attrs>[^>]*)>(?P<text>.*?)</a\s*>", row, re.S | re.I
        )
        for anchor in anchors:
            attrs = anchor.group("attrs")
            href_match = re.search(
                r"\bhref\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", attrs, re.I
            )
            if not href_match:
                continue
            anchor_text = html.unescape(_strip_html(anchor.group("text")))
            month_match = re.search(r"(?<!\d)(1[0-2]|[1-9])\s*月", anchor_text)
            if not month_match:
                continue
            month = f"{int(year):04d}-{int(month_match.group(1)):02d}"
            href = next(value for value in href_match.groups() if value is not None)
            resource_url = _annual_resource_url(href, annual_url)
            previous = links.get(month)
            if previous is not None and previous != resource_url:
                raise CustomsError(f"年度栏目中 {month} 有多个不同链接，请显式提供 --url")
            links[month] = resource_url
    if not target_found:
        raise CustomsError(f"年度栏目中未找到 {year} 年人民币出口主要/重点商品量值表")
    return links


def _decode_customs_html(response: requests.Response, url: str) -> str:
    content = response.content
    if not content or len(content) > MAX_HTML_BYTES:
        raise CustomsError(f"栏目/文章响应为空或超过 {MAX_HTML_BYTES // 1024 // 1024} MB：{url}")
    encodings = []
    apparent = getattr(response, "apparent_encoding", None)
    for encoding in (apparent, "utf-8", "gb18030"):
        if encoding and str(encoding).lower() not in {str(item).lower() for item in encodings}:
            encodings.append(str(encoding))
    for encoding in encodings:
        try:
            return content.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    raise CustomsError(f"无法解码海关栏目/文章 HTML：{url}")


def fetch_customs_html(url: str, *, session: requests.Session | None = None) -> str:
    """抓取栏目或文章正文；禁止重定向并拒绝空页、代理错误和瑞数/WAF 挑战。"""
    getter = session.get if session is not None else requests.get
    try:
        response = getter(
            url,
            headers=_customs_headers("text/html,application/xhtml+xml,*/*;q=0.8"),
            timeout=60,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise CustomsError(f"抓取海关栏目/文章失败：{url}（{exc}）") from exc
    if response.status_code != 200:
        raise CustomsError(f"海关栏目/文章返回 HTTP {response.status_code}：{url}")
    text = _decode_customs_html(response, url)
    lowered = text.lower()
    if any(marker in lowered for marker in ("$_ts", "waf challenge", "瑞数", "bad gateway")):
        raise CustomsError(f"海关返回瑞数/WAF/代理挑战页而非正文：{url}")
    if not re.search(r"<(?:!doctype|html|body|table|a|iframe)\b", text, re.I):
        raise CustomsError(f"海关栏目/文章响应不是有效 HTML 正文：{url}")
    return text


def find_customs_article_attachments(html_text: str, base_url: str) -> list[str]:
    """从文章 href/src 中提取并解码海关 XLS；忽略其它普通资源。"""
    parser = _ResourceLinkParser()
    parser.feed(html_text)
    parser.close()
    attachments: list[str] = []
    for link in parser.links:
        candidate = urljoin(base_url, link)
        try:
            direct_url = resolve_customs_xls_url(candidate)
        except CustomsError:
            continue
        if direct_url not in attachments:
            attachments.append(direct_url)
    return attachments


def resolve_auto_month(
    year: int | None = None, month: str | int | None = None, *, today: date | None = None
) -> str:
    """解析 --year/--month；未指定时按海关 18 日发布规则取最新应发布月。"""
    if month is not None and str(month).strip():
        value = str(month).strip()
        full_match = re.fullmatch(r"(20\d{2})-(1[0-2]|[1-9])", value)
        if full_match:
            target_year, target_month = int(full_match.group(1)), int(full_match.group(2))
            if year is not None and int(year) != target_year:
                raise CustomsError("--year 与 --month 中的年份不一致")
            return f"{target_year}-{target_month:02d}"
        if year is None or not re.fullmatch(r"1[0-2]|[1-9]", value):
            raise CustomsError("--month 请使用 YYYY-MM，或与 --year 合用的 1-12")
        return f"{int(year):04d}-{int(value):02d}"
    if year is not None:
        raise CustomsError("单独指定 --year 时还必须提供数字 --month")
    current = today or date.today()
    latest = current.replace(day=1) - timedelta(days=1)
    if current.day < 18:
        latest = latest.replace(day=1) - timedelta(days=1)
    return latest.strftime("%Y-%m")


def discover_customs_xls_url(
    month: str, *, session: requests.Session | None = None
) -> str:
    """从固定年度页发现目标月 XLS；月份链接为文章时继续提取唯一附件。"""
    target_month = resolve_auto_month(month=month)
    annual_url = customs_annual_url(int(target_month[:4]))
    annual_html = fetch_customs_html(annual_url, session=session)
    links = parse_customs_annual_links(annual_html, int(target_month[:4]), annual_url)
    resource_url = links.get(target_month)
    if resource_url is None:
        available = "、".join(sorted(links)) or "无"
        raise CustomsError(
            f"年度栏目尚未发布 {target_month} 人民币出口月报（已发现：{available}）；保留现有缓存"
        )
    if urlsplit(resource_url).path.lower().endswith((".xls", ".xlsx")):
        return resolve_customs_xls_url(resource_url)

    article_html = fetch_customs_html(resource_url, session=session)
    attachments = find_customs_article_attachments(article_html, resource_url)
    if len(attachments) != 1:
        raise CustomsError(
            f"{target_month} 文章页应包含且只能包含一个有效 XLS 附件，实际发现 {len(attachments)} 个：{resource_url}"
        )
    return attachments[0]


def import_auto(
    month: str,
    apply: bool,
    path: str | Path | None = None,
    allow_partial: bool = False,
    *,
    directory: str | Path = BACKFILL_DIR,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    """自动发现、下载并导入目标月正式月报；任何校验失败均不写本地 CSV。"""
    target_month = resolve_auto_month(month=month)
    direct_url = discover_customs_xls_url(target_month, session=session)
    print(f"发现 {target_month} 月报附件：{direct_url}")
    file = download_customs_xls(direct_url, directory, session=session)
    actual_month = month_from_file(file)
    if actual_month != target_month:
        raise CustomsError(
            f"附件标题月份为 {actual_month or '无法识别'}，与目标 {target_month} 不符；未写入本地缓存"
        )
    return _import_sources([(file, direct_url)], apply, path, allow_partial)


def import_urls(
    urls: list[str],
    apply: bool,
    path: str | Path | None = None,
    allow_partial: bool = False,
    *,
    directory: str | Path = BACKFILL_DIR,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    """下载一组海关附件后统一导入；真实附件地址写入 source_url。"""
    if not urls:
        raise CustomsError("至少提供一个海关附件 URL")
    sources = []
    for url in urls:
        direct_url = resolve_customs_xls_url(url)
        file = download_customs_xls(direct_url, directory, session=session)
        sources.append((file, direct_url))
    return _import_sources(sources, apply, path, allow_partial)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", default=str(BACKFILL_DIR), help="HTML/XLS 目录，也是 URL 附件归档目录")
    parser.add_argument("--url", action="append", default=[], help="海关 XLS 直链或 Office viewer 链接；可重复")
    parser.add_argument("--auto", action="store_true", help="从固定年度栏目自动发现并导入目标月 XLS")
    parser.add_argument("--year", type=int, default=None, help="与数字 --month 合用的年度，如 2026")
    parser.add_argument("--month", default=None, help="目标月份 YYYY-MM，或与 --year 合用的 1-12")
    parser.add_argument("--apply", action="store_true", help="实际写入（默认 dry-run 只预览）")
    parser.add_argument("--path", default=None, help="自定义 CSV 路径")
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="显式允许部分快报按商品合并；同批完整月报仍优先并整月替换",
    )
    args = parser.parse_args()
    if args.auto and args.url:
        parser.error("--auto 与 --url 不能同时使用")
    if not args.auto and (args.year is not None or args.month is not None):
        parser.error("--year/--month 只能与 --auto 合用")
    if args.auto:
        try:
            target_month = resolve_auto_month(args.year, args.month)
        except CustomsError as exc:
            parser.error(str(exc))
        import_auto(
            target_month,
            args.apply,
            args.path,
            args.allow_partial,
            directory=args.dir,
        )
    elif args.url:
        import_urls(
            args.url,
            args.apply,
            args.path,
            args.allow_partial,
            directory=args.dir,
        )
    else:
        import_dir(Path(args.dir), args.apply, args.path, args.allow_partial)


if __name__ == "__main__":
    main()
