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


if __name__ == "__main__":
    unittest.main()
