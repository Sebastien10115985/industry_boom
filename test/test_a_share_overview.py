# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""A股总换手率取数与缓存的单元测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

import a_share_overview as ao


class AShareOverviewTests(unittest.TestCase):
    def test_fetch_computes_turnover(self):
        sse = pd.DataFrame(
            {
                "单日情况": ["市价总值", "成交金额"],
                "股票": [529411.2, 6759.46],
            }
        )
        szse = pd.DataFrame(
            {
                "证券类别": ["股票", "主板A股"],
                "数量": [2941, 1493],
                "成交金额": [4.92746e11, 3.0e11],
                "总市值": [2.5837665e13, 1.5e13],
                "流通市值": [2.2e13, 1.3e13],
            }
        )
        with (
            mock.patch("akshare.stock_sse_deal_daily", return_value=sse),
            mock.patch("akshare.stock_szse_summary", return_value=szse),
        ):
            frame = ao.fetch_a_share_turnover()

        self.assertEqual(len(frame), 1)
        amount = 6759.46 + 4927.46
        cap = 529411.2 + 258376.65
        self.assertAlmostEqual(float(frame["amount_yi"].iloc[0]), amount, places=1)
        self.assertAlmostEqual(float(frame["market_cap_yi"].iloc[0]), cap, places=1)
        self.assertAlmostEqual(
            float(frame["turnover_rate"].iloc[0]), amount / cap * 100, places=3
        )

    def test_cache_roundtrip(self):
        frame = pd.DataFrame(
            [
                {
                    "date": "2026-12-21",
                    "amount_yi": 11686.92,
                    "market_cap_yi": 787787.85,
                    "turnover_rate": 1.4835,
                    "retrieved_at": "2026-12-21",
                }
            ],
            columns=ao.COLUMNS,
        )
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "turnover.csv"
            with mock.patch.object(ao, "DEFAULT_CACHE_PATH", cache):
                ao.save_turnover(frame)
                loaded = ao.load_cached_turnover()
            self.assertEqual(len(loaded), 1)
            self.assertAlmostEqual(float(loaded["turnover_rate"].iloc[0]), 1.4835)

    def test_load_empty_when_no_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "missing.csv"
            with mock.patch.object(ao, "DEFAULT_CACHE_PATH", cache):
                loaded = ao.load_cached_turnover()
        self.assertTrue(loaded.empty)
        self.assertEqual(list(loaded.columns), ao.COLUMNS)

    def test_fetch_history_computes_daily_turnover(self):
        monthly = pd.DataFrame(
            {
                "数据日期": ["2026年11月份", "2026年12月份"],
                "市价总值-上海": [644901.06, None],
                "市价总值-深圳": [371225.18, None],
                "成交金额-上海": [163151.14, None],
                "成交金额-深圳": [185486.82, None],
            }
        )
        sse = pd.DataFrame(
            {"date": pd.bdate_range("2026-11-02", periods=21).astype(str)}
        )
        with (
            mock.patch("akshare.macro_china_stock_market_cap", return_value=monthly),
            mock.patch("akshare.stock_zh_index_daily", return_value=sse),
        ):
            frame = ao.fetch_a_share_turnover_history(start_year=2014)

        self.assertEqual(len(frame), 1)  # 12 月为 NaN 被丢弃，仅保留 11 月
        self.assertEqual(frame["date"].iloc[0], "2026-11-30")
        amount = 163151.14 + 185486.82
        cap = 644901.06 + 371225.18
        expected = (amount / 21) / cap * 100
        self.assertAlmostEqual(float(frame["turnover_rate"].iloc[0]), expected, places=3)

    def test_history_cache_roundtrip(self):
        frame = pd.DataFrame(
            [
                {
                    "date": "2026-11-30",
                    "turnover_rate": 1.6338,
                    "monthly_amount_yi": 348637.96,
                    "market_cap_yi": 1016126.24,
                }
            ],
            columns=ao.HISTORY_COLUMNS,
        )
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "history.csv"
            with mock.patch.object(ao, "HISTORY_CACHE_PATH", cache):
                ao.save_turnover_history(frame)
                loaded = ao.load_cached_turnover_history()
            self.assertEqual(len(loaded), 1)
            self.assertAlmostEqual(float(loaded["turnover_rate"].iloc[0]), 1.6338)

    def test_fetch_daily_amount_sums_both_markets(self):
        def em(symbol):
            if symbol == "sh000001":
                return pd.DataFrame(
                    {"date": ["2026-12-18", "2026-12-21"], "amount": [6.0e11, 6.16e11]}
                )
            return pd.DataFrame(
                {"date": ["2026-12-18", "2026-12-21"], "amount": [5.0e11, 5.5e11]}
            )

        with mock.patch("akshare.stock_zh_index_daily_em", side_effect=em):
            frame = ao.fetch_a_share_daily_amount(years=1)

        self.assertEqual(list(frame["date"]), ["2026-12-18", "2026-12-21"])
        self.assertAlmostEqual(float(frame["amount_yi"].iloc[0]), (6.0e11 + 5.0e11) / 1e8, places=2)
        self.assertAlmostEqual(float(frame["amount_yi"].iloc[1]), (6.16e11 + 5.5e11) / 1e8, places=2)


if __name__ == "__main__":
    unittest.main()
