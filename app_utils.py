# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
from __future__ import annotations

import pandas as pd


def _model_weight_key(sector_title: str, model: str, metric: str) -> str:
    return f"mw_{sector_title}_{model}_{metric}"


def _weight_slider_key(metric_id: str) -> str:
    return f"liq_w_{metric_id}"


def _normalize_daily(daily: dict) -> dict[str, dict]:
    """把每日明细统一为 {day: {"visitors": [...], "visits": n}} 结构。"""
    out: dict[str, dict] = {}
    for day, value in (daily or {}).items():
        if isinstance(value, dict):
            out[str(day)] = {
                "visitors": [str(v) for v in (value.get("visitors") or [])],
                "visits": int(value.get("visits") or 0),
            }
        else:
            out[str(day)] = {"visitors": [], "visits": int(value or 0)}
    return out


def sort_by_metric(frame: pd.DataFrame, metric_column: str | None) -> pd.DataFrame:
    """按指定指标从高到低排序；缺少该指标的行排在最后。"""
    if frame.empty or not metric_column or metric_column not in frame.columns:
        return frame
    values = pd.to_numeric(frame[metric_column], errors="coerce")
    # 表格列可能已经是「8.07%(2.98百万)」这类文本，表头点击排序时补一次数值解析
    if values.isna().any():
        texts = frame[metric_column].astype(str).str.strip()
        parsed = texts.str.extract(r"^(-?\d+(?:\.\d+)?)")[0]
        values = values.fillna(pd.to_numeric(parsed, errors="coerce"))
    ordered = frame.assign(_sort_value=values).sort_values(
        "_sort_value", ascending=False, na_position="last", kind="mergesort"
    )
    return ordered.drop(columns="_sort_value")


# 海外占比列与金额辅助列的对应关系：金额在展示时并入占比单元格后删除辅助列
OVERSEAS_RATIO_AMOUNT_PAIRS = (
    ("海外营收占比(海外营收金额)", "海外营收金额(元)"),
    ("海外利润占比(海外利润)", "海外利润金额(元)"),
)


def _sortable_ratio_text(value: float) -> str:
    """固定百分比宽度，使表头按文本排序时也与数值大小一致。"""
    return f"{value:.2f}%".rjust(7)


def _format_overseas_amount(value: object) -> str:
    """把以元为单位的金额格式化为「9.36亿 / 1.20千万 / 3.45万」文本。"""
    number = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if pd.isna(number):
        return ""
    number = float(number)
    if abs(number) >= 1e8:
        return f"{number / 1e8:.2f}亿"
    if abs(number) >= 1e7:
        return f"{number / 1e7:.2f}千万"
    if abs(number) >= 1e4:
        return f"{number / 1e4:.2f}万"
    return f"{number:.0f}元"


def apply_display_units(shown: pd.DataFrame) -> pd.DataFrame:
    """把原始数值换算成表格展示单位并统一小数位。"""
    shown = shown.copy()
    for column in ("市值(亿元)", "总市值(亿元)", "历史融资(亿元)", "累计分红(亿元)"):
        if column in shown:
            shown[column] = (pd.to_numeric(shown[column], errors="coerce") / 1e8).round(2)
    if "融资分红比" in shown:
        shown["融资分红比"] = pd.to_numeric(shown["融资分红比"], errors="coerce").round(2)
    for column in ("营收(千万元)", "净利润(千万元)"):
        if column in shown:
            shown[column] = (pd.to_numeric(shown[column], errors="coerce") / 1e7).round(2)
    for column in ("营收增长率(%)", "利润增长率(%)", "毛利率(%)"):
        if column in shown:
            shown[column] = (pd.to_numeric(shown[column], errors="coerce") * 100).round(2)
    for ratio_column, amount_column in OVERSEAS_RATIO_AMOUNT_PAIRS:
        if ratio_column not in shown:
            continue
        values = (pd.to_numeric(shown[ratio_column], errors="coerce") * 100).round(2)
        if amount_column in shown:
            ratio_text = values.map(
                lambda value: "" if pd.isna(value) else _sortable_ratio_text(value)
            )
            amount_text = shown[amount_column].map(_format_overseas_amount)
            shown[ratio_column] = [
                f"{ratio}({amount})" if ratio and amount else ratio or amount
                for ratio, amount in zip(ratio_text, amount_text)
            ]
            shown = shown.drop(columns=[amount_column])
        else:
            shown[ratio_column] = values.map(
                lambda value: "" if pd.isna(value) else _sortable_ratio_text(value)
            )
    if "综合得分" in shown:
        shown["综合得分"] = pd.to_numeric(shown["综合得分"], errors="coerce").round(2)
    if "数据完整度" in shown:
        shown["数据完整度"] = (
            pd.to_numeric(shown["数据完整度"], errors="coerce") * 100
        ).round(1).astype(str) + "%"
    for column in ("报告期", "公告日"):
        if column in shown:
            shown[column] = pd.to_datetime(shown[column], errors="coerce").dt.strftime("%Y-%m-%d")
    return shown


def align_profit_growth(frame: pd.DataFrame) -> pd.DataFrame:
    """创新药行业的利润增长率换成参与排名的对称增长率，保证各处展示口径一致。"""
    prepared = frame.copy()
    if "profit_growth_symmetric" not in prepared.columns:
        return prepared
    model_column = "rank_model" if "rank_model" in prepared.columns else "model_type"
    if model_column not in prepared.columns:
        return prepared
    symmetric_rows = prepared[model_column].astype(str).eq("innovative_drug")
    if symmetric_rows.any():
        prepared.loc[symmetric_rows, "profit_growth_adjusted"] = prepared.loc[
            symmetric_rows, "profit_growth_symmetric"
        ]
    return prepared


def _low_return_grey_mask(group: pd.DataFrame, index) -> pd.Series:
    """上市超 20 年且分红融资比 < 0.6 的公司行（整行灰化提示分红回报不足）。"""
    ratio = pd.to_numeric(group.get("dividend_funding_ratio"), errors="coerce")
    listing = pd.to_datetime(group.get("listing_date"), errors="coerce")
    twenty_years_ago = pd.Timestamp.today() - pd.DateOffset(years=20)
    grey = listing.notna() & listing.lt(twenty_years_ago) & ratio.lt(0.6)
    return grey.reindex(index).fillna(False)


def _grey_low_payers(shown: pd.DataFrame, group: pd.DataFrame):
    """给需要灰化的行整行加灰色文字样式，其余保持原样。"""
    grey = _low_return_grey_mask(group, shown.index)
    if not grey.any():
        return shown

    def _style(row: pd.Series) -> list[str]:
        if bool(grey.loc[row.name]):
            return ["color: #9e9e9e;"] * len(row)
        return [""] * len(row)

    return shown.style.apply(_style, axis=1)


# ---- 历史趋势：企业财务多期曲线（迷你图 + 点击行看大图） ----
# 表格迷你趋势列（横截面表格里嵌每行的 sparkline）；五项指标的大图见点击行展开
TREND_TABLE_METRICS: dict[str, str] = {
    "revenue": "营收趋势",
    "net_profit": "净利润趋势",
    "gross_margin": "毛利率趋势",
}
TREND_MAX_POINTS = 8

# 迷你趋势列默认紧跟在各自对应的数据列后面
TREND_ANCHOR_COLUMNS: dict[str, str] = {
    "营收趋势": "营收(千万元)",
    "净利润趋势": "净利润(千万元)",
    "毛利率趋势": "毛利率(%)",
}


def _place_trend_after(frame: pd.DataFrame, anchor_map: dict[str, str]) -> pd.DataFrame:
    """把迷你趋势列移动到各自锚点数据列的后面，其余列保持原顺序。"""
    valid = {
        label: anchor
        for label, anchor in anchor_map.items()
        if label in frame.columns and anchor in frame.columns
    }
    if not valid:
        return frame
    trend_labels = set(valid)
    order: list[str] = []
    for column in frame.columns:
        if column in trend_labels:
            continue
        order.append(column)
        for label, anchor in valid.items():
            if anchor == column:
                order.append(label)
    return frame[order]


def _company_trend_map(
    source: pd.DataFrame, metric: str, company_ids: set[str]
) -> dict[str, list[float]]:
    """按报告期升序取每家公司最近 N 期的指标序列，供迷你趋势列使用。"""
    if source is None or source.empty or metric not in source.columns:
        return {}
    frame = source[["company_id", "report_period", metric]].copy()
    frame = frame[frame["company_id"].astype(str).isin(company_ids)]
    if frame.empty:
        return {}
    frame["_period"] = pd.to_datetime(frame["report_period"], errors="coerce")
    frame = frame.dropna(subset=["_period"]).sort_values(["company_id", "_period"])
    result: dict[str, list[float]] = {}
    for company_id, group in frame.groupby(frame["company_id"].astype(str), sort=False):
        values = (
            pd.to_numeric(group[metric], errors="coerce").dropna().tail(TREND_MAX_POINTS)
        )
        result[company_id] = [float(value) for value in values]
    return result


def _attach_trend_columns(
    shown: pd.DataFrame, row_source: pd.DataFrame, history: pd.DataFrame
) -> pd.DataFrame:
    """给重命名后的展示表追加迷你趋势列（行 index 对齐原数据以定位公司）。"""
    if shown.empty or row_source.empty or history.empty:
        return shown
    try:
        company_ids = row_source.loc[shown.index, "company_id"].astype(str)
    except Exception:  # noqa: BLE001 - index 不对齐时直接不展示趋势列
        return shown
    result = shown.copy()
    for metric, label in TREND_TABLE_METRICS.items():
        trend_map = _company_trend_map(history, metric, set(company_ids))
        result[label] = [trend_map.get(company_id, []) for company_id in company_ids]
    return _place_trend_after(result, TREND_ANCHOR_COLUMNS)


def _company_history_chart(history: pd.DataFrame, company_id: str) -> pd.DataFrame:
    """取一家公司五项指标的全部历史期，转成绘趋势图用的长表。"""
    if history.empty:
        return pd.DataFrame()
    frame = history[history["company_id"].astype(str).eq(str(company_id))].copy()
    if frame.empty:
        return pd.DataFrame()
    frame["_period"] = pd.to_datetime(frame["report_period"], errors="coerce")
    frame = frame.dropna(subset=["_period"]).sort_values("_period")
    available = [metric for metric in TREND_TABLE_METRICS if metric in frame.columns]
    long = frame.melt(
        id_vars=["_period"],
        value_vars=available,
        var_name="指标",
        value_name="数值",
    )
    long["指标"] = long["指标"].map(
        {"revenue": "营收(千万)", "net_profit": "净利润(千万)", "revenue_yoy": "营收增长率(%)",
         "profit_yoy": "利润增长率(%)", "gross_margin": "毛利率(%)"}
    )
    return long.rename(columns={"_period": "报告期"})


def merge_stat_items(
    items: list[dict[str, object]],
) -> list[list[dict[str, object]]]:
    """把对应申万三级行业互为子集的统计局大类合并成一组。

    例如「有色金属矿采选业」的 12 个三级行业完全包含于「有色金属冶炼和压延加工业」
    的 14 个，成分公司 100% 重叠，合并后只显示一个展开框。
    """
    groups: list[list[dict[str, object]]] = []
    for item in sorted(items, key=lambda it: -len(tuple(it["l3_ids"]))):
        ids = set(item["l3_ids"])  # type: ignore[arg-type]
        for group in groups:
            if ids <= set(group[0]["l3_ids"]):  # type: ignore[arg-type]
                group.append(item)
                break
        else:
            groups.append([item])
    return groups


def _blend_with_white(color: str, alpha: float) -> str:
    """把颜色按 alpha 与白底预混，避免面积图 opacity 编码渲染失真。"""
    value = str(color).lstrip("#")
    channels = [int(value[index:index + 2], 16) for index in (0, 2, 4)]
    blended = [
        max(0, min(255, round(channel * float(alpha) + 255 * (1 - float(alpha)))))
        for channel in channels
    ]
    return "#" + "".join(f"{channel:02x}" for channel in blended)
