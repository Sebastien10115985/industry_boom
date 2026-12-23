# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
import unittest
from pathlib import Path

import pandas as pd

import deflation
import deflation_sources as ds
from liquidity_sources import SOURCE_REGISTRY


def _monthly(values: dict[str, float]) -> pd.Series:
    index = pd.to_datetime(list(values))
    return pd.Series(list(values.values()), index=index, dtype="float64")


class DeflationConfigTests(unittest.TestCase):
    def test_weights_sum_to_one(self):
        total = sum(float(spec["weight"]) for spec in deflation.DEFLATION_METRICS.values())
        self.assertAlmostEqual(total, 1.0, places=9)

    def test_group_weights_match_design(self):
        expected = {"price": 0.40, "credit": 0.25, "demand": 0.20, "rates": 0.15}
        for group, weight in expected.items():
            actual = sum(
                float(spec["weight"])
                for spec in deflation.DEFLATION_METRICS.values()
                if spec["group"] == group
            )
            self.assertAlmostEqual(actual, weight, places=9)

    def test_directions(self):
        specs = deflation.DEFLATION_METRICS
        self.assertEqual(specs["ppi_yoy"]["direction"], -1)
        self.assertEqual(specs["urban_unemployment_rate"]["direction"], 1)
        self.assertEqual(specs["real_rate"]["direction"], 1)
        self.assertEqual(specs["bond_30y"]["direction"], -1)
        self.assertEqual(specs["m1_m2_gap"]["direction"], -1)

    def test_quarterly_metrics_have_quarterly_frequency(self):
        specs = deflation.DEFLATION_METRICS
        self.assertEqual(specs["gdp_deflator"]["frequency"], "quarterly")
        self.assertEqual(specs["capacity_utilization"]["frequency"], "quarterly")

    def test_quarterly_effective_day_and_window(self):
        series = pd.Series([78.0], index=pd.DatetimeIndex(["2026-06-30"]))
        prepared = deflation.prepare_deflation_series("capacity_utilization", series)
        self.assertEqual(prepared.index[0].month, 7)
        self.assertEqual(prepared.index[0].day, 15)
        self.assertEqual(deflation.ZSCORE_WINDOW_QUARTERS, 12)
        self.assertEqual(deflation.ZSCORE_MIN_QUARTERS, 6)

    def test_sources_registered(self):
        ds.register_sources()
        for metric_id in ds.DEFLATION_SOURCES:
            self.assertIn(metric_id, SOURCE_REGISTRY)


class ParseTests(unittest.TestCase):
    def test_cpi_frame_sorted_with_yoy_field(self):
        rows = [
            ("2026-10-01", 0.7),
            ("2026-11-01", 0.6),
            ("2026-09-01", 0.9),
        ]
        from deflation_sources import _monthly_frame

        frame = _monthly_frame(rows, "http://example.com")
        self.assertEqual(list(frame["value"]), [0.9, 0.7, 0.6])
        self.assertEqual(str(frame["date"].iloc[-1])[:10], "2026-11-30")

    def test_row_value_picks_nth_numeric(self):
        rows = [["其中：不包括食品和能源", "-0.1", "0.8", "1.0"]]
        self.assertAlmostEqual(ds._row_value(rows, "不包括食品和能源", 1), -0.1)
        self.assertAlmostEqual(ds._row_value(rows, "不包括食品和能源", 2), 0.8)

    def test_article_stat_month_handles_quarters_and_year_boundary(self):
        from unittest import mock

        cases = {
            "https://www.stats.gov.cn/sj/zxfb/202604/t1.html": (
                "<title>一季度国民经济运行总体平稳</title>",
                "2026-03",
            ),
            "https://www.stats.gov.cn/sj/zxfb/202607/t2.html": (
                "<title>上半年国民经济运行总体平稳</title>",
                "2026-06",
            ),
            "https://www.stats.gov.cn/sj/zxfb/202610/t3.html": (
                "<title>前三季度国民经济运行总体平稳</title>",
                "2026-09",
            ),
            "https://www.stats.gov.cn/sj/zxfb/202701/t4.html": (
                "<title>12月份国民经济运行总体平稳</title>",
                "2026-12",
            ),
        }
        with mock.patch.object(
            ds, "_request_text", side_effect=lambda url: cases[url][0]
        ):
            for url, (_, expected) in cases.items():
                with self.subTest(url=url):
                    self.assertEqual(ds._article_stat_month(url), expected)

    def test_parse_pmi_ex_factory(self):
        html = """
        <table>
        <tr><td>单位：%</td></tr>
        <tr><td></td><td>PMI</td></tr>
        <tr><td>生产</td><td>新订单</td></tr>
        <tr><td>2026年10月</td><td>49.3</td></tr>
        <tr><td>2026年11月</td><td>49.4</td></tr>
        <tr><td></td><td>新出口 订单</td><td>进口</td><td>采购量</td>
            <td>主要原材料 购进价格</td><td>出厂 价格</td><td>产成品 库存</td></tr>
        <tr><td>2026年10月</td><td>48.7</td><td>47.0</td><td>48.9</td><td>56.8</td><td>51.7</td><td>47.5</td></tr>
        <tr><td>2026年11月</td><td>48.9</td><td>46.8</td><td>48.5</td><td>49.5</td><td>46.3</td><td>48.9</td></tr>
        </table>
        """
        frame = ds._parse_pmi_ex_factory_from_html(html, "http://example.com")
        self.assertEqual(len(frame), 2)
        self.assertAlmostEqual(float(frame["value"].iloc[-1]), 46.3)

    def test_gdp_deflator_from_eastmoney(self):
        self.assertTrue(hasattr(ds, "fetch_gdp_deflator"))

    def test_capacity_history_supports_nbs_alias_and_official_fallback(self):
        from unittest import mock

        history_urls = tuple(
            f"https://www.stats.gov.cn/sj/zxfb/202407/history_{index}.html"
            for index in range(3)
        )
        history_values = {
            history_urls[0]: ("2024-06-30", 74.9),
            history_urls[1]: ("2024-09-30", 75.1),
            history_urls[2]: ("2024-12-31", 76.2),
        }
        quarters = ("二", "三", "四")
        html_by_url = {
            url: f"<title>2024年{quarter}季度全国规模以上工业产能利用率</title>"
            for url, quarter in zip(history_urls, quarters)
        }
        rows_by_url = {
            history_urls[0]: [],
            history_urls[1]: [["规模以上工业", "75.1"]],
            history_urls[2]: [["工业：", "76.2"]],
        }
        with (
            mock.patch.object(
                ds,
                "_nbs_datastream",
                return_value=pd.DataFrame(columns=["date", "value", "source_url"]),
            ),
            mock.patch.object(ds, "CAPACITY_UTILIZATION_HISTORY_URLS", history_urls),
            mock.patch.object(ds, "CAPACITY_UTILIZATION_HISTORY_VALUES", history_values),
            mock.patch.object(ds, "_nbs_release_links") as release_links,
            mock.patch.object(ds, "_request_text", side_effect=html_by_url.__getitem__),
            mock.patch.object(ds, "_table_rows", side_effect=rows_by_url.__getitem__),
        ):
            frame = ds.fetch_capacity_utilization(full_history=True)

        release_links.assert_not_called()
        self.assertEqual(
            list(frame["date"]),
            list(pd.to_datetime(["2024-06-30", "2024-09-30", "2024-12-31"])),
        )
        self.assertEqual(list(frame["value"]), [74.9, 75.1, 76.2])

    def test_nbs_datastream_parses_values_and_filters_pre_2015(self):
        from unittest import mock

        response = mock.Mock()
        response.json.return_value = {
            "data": [
                {
                    "code": "201412SS",
                    "values": [{"_id": "indicator", "value": "99.0"}],
                },
                {
                    "code": "201501SS",
                    "values": [
                        {"_id": "indicator", "value": "49.1"},
                        {"_id": "other", "value": "50.0"},
                    ],
                },
                {"code": "201502SS", "values": [{"_id": "indicator", "value": ""}]},
                {
                    "code": "201503SS",
                    "values": [{"_id": "indicator", "value": "50.2"}],
                },
            ]
        }
        with mock.patch.object(ds.requests, "post", return_value=response) as post:
            frame = ds._nbs_datastream(
                catalog_id="catalog",
                root_id="root",
                indicator_id="indicator",
                period_code="SS",
                source_url="source",
            )

        self.assertEqual(
            list(frame["date"]), list(pd.to_datetime(["2015-03-31", "2015-09-30"]))
        )
        self.assertEqual(list(frame["value"]), [49.1, 50.2])
        self.assertTrue(post.call_args.kwargs["json"]["dts"][0].startswith("201501SS-"))
        response.raise_for_status.assert_called_once_with()

    def test_history_fetchers_use_official_indicator_ids(self):
        from unittest import mock

        expected = pd.DataFrame(columns=["date", "value", "source_url"])
        with mock.patch.object(ds, "_nbs_datastream", return_value=expected) as stream:
            self.assertIs(ds.fetch_urban_unemployment_rate(), expected)
            self.assertIs(ds.fetch_pmi_ex_factory_price(), expected)
            self.assertIs(ds.fetch_capacity_utilization(), expected)

        self.assertEqual(
            [call.kwargs["indicator_id"] for call in stream.call_args_list],
            [
                "3888eac6062945a79c8a27e5f13d4953",
                "105a73cd48cc47d4a914ebccdedf24ec",
                "57ae79552303418087eee8f4f35b4368",
            ],
        )
        self.assertEqual(
            [call.kwargs["period_code"] for call in stream.call_args_list],
            ["MM", "MM", "SS"],
        )


class RealRateTests(unittest.TestCase):
    def test_derive_real_rate(self):
        bond = _monthly({"2026-09-30": 1.8, "2026-10-31": 1.7, "2026-11-30": 1.6})
        cpi = _monthly({"2026-09-30": 0.9, "2026-10-31": 0.7, "2026-11-30": 0.6})
        rate = deflation.derive_real_rate(bond, cpi)
        self.assertAlmostEqual(float(rate.iloc[-1]), 1.0)
        self.assertAlmostEqual(float(rate.iloc[0]), 0.9)


class ComputeTests(unittest.TestCase):
    @staticmethod
    def _long_series(value: float, *, freq: str = "ME") -> pd.Series:
        index = pd.date_range("2023-01-01", periods=40, freq=freq)
        # 轻微波动 → 滚动标准差非零，Z-score 有效（常数序列按设计应无 Z 值）
        values = [value * (1 + 0.01 * (i % 5 - 2)) for i in range(40)]
        return pd.Series(values, index=index, dtype="float64")

    def test_compute_produces_index_and_components(self):
        def weekly(value: float) -> pd.Series:
            index = pd.date_range("2023-01-01", periods=200, freq="W-FRI")
            values = [value * (1 + 0.01 * (i % 5 - 2)) for i in range(200)]
            return pd.Series(values, index=index, dtype="float64")

        metrics = {
            "ppi_yoy": self._long_series(2.0),
            "cpi_yoy": self._long_series(1.0),
            "core_cpi_yoy": self._long_series(0.8),
            "gdp_deflator": self._long_series(1.0),
            "m1_yoy": self._long_series(3.0),
            "m1_m2_gap": self._long_series(-2.0),
            "social_financing_yoy": self._long_series(8.0),
            "capacity_utilization": self._long_series(73.0),
            "urban_unemployment_rate": self._long_series(5.1),
            "pmi_ex_factory_price": self._long_series(48.0),
            "bond_10y": weekly(1.7),
            "bond_30y": weekly(2.0),
        }
        indices, components, notes = deflation.compute_deflation_indices(metrics)
        self.assertIn("deflation_index", indices.columns)
        self.assertIn("price_index", indices.columns)
        self.assertIn("credit_index", indices.columns)
        self.assertIn("rates_index", indices.columns)
        self.assertEqual(len(components), len(deflation.DEFLATION_METRICS))
        self.assertEqual(list(components.columns)[:4], ["metric", "指标", "分组", "方向"])

    def test_empty_metrics_returns_empty(self):
        indices, components, notes = deflation.compute_deflation_indices({})
        self.assertTrue(indices.empty)
        self.assertEqual(len(components), len(deflation.DEFLATION_METRICS))
        self.assertTrue(notes)

    def test_component_table_shows_original_value(self):
        # 负向指标（PPI direction=-1）同向化取负，成分表「最新值」应还原为原始值
        prepared = -pd.Series([3.9, 3.8], index=pd.to_datetime(["2026-07-31", "2026-08-31"]))
        table = deflation.build_deflation_component_table(
            {}, {"ppi_yoy": pd.Series(dtype="float64")}, {"ppi_yoy": prepared}
        )
        row = table[table["metric"].eq("ppi_yoy")].iloc[0]
        self.assertEqual(row["最新值"], "3.80")

    def test_total_uses_fixed_group_weights_when_group_missing(self):
        # 仅利率组（周频）有数据时，通缩指数应为 0.15×利率子指数，而非 100% 利率
        weekly = pd.Series(
            [1.7 + 0.01 * (i % 5) for i in range(80)],
            index=pd.date_range("2025-01-03", periods=80, freq="W-FRI"),
        )
        indices, _, _ = deflation.compute_deflation_indices(
            {"bond_10y": weekly.copy(), "bond_30y": weekly.copy()}
        )
        self.assertIn("deflation_index", indices.columns)
        self.assertIn("rates_index", indices.columns)
        check = indices.dropna(subset=["deflation_index", "rates_index"])
        self.assertFalse(check.empty)
        diff = (check["deflation_index"] - 0.15 * check["rates_index"]).abs()
        self.assertLess(float(diff.max()), 1e-9)


class DeflationCacheAndLayoutTests(unittest.TestCase):
    def test_real_rate_has_independent_cache_and_registration(self):
        ds.register_sources()
        self.assertEqual(SOURCE_REGISTRY["real_rate"]["mode"], "派生")
        cache = Path(__file__).resolve().parents[1] / "data" / "liquidity" / "real_rate.csv"
        self.assertTrue(cache.exists())

    def test_app_shows_deflation_after_raw_charts(self):
        app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
        self.assertIn("register_deflation_sources()", app_source)
        raw_order = app_source.split("DEFLATION_RAW_METRICS", 1)[1].split(")", 1)[0]
        for metric_id in (
            "cpi_yoy",
            "ppi_yoy",
            "core_cpi_yoy",
            "gdp_deflator",
            "m1_yoy",
            "capacity_utilization",
            "urban_unemployment_rate",
            "pmi_ex_factory_price",
            "bond_30y",
            "real_rate",
        ):
            self.assertIn(f'"{metric_id}"', raw_order)
        raw_pos = app_source.index('st.subheader("原始指标走势")')
        deflation_pos = app_source.index('st.subheader("通缩指数")')
        self.assertLess(raw_pos, deflation_pos)
        self.assertIn('st.subheader("通缩指数原始指标")', app_source)
        self.assertIn("_build_cpi_comparison_chart(", app_source)
        self.assertIn("_build_capacity_utilization_chart(", app_source)
        self.assertIn("scale=alt.Scale(domain=[60, 90], nice=False)", app_source)
        self.assertIn('average_label = "4 季度均线"', app_source)
        self.assertIn("rolling(window=4, min_periods=4)", app_source)
        self.assertIn('if metric_id == "core_cpi_yoy":\n                    continue', app_source)
        self.assertIn('mark_rule(color="#dc2626", strokeWidth=1)', app_source)
        self.assertIn('mark_text(align="left", dx=6, dy=-5, color="#dc2626"', app_source)
        export_block = app_source.split("raw_charts = globals().get", 1)[1]
        self.assertIn('"原始指标走势"', export_block)
        self.assertNotIn('"title": "通缩指数"', export_block)
        self.assertNotIn('add_image(f"通缩指数原始指标-', export_block)
        self.assertNotIn("build_open_market_chart(", export_block)
        self.assertIn('st.markdown("**其它参考项：公开市场操作**")', app_source)


if __name__ == "__main__":
    unittest.main()
