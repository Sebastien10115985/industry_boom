# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
from __future__ import annotations

import re
from io import BytesIO
from typing import Iterable

import numpy as np

from cninfo_provider import ReportRecord


NUMBER_PATTERN = re.compile(r"(?<![\d.])[-－—]?\s*\(?\d[\d,，]*(?:\.\d+)?\)?(?![\d.%％])")

# 合并利润表里科目常带附注列，例如「其中：营业成本 七、61 9,988,691,327.59」，
# 其中的「七、61」不是金额，必须先剥掉，否则会被当成数值。
NOTE_REFERENCE_PATTERN = re.compile(r"[\u4e00-\u9fa5]{1,4}、\d{1,4}(?![\d,.])")

MAX_GROSS_MARGIN = 0.995

# 分地区表行标签通常独立出现，或紧跟「分地区 / 其中：」；
# 「发行境外上市」「境外上市外资股」这类叙述不能当成地区收入行。
ROW_PREFIX_HINTS = ("分地区", "地区分类", "分类")
NON_ROW_LEAD_WORDS = (
    "上市",
    "公司",
    "股东",
    "持股",
    "应收账款",
    "应付账款",
    "资产",
    "负债",
)

# 年报分地区表常用「境外 / 海外地区」，部分公司用「外销 / 出口」。
# 括号里的口径（如「包括中国港澳台」）一并吞掉，避免把说明文字当成数据行。
OVERSEAS_LABEL_PATTERN = re.compile(
    r"海外地区(?:（[^）]{0,40}）|\([^)]{0,40}\))?"
    r"|境外地区(?:（[^）]{0,40}）|\([^)]{0,40}\))?"
    r"|中国大陆以外(?:地区)?"
    r"|中国境外"
    r"|海外|境外|国外|外销|出口"
)


def _parse_number(token: str) -> float | None:
    cleaned = token.replace(",", "").replace("，", "").replace(" ", "").replace("－", "-").replace("—", "-")
    negative_parentheses = cleaned.startswith("(") and cleaned.endswith(")")
    cleaned = cleaned.strip("()")
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return -value if negative_parentheses else value


def _numbers_after_label(text: str, labels: Iterable[str], width: int = 260) -> list[float]:
    normalized = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text)
    for label in labels:
        position = normalized.find(label)
        if position < 0:
            continue
        segment = normalized[position + len(label) : position + len(label) + width]
        segment = NOTE_REFERENCE_PATTERN.sub(" ", segment)
        values = []
        for token in NUMBER_PATTERN.findall(segment):
            parsed = _parse_number(token)
            if parsed is not None:
                values.append(parsed)
        if values:
            return values
    return []


def _unit_multiplier(text: str) -> float:
    header = text[:1200].replace(" ", "")
    if re.search(r"单位[:：](?:人民币)?百万元", header):
        return 1_000_000.0
    if re.search(r"单位[:：](?:人民币)?万元", header):
        return 10_000.0
    if re.search(r"单位[:：](?:人民币)?千元", header):
        return 1_000.0
    return 1.0


def _statement_candidates(page_texts: list[str]) -> list[str]:
    candidates: list[str] = []
    for index, text in enumerate(page_texts):
        compact = text.replace(" ", "")
        if any(
            marker in compact
            for marker in ("合并利润表", "合并年初到报告期末利润表", "合并及公司利润表")
        ):
            joined = "\n".join(page_texts[index : index + 3])
            if NUMBER_PATTERN.search(joined):
                candidates.append(joined)
    return candidates


def _extract_pages(pdf_content: bytes, maximum_pages: int | None = None) -> list[str]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("缺少 pypdf，请先安装 requirements.txt") from exc
    reader = PdfReader(BytesIO(pdf_content))
    page_count = len(reader.pages) if maximum_pages is None else min(len(reader.pages), maximum_pages)
    texts: list[str] = []
    for page in reader.pages[:page_count]:
        try:
            texts.append(page.extract_text() or "")
        except Exception:
            texts.append("")
    return texts


def _normalize_page(text: str) -> tuple[str, list[int]]:
    """按 _extract_overseas_metrics 的规则拼接换行汉字，同时保留原始下标。"""
    chars: list[str] = []
    positions: list[int] = []
    index = 0
    while index < len(text):
        char = text[index]
        if (
            char.isspace()
            and chars
            and index + 1 < len(text)
            and not (chars[-1].isdigit() or chars[-1] in ".,，%％" or chars[-1].isspace())
            and not (text[index + 1].isdigit() or text[index + 1] in ".,，%％" or text[index + 1].isspace())
        ):
            index += 1
            continue
        chars.append(char)
        positions.append(index)
        index += 1
    return "".join(chars), positions


def _extract_overseas_metrics(
    page_texts: list[str],
    revenue: float,
    operating_cost: float,
    statement_multiplier: float,
    net_profit: float = np.nan,
) -> dict[str, float]:
    """从分地区收入/成本表估算海外营收占比与毛利占比。

    年报通常只在分地区表披露收入、成本和毛利率，不披露分地区净利润，
    因此利润口径采用「海外毛利 / 合并毛利」，并在界面注明为估算值。
    """
    result = {
        "overseas_revenue": np.nan,
        "overseas_profit": np.nan,
        "overseas_revenue_share": np.nan,
        "overseas_profit_share": np.nan,
    }
    if not np.isfinite(revenue) or revenue <= 0:
        return result

    candidates: list[tuple[float, float, float, float, float]] = []
    # 只拼接被换行拆开的中文字/括号，保留数字之间的空格，避免 600 320 连成 600320
    normalized: list[tuple[str, list[int]]] = [_normalize_page(page) for page in page_texts]
    normalized_pages = [flat for flat, _ in normalized]
    for index, flat in enumerate(normalized_pages):
        if not any(token in flat for token in ("海外", "境外", "国外", "外销", "出口")):
            continue
        multiplier = _unit_multiplier(flat)
        if multiplier == 1.0 and statement_multiplier != 1.0 and "单位：" not in flat[:1200]:
            multiplier = statement_multiplier
        # 表头可能在上一页末尾（分地区表跨页时很常见），与上一页拼成上下文做校验
        context = (normalized_pages[index - 1] + "\n" if index else "") + flat
        offset = len(context) - len(flat)

        previous_tail = normalized_pages[index - 1][-800:] if index else ""
        for match in OVERSEAS_LABEL_PATTERN.finditer(context):
            if match.start() < offset:
                continue
            local_start = match.start() - offset
            local_head = flat[max(0, local_start - 400) : match.end() - offset + 180]
            same_page_header = "收入" in local_head and (
                "成本" in local_head or "毛利率" in local_head
            )
            continued_region_table = (
                index > 0
                and "分地区" in previous_tail
                and ("收入" in previous_tail or "成本" in previous_tail)
            )
            # 没有收入/成本表头就跳过，避免把「境外上市外资股」等股东表数字当收入
            if not (same_page_header or continued_region_table):
                continue
            # 用原始页面判断行首：归一化后「增加4.70个百分点\n境外」会被粘成
            # 「个百分点境外」，只看归一化文本会误删真实分地区行。
            raw_positions = normalized[index][1]
            raw_start = raw_positions[local_start] if local_start < len(raw_positions) else local_start
            prefix = page_texts[index][max(0, raw_start - 10) : raw_start]
            if re.search(r"[\u4e00-\u9fffA-Za-z]\Z", prefix) and not any(
                hint in prefix for hint in ROW_PREFIX_HINTS
            ):
                continue
            raw_segment = context[match.end() : match.end() + 180]
            first_number = NUMBER_PATTERN.search(raw_segment)
            lead = raw_segment[: first_number.start()] if first_number else raw_segment
            if any(word in lead for word in NON_ROW_LEAD_WORDS):
                continue
            segment = NOTE_REFERENCE_PATTERN.sub(" ", raw_segment)
            values: list[float] = []
            for token in NUMBER_PATTERN.findall(segment):
                parsed = _parse_number(token)
                if parsed is not None:
                    values.append(parsed)
            if len(values) < 2:
                continue

            overseas_revenue = values[0] * multiplier
            overseas_cost = values[1] * multiplier
            # 先与合并利润表已抽取的营业收入对照：海外营收不能小于营收的万分之一，
            # 也不能大于营收；否则多半是叙述里的「96.41亿元」或单位换算错误。
            if not revenue * 0.0001 <= overseas_revenue <= revenue * 1.05:
                continue
            if not 0 <= overseas_cost <= overseas_revenue * 2:
                continue

            total_revenue = revenue
            total_cost = operating_cost
            matched_total = False
            totals = _numbers_after_label(segment, ("合计",), width=160)
            if len(totals) >= 2:
                candidate_total_revenue = totals[0] * multiplier
                candidate_total_cost = totals[1] * multiplier
                if (
                    overseas_revenue * 0.95 <= candidate_total_revenue <= revenue * 1.05
                    and 0 <= candidate_total_cost <= candidate_total_revenue * 2
                ):
                    total_revenue = candidate_total_revenue
                    total_cost = candidate_total_cost
                    matched_total = True

            overseas_profit = overseas_revenue - overseas_cost
            # 海外金额来自分地区毛利，与归母净利润不是同一口径，但数量级不应离谱；
            # 若远超净利润，通常说明把百分比或附注数字当成了金额。
            if np.isfinite(net_profit) and net_profit > 0:
                if abs(overseas_profit) > net_profit * 20:
                    continue
            # 营收占比与年报披露口径一致，固定以合并利润表营业收入为分母；
            # 分地区表的合计仅用于毛利占比，避免两张表口径微差影响毛利分母。
            # 分地区表合计与利润表营业收入可能存在微小口径差，占比上限按 100% 处理
            revenue_share = min(overseas_revenue / revenue, 1.0)
            total_profit = total_revenue - total_cost if np.isfinite(total_cost) else np.nan
            profit_share = np.nan
            if np.isfinite(total_profit) and total_profit > 0:
                profit_share = overseas_profit / total_profit
                if not -10 <= profit_share <= 10:
                    profit_share = np.nan

            rank = (
                (2.0 if matched_total else 0.0)
                + (1.0 if np.isfinite(profit_share) else 0.0)
                + overseas_revenue / revenue
            )
            candidates.append((rank, overseas_revenue, overseas_profit, revenue_share, profit_share))

    if not candidates:
        return result
    _, overseas_revenue, overseas_profit, revenue_share, profit_share = max(
        candidates, key=lambda item: item[0]
    )
    result.update(
        {
            "overseas_revenue": float(overseas_revenue),
            "overseas_profit": float(overseas_profit),
            "overseas_revenue_share": float(revenue_share),
            "overseas_profit_share": float(profit_share) if np.isfinite(profit_share) else np.nan,
        }
    )
    return result


def extract_financial_metrics(
    pdf_content: bytes,
    report: ReportRecord,
    maximum_pages: int | None = None,
) -> dict[str, object]:
    """从正式定期报告提取合并口径财务值；返回来源与置信度供人工复核。"""
    page_texts = _extract_pages(pdf_content, maximum_pages=maximum_pages)
    statements = _statement_candidates(page_texts)
    whole_text = "\n".join(page_texts)
    search_blocks = statements + [whole_text]

    revenue_values: list[float] = []
    profit_values: list[float] = []
    cost_values: list[float] = []
    multiplier = 1.0
    for block in search_blocks:
        revenue_values = _numbers_after_label(block, ("营业总收入", "营业收入"))
        profit_values = _numbers_after_label(
            block,
            (
                "归属于母公司所有者的净利润",
                "归属于母公司股东的净利润",
                "归属于上市公司股东的净利润",
            ),
        )
        cost_values = _numbers_after_label(block, ("其中：营业成本", "营业成本"))
        if revenue_values and profit_values:
            multiplier = _unit_multiplier(block)
            break

    revenue = revenue_values[0] * multiplier if revenue_values else np.nan
    prior_revenue = revenue_values[1] * multiplier if len(revenue_values) > 1 else np.nan
    net_profit = profit_values[0] * multiplier if profit_values else np.nan
    prior_profit = profit_values[1] * multiplier if len(profit_values) > 1 else np.nan
    operating_cost = cost_values[0] * multiplier if cost_values else np.nan

    gross_margin = np.nan
    if np.isfinite(revenue) and revenue != 0 and np.isfinite(operating_cost):
        gross_margin = (revenue - operating_cost) / revenue
        # 毛利率不可能接近 100%，出现这种值说明营业成本没抽对，宁可留空也不要给出错误数
        if not -2 <= gross_margin <= MAX_GROSS_MARGIN:
            gross_margin = np.nan

    revenue_yoy = np.nan
    if np.isfinite(revenue) and np.isfinite(prior_revenue) and prior_revenue != 0:
        revenue_yoy = (revenue - prior_revenue) / abs(prior_revenue)
    profit_yoy = np.nan
    if np.isfinite(net_profit) and np.isfinite(prior_profit):
        if prior_profit > 0:
            profit_yoy = (net_profit - prior_profit) / abs(prior_profit)
        elif abs(net_profit) + abs(prior_profit) > 0:
            profit_yoy = 2 * (net_profit - prior_profit) / (abs(net_profit) + abs(prior_profit))

    overseas = _extract_overseas_metrics(
        page_texts, revenue, operating_cost, multiplier, net_profit
    )

    found = sum(np.isfinite(value) for value in (revenue, net_profit, gross_margin))
    confidence = found / 3
    return {
        "company_id": report.company_id,
        "company_name": report.company_name,
        "report_period": report.report_period,
        "announcement_date": report.announcement_date,
        "revenue": revenue,
        "net_profit": net_profit,
        "revenue_yoy": revenue_yoy,
        "profit_yoy": profit_yoy,
        "gross_margin": gross_margin,
        **overseas,
        "source_url": report.pdf_url,
        "source_title": report.title,
        "announcement_id": report.announcement_id,
        "extraction_confidence": confidence,
        "needs_review": confidence < 2 / 3,
    }
