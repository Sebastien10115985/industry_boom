# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""通缩指数：四维加权合成，数值越大越通缩。

方向约定：通缩 = 数值变大（与流动性指数相反）。
- 物价类（PPI/CPI/核心 CPI/GDP 平减）同比越低越通缩，direction = -1；
- 货币信用类 M1 同比、社融同比越低越通缩，direction = -1；M1-M2 剪刀差越负越通缩，direction = -1；
- 需求产能类失业率越高越通缩，direction = 1；产能利用率、PMI 出厂价格越低越通缩，direction = -1；
- 利率类 10Y/30Y 国债收益率越低越通缩，direction = -1；实际利率越高越通缩，direction = 1。

标准化与合成复用 liquidity.py：周频指标 52 周、月频指标 36 个月、季频指标 12 个季度滚动 Z-score，
月度数据在次月 10 日生效、季频数据在次季首月中旬（约 15 日）生效；组内缺失按现有权重归一化补位。指数 = 四维子指数按
维度权重（物价 40% / 货币信用 25% / 需求产能 20% / 利率预期 15%）加权合成。
详见 doc/design.md 3.10.3。
"""

from __future__ import annotations

import pandas as pd

from liquidity import (
    ZSCORE_MIN_MONTHS,
    ZSCORE_MIN_WEEKS,
    ZSCORE_WINDOW_MONTHS,
    ZSCORE_WINDOW_WEEKS,
    _weighted_sum,
    align_monthly_to_weekly,
    directional,
    resample_weekly,
    rolling_zscore,
)

DEFLATION_GROUP_LABELS = {
    "price": "物价实测",
    "credit": "货币信用",
    "demand": "需求与产能",
    "rates": "长期利率",
}
DEFLATION_INDEX_LABELS = {
    "deflation_index": "通缩指数",
    "price_index": "物价实测",
    "credit_index": "货币信用",
    "demand_index": "需求与产能",
    "rates_index": "长期利率",
}

# 季频指标单独窗口：12 个季度（3 年）滚动、至少 6 个季度（1.5 年），
# 与月频 36 个月（3 年）/ 18 个月（1.5 年）在时间跨度上对齐，避免 Z 值尺度不可比。
ZSCORE_WINDOW_QUARTERS = 12
ZSCORE_MIN_QUARTERS = 6
QUARTERLY_EFFECTIVE_DAYS = 15  # 季末 + 15 天 ≈ 次季首月中旬

# 13 项指标，权重合计 1.0
DEFLATION_METRICS: dict[str, dict[str, object]] = {
    "ppi_yoy": {"label": "PPI 当月同比", "frequency": "monthly", "direction": -1, "weight": 0.18, "group": "price"},
    "cpi_yoy": {"label": "CPI 当月同比", "frequency": "monthly", "direction": -1, "weight": 0.12, "group": "price"},
    "core_cpi_yoy": {"label": "核心 CPI 当月同比", "frequency": "monthly", "direction": -1, "weight": 0.06, "group": "price"},
    "gdp_deflator": {"label": "GDP 平减指数同比", "frequency": "quarterly", "direction": -1, "weight": 0.04, "group": "price"},
    "m1_yoy": {"label": "M1 同比增速", "frequency": "monthly", "direction": -1, "weight": 0.10, "group": "credit"},
    "m1_m2_gap": {"label": "M1-M2 同比剪刀差", "frequency": "monthly", "direction": -1, "weight": 0.08, "group": "credit"},
    "social_financing_yoy": {"label": "社融存量同比", "frequency": "monthly", "direction": -1, "weight": 0.07, "group": "credit"},
    "capacity_utilization": {"label": "工业产能利用率", "frequency": "quarterly", "direction": -1, "weight": 0.08, "group": "demand"},
    "urban_unemployment_rate": {"label": "城镇调查失业率", "frequency": "monthly", "direction": 1, "weight": 0.07, "group": "demand"},
    "pmi_ex_factory_price": {"label": "PMI 出厂价格指数", "frequency": "monthly", "direction": -1, "weight": 0.05, "group": "demand"},
    "bond_10y": {"label": "十年期国债收益率", "frequency": "weekly", "direction": -1, "weight": 0.06, "group": "rates"},
    "bond_30y": {"label": "三十年期国债收益率", "frequency": "weekly", "direction": -1, "weight": 0.05, "group": "rates"},
    "real_rate": {"label": "实际利率（10Y−CPI）", "frequency": "monthly", "direction": 1, "weight": 0.04, "group": "rates"},
}

GROUP_ORDER = ("price", "credit", "demand", "rates")


def derive_real_rate(
    bond_10y: pd.Series, cpi_yoy: pd.Series
) -> pd.Series:
    """实际利率 = 10Y 国债收益率 − CPI 同比，按月对齐。"""
    if bond_10y.empty or cpi_yoy.empty:
        return pd.Series(dtype="float64")
    monthly_bond = bond_10y.resample("ME").last()
    monthly_cpi = cpi_yoy.resample("ME").last()
    return (monthly_bond - monthly_cpi).dropna()


def prepare_deflation_series(metric_id: str, series: pd.Series) -> pd.Series:
    """把原始序列整理为周度、同向化后的口径（未标准化）。

    季频指标用独立的生效日（次季首月中旬 ≈ 15 日），避免与月频共用次月 10 日带来的前视。
    """
    spec = DEFLATION_METRICS[metric_id]
    frequency = str(spec["frequency"])
    if frequency == "weekly":
        series = resample_weekly(series)
    elif frequency == "quarterly":
        series = align_monthly_to_weekly(series, effective_days=QUARTERLY_EFFECTIVE_DAYS)
    else:
        series = align_monthly_to_weekly(series)
    return directional(series, int(spec["direction"]))


def build_deflation_component_table(
    aligned: dict[str, pd.Series],
    zscores: dict[str, pd.Series],
    prepared: dict[str, pd.Series],
    *,
    now: pd.Timestamp | None = None,
) -> pd.DataFrame:
    """通缩指数成分表：与流动性口径相反，方向列为「越高越通缩/越低越通缩」。"""
    rows: list[dict] = []
    for metric_id, spec in DEFLATION_METRICS.items():
        raw_series = prepared.get(metric_id)
        direction_text = "越高越通缩" if int(spec["direction"]) >= 0 else "越低越通缩"
        base = {
            "metric": metric_id,
            "指标": str(spec["label"]),
            "分组": DEFLATION_GROUP_LABELS[str(spec["group"])],
            "方向": direction_text,
            "权重": f"{float(spec['weight']):.0%}",
        }
        if raw_series is None or raw_series.dropna().empty:
            rows.append({**base, "最新值": "—", "Z值": "—", "数据区间": "无数据"})
            continue
        raw_series = raw_series.dropna()
        if now is not None:
            raw_series = raw_series[raw_series.index.le(pd.Timestamp(now))]
        if raw_series.empty:
            rows.append({**base, "最新值": "—", "Z值": "—", "数据区间": "无数据"})
            continue
        zscore = zscores.get(metric_id)
        latest_z = "—" if zscore is None or zscore.dropna().empty else f"{zscore.dropna().iloc[-1]:.2f}"
        # 成分表展示原始口径：prepared 已按方向因子同向化，乘 int(direction) 还原原值
        latest_raw = raw_series.iloc[-1] * int(spec["direction"])
        rows.append(
            {
                **base,
                "最新值": f"{latest_raw:.2f}",
                "Z值": latest_z,
                "数据区间": f"{raw_series.index.min():%Y-%m-%d} → {raw_series.index.max():%Y-%m-%d}",
            }
        )
    return pd.DataFrame(rows)


def compute_deflation_indices(
    metrics: dict[str, pd.Series],
    *,
    now: pd.Timestamp | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    """计算通缩指数与四个子指数。

    返回 (indices, components, notes)；indices 为周五日历，列
    deflation_index / price_index / credit_index / demand_index / rates_index。
    """
    notes: list[str] = []
    working = dict(metrics)
    if "real_rate" not in working and "bond_10y" in working and "cpi_yoy" in working:
        working["real_rate"] = derive_real_rate(working["bond_10y"], working["cpi_yoy"])

    prepared: dict[str, pd.Series] = {}
    for metric_id, series in working.items():
        if metric_id not in DEFLATION_METRICS or series is None or series.dropna().empty:
            continue
        prepared[metric_id] = prepare_deflation_series(metric_id, series)

    missing = [mid for mid in DEFLATION_METRICS if mid not in prepared]
    for mid in missing:
        notes.append(
            f"{DEFLATION_METRICS[mid]['label']}：暂无缓存，参与合成时其权重已在组内按现有指标归一化。"
        )

    weekly_frames = {
        mid: series
        for mid, series in prepared.items()
        if str(DEFLATION_METRICS[mid]["frequency"]) == "weekly"
    }
    if not weekly_frames:
        components = build_deflation_component_table({}, {}, prepared)
        return pd.DataFrame(), components, notes

    calendar = pd.DatetimeIndex(sorted(set().union(*(series.index for series in weekly_frames.values()))))
    aligned: dict[str, pd.Series] = {}
    monthly_zscores: dict[str, pd.Series] = {}
    for mid, series in prepared.items():
        frequency = str(DEFLATION_METRICS[mid]["frequency"])
        if frequency == "weekly":
            aligned[mid] = series.reindex(calendar)
            continue
        aligned[mid] = series.reindex(calendar, method="ffill")
        if frequency == "quarterly":
            monthly_zscores[mid] = rolling_zscore(series, ZSCORE_WINDOW_QUARTERS, ZSCORE_MIN_QUARTERS)
        else:
            monthly_zscores[mid] = rolling_zscore(series, ZSCORE_WINDOW_MONTHS, ZSCORE_MIN_MONTHS)

    zscores: dict[str, pd.Series] = {}
    for mid, series in aligned.items():
        if str(DEFLATION_METRICS[mid]["frequency"]) == "weekly":
            zscores[mid] = rolling_zscore(series, ZSCORE_WINDOW_WEEKS, ZSCORE_MIN_WEEKS)
        else:
            zscores[mid] = monthly_zscores[mid].reindex(calendar, method="ffill")

    group_frames: dict[str, pd.Series] = {}
    for group in GROUP_ORDER:
        weights_in_group = {
            mid: float(spec["weight"])
            for mid, spec in DEFLATION_METRICS.items()
            if spec["group"] == group
        }
        zscores_in_group = {mid: zscores[mid] for mid in weights_in_group if mid in zscores}
        combined = _weighted_sum(weights_in_group, zscores_in_group)
        if combined is not None:
            group_frames[group] = combined.dropna()
        else:
            notes.append(f"{DEFLATION_GROUP_LABELS[group]}：组内还没有可通过窗口检验的数据。")

    group_weights = {
        group: sum(
            float(spec["weight"])
            for spec in DEFLATION_METRICS.values()
            if spec["group"] == group
        )
        for group in GROUP_ORDER
    }
    group_parts = [(group_weights[g], group_frames[g]) for g in GROUP_ORDER if g in group_frames]
    combined_all = None
    if group_parts:
        total_weight = sum(weight for weight, _ in group_parts)
        for weight, series in group_parts:
            part = series * (weight / total_weight)
            combined_all = part if combined_all is None else combined_all.add(part, fill_value=float("nan"))

    indices = pd.DataFrame(index=calendar)
    indices.index.name = "date"
    if combined_all is not None and not combined_all.dropna().empty:
        indices["deflation_index"] = combined_all
    for group in GROUP_ORDER:
        if group in group_frames:
            indices[f"{group}_index"] = group_frames[group]
    indices = indices.dropna(how="all")

    components = build_deflation_component_table(aligned, zscores, prepared, now=now)
    return indices, components, notes
