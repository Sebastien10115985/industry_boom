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

        quarters = ("二", "三", "四")
        html_by_url = {
            url: f"<title>2024年{quarter}季度全国规模以上工业产能利用率</title>"
            for url, quarter in zip(ds.CAPACITY_UTILIZATION_HISTORY_URLS, quarters)
        }
        rows_by_url = {
            ds.CAPACITY_UTILIZATION_HISTORY_URLS[0]: [],
            ds.CAPACITY_UTILIZATION_HISTORY_URLS[1]: [["规模以上工业", "75.1"]],
            ds.CAPACITY_UTILIZATION_HISTORY_URLS[2]: [["工业：", "76.2"]],
        }
        with (
            mock.patch.object(ds, "_nbs_release_links", return_value=[]),
            mock.patch.object(ds, "_request_text", side_effect=html_by_url.__getitem__),
            mock.patch.object(ds, "_table_rows", side_effect=rows_by_url.__getitem__),
        ):
            frame = ds.fetch_capacity_utilization(full_history=True)

        self.assertEqual(
            list(frame["date"]),
            list(pd.to_datetime(["2024-06-30", "2024-09-30", "2024-12-31"])),
        )
        self.assertEqual(list(frame["value"]), [74.9, 75.1, 76.2])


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
        export_block = app_source.split("raw_charts = globals().get", 1)[1]
        self.assertLess(
            export_block.index('"原始指标走势"'), export_block.index('"通缩指数"')
        )
        self.assertIn('"通缩指数原始指标"', export_block)


if __name__ == "__main__":
    unittest.main()
