# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""流动性指数计算与缓存的单元测试。"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

import liquidity as lq
import liquidity_sources as ls


def make_weekly_series(days: int = 400, seed: int = 7) -> pd.Series:
    index = pd.date_range("2025-01-03", periods=days, freq="D")
    values = pd.Series(np.sin(np.arange(days) / 20) * 2 + 2, index=index)
    values.index.name = "date"
    return values


def make_monthly_series(months: int = 48, seed: int = 3) -> pd.Series:
    index = pd.date_range("2022-01-31", periods=months, freq="ME")
    values = pd.Series(np.linspace(8, 6, months) + np.sin(np.arange(months)) * 0.5, index=index)
    values.index.name = "date"
    return values


class DirectionAndScalingTests(unittest.TestCase):
    def test_directional_inverts_rates(self):
        series = pd.Series([1.5, 2.0], index=pd.date_range("2026-01-02", periods=2))
        inverted = lq.directional(series, -1)
        self.assertTrue(np.allclose(inverted.to_numpy(), [-1.5, -2.0]))
        kept = lq.directional(series, 1)
        self.assertTrue(np.allclose(kept.to_numpy(), [1.5, 2.0]))

    def test_component_table_shows_original_value(self):
        # 负向指标（DR007 direction=-1）同向化取负，成分表「最新值」应还原为原始正值
        raw = pd.Series([1.85, 1.90], index=pd.date_range("2026-01-02", periods=2, freq="W-FRI"))
        prepared = lq.directional(raw, -1)
        table = lq.build_component_table(
            {}, {"dr007": pd.Series(dtype="float64")}, {"dr007": prepared}
        )
        row = table[table["metric"].eq("dr007")].iloc[0]
        self.assertEqual(row["最新值"], "1.90")

    def test_rolling_zscore_standardizes(self):
        series = make_weekly_series()
        zscore = lq.rolling_zscore(series, window=52, min_periods=26)
        self.assertEqual(zscore.first_valid_index(), series.index[25])
        recent = zscore.iloc[100:]
        self.assertLess(abs(recent.mean()), 0.3)
        self.assertGreater(recent.std(), 0.2)

    def test_rolling_zscore_constant_series_is_empty(self):
        index = pd.date_range("2026-01-02", periods=60, freq="D")
        series = pd.Series(2.0, index=index)
        zscore = lq.rolling_zscore(series, window=20, min_periods=10)
        self.assertTrue(zscore.dropna().empty)


class ResamplingTests(unittest.TestCase):
    def test_resample_weekly_takes_last_trading_day(self):
        series = make_weekly_series(60)
        weekly = lq.resample_weekly(series)
        self.assertEqual(weekly.index.dayofweek.unique().tolist(), [4])
        self.assertEqual(len(weekly), series.index.isocalendar().week.nunique())

    def test_weekly_to_yoy(self):
        index = pd.date_range("2024-01-05", periods=80, freq="W-FRI")
        values = pd.Series(100.0, index=index)
        values.iloc[52:] = 110.0
        yoy = lq.weekly_to_yoy(values)
        self.assertTrue(np.isclose(yoy.dropna().iloc[0], 10.0))
        self.assertTrue(yoy.iloc[:51].isna().all())

    def test_derive_psl_balance_yoy(self):
        index = pd.date_range("2024-01-31", periods=15, freq="ME")
        values = pd.Series(100.0, index=index)
        values.iloc[12:] = 110.0
        yoy = lq.derive_psl_balance_yoy(values)
        self.assertTrue(yoy.iloc[:11].isna().all())
        self.assertTrue(np.isclose(yoy.dropna().iloc[0], 10.0))

    def test_rolling_reference_band(self):
        series = make_weekly_series(300)
        reference = lq.rolling_reference(series, lq.REFERENCE_WINDOW_WEEKS, lq.REFERENCE_MIN_WEEKS)
        self.assertEqual(
            list(reference.columns),
            ["滚动均值", "区间上轨(90%分位)", "区间下轨(10%分位)"],
        )
        valid = reference.dropna()
        self.assertFalse(valid.empty)
        self.assertTrue((valid["区间下轨(10%分位)"] <= valid["滚动均值"]).all())
        self.assertTrue((valid["滚动均值"] <= valid["区间上轨(90%分位)"]).all())
        # 窗口未满时留空，第 min_periods 个观测起才有值
        self.assertEqual(reference.first_valid_index(), series.index[lq.REFERENCE_MIN_WEEKS - 1])

    def test_monthly_alignment_delays_publication(self):
        series = make_monthly_series(6)
        aligned = lq.align_monthly_to_weekly(series, effective_days=10)
        self.assertEqual(aligned.index[0], series.index[0] + pd.DateOffset(days=10))

    def test_monthly_values_not_dropped_on_non_friday_effective_days(self):
        """生效日不是周五时，月份值也不能丢：对齐到周五日历后每个周五都有值。"""
        series = make_monthly_series(24)
        effective = lq.align_monthly_to_weekly(series)
        # 月末+10 天大多不是周五，reindex 精确匹配会把它们整月丢掉
        friday_calendar = pd.date_range(effective.index.min(), effective.index.max(), freq="W-FRI")
        aligned = effective.reindex(friday_calendar, method="ffill")
        self.assertFalse(aligned.isna().any())
        # 每个生效月都应体现在对齐后的序列里
        covered_months = {day.to_period("M") for day in aligned.dropna().index}
        expected_months = {day.to_period("M") for day in effective.index}
        self.assertTrue(expected_months.issubset(covered_months))

    def test_monthly_zscore_carried_to_calendar_unchanged(self):
        """月度 z 按月观测算好后搬上周五日历：对齐只做搬运，不得改变数值或放大跳变。"""
        noise = np.sin(np.arange(30)) * 0.2
        index = pd.date_range("2024-01-31", periods=30, freq="ME")
        values = pd.Series(7.0 + noise, index=index)
        values.iloc[-3:] = values.iloc[-3:] + 0.8
        effective = lq.align_monthly_to_weekly(values)
        friday_calendar = pd.date_range(effective.index.min(), effective.index.max(), freq="W-FRI")
        z_monthly = lq.rolling_zscore(effective, lq.ZSCORE_WINDOW_MONTHS, lq.ZSCORE_MIN_MONTHS)
        z_aligned = z_monthly.reindex(friday_calendar, method="ffill")
        # 月度 z 窗口未满的早期为空，窗口满后日历上不应再有空洞
        self.assertFalse(z_aligned.loc[z_monthly.first_valid_index():].isna().any())
        # 每个周五的 z 必须等于其生效月的月度 z
        for day in friday_calendar[friday_calendar >= z_monthly.first_valid_index()]:
            effective_day = z_monthly.index[z_monthly.index <= day][-1]
            self.assertAlmostEqual(z_aligned[day], z_monthly[effective_day], places=10)
        # 正常月间波动下，单月跳档的 z 在 4σ 左右属真实信号；
        # 若错按周五观测数滚动，同一路径会被放大到 8σ 以上
        self.assertLess(z_aligned.loc[z_monthly.first_valid_index():].abs().max(), 5.0)


def make_source_metrics() -> dict[str, pd.Series]:
    """按缓存口径构造来源数据（两融与 PSL 余额为水平值，同比由 compute 派生）。"""
    levels = pd.Series(1.5e12 + np.sin(np.arange(400)) * 1e11, index=make_weekly_series(400).index)
    return {
        "dr007": make_weekly_series(400, seed=1),
        "bond_10y": make_weekly_series(400, seed=2),
        "margin_balance": levels,
        "m1_m2_gap": make_monthly_series(48),
        "m2_yoy": make_monthly_series(48),
        "psl_balance": make_monthly_series(48) * 1000,
    }


class WeightAndSynthesisTests(unittest.TestCase):
    def test_metric_weights_sum_to_one(self):
        total = sum(float(spec["weight"]) for spec in lq.METRICS.values())
        self.assertAlmostEqual(total, 1.0)
        group_totals = {
            group: sum(
                float(spec["weight"])
                for spec in lq.METRICS.values()
                if spec["group"] == group
            )
            for group in ("short_term", "money")
        }
        self.assertAlmostEqual(group_totals["short_term"], 0.37)
        self.assertAlmostEqual(group_totals["money"], 0.63)
        expected = {
            "dr007": 0.15,
            "margin_balance": 0.11,
            "margin_balance_yoy": 0.11,
            "bond_10y": 0.13,
            "m1_m2_gap": 0.15,
            "m2_yoy": 0.10,
            "psl_balance_yoy": 0.10,
            "social_financing_yoy": 0.15,
        }
        self.assertEqual(set(lq.METRICS), set(expected))
        for metric_id, weight in expected.items():
            self.assertAlmostEqual(float(lq.METRICS[metric_id]["weight"]), weight)

    def test_compute_indices_without_social_financing(self):
        indices, components, notes = lq.compute_liquidity_indices(make_source_metrics())
        self.assertFalse(indices.empty)
        self.assertIn("社融存量同比", "".join(notes))
        self.assertIn("liquidity_index", indices.columns)
        self.assertIn("short_term_index", indices.columns)
        self.assertIn("money_index", indices.columns)
        short_term_rows = components[components["分组"].eq("短期资金价格与市场风偏")]
        self.assertEqual(len(short_term_rows), 3)
        money_rows = components[components["分组"].eq("信用货币长期利率与增速")]
        self.assertEqual(len(money_rows), 5)
        manual_row = components[components["metric"].eq("social_financing_yoy")].iloc[0]
        self.assertEqual(manual_row["数据区间"], "无数据")
        # 两融余额同比由两融余额水平派生，自动参与短期资金价格与市场风偏组合成
        yoy_row = components[components["metric"].eq("margin_balance_yoy")].iloc[0]
        self.assertNotEqual(yoy_row["数据区间"], "无数据")
        # PSL余额同比由月末余额派生，自动进入长期组成分表
        psl_yoy_row = components[components["metric"].eq("psl_balance_yoy")].iloc[0]
        self.assertEqual(psl_yoy_row["权重"], "10%")
        self.assertNotEqual(psl_yoy_row["数据区间"], "无数据")

    def test_total_equals_weighted_children_when_complete(self):
        indices, _, _ = lq.compute_liquidity_indices(make_source_metrics())
        check = indices.dropna()
        self.assertFalse(check.empty)
        rebuilt = 0.37 * check["short_term_index"] + 0.63 * check["money_index"]
        self.assertTrue(np.allclose(rebuilt, check["liquidity_index"], atol=1e-6))

    def test_total_uses_fixed_group_weights_when_group_missing(self):
        # 只有短期组数据时，总指数应为 0.37×短期（长期缺失视为 0），而非 100% 短期
        weekly = pd.Series(
            np.sin(np.arange(60)) + 2,
            index=pd.date_range("2025-01-03", periods=60, freq="W-FRI"),
        )
        metrics = {
            "dr007": weekly.copy(),
            "margin_balance": weekly * 1000,
            "margin_balance_yoy": weekly * 0.01,
        }
        indices, _, _ = lq.compute_liquidity_indices(metrics)
        self.assertIn("liquidity_index", indices.columns)
        self.assertIn("short_term_index", indices.columns)
        self.assertNotIn("money_index", indices.columns)
        check = indices.dropna(subset=["liquidity_index", "short_term_index"])
        self.assertFalse(check.empty)
        self.assertTrue(
            np.allclose(check["liquidity_index"], 0.37 * check["short_term_index"], atol=1e-9)
        )

    def test_custom_weights_change_index_and_tables(self):
        metrics = make_source_metrics()
        base_indices, _, _ = lq.compute_liquidity_indices(metrics)
        custom = {metric_id: float(spec["weight"]) for metric_id, spec in lq.METRICS.items()}
        custom["dr007"] = 0.30
        custom["bond_10y"] = 0.05
        custom["margin_balance"] = 0.01
        custom["margin_balance_yoy"] = 0.25
        custom["m1_m2_gap"] = 0.05
        custom["m2_yoy"] = 0.20
        custom["psl_balance_yoy"] = 0.05
        custom["social_financing_yoy"] = 0.09
        custom_indices, custom_components, _ = lq.compute_liquidity_indices(
            metrics, weights=custom
        )
        check = custom_indices.dropna()
        # 自定义权重下，组权重 = 组内自定义权重之和（本例短期 0.56、信用货币长期利率与增速 0.44），组合式仍成立
        rebuilt = 0.56 * check["short_term_index"] + 0.44 * check["money_index"]
        self.assertTrue(np.allclose(rebuilt, check["liquidity_index"], atol=1e-6))
        # 指数数值确实随权重变化
        self.assertFalse(
            np.allclose(
                base_indices["liquidity_index"].dropna(),
                custom_indices["liquidity_index"].dropna(),
            )
        )
        # 成分表权重列反映自定义权重（无数据行同样生效）
        dr_row = custom_components[custom_components["metric"].eq("dr007")].iloc[0]
        self.assertEqual(dr_row["权重"], "30%")
        sf_row = custom_components[custom_components["metric"].eq("social_financing_yoy")].iloc[0]
        self.assertEqual(sf_row["权重"], "9%")
        # 权重缺省（None）时回退默认
        fallback = lq.effective_weight("dr007", {"dr007": None})
        self.assertAlmostEqual(fallback, float(lq.METRICS["dr007"]["weight"]))

    def test_empty_metrics_returns_empty_frame(self):
        indices, components, notes = lq.compute_liquidity_indices({})
        self.assertTrue(indices.empty)
        self.assertEqual(len(components), len(lq.METRICS))
        self.assertTrue(notes)

    def test_summarize_index_trend(self):
        index = pd.date_range("2026-08-07", periods=6, freq="W-FRI")
        series = pd.Series([0.0, 0.1, 0.2, 0.3, 0.4, 0.6], index=index)
        summary = lq.summarize_index(series)
        self.assertEqual(summary["trend"], "较上期明显宽松化")
        self.assertTrue(np.isclose(summary["change"], 0.2))


class SocialFinancingParseTests(unittest.TestCase):
    """央行《社会融资规模存量统计表》解析。"""

    HTML = (
        "<table><tr><td>项目</td><td>&nbsp;</td><td>Items</td>"
        "<td>存量</td><td>增速（%）</td><td>存量</td><td>增速（%）</td></tr>"
        "<tr><td>社会融资规模存量</td><td>&nbsp;</td><td>AFRE(stock)</td>"
        "<td>449.11 </td><td>8.2 </td><td>451.40 </td><td>8.2 </td>"
        "<td></td><td></td></tr>"
        "<tr><td>人民币贷款</td><td>&nbsp;</td><td>RMB loans</td>"
        "<td>273.30 </td><td>6.1 </td><td>274.15 </td><td>6.1 </td></tr></table>"
    )

    def test_parse_keeps_only_stats_and_skips_unpublished_months(self):
        pairs = ls.parse_afre_stock_table(self.HTML)
        self.assertEqual(pairs, [(449.11, 8.2), (451.40, 8.2)])

    def test_parse_returns_empty_when_row_missing(self):
        self.assertEqual(ls.parse_afre_stock_table("<table></table>"), [])

    def test_decode_best_handles_both_encodings(self):
        text = "中国人民银行统计数据社会融资规模"
        self.assertEqual(ls._decode_best(text.encode("gb18030")), text)
        self.assertEqual(ls._decode_best(text.encode("utf-8")), text)


class FiscalVatSourceTests(unittest.TestCase):
    """财政部《财政收支情况》国内增值税累计同比解析。"""

    def test_period_titles_map_to_month_end(self):
        cases = {
            "2026年1-10月财政收支情况": "2026-10-31",
            "2026年1—2月财政收支情况": "2026-02-28",
            "2026年前三季度财政收支情况": "2026-09-30",
            "2026年上半年财政收支情况": "2026-06-30",
            "2026年一季度财政收支情况": "2026-03-31",
            "2026年1-12月财政收支情况": "2026-12-31",
            "2025年财政收支情况": "2025-12-31",
            "2026年7月财政收支情况": "2026-07-31",
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(ls.parse_mof_fiscal_period(title), pd.Timestamp(expected))

    def test_parse_fiscal_vat_yoy_handles_growth_decline_and_flat(self):
        growth = "<p>1.国内增值税15838亿元，同比增长4.7%。</p>"
        decline = "<p>1.国内增值税15838亿元，同比下降4.7%。</p>"
        flat = "<p>1.国内增值税15838亿元，同比持平。</p>"
        decoy = "<p>5.进口货物增值税、消费税16988亿元，同比增长13.2%。</p>"
        self.assertAlmostEqual(ls.parse_fiscal_vat_yoy(growth), 4.7)
        self.assertAlmostEqual(ls.parse_fiscal_vat_yoy(decline), -4.7)
        self.assertEqual(ls.parse_fiscal_vat_yoy(flat), 0.0)
        self.assertIsNone(ls.parse_fiscal_vat_yoy(decoy))

    def test_parse_fiscal_vat_observation_reads_amount_and_yoy(self):
        cases = [
            ("<p>1.国内增值税15838亿元，同比增长4.7%。</p>", 15838.0, 4.7),
            ("<p>1.国内增值税1,234.5亿元，同比下降1.2%。</p>", 1234.5, -1.2),
            ("<p>1.国内增值税15838亿元，同比持平。</p>", 15838.0, 0.0),
        ]
        for html, amount, yoy in cases:
            with self.subTest(html=html):
                parsed = ls.parse_fiscal_vat_observation(html)
                self.assertAlmostEqual(parsed["amount_yi"], amount)
                self.assertAlmostEqual(parsed["yoy"], yoy)
        decoy = "<p>5.进口货物增值税、消费税16988亿元，同比增长13.2%。</p>"
        self.assertIsNone(ls.parse_fiscal_vat_observation(decoy)["amount_yi"])

    def test_parse_fiscal_tax_observation_reads_all_six_items(self):
        html = (
            "<p>1.国内增值税61996亿元，同比增长5.3%。"
            "2.国内消费税13917亿元，同比下降3.3%。"
            "3.企业所得税41480亿元，同比增长5.9%。"
            "4.个人所得税16428亿元，同比增长22.9%。"
            "9.印花税4712亿元，同比增长24.6%。其中，证券交易印花税2511亿元，同比增长54.1%。"
            "11.契税3102亿元，同比下降14.9%。</p>"
        )
        expected = {
            "fiscal_vat_yoy": (61996.0, 5.3),
            "fiscal_consumption_tax_yoy": (13917.0, -3.3),
            "fiscal_cit_yoy": (41480.0, 5.9),
            "fiscal_iit_yoy": (16428.0, 22.9),
            "fiscal_stock_stamp_duty_yoy": (2511.0, 54.1),
            "fiscal_deed_tax_yoy": (3102.0, -14.9),
        }
        for metric_id, (amount, yoy) in expected.items():
            with self.subTest(metric_id=metric_id):
                parsed = ls.parse_fiscal_tax_observation(html, ls.FISCAL_TAX_SPECS[metric_id])
                self.assertAlmostEqual(parsed["amount_yi"], amount)
                self.assertAlmostEqual(parsed["yoy"], yoy)

    def test_parse_fiscal_tax_observation_handles_spaced_digits(self):
        html = "<p>11.契税 3 1 0 2 亿元， 同比 下降 1 4.9 % 。</p>"
        parsed = ls.parse_fiscal_tax_observation(html, "契税")
        self.assertEqual(parsed, {"amount_yi": 3102.0, "yoy": -14.9})

    def test_parse_mof_fiscal_links_reads_relative_links(self):
        html = """
        <ul>
          <li><a href="202611/t20261119_4004986.htm">2026年1-10月财政收支情况</a></li>
          <li><a href="202610/t20261023_4003380.htm">2026年前三季度财政收支情况</a></li>
          <li><a href="202609/x.pdf">2026年1-8月财政收支情况</a></li>
          <li><a href="foo.htm">2025年全国政府采购简要情况</a></li>
        </ul>
        """
        links = ls.parse_mof_fiscal_links(html, "https://gks.mof.gov.cn/tongjishuju/index.htm")
        self.assertEqual(
            [row[0] for row in links],
            [pd.Timestamp("2026-09-30"), pd.Timestamp("2026-10-31")],
        )
        self.assertEqual(
            links[1][1], "https://gks.mof.gov.cn/tongjishuju/202611/t20261119_4004986.htm"
        )

    def test_fetch_fiscal_taxes_collects_pages_and_sorts(self):
        first_page = """
        <a href="202611/oct.htm">2026年1-10月财政收支情况</a>
        <a href="202610/sep.htm">2026年前三季度财政收支情况</a>
        """
        second_page = """
        <a href="202603/feb.htm">2026年1-2月财政收支情况</a>
        <a href="202601/dec.htm">2025年财政收支情况</a>
        """

        def article(vat: str) -> str:
            return (
                f"<p>1.国内增值税{vat}亿元，同比增长5.3%。"
                "2.国内消费税13917亿元，同比下降3.3%。"
                "3.企业所得税41480亿元，同比增长5.9%。"
                "4.个人所得税16428亿元，同比增长22.9%。"
                "9.印花税4712亿元，同比增长24.6%。其中，证券交易印花税2511亿元，同比增长54.1%。"
                "11.契税3102亿元，同比下降14.9%。</p>"
            )

        articles = {
            "https://gks.mof.gov.cn/tongjishuju/202611/oct.htm": article("61996"),
            "https://gks.mof.gov.cn/tongjishuju/202610/sep.htm": article("50000"),
            "https://gks.mof.gov.cn/tongjishuju/202603/feb.htm": article("10000"),
            "https://gks.mof.gov.cn/tongjishuju/202601/dec.htm": article("80000"),
        }

        def fake_request(url: str) -> str:
            if url == ls.MOF_FISCAL_INDEX_URL:
                return first_page
            if url == f"{ls.MOF_FISCAL_INDEX_URL}index_1.htm":
                return second_page
            return articles[url]

        with mock.patch.object(ls, "_request_text", side_effect=fake_request), mock.patch.object(
            ls.time, "sleep"
        ):
            frames = ls.fetch_fiscal_taxes(pages=2, years=3)

        self.assertEqual(set(frames), set(ls.FISCAL_TAX_SPECS))
        expected_dates = [
            pd.Timestamp("2025-12-31"),
            pd.Timestamp("2026-02-28"),
            pd.Timestamp("2026-09-30"),
            pd.Timestamp("2026-10-31"),
        ]
        for frame in frames.values():
            self.assertEqual(list(frame["date"]), expected_dates)
        vat = frames["fiscal_vat_yoy"]
        self.assertEqual(list(vat["value"]), [5.3, 5.3, 5.3, 5.3])
        self.assertEqual(list(vat["amount_yi"]), [80000.0, 10000.0, 50000.0, 61996.0])
        self.assertEqual(
            vat.iloc[-1]["source_url"],
            "https://gks.mof.gov.cn/tongjishuju/202611/oct.htm",
        )
        self.assertEqual(frames["fiscal_consumption_tax_yoy"]["value"].iloc[-1], -3.3)
        self.assertEqual(frames["fiscal_cit_yoy"]["value"].iloc[-1], 5.9)
        self.assertEqual(frames["fiscal_iit_yoy"]["value"].iloc[-1], 22.9)
        self.assertEqual(frames["fiscal_stock_stamp_duty_yoy"]["value"].iloc[-1], 54.1)
        self.assertEqual(frames["fiscal_deed_tax_yoy"]["value"].iloc[-1], -14.9)


class MoneySupplyTests(unittest.TestCase):
    @mock.patch.object(ls, "_request_json")
    def test_fetch_money_supply_includes_m2_balance(self, request_json):
        request_json.return_value = {
            "result": {
                "data": [
                    {
                        "REPORT_DATE": "2026-10-01 00:00:00",
                        "BASIC_CURRENCY": 3590550.61,
                        "BASIC_CURRENCY_SAME": 7.1,
                        "CURRENCY_SAME": 4.4,
                    }
                ]
            }
        }
        frame = ls.fetch_money_supply()
        self.assertEqual(list(frame["date"]), [pd.Timestamp("2026-10-31")])
        self.assertEqual(frame.iloc[0]["m2_balance"], 3590550.61)
        self.assertEqual(frame.iloc[0]["m2_yoy"], 7.1)
        self.assertEqual(frame.iloc[0]["m1_yoy"], 4.4)
        columns = request_json.call_args.kwargs["params"]["columns"]
        self.assertIn("BASIC_CURRENCY", columns)

    def test_m2_balance_is_raw_observation_only(self):
        self.assertIn("m2_balance", ls.SOURCE_REGISTRY)
        self.assertEqual(ls.METRIC_LABELS["m2_balance"], "M2余额")
        self.assertNotIn("m2_balance", lq.METRICS)

    def test_app_combines_balance_yoy_charts_and_wechat_reuses_them(self):
        app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
            encoding="utf-8"
        )
        order_block = app_source.split("METRIC_CHART_ORDER", 1)[1].split(")", 1)[0]
        raw_block = app_source.split("liquidity_raw_charts:", 1)[1].split(
            'st.subheader("数据源留存")', 1
        )[0]
        export_block = app_source.split("raw_charts = globals().get", 1)[1].split(
            "# ---- 行业景气/详情 ----", 1
        )[0]
        self.assertNotIn('"margin_balance_yoy"', order_block)
        self.assertNotIn('"psl_balance"', order_block)
        self.assertEqual(raw_block.count("build_liquidity_balance_yoy_chart("), 5)
        self.assertIn('chart_label = "两融余额与同比"', raw_block)
        self.assertIn('chart_label = "M2余额与同比增速"', raw_block)
        self.assertIn('chart_label = "PSL余额与同比"', raw_block)
        self.assertIn('chart_label = "社会融资规模存量与同比"', raw_block)
        self.assertIn('balance_name="GDP 平减指数（链式定基）"', raw_block)
        self.assertIn('yoy_name="GDP 平减指数同比"', raw_block)
        self.assertIn(
            'if metric_id == "social_financing_yoy" and social_financing_combined:',
            raw_block,
        )
        self.assertIn('balance_unit="亿元"', raw_block)
        self.assertIn("for label, chart in raw_charts", export_block)
        self.assertIn("prepare_chart(chart, width=900)", export_block)
        self.assertNotIn('if label != METRIC_LABELS["psl_balance_yoy"]', export_block)


class FiscalTaxMetadataTests(unittest.TestCase):
    """六税种只在国税数据页展示，保留共享缓存且不进入指数权重。"""

    def test_registered_as_raw_observation_only(self):
        self.assertEqual(ls.DEFAULT_FISCAL_TAX_YEARS, 5)
        self.assertGreaterEqual(ls.DEFAULT_MOF_FISCAL_PAGES, 7)
        self.assertEqual(len(ls.FISCAL_TAX_SPECS), 6)
        expected_labels = [
            "国内增值税累计同比",
            "企业所得税累计同比",
            "国内消费税累计同比",
            "个人所得税累计同比",
            "证券交易印花税累计同比",
            "契税累计同比",
        ]
        self.assertEqual(
            [ls.METRIC_LABELS[metric_id] for metric_id in ls.FISCAL_TAX_METRICS],
            expected_labels,
        )
        self.assertEqual(
            ls.FISCAL_TAX_METRICS[:3],
            ("fiscal_vat_yoy", "fiscal_cit_yoy", "fiscal_consumption_tax_yoy"),
        )
        for metric_id, tax_name in ls.FISCAL_TAX_SPECS.items():
            with self.subTest(metric_id=metric_id):
                self.assertIn(metric_id, ls.SOURCE_REGISTRY)
                self.assertEqual(
                    ls.SOURCE_REGISTRY[metric_id]["provider"],
                    f"财政部《财政收支情况》·{tax_name}",
                )
                self.assertEqual(ls.SOURCE_REGISTRY[metric_id]["release_day"], "20")
                self.assertNotIn(metric_id, lq.METRICS)

    def test_app_shows_taxes_only_in_tax_tab(self):
        app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
        tabs_block = app_source.split(") = st.tabs(", 1)[1].split(")", 1)[0]
        customs_block = app_source.split("with customs_tab:", 1)[1].split("\nwith tax_tab:", 1)[0]
        tax_block = app_source.split("with tax_tab:", 1)[1].split("\nwith liquidity_tab:", 1)[0]
        order_block = app_source.split("METRIC_CHART_ORDER", 1)[1].split(")", 1)[0]
        axis_block = app_source.split("YEAR_MONTH_AXIS_METRICS", 1)[1][:200]
        notes_block = app_source.split("METRIC_CHART_NOTES", 1)[1].split("\n}\n", 1)[0]

        self.assertIn('"国税数据"', tabs_block)
        for metric_id in ls.FISCAL_TAX_METRICS:
            self.assertNotIn(metric_id, customs_block)
            self.assertIn(f'"{metric_id}":', notes_block)
            self.assertNotIn(f'"{metric_id}"', order_block)
            self.assertNotIn(f'"{metric_id}"', axis_block)
        self.assertIn("fetch_fiscal_taxes()", tax_block)
        self.assertIn("enumerate(FISCAL_TAX_METRICS)", tax_block)
        self.assertIn("amount_yi", tax_block)
        self.assertIn("_build_fiscal_tax_chart(frame, tax_name)", tax_block)
        self.assertIn("def _build_fiscal_tax_chart", app_source)
        self.assertIn("alt.layer(bars, line)", app_source)
        self.assertNotIn("最近 12 个月", tax_block)
        self.assertNotIn("vat_amount_yi", tax_block)
        self.assertIn("扣除留抵退税因素", notes_block)
        self.assertIn("大白话", notes_block)
        self.assertIn("并不代表企业当期经营活动变差", notes_block)

    def test_wechat_export_includes_first_three_tax_charts(self):
        app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
        export_block = app_source.split("def _export_wechat_content", 1)[1]
        self.assertIn('"title": "国税数据"', export_block)
        self.assertIn("FISCAL_TAX_METRICS[:3]", export_block)
        self.assertIn("_build_fiscal_tax_chart(", export_block)
        self.assertIn("prepare_chart(tax_export_chart, width=900)", export_block)


class CacheTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self._original_dir = ls.LIQUIDITY_DATA_DIR
        ls.LIQUIDITY_DATA_DIR = Path(self._tmp.name)

    def tearDown(self):
        ls.LIQUIDITY_DATA_DIR = self._original_dir
        self._tmp.cleanup()

    def test_save_and_load_roundtrip(self):
        frame = pd.DataFrame(
            {
                "date": pd.to_datetime(["2026-10-30", "2026-10-31"]),
                "value": [1.38, 1.40],
                "source_url": ["x"] * 2,
            }
        )
        count = ls.save_metric("dr007", frame, retrieved_at="2026-11-04")
        self.assertEqual(count, 2)
        loaded = ls.load_cached_metric("dr007")
        self.assertEqual(len(loaded), 2)
        self.assertTrue((loaded["retrieved_at"] == "2026-11-04").all())

    def test_save_merges_and_keeps_newest(self):
        first = pd.DataFrame(
            {"date": pd.to_datetime(["2026-10-30"]), "value": [1.38], "source_url": ["x"]}
        )
        ls.save_metric("dr007", first, retrieved_at="2026-11-01")
        second = pd.DataFrame(
            {"date": pd.to_datetime(["2026-10-30"]), "value": [1.40], "source_url": ["y"]}
        )
        ls.save_metric("dr007", second, retrieved_at="2026-11-04")
        loaded = ls.load_cached_metric("dr007")
        self.assertEqual(len(loaded), 1)
        self.assertAlmostEqual(loaded["value"].iloc[0], 1.40)
        self.assertEqual(loaded["retrieved_at"].iloc[0], "2026-11-04")

    def test_fiscal_tax_cache_roundtrip(self):
        frame = pd.DataFrame(
            {
                "date": pd.to_datetime(["2026-09-30", "2026-10-31"]),
                "value": [4.1, 5.3],
                "amount_yi": [50000.0, 61996.0],
                "source_url": [
                    "https://gks.mof.gov.cn/tongjishuju/202610/t20261023_4003380.htm",
                    "https://gks.mof.gov.cn/tongjishuju/202611/t20261119_4004986.htm",
                ],
            }
        )
        count = ls.save_metric("fiscal_vat_yoy", frame, retrieved_at="2026-11-21")
        self.assertEqual(count, 2)
        loaded = ls.load_cached_metric("fiscal_vat_yoy")
        self.assertEqual(list(loaded["value"]), [4.1, 5.3])
        self.assertEqual(list(loaded["amount_yi"]), [50000.0, 61996.0])
        self.assertTrue((loaded["retrieved_at"] == "2026-11-21").all())


class PslSourceTests(unittest.TestCase):
    def test_parse_psl_tool_page_reads_injection_withdrawal_and_net(self):
        html = (
            "<table><tr><td>中央银行贷款</td><td>抵押补充贷款（PSL）</td>"
            "<td>1168</td><td>123</td><td>1045</td></tr></table>"
        )
        parsed = ls.parse_psl_tool_page(html, 2026, 11, "https://example.com/2026-11")
        self.assertEqual(parsed["date"], pd.Timestamp("2026-11-30"))
        self.assertEqual(parsed["value"], 1045.0)
        self.assertEqual(parsed["injection"], 1168.0)
        self.assertEqual(parsed["withdrawal"], 123.0)

    def test_parse_psl_work_page_reads_official_balance_and_repayment(self):
        html = (
            "<p>2025年3月，国家开发银行、中国进出口银行、中国农业发展银行"
            "净归还抵押补充贷款2000亿元。期末抵押补充贷款余额为20639亿元。</p>"
        )
        parsed = ls.parse_psl_work_page(html, 2025, 3, "https://example.com/2025-03")
        self.assertEqual(parsed["date"], pd.Timestamp("2025-03-31"))
        self.assertEqual(parsed["value"], 20639.0)
        self.assertEqual(parsed["net"], -2000.0)
        self.assertEqual(parsed["balance_type"], "官方")

    def test_parse_psl_work_page_reads_older_increase_wording_with_spaces(self):
        html = (
            "<p>2018 年 7 月，人民银行对三家银行净增加抵押补充贷款共 303 亿元，"
            "7 月末抵押补充贷款余额为 32155 亿元。</p>"
        )
        parsed = ls.parse_psl_work_page(html, 2018, 7, "https://example.com/2018-07")
        self.assertEqual(parsed["value"], 32155.0)
        self.assertEqual(parsed["net"], 303.0)

    def test_parse_psl_work_page_handles_spaced_decimal(self):
        html = (
            "<p>2016年5月，人民银行净增加抵押补充贷款共1088亿元，"
            "5月末抵押补充贷款余额为14999 .89亿元。</p>"
        )
        parsed = ls.parse_psl_work_page(html, 2016, 5, "https://example.com/2016-05")
        self.assertEqual(parsed["value"], 14999.89)
        self.assertEqual(parsed["net"], 1088.0)

    def test_fill_psl_net_from_balance_when_announcement_has_no_net(self):
        records = [
            {"date": pd.Timestamp("2024-01-31"), "value": 100.0, "net": 0.0},
            {"date": pd.Timestamp("2024-02-29"), "value": 130.0},
        ]
        filled = ls.fill_psl_net_from_balance(records)
        self.assertEqual(filled[1]["net"], 30.0)

    def test_parse_psl_work_page_handles_flat_balance(self):
        html = "<p>2025年4月，抵押补充贷款余额与上月持平，为20639亿元。</p>"
        parsed = ls.parse_psl_work_page(html, 2025, 4, "https://example.com/2025-04")
        self.assertEqual(parsed["value"], 20639.0)
        self.assertTrue(pd.isna(parsed["net"]))

    def test_pagination_next_ignores_navigation_placeholders(self):
        html = (
            '<a tagname="[HOMEPAGE]">首页</a>'
            '<a tagname="/x/42cabc95-1.html">上一页</a>'
            '<a tagname="/x/42cabc95-3.html">下一页</a>'
        )
        next_url = ls._pagination_next("https://www.pbc.gov.cn/x/index.html", html)
        self.assertEqual(next_url, "https://www.pbc.gov.cn/x/42cabc95-3.html")

    def test_psl_raw_series_not_in_metrics_and_yoy_participates(self):
        self.assertIn("psl_net", ls.SOURCE_REGISTRY)
        self.assertIn("psl_balance", ls.SOURCE_REGISTRY)
        self.assertNotIn("psl_net", lq.METRICS)
        self.assertNotIn("psl_balance", lq.METRICS)
        spec = lq.METRICS["psl_balance_yoy"]
        self.assertEqual(spec["group"], "money")
        self.assertEqual(spec["frequency"], "monthly")
        self.assertEqual(spec["direction"], 1)
        self.assertAlmostEqual(float(spec["weight"]), 0.10)


if __name__ == "__main__":
    unittest.main()
