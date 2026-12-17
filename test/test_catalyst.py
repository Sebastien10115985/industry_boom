# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""消息催化页的纯技术模块单元测试。"""

from __future__ import annotations

import json
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

import catalyst


def make_volume_daily(
    closes: list[float], lows: list[float], volumes: list[float]
) -> pd.DataFrame:
    frame = make_daily(closes, lows)
    frame["volume"] = volumes
    return frame.set_index("date")


def make_daily(closes: list[float], lows: list[float] | None = None) -> pd.DataFrame:
    dates = pd.date_range("2026-01-01", periods=len(closes), freq="D")
    lows = lows or [value - 1.0 for value in closes]
    return pd.DataFrame(
        {
            "date": dates,
            "open": closes,
            "high": [value + 1.0 for value in closes],
            "low": lows,
            "close": closes,
            "volume": [1000] * len(closes),
            "hold": [100] * len(closes),
            "settle": closes,
        }
    )


class ScoreTests(unittest.TestCase):
    def test_state_thresholds(self):
        config = catalyst.CatalystConfig()
        self.assertEqual(catalyst.state_of(81.0, config), "DEEP_BULL")
        self.assertEqual(catalyst.state_of(60.0, config), "BULL")
        self.assertEqual(catalyst.state_of(0.0, config), "RANGE")
        self.assertEqual(catalyst.state_of(-60.0, config), "BEAR")
        self.assertEqual(catalyst.state_of(-81.0, config), "DEEP_BEAR")
        self.assertEqual(catalyst.state_of(float("nan"), config), "INSUFFICIENT")

    def test_percentile_maps_to_minus100_to_100(self):
        config = catalyst.CatalystConfig(window=250)
        daily = make_daily(list(range(1, 301)))
        scored = catalyst.compute_score(daily, config)
        self.assertTrue(scored["score"].iloc[:249].isna().all())
        self.assertAlmostEqual(float(scored["score"].iloc[-1]), 100.0, places=6)
        self.assertEqual(scored["state"].iloc[-1], "DEEP_BULL")

    def test_no_new_low_streak(self):
        config = catalyst.CatalystConfig(window=20, no_new_days=5)
        closes = [100.0] * 24 + [111.0, 112.0, 113.0, 114.0, 115.0, 116.0]
        lows = [99.0] * 24 + [101.0, 102.0, 103.0, 104.0, 105.0, 106.0]
        scored = catalyst.compute_score(make_daily(closes, lows), config)
        self.assertGreaterEqual(int(scored["no_new_low_streak"].iloc[-1]), 5)

    def test_failed_high_breakout_keeps_no_new_high_streak(self):
        config = catalyst.CatalystConfig(window=20, no_new_days=5)
        rows = []
        for index in range(30):
            high = 100.0 if index < 25 else 99.0
            rows.append(
                {
                    "date": pd.Timestamp("2026-01-01") + pd.Timedelta(days=index),
                    "open": 98.0,
                    "high": high,
                    "low": 97.0,
                    "close": 98.0,
                    "volume": 1000,
                    "hold": 100,
                    "settle": 98.0,
                }
            )
        rows[-1].update({"high": 105.0, "close": 98.5, "settle": 98.5})
        scored = catalyst.compute_score(pd.DataFrame(rows), config)
        self.assertTrue(bool(scored["failed_high_breakout"].iloc[-1]))
        self.assertGreaterEqual(int(scored["no_new_high_streak"].iloc[-1]), 5)


class AlertTests(unittest.TestCase):
    def test_transition_and_reversal_alerts(self):
        config = catalyst.CatalystConfig()
        scored = pd.DataFrame(
            {
                "date": pd.date_range("2026-01-01", periods=5),
                "state": ["RANGE", "BEAR", "BEAR", "BULL", "BULL"],
                "score": [0.0, -60.0, -62.0, 60.0, 62.0],
                "close": [100.0, 95.0, 90.0, 96.0, 98.0],
                "change_pct": [0.0, -5.0, 5.0, 6.0, 2.0],
                "drawdown_pct": [10.0, 15.0, 20.0, 15.0, 12.0],
                "rally_pct": [10.0, 5.0, 2.0, 8.0, 10.0],
                "no_new_low_streak": [0, 0, 0, 0, 0],
                "no_new_high_streak": [0, 0, 0, 0, 0],
                "failed_high_breakout": [False] * 5,
                "deep_bear_watch": [False] * 5,
                "deep_bull_watch": [False] * 5,
            }
        )
        alerts = catalyst.generate_alerts(scored, "SC0", config)
        kinds = {alert["kind"] for alert in alerts}
        self.assertIn("short_entry", kinds)
        self.assertIn("long_entry", kinds)
        self.assertIn("bull_reversal", kinds)

    def test_failed_breakout_reversal_alert_on_deep_bull_exit(self):
        config = catalyst.CatalystConfig()
        scored = pd.DataFrame(
            {
                "date": pd.date_range("2026-01-01", periods=3),
                "state": ["DEEP_BULL", "DEEP_BULL", "BULL"],
                "score": [85.0, 86.0, 76.0],
                "close": [100.0, 101.0, 99.0],
                "change_pct": [0.0, 1.0, -2.0],
                "drawdown_pct": [30.0, 30.0, 30.0],
                "rally_pct": [40.0, 40.0, 40.0],
                "no_new_low_streak": [0, 0, 0],
                "no_new_high_streak": [5, 6, 7],
                "failed_high_breakout": [False, False, True],
                "deep_bear_watch": [False] * 3,
                "deep_bull_watch": [True] * 3,
            }
        )
        alerts = catalyst.generate_alerts(scored, "SC0", config)
        matches = [item for item in alerts if item["kind"] == "failed_breakout_reversal"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["date"], "2026-01-03")
        self.assertEqual(matches[0]["level"], "REVERSAL")
        self.assertEqual(matches[0]["side"], "SHORT")
        self.assertEqual(matches[0]["streak"], 7)

    def test_append_alerts_deduplicates(self):
        item = {
            "id": "fixed-id",
            "date": "2026-01-02",
            "code": "SC0",
            "kind": "short_entry",
            "side": "SHORT",
            "level": "ENTRY",
            "state": "BEAR",
            "score": -60.0,
            "close": 90.0,
            "change_pct": -3.5,
            "drawdown_pct": 12.0,
            "rally_pct": 0.0,
            "streak": 0,
            "catalyst_confirmed": False,
            "message": "test",
            "created_at": "2026-01-02T00:00:00+00:00",
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "alerts.json"
            catalyst.append_alerts([item], path, keep=10)
            catalyst.append_alerts([dict(item)], path, keep=10)
            self.assertEqual(len(catalyst.load_alerts(path)), 1)

    def test_append_alerts_keeps_recent_per_code(self):
        def alert(alert_id: str, code: str, day: str) -> dict[str, object]:
            return {
                "id": alert_id,
                "code": code,
                "date": day,
                "created_at": f"{day}T00:00:00+00:00",
            }

        items = [
            alert("s1", "SC0", "2026-01-01"),
            alert("s2", "SC0", "2026-01-02"),
            alert("s3", "SC0", "2026-01-03"),
            alert("c1", "CU0", "2026-01-04"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "alerts.json"
            catalyst.append_alerts(items, path, keep=2)
            saved = catalyst.load_alerts(path)
        self.assertEqual({str(item["id"]) for item in saved}, {"s2", "s3", "c1"})


class ConfigTests(unittest.TestCase):
    def test_multi_symbol_config_round_trip(self):
        config = catalyst.CatalystConfig(
            symbols=[
                {"code": "SC0", "name": "原油连续", "source_symbol": "SC0"},
                {"code": "RB0", "name": "螺纹钢连续", "source_symbol": "RB0"},
            ]
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalyst.json"
            catalyst.save_config(config, path)
            loaded = catalyst.load_config(path)
        self.assertEqual([item["code"] for item in loaded.symbols], ["SC0", "RB0"])
        self.assertEqual(loaded.window, 250)
        self.assertEqual(loaded.no_new_days, 5)
        self.assertEqual(loaded.big_move_pct, 3.0)

    def test_invalid_threshold_order_rejected(self):
        with self.assertRaises(catalyst.CatalystError):
            catalyst.CatalystConfig(bear=60.0, bull=50.0)


class ManualEventTests(unittest.TestCase):
    def test_keywords_default_and_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            defaults = catalyst.keywords_for("SC0", directory)
            self.assertTrue(defaults)
            saved = catalyst.save_keywords_for("SC0", "库存\n 产量 \n库存\n", directory)
            self.assertEqual(saved, ["库存", "产量"])
            self.assertEqual(catalyst.keywords_for("SC0", directory), ["库存", "产量"])
            self.assertTrue(catalyst.keywords_path("SC0", directory).exists())

    def test_keywords_are_isolated_per_symbol(self):
        with tempfile.TemporaryDirectory() as directory:
            catalyst.save_keywords_for("SC0", "原油库存", directory)
            catalyst.save_keywords_for("RB0", "螺纹钢库存", directory)
            self.assertEqual(catalyst.keywords_for("SC0", directory), ["原油库存"])
            self.assertEqual(catalyst.keywords_for("RB0", directory), ["螺纹钢库存"])
            self.assertNotEqual(
                catalyst.keywords_path("SC0", directory),
                catalyst.keywords_path("RB0", directory),
            )

    def test_keywords_migrate_legacy_single_file(self):
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "legacy_keywords.json"
            legacy.write_text(
                json.dumps({"keywords": {"SC0": ["旧版库存"]}}, ensure_ascii=False),
                encoding="utf-8",
            )
            with patch.object(catalyst, "DEFAULT_KEYWORDS_PATH", legacy):
                words = catalyst.keywords_for("SC0", directory)
            self.assertEqual(words, ["旧版库存"])
            self.assertEqual(catalyst.keywords_for("SC0", directory), ["旧版库存"])

    def test_parse_keywords_limits_and_deduplicates(self):
        text = "\n".join(f"词{index}" for index in range(60))
        parsed = catalyst.parse_keywords(text)
        self.assertEqual(len(parsed), 50)
        self.assertEqual(len(set(parsed)), 50)

    def test_parse_keywords_accepts_chinese_enumeration_comma(self):
        parsed = catalyst.parse_keywords("库存、 产量 、库存\n开工率")
        self.assertEqual(parsed, ["库存", "产量", "开工率"])

    def test_add_event_deduplicates_and_delete(self):
        record = {
            "code": "SC0",
            "date": "2026-12-01",
            "title": "人工记录标题",
            "link": "",
            "direction": "利多",
            "catalyst_confirmed": True,
            "note": "人工判断",
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.json"
            catalyst.add_event(record, path)
            events = catalyst.add_event(dict(record), path)
            self.assertEqual(len(events), 1)
            self.assertEqual(len(catalyst.events_for("SC0", path)), 1)
            self.assertTrue(catalyst.delete_event(events[0]["id"], path))
            self.assertEqual(catalyst.events_for("SC0", path), [])

    def test_invalid_event_direction_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.json"
            with self.assertRaises(catalyst.CatalystError):
                catalyst.add_event(
                    {"code": "SC0", "date": "2026-12-01", "title": "x", "direction": "未知"},
                    path,
                )


class FinanceNewsTests(unittest.TestCase):
    def test_fetch_finance_news_sorts_and_limits(self):
        raw = pd.DataFrame(
            {
                "标题": [f"标题{i}" for i in range(15)],
                "摘要": [f"摘要{i}" for i in range(15)],
                "发布时间": [f"2026-12-01 10:{i:02d}:00" for i in range(15)],
                "链接": [f"https://example.com/{i}" for i in range(15)],
            }
        )
        items = catalyst.fetch_finance_news(limit=10, fetcher=lambda: raw)
        self.assertEqual(len(items), 10)
        self.assertEqual(items[0]["title"], "标题14")
        self.assertEqual(items[0]["time"], "2026-12-01 10:14:00")
        self.assertEqual(set(items[0]), {"time", "title", "summary", "link"})

    def test_fetch_finance_news_filters_by_keywords(self):
        raw = pd.DataFrame(
            {
                "标题": ["铜价上涨", "原油回落"],
                "摘要": ["库存下降", "需求走弱"],
                "发布时间": ["2026-12-01 10:00:00", "2026-12-01 09:00:00"],
                "链接": ["https://example.com/1", "https://example.com/2"],
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keywords.json"
            path.write_text(json.dumps({"keywords": ["铜价"]}), encoding="utf-8")
            items = catalyst.fetch_finance_news(
                limit=50, fetcher=lambda: raw, keyword_json_path=path
            )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "铜价上涨")

    def test_fetch_finance_news_rejects_unexpected_columns(self):
        with self.assertRaises(catalyst.CatalystError):
            catalyst.fetch_finance_news(fetcher=lambda: pd.DataFrame({"a": [1]}))


class CacheTests(unittest.TestCase):
    def test_cache_hit_skips_recompute(self):
        daily = make_daily(list(range(1, 301))).set_index("date")
        config = catalyst.CatalystConfig(window=250)
        item = {"code": "SC0", "name": "原油连续", "source_symbol": "SC0"}
        with tempfile.TemporaryDirectory() as directory:
            alerts_path = Path(directory) / "alerts.json"
            with patch.object(
                catalyst, "load_or_fetch_daily", return_value=(daily, "cache", "")
            ):
                with patch.object(
                    catalyst, "compute_score", wraps=catalyst.compute_score
                ) as compute, patch.object(
                    catalyst, "generate_alerts", wraps=catalyst.generate_alerts
                ) as generate:
                    first = catalyst.build_symbol_report(
                        item, config, cache_dir=directory, alerts_path=alerts_path,
                        persist_alerts=False,
                    )
                    second = catalyst.build_symbol_report(
                        item, config, cache_dir=directory, alerts_path=alerts_path,
                        persist_alerts=False,
                    )
        self.assertFalse(first["cache_hit"])
        self.assertTrue(second["cache_hit"])
        self.assertEqual(compute.call_count, 1)
        self.assertEqual(generate.call_count, 1)
        self.assertEqual(second["alerts"], [])

    def test_daily_update_appends_only_new_alerts(self):
        closes1 = [100.0 + index for index in range(300)]
        closes2 = closes1 + [closes1[-1] + 1.0, (closes1[-1] + 1.0) * 0.95]
        daily1 = make_daily(closes1).set_index("date")
        daily2 = make_daily(closes2).set_index("date")
        config = catalyst.CatalystConfig(window=250)
        item = {"code": "SC0", "name": "原油连续", "source_symbol": "SC0"}
        with tempfile.TemporaryDirectory() as directory:
            alerts_path = Path(directory) / "alerts.json"
            with patch.object(
                catalyst,
                "load_or_fetch_daily",
                side_effect=[(daily1, "cache", ""), (daily2, "cache", "")],
            ):
                first = catalyst.build_symbol_report(
                    item, config, cache_dir=directory, alerts_path=alerts_path
                )
                before = len(catalyst.load_alerts(alerts_path))
                second = catalyst.build_symbol_report(
                    item, config, cache_dir=directory, alerts_path=alerts_path
                )
                after = len(catalyst.load_alerts(alerts_path))
        self.assertFalse(first["cache_hit"])
        self.assertFalse(second["cache_hit"])
        self.assertTrue(second["alerts"])
        self.assertGreater(after, before)

    def test_config_change_rebuilds_alerts(self):
        daily = make_daily(list(range(1, 301))).set_index("date")
        item = {"code": "SC0", "name": "原油连续", "source_symbol": "SC0"}
        with tempfile.TemporaryDirectory() as directory:
            alerts_path = Path(directory) / "alerts.json"
            with patch.object(
                catalyst, "load_or_fetch_daily", return_value=(daily, "cache", "")
            ):
                catalyst.build_symbol_report(
                    item,
                    catalyst.CatalystConfig(window=250),
                    cache_dir=directory,
                    alerts_path=alerts_path,
                )
                before = catalyst.load_alerts(alerts_path)
                with patch.object(
                    catalyst, "clear_alerts_for_code", wraps=catalyst.clear_alerts_for_code
                ) as clear:
                    catalyst.build_symbol_report(
                        item,
                        catalyst.CatalystConfig(window=200),
                        cache_dir=directory,
                        alerts_path=alerts_path,
                    )
                after = catalyst.load_alerts(alerts_path)
        self.assertTrue(before)
        self.assertEqual(clear.call_count, 1)
        self.assertTrue(after)


class DailyFetchTests(unittest.TestCase):
    def test_fetch_stock_daily_normalizes_and_adds_placeholder_columns(self):
        raw = pd.DataFrame(
            {
                "date": ["2026-01-02", "2026-01-01"],
                "open": [11.0, 10.0],
                "high": [12.0, 11.0],
                "low": [10.0, 9.0],
                "close": [11.5, 10.5],
                "volume": [100, 200],
            }
        )
        with patch("akshare.stock_zh_a_daily", return_value=raw) as mocked:
            result = catalyst.fetch_stock_daily("sh601857", "601857")
        mocked.assert_called_once_with(symbol="sh601857", adjust="qfq")
        self.assertEqual(list(result.columns), catalyst.DAILY_COLUMNS[1:])
        self.assertEqual(result.index[0], pd.Timestamp("2026-01-01"))
        self.assertTrue(result["hold"].isna().all())
        self.assertTrue(result["settle"].isna().all())

    def test_load_or_fetch_daily_dispatches_stock(self):
        item = {"code": "601857", "source_symbol": "sh601857", "kind": "stock"}
        daily = make_daily([10.0, 11.0]).set_index("date")
        with patch.object(
            catalyst, "load_daily", return_value=pd.DataFrame(columns=catalyst.DAILY_COLUMNS)
        ), patch.object(
            catalyst, "fetch_stock_daily", return_value=daily
        ) as fetch, patch.object(catalyst, "save_daily") as save:
            result, source, warning = catalyst.load_or_fetch_daily(item, force_refresh=True)
        self.assertEqual(source, "akshare")
        self.assertEqual(warning, "")
        fetch.assert_called_once_with("sh601857", "601857")
        self.assertTrue(save.called)
        self.assertFalse(result.empty)


class BottomVolumeTests(unittest.TestCase):
    @staticmethod
    def candidate_daily() -> pd.DataFrame:
        closes = [200.0 - index * 0.4 for index in range(240)] + [50.0] * 60
        lows = [value - 1.0 for value in closes]
        volumes = [1000.0] * 300
        volumes[-3:] = [1000.0, 2000.0, 4000.0]
        return make_volume_daily(closes, lows, volumes)

    def test_stock_source_symbol_conversion(self):
        self.assertEqual(catalyst.stock_source_symbol("000612.SZ"), "sz000612")
        self.assertEqual(catalyst.stock_source_symbol("600938.SH"), "sh600938")
        self.assertEqual(catalyst.stock_source_symbol("830001"), "bj830001")
        self.assertEqual(catalyst.stock_source_symbol("300750"), "sz300750")

    def test_bottom_volume_signal_accepts_low_bottoming_and_rising_liquidity(self):
        signal = catalyst.bottom_volume_signal(self.candidate_daily())
        self.assertIsNotNone(signal)
        self.assertLessEqual(signal["250日价格分位"], 0.15)
        self.assertGreaterEqual(signal["筑底交易日"], 40)
        self.assertEqual(signal["连续放量天数"], 3)
        self.assertAlmostEqual(signal["最新价"], 50.0)

    def test_bottom_volume_signal_rejects_high_price_short_bottom_and_flat_volume(self):
        base = self.candidate_daily()

        rising = make_volume_daily(
            [float(value) for value in range(1, 301)],
            [float(value) - 1 for value in range(1, 301)],
            [1000.0] * 297 + [1000.0, 2000.0, 4000.0],
        )
        self.assertIsNone(catalyst.bottom_volume_signal(rising))

        short_bottom = base.copy()
        short_bottom.iloc[-5, short_bottom.columns.get_loc("low")] = 48.0
        self.assertIsNone(catalyst.bottom_volume_signal(short_bottom))

        flat_volume = base.copy()
        flat_volume["volume"] = 1000.0
        self.assertIsNone(catalyst.bottom_volume_signal(flat_volume))

    def test_screen_bottom_volume_returns_hits_and_failure_details(self):
        watchlist = pd.DataFrame(
            {
                "company_id": ["600001.SH", "000002.SZ", "300003.SZ"],
                "company_name": ["甲", "乙", "丙"],
                "weighted_score": [88.0, 77.0, 91.0],
                "industry_l3_name": ["行业A", "行业B", "行业C"],
                "rank_model_label": ["成长", "价值", "成长"],
            }
        )
        rising = make_volume_daily(
            [float(value) for value in range(1, 301)],
            [float(value) - 1 for value in range(1, 301)],
            [1000.0] * 297 + [1000.0, 2000.0, 4000.0],
        )

        def loader(code: str) -> pd.DataFrame:
            if code == "600001.SH":
                return self.candidate_daily()
            if code == "000002.SZ":
                raise RuntimeError("网络失败")
            return rising

        progress: list[tuple[int, int]] = []
        result, failures = catalyst.screen_bottom_volume(
            watchlist,
            daily_loader=loader,
            progress=lambda done, total: progress.append((done, total)),
            max_workers=1,
        )
        self.assertEqual(result["证券代码"].tolist(), ["600001.SH"])
        self.assertEqual(result.iloc[0]["综合得分"], 88.0)
        self.assertTrue(any("网络失败" in item for item in failures))
        self.assertEqual(progress, [(1, 3), (2, 3), (3, 3)])

    def test_is_st_name_and_exclude_st_stocks(self):
        for name in ("ST龙元", "*ST建艺", "S*ST华", "SST华新", " ST 人福 ", "st金顶"):
            self.assertTrue(catalyst.is_st_name(name), name)
        for name in ("藏格矿业", "西部矿业", "上峰材料", "", None):
            self.assertFalse(catalyst.is_st_name(name), name)
        frame = pd.DataFrame(
            {
                "company_id": ["1", "2", "3", "4"],
                "company_name": ["ST龙元", "藏格矿业", "*ST建艺", "西部矿业"],
            }
        )
        filtered = catalyst.exclude_st_stocks(frame, "company_name")
        self.assertEqual(filtered["company_id"].tolist(), ["2", "4"])
        self.assertEqual(catalyst.exclude_st_stocks(frame, "missing").shape, frame.shape)
        self.assertTrue(catalyst.exclude_st_stocks(pd.DataFrame(), "company_name").empty)

    def test_screen_bottom_volume_excludes_st_before_loading_daily(self):
        watchlist = pd.DataFrame(
            {
                "company_id": ["600001.SH", "000002.SZ", "600003.SH", "600004.SH"],
                "company_name": ["ST龙元", "*ST建艺", "甲", "乙"],
                "weighted_score": [88.0, 77.0, 91.0, 70.0],
                "industry_l3_name": ["行业A"] * 4,
                "rank_model_label": ["成长"] * 4,
            }
        )
        rising = make_volume_daily(
            [float(value) for value in range(1, 301)],
            [float(value) - 1 for value in range(1, 301)],
            [1000.0] * 300,
        )
        loaded: list[str] = []

        def loader(code: str) -> pd.DataFrame:
            loaded.append(code)
            return self.candidate_daily() if code == "600003.SH" else rising

        progress: list[tuple[int, int]] = []
        result, failures = catalyst.screen_bottom_volume(
            watchlist,
            daily_loader=loader,
            progress=lambda done, total: progress.append((done, total)),
            max_workers=1,
        )
        self.assertEqual(result["证券代码"].tolist(), ["600003.SH"])
        self.assertEqual(loaded, ["600003.SH", "600004.SH"])
        self.assertEqual(progress, [(1, 2), (2, 2)])
        self.assertEqual(failures, [])

    def test_bottom_volume_cache_load_filters_st_from_pool_and_universe(self):
        pool = pd.DataFrame(
            [
                {"证券代码": "600001.SH", "公司名称": "ST龙元", "综合得分": 88.0},
                {"证券代码": "600002.SH", "公司名称": "甲", "综合得分": 77.0},
            ]
        )
        universe = pd.DataFrame(
            [
                {"company_id": "600001.SH", "company_name": "ST龙元"},
                {"company_id": "600002.SH", "company_name": "甲"},
            ]
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bottom_volume_pool.json"
            catalyst.save_bottom_volume_cache(
                pool, [], scanned=2, as_of="2026-12-11", universe=universe, path=path
            )
            cached = catalyst.load_bottom_volume_cache(path)
        self.assertIsNotNone(cached)
        self.assertEqual(cached["pool"]["证券代码"].tolist(), ["600002.SH"])
        self.assertEqual(cached["universe"]["company_id"].tolist(), ["600002.SH"])
        self.assertEqual(cached["matched"], 1)

    def test_bottom_volume_cache_roundtrip(self):
        pool = pd.DataFrame(
            [
                {
                    "证券代码": "600001.SH",
                    "公司名称": "甲",
                    "综合得分": 88.0,
                    "250日价格分位": 0.08,
                }
            ]
        )
        universe = pd.DataFrame(
            [
                {
                    "company_id": "600001.SH",
                    "company_name": "甲",
                    "weighted_score": 88.0,
                    "industry_l3_name": "行业A",
                    "rank_model_label": "成长",
                }
            ]
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bottom_volume_pool.json"
            saved = catalyst.save_bottom_volume_cache(
                pool,
                ["600002.SZ 数据不足"],
                scanned=3,
                as_of="2026-12-11",
                universe=universe,
                path=path,
            )
            self.assertEqual(saved, path)
            cached = catalyst.load_bottom_volume_cache(path)
            self.assertIsNotNone(cached)
            self.assertEqual(cached["scanned"], 3)
            self.assertEqual(cached["matched"], 1)
            self.assertEqual(cached["as_of"], "2026-12-11")
            self.assertEqual(cached["failed"], ["600002.SZ 数据不足"])
            self.assertEqual(cached["pool"]["证券代码"].tolist(), ["600001.SH"])
            self.assertEqual(
                list(cached["pool"].columns), list(catalyst.BOTTOM_VOLUME_RESULT_COLUMNS)
            )
            self.assertEqual(cached["universe"]["company_id"].tolist(), ["600001.SH"])
            self.assertEqual(
                list(cached["universe"].columns), list(catalyst.BOTTOM_VOLUME_UNIVERSE_COLUMNS)
            )
            self.assertIsNone(
                catalyst.load_bottom_volume_cache(Path(directory) / "missing.json")
            )

    def test_bottom_volume_cache_stamp_tracks_new_generation(self):
        first = {"as_of": "2026-12-11", "generated_at": "2026-12-11T06:00:00+00:00"}
        second = {"as_of": "2026-12-12", "generated_at": "2026-12-12T08:00:00+00:00"}
        self.assertEqual(
            catalyst.bottom_volume_cache_stamp(first),
            "2026-12-11|2026-12-11T06:00:00+00:00",
        )
        self.assertNotEqual(
            catalyst.bottom_volume_cache_stamp(first),
            catalyst.bottom_volume_cache_stamp(second),
        )


class VolumeSurgeTests(unittest.TestCase):
    @staticmethod
    def amount_daily(volumes: list[float]) -> pd.DataFrame:
        closes = [10.0] * len(volumes)
        return make_volume_daily(closes, [value - 1.0 for value in closes], volumes)

    def test_default_windows_and_result_columns(self):
        self.assertEqual(
            (
                catalyst.VOLUME_SURGE_RECENT_DAYS,
                catalyst.VOLUME_SURGE_YEAR_DAYS,
                catalyst.VOLUME_SURGE_LONG_DAYS,
                catalyst.VOLUME_SURGE_MIN_RATIO,
            ),
            (20, 250, 750, 1.20),
        )
        for column in ("一年放大倍数", "长期放大倍数", "命中基准"):
            self.assertIn(column, catalyst.VOLUME_SURGE_RESULT_COLUMNS)

    def test_base_year_options_and_long_days_mapping(self):
        self.assertEqual(catalyst.VOLUME_SURGE_BASE_YEAR_OPTIONS, (1, 2, 3, 4, 5))
        self.assertEqual(catalyst.DEFAULT_VOLUME_SURGE_BASE_YEARS, 3)
        for years in catalyst.VOLUME_SURGE_BASE_YEAR_OPTIONS:
            self.assertEqual(catalyst.volume_surge_long_days(years), 250 * years)
        for bad in (0, 6, -1):
            with self.assertRaises(ValueError):
                catalyst.volume_surge_long_days(bad)

    def test_base_years_config_roundtrip_and_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "volume_surge_config.json"
            self.assertEqual(catalyst.load_volume_surge_base_years(path), 3)
            for years in (1, 5):
                catalyst.save_volume_surge_base_years(years, path)
                self.assertEqual(catalyst.load_volume_surge_base_years(path), years)
            with self.assertRaises(ValueError):
                catalyst.save_volume_surge_base_years(6, path)
            path.write_text('{"base_years": 9}', encoding="utf-8")
            self.assertEqual(catalyst.load_volume_surge_base_years(path), 3)
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(catalyst.load_volume_surge_base_years(path), 3)

    def test_screen_volume_surge_with_one_year_base_uses_single_baseline(self):
        watchlist = pd.DataFrame(
            {
                "company_id": ["600001.SH"],
                "company_name": ["甲"],
                "weighted_score": [88.0],
                "industry_l3_name": ["行业A"],
                "rank_model_label": ["成长"],
            }
        )
        daily = self.amount_daily([1000.0] * 250 + [1500.0] * 20)
        result, failures = catalyst.screen_volume_surge(
            watchlist, daily_loader=lambda code: daily, base_years=1, max_workers=1
        )
        self.assertEqual(failures, [])
        self.assertEqual(result["命中基准"].tolist(), ["一年"])
        self.assertAlmostEqual(result.iloc[0]["一年放大倍数"], 1.5)
        self.assertTrue(pd.isna(result.iloc[0]["长期放大倍数"]))

    def test_volume_surge_cache_records_base_years(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "volume_surge_pool.json"
            catalyst.save_volume_surge_cache(
                pd.DataFrame(), [], scanned=0, as_of="2026-12-13", base_years=5, path=path
            )
            chosen = catalyst.load_volume_surge_cache(path)
            path.write_text(
                json.dumps({"pool": [], "as_of": "2026-12-13", "columns": []}), encoding="utf-8"
            )
            legacy = catalyst.load_volume_surge_cache(path)
        self.assertEqual(chosen["base_years"], 5)
        self.assertEqual(legacy["base_years"], 3)

    def test_signal_hits_year_baseline_when_long_window_incomplete(self):
        daily = self.amount_daily([1000.0] * 30 + [1500.0] * 5)
        signal = catalyst.volume_surge_signal(
            daily, recent_days=5, year_days=10, long_days=31
        )
        self.assertIsNotNone(signal)
        self.assertAlmostEqual(signal["一年放大倍数"], 1.5)
        self.assertTrue(pd.isna(signal["长期放大倍数"]))
        self.assertEqual(signal["命中基准"], "一年")
        self.assertAlmostEqual(signal["近20日日均成交额(亿元)"], 10 * 1500 / 1e8)

    def test_signal_hits_long_baseline_when_year_baseline_below_threshold(self):
        daily = self.amount_daily([1000.0] * 31 + [1200.0] * 10 + [1300.0] * 5)
        signal = catalyst.volume_surge_signal(
            daily, recent_days=5, year_days=10, long_days=31
        )
        self.assertIsNotNone(signal)
        self.assertLess(signal["一年放大倍数"], 1.20)
        self.assertGreater(signal["长期放大倍数"], 1.20)
        self.assertEqual(signal["命中基准"], "长期")
        self.assertEqual(signal["数据日期"], "2026-02-15")

    def test_signal_rejects_flat_amount_and_short_history(self):
        self.assertIsNone(
            catalyst.volume_surge_signal(
                self.amount_daily([1000.0] * 46),
                recent_days=5,
                year_days=10,
                long_days=31,
            )
        )
        self.assertIsNone(
            catalyst.volume_surge_signal(
                self.amount_daily([1000.0] * 3), recent_days=5, year_days=10, long_days=31
            )
        )

    def test_screen_volume_surge_excludes_st_and_sorts_by_ratio(self):
        watchlist = pd.DataFrame(
            {
                "company_id": ["600001.SH", "000002.SZ", "300003.SZ", "600004.SH"],
                "company_name": ["甲", "乙", "*ST建艺", "丙"],
                "weighted_score": [88.0, 77.0, 99.0, 60.0],
                "industry_l3_name": ["行业A"] * 4,
                "rank_model_label": ["成长"] * 4,
            }
        )
        surge = self.amount_daily([1000.0] * 30 + [1500.0] * 5)
        flat = self.amount_daily([1000.0] * 35)
        loaded: list[str] = []

        def loader(code: str) -> pd.DataFrame:
            loaded.append(code)
            if code == "600004.SH":
                raise RuntimeError("网络失败")
            return surge if code == "600001.SH" else flat

        result, failures = catalyst.screen_volume_surge(
            watchlist,
            daily_loader=loader,
            recent_days=5,
            year_days=10,
            long_days=31,
            max_workers=1,
        )
        self.assertEqual(result["证券代码"].tolist(), ["600001.SH"])
        self.assertEqual(result.iloc[0]["命中基准"], "一年")
        self.assertEqual(
            list(result.columns), list(catalyst.VOLUME_SURGE_RESULT_COLUMNS)
        )
        self.assertEqual(loaded, ["600001.SH", "000002.SZ", "600004.SH"])
        self.assertTrue(any("网络失败" in item for item in failures))

    def test_volume_surge_cache_roundtrip_and_st_filter(self):
        pool = pd.DataFrame(
            [
                {"证券代码": "600001.SH", "公司名称": "甲", "一年放大倍数": 1.5},
                {"证券代码": "600002.SH", "公司名称": "ST龙元", "一年放大倍数": 2.0},
            ]
        )
        universe = pd.DataFrame(
            [
                {"company_id": "600001.SH", "company_name": "甲"},
                {"company_id": "600002.SH", "company_name": "ST龙元"},
            ]
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "volume_surge_pool.json"
            saved = catalyst.save_volume_surge_cache(
                pool,
                ["300003.SZ 数据不足"],
                scanned=3,
                as_of="2026-12-11",
                universe=universe,
                path=path,
            )
            self.assertEqual(saved, path)
            cached = catalyst.load_volume_surge_cache(path)
            self.assertIsNone(catalyst.load_volume_surge_cache(Path(directory) / "missing.json"))
        self.assertIsNotNone(cached)
        self.assertEqual(cached["scanned"], 3)
        self.assertEqual(cached["matched"], 1)
        self.assertEqual(cached["as_of"], "2026-12-11")
        self.assertEqual(cached["failed"], ["300003.SZ 数据不足"])
        self.assertEqual(cached["pool"]["证券代码"].tolist(), ["600001.SH"])
        self.assertEqual(
            list(cached["pool"].columns), list(catalyst.VOLUME_SURGE_RESULT_COLUMNS)
        )
        self.assertEqual(cached["universe"]["company_id"].tolist(), ["600001.SH"])
        self.assertEqual(
            catalyst.pool_cache_stamp(cached), catalyst.bottom_volume_cache_stamp(cached)
        )


class RecentListingTests(unittest.TestCase):
    def test_load_candidates_filters_by_listing_date_and_deduplicates(self):
        catalog = pd.DataFrame(
            {
                "industry_l3_name": ["行业A", "行业B", "行业B", "行业C", "行业D"],
                "company_id": [
                    "600001.SH",
                    "600002.SH",
                    "600002.SH",
                    "300001.SZ",
                    "000001.SZ",
                ],
                "company_name": ["老公司", "新公司", "新公司", "未来公司", "缺日期"],
                "include_date": ["2020-01-01"] * 5,
            }
        )
        financing = pd.DataFrame(
            {
                "company_id": catalog["company_id"],
                "listing_date": [
                    "2020-01-01",
                    "2025-01-01",
                    "2025-01-01",
                    "2027-01-01",
                    "",
                ],
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            catalog_path = Path(directory) / "catalog.csv"
            financing_path = Path(directory) / "financing.csv"
            catalog.to_csv(catalog_path, index=False, encoding="utf-8-sig")
            financing.to_csv(financing_path, index=False, encoding="utf-8-sig")
            result = catalyst.load_recent_listing_candidates(
                as_of="2026-12-13",
                catalog_path=catalog_path,
                financing_path=financing_path,
            )
        self.assertEqual(result["证券代码"].tolist(), ["600002.SH"])
        self.assertEqual(result.iloc[0]["上市日期"], "2025-01-01")
        self.assertEqual(list(result.columns), list(catalyst.RECENT_LISTING_SOURCE_COLUMNS))

    def test_recent_listing_amount_signal_applies_50m_threshold(self):
        liquid = make_volume_daily(
            [10.0] * 20, [9.0] * 20, [10_000_000.0] * 20
        )
        signal = catalyst.recent_listing_amount_signal(liquid)
        self.assertIsNotNone(signal)
        self.assertAlmostEqual(signal["近20日日均成交额(亿元)"], 1.0)
        self.assertEqual(signal["数据日期"], "2026-01-20")

        illiquid = make_volume_daily([10.0] * 20, [9.0] * 20, [1_000.0] * 20)
        self.assertIsNone(catalyst.recent_listing_amount_signal(illiquid))
        self.assertIsNone(catalyst.recent_listing_amount_signal(pd.DataFrame()))

    def test_screen_recent_listings_returns_hits_and_failure_details(self):
        candidates = pd.DataFrame(
            {
                "证券代码": ["600001.SH", "600002.SH", "600003.SH"],
                "公司名称": ["甲", "乙", "丙"],
                "申万三级行业": ["行业A", "行业B", "行业C"],
                "上市日期": ["2025-01-01", "2025-02-01", "2025-03-01"],
            }
        )
        liquid = make_volume_daily([10.0] * 20, [9.0] * 20, [10_000_000.0] * 20)

        def loader(code: str) -> pd.DataFrame:
            if code == "600001.SH":
                return liquid
            if code == "600002.SH":
                raise RuntimeError("网络失败")
            return pd.DataFrame(columns=catalyst.DAILY_COLUMNS)

        progress: list[tuple[int, int]] = []
        result, failures = catalyst.screen_recent_listings(
            candidates,
            daily_loader=loader,
            progress=lambda done, total: progress.append((done, total)),
            max_workers=1,
        )
        self.assertEqual(result["证券代码"].tolist(), ["600001.SH"])
        self.assertEqual(list(result.columns), list(catalyst.RECENT_LISTING_RESULT_COLUMNS))
        self.assertEqual(failures, ["600002.SH 乙：网络失败"])
        self.assertEqual(progress, [(1, 3), (2, 3), (3, 3)])


class NotificationTests(unittest.TestCase):
    def setUp(self) -> None:
        import daily_refresh

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        patcher = patch.object(
            daily_refresh,
            "WEBHOOK_CONFIG_PATH",
            Path(temp_dir.name) / "notify_webhooks.json",
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        # 消息测试与真实成交额放大缓存解耦；合并场景单独覆盖。
        surge_patcher = patch.object(
            daily_refresh, "load_volume_surge_cache", return_value=None
        )
        surge_patcher.start()
        self.addCleanup(surge_patcher.stop)
        self.pool = pd.DataFrame(
            [
                {
                    "证券代码": "600001.SH",
                    "公司名称": "甲",
                    "综合得分": 88.0,
                    "250日价格分位": 0.08,
                    "连续放量天数": 4,
                },
                {
                    "证券代码": "600002.SZ",
                    "公司名称": "乙",
                    "综合得分": 76.5,
                    "250日价格分位": 0.12,
                    "连续放量天数": 3,
                },
            ]
        )

    @staticmethod
    def ok_response() -> Mock:
        response = Mock()
        response.content = b'{"errcode":0,"errmsg":"ok"}'
        response.json.return_value = {"errcode": 0, "errmsg": "ok"}
        return response

    def test_build_bottom_volume_message_contains_keyword_date_and_rows(self) -> None:
        from daily_refresh import build_bottom_volume_message

        text = build_bottom_volume_message(
            self.pool,
            date(2026, 12, 11),
            scanned=3,
            keyword="底部放量标的",
            max_items=1,
        )
        self.assertIn("底部放量标的｜2026-12-11", text)
        self.assertIn("命中 2 只（扫描 3 只）", text)
        self.assertIn("600001.SH 甲", text)
        self.assertIn("综合得分 88.00", text)
        self.assertIn("连续放量 4 日", text)
        self.assertIn("250日价格分位 8.0%", text)
        self.assertNotIn("600002.SZ", text)
        self.assertIn("仅展示前 1 只", text)

    def test_build_bottom_volume_text_drops_markdown_heading(self) -> None:
        from daily_refresh import build_bottom_volume_text

        text = build_bottom_volume_text(
            self.pool, date(2026, 12, 11), scanned=3, keyword="底部放量标的", max_items=1
        )
        self.assertTrue(text.startswith("底部放量标的｜2026-12-11"))
        self.assertNotIn("###", text)

    def test_notify_bottom_volume_posts_once_with_markdown_payload(self) -> None:
        import daily_refresh

        env = {
            "NOTIFY_ENABLED": "true",
            "DINGTALK_ENABLED": "true",
            "DINGTALK_WEBHOOKS": "https://oapi.dingtalk.com/robot/send?access_token=test",
            "DINGTALK_KEYWORD": "底部放量标的",
            "WECOM_WEBHOOKS": "",
        }
        with patch.dict(os.environ, env), patch.object(
            daily_refresh.requests, "post", return_value=self.ok_response()
        ) as post:
            sent = daily_refresh.notify_bottom_volume(self.pool, date(2026, 12, 11), 3)
        self.assertTrue(sent)
        post.assert_called_once()
        args, kwargs = post.call_args
        self.assertEqual(args[0], env["DINGTALK_WEBHOOKS"])
        self.assertEqual(kwargs["json"]["msgtype"], "markdown")
        self.assertIn("底部放量标的", kwargs["json"]["markdown"]["text"])
        self.assertIn("2026-12-11", kwargs["json"]["markdown"]["title"])
        self.assertEqual(kwargs["timeout"], 10)

    def test_notify_bottom_volume_posts_to_all_dingtalk_and_wecom_targets(self) -> None:
        import daily_refresh

        dingtalk_urls = [
            "https://oapi.dingtalk.com/robot/send?access_token=one",
            "https://oapi.dingtalk.com/robot/send?access_token=two",
        ]
        wecom_urls = [
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=one",
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=two",
        ]
        env = {
            "NOTIFY_ENABLED": "true",
            "DINGTALK_WEBHOOKS": ",".join(dingtalk_urls),
            "WECOM_WEBHOOKS": ";".join(wecom_urls),
            "DINGTALK_KEYWORD": "底部放量标的",
        }
        with patch.dict(os.environ, env), patch.object(
            daily_refresh.requests,
            "post",
            side_effect=[self.ok_response() for _ in range(4)],
        ) as post:
            sent = daily_refresh.notify_bottom_volume(self.pool, date(2026, 12, 11), 3)
        self.assertTrue(sent)
        self.assertEqual(post.call_count, 4)
        self.assertEqual([item[0][0] for item in post.call_args_list], dingtalk_urls + wecom_urls)
        payloads = [item[1]["json"] for item in post.call_args_list]
        self.assertEqual([item["msgtype"] for item in payloads], ["markdown", "markdown", "text", "text"])
        self.assertTrue(all("底部放量标的" in json.dumps(item, ensure_ascii=False) for item in payloads))

    def test_refresh_bottom_volume_notifies_after_cache_save(self) -> None:
        import daily_refresh

        universe = pd.DataFrame([{"company_id": "600001.SH"}])
        with patch.object(
            daily_refresh, "load_bottom_volume_cache", return_value={"universe": universe}
        ), patch.object(
            daily_refresh, "screen_bottom_volume", return_value=(self.pool, [])
        ), patch.object(
            daily_refresh, "save_bottom_volume_cache"
        ) as save, patch.object(
            daily_refresh, "notify_bottom_volume"
        ) as notify:
            daily_refresh.refresh_bottom_volume(date(2026, 12, 11))
        save.assert_called_once()
        notify.assert_called_once_with(self.pool, date(2026, 12, 11), 1)

    def test_notify_bottom_volume_skips_without_webhook_or_hits(self) -> None:
        import daily_refresh

        env = {
            "NOTIFY_ENABLED": "true",
            "DINGTALK_WEBHOOK": "",
            "DINGTALK_WEBHOOKS": "",
            "WECOM_WEBHOOKS": "",
        }
        with patch.dict(os.environ, env), patch.object(
            daily_refresh.requests, "post"
        ) as post:
            self.assertFalse(
                daily_refresh.notify_bottom_volume(self.pool, date(2026, 12, 11), 3)
            )
            self.assertFalse(
                daily_refresh.notify_bottom_volume(pd.DataFrame(), date(2026, 12, 11), 3)
            )
        post.assert_not_called()

    def test_notify_bottom_volume_excludes_st_and_skips_all_st_pool(self) -> None:
        import daily_refresh

        pool = pd.DataFrame(
            [
                {
                    "证券代码": "600001.SH",
                    "公司名称": "ST龙元",
                    "综合得分": 88.0,
                    "250日价格分位": 0.08,
                    "连续放量天数": 4,
                },
                {
                    "证券代码": "600002.SH",
                    "公司名称": "甲",
                    "综合得分": 76.5,
                    "250日价格分位": 0.12,
                    "连续放量天数": 3,
                },
            ]
        )
        env = {
            "NOTIFY_ENABLED": "true",
            "DINGTALK_ENABLED": "true",
            "DINGTALK_WEBHOOKS": "https://oapi.dingtalk.com/robot/send?access_token=test",
            "DINGTALK_KEYWORD": "底部放量标的",
            "WECOM_WEBHOOKS": "",
        }
        with patch.dict(os.environ, env), patch.object(
            daily_refresh.requests, "post", return_value=self.ok_response()
        ) as post:
            self.assertTrue(daily_refresh.notify_bottom_volume(pool, date(2026, 12, 11), 3))
            text = post.call_args[1]["json"]["markdown"]["text"]
            self.assertIn("600002.SH", text)
            self.assertNotIn("ST龙元", text)
            self.assertNotIn("600001.SH", text)
            self.assertIn("命中 1 只", text)
            post.reset_mock()
            self.assertFalse(
                daily_refresh.notify_bottom_volume(pool.head(1), date(2026, 12, 11), 3)
            )
        post.assert_not_called()

    def test_build_bottom_volume_message_excludes_st(self) -> None:
        from daily_refresh import build_bottom_volume_message

        pool = pd.DataFrame(
            [
                {"证券代码": "600001.SH", "公司名称": "*ST建艺"},
                {"证券代码": "600002.SH", "公司名称": "甲"},
            ]
        )
        text = build_bottom_volume_message(pool, date(2026, 12, 11), scanned=3)
        self.assertIn("命中 1 只", text)
        self.assertIn("600002.SH", text)
        self.assertNotIn("*ST建艺", text)

    def test_refresh_bottom_volume_excludes_st_universe(self) -> None:
        import daily_refresh

        universe = pd.DataFrame(
            [
                {"company_id": "600001.SH", "company_name": "ST龙元"},
                {"company_id": "600002.SH", "company_name": "甲"},
            ]
        )
        with patch.object(
            daily_refresh, "load_bottom_volume_cache", return_value={"universe": universe}
        ), patch.object(
            daily_refresh, "screen_bottom_volume", return_value=(self.pool, [])
        ) as screen, patch.object(
            daily_refresh, "save_bottom_volume_cache"
        ), patch.object(
            daily_refresh, "notify_bottom_volume"
        ) as notify:
            daily_refresh.refresh_bottom_volume(date(2026, 12, 11))
        source = screen.call_args[0][0]
        self.assertEqual(source["company_id"].tolist(), ["600002.SH"])
        notify.assert_called_once_with(self.pool, date(2026, 12, 11), 1)

    @staticmethod
    def surge_cache() -> dict:
        return {
            "as_of": "2026-12-11",
            "base_years": 3,
            "pool": pd.DataFrame(
                [
                    {
                        "证券代码": "000408.SZ",
                        "公司名称": "藏格矿业",
                        "一年放大倍数": float("nan"),
                        "长期放大倍数": 1.45,
                        "命中基准": "长期",
                    },
                    {
                        "证券代码": "600001.SH",
                        "公司名称": "ST龙元",
                        "一年放大倍数": 3.0,
                        "长期放大倍数": 2.0,
                        "命中基准": "一年+长期",
                    },
                ]
            ),
        }

    def test_build_volume_surge_section_handles_missing_and_empty_cache(self) -> None:
        from daily_refresh import build_volume_surge_section

        self.assertIn("暂无扫描结果", build_volume_surge_section(None))
        self.assertIn(
            "本次无符合条件标的",
            build_volume_surge_section({"as_of": "2026-12-11", "pool": pd.DataFrame()}),
        )

    def test_build_bottom_volume_message_merges_surge_section(self) -> None:
        import daily_refresh

        with patch.object(
            daily_refresh, "load_volume_surge_cache", return_value=self.surge_cache()
        ):
            text = daily_refresh.build_bottom_volume_message(
                self.pool, date(2026, 12, 11), scanned=3, max_items=1
            )
        self.assertTrue(text.startswith("### 底部放量标的｜2026-12-11"))
        self.assertIn("成交额放大观察（长期基准 3 年，2026-12-11）：命中 1 只", text)
        self.assertIn("000408.SZ 藏格矿业", text)
        self.assertIn("3年 1.45x", text)
        self.assertNotIn("一年 3.00x", text)
        self.assertNotIn("ST龙元", text)
        self.assertIn("命中基准 3年", text)
        self.assertIn("仅展示前 1 只", text)
        self.assertEqual(text.count("###"), 1)

    def test_notify_bottom_volume_posts_one_merged_message_when_only_surge_hits(self) -> None:
        import daily_refresh

        env = {
            "NOTIFY_ENABLED": "true",
            "DINGTALK_ENABLED": "true",
            "DINGTALK_WEBHOOKS": "https://oapi.dingtalk.com/robot/send?access_token=test",
            "DINGTALK_KEYWORD": "底部放量标的",
            "WECOM_WEBHOOKS": "",
        }
        with patch.dict(os.environ, env), patch.object(
            daily_refresh, "load_volume_surge_cache", return_value=self.surge_cache()
        ), patch.object(
            daily_refresh.requests, "post", return_value=self.ok_response()
        ) as post:
            self.assertTrue(
                daily_refresh.notify_bottom_volume(pd.DataFrame(), date(2026, 12, 11), 3)
            )
        post.assert_called_once()
        payload = post.call_args[1]["json"]["markdown"]
        self.assertIn("底部放量标的", payload["title"])
        self.assertIn("底部放量标的：命中 0 只", payload["text"])
        self.assertIn("成交额放大观察", payload["text"])
        self.assertIn("000408.SZ 藏格矿业", payload["text"])

    def test_notify_bottom_volume_skips_when_both_pools_empty(self) -> None:
        import daily_refresh

        empty = {"as_of": "2026-12-11", "pool": pd.DataFrame()}
        env = {
            "NOTIFY_ENABLED": "true",
            "DINGTALK_ENABLED": "true",
            "DINGTALK_WEBHOOKS": "https://oapi.dingtalk.com/robot/send?access_token=test",
            "WECOM_WEBHOOKS": "",
        }
        with patch.dict(os.environ, env), patch.object(
            daily_refresh, "load_volume_surge_cache", return_value=empty
        ), patch.object(daily_refresh.requests, "post") as post:
            self.assertFalse(
                daily_refresh.notify_bottom_volume(pd.DataFrame(), date(2026, 12, 11), 3)
            )
        post.assert_not_called()

    def test_refresh_volume_surge_saves_cache_without_notifying(self) -> None:
        import daily_refresh

        universe = pd.DataFrame([{"company_id": "600001.SH"}])
        with patch.object(
            daily_refresh, "_volume_surge_source", return_value=universe
        ), patch.object(
            daily_refresh, "screen_volume_surge", return_value=(self.pool, [])
        ) as screen, patch.object(
            daily_refresh, "save_volume_surge_cache"
        ) as save, patch.object(
            daily_refresh, "notify_bottom_volume"
        ) as notify:
            daily_refresh.refresh_volume_surge(date(2026, 12, 11))
        screen.assert_called_once()
        save.assert_called_once()
        self.assertEqual(save.call_args[1]["as_of"], "2026-12-11")
        self.assertEqual(save.call_args[1]["scanned"], 1)
        notify.assert_not_called()

    def test_build_sources_scans_surge_before_bottom_volume(self) -> None:
        import daily_refresh

        sources = daily_refresh._build_sources(date(2026, 12, 11), None)
        names = [item["name"] for item in sources]
        self.assertLess(names.index("成交额放大观察扫描"), names.index("底部放量观察扫描"))
        surge = sources[names.index("成交额放大观察扫描")]
        self.assertEqual(surge["check"](), (True, "本地无成交额放大扫描缓存"))

    def test_volume_surge_section_labels_selected_base_years(self) -> None:
        import daily_refresh

        cache = self.surge_cache()
        cache["base_years"] = 5
        text = daily_refresh.build_volume_surge_section(cache, max_items=2)
        self.assertIn("长期基准 5 年", text)
        self.assertIn("5年 1.45x", text)
        self.assertIn("命中基准 5年", text)
        self.assertNotIn("3年", text)

    def test_refresh_volume_surge_uses_configured_base_years(self) -> None:
        import daily_refresh

        universe = pd.DataFrame([{"company_id": "600001.SH"}])
        with patch.object(
            daily_refresh, "_volume_surge_source", return_value=universe
        ), patch.object(
            daily_refresh, "load_volume_surge_base_years", return_value=4
        ), patch.object(
            daily_refresh, "screen_volume_surge", return_value=(self.pool, [])
        ) as screen, patch.object(
            daily_refresh, "save_volume_surge_cache"
        ) as save:
            daily_refresh.refresh_volume_surge(date(2026, 12, 11))
        self.assertEqual(screen.call_args[1]["base_years"], 4)
        self.assertEqual(save.call_args[1]["base_years"], 4)

    def test_volume_surge_check_requires_rescan_after_base_year_change(self) -> None:
        import daily_refresh

        names = [
            item["name"] for item in daily_refresh._build_sources(date(2026, 12, 11), None)
        ]
        check = daily_refresh._build_sources(date(2026, 12, 11), None)[
            names.index("成交额放大观察扫描")
        ]["check"]
        cache = self.surge_cache()
        with patch.object(
            daily_refresh, "load_volume_surge_cache", return_value=cache
        ), patch.object(
            daily_refresh, "load_volume_surge_base_years", return_value=5
        ):
            self.assertIn("长期基准年数已变更", check()[1])
        with patch.object(
            daily_refresh, "load_volume_surge_cache", return_value=cache
        ), patch.object(
            daily_refresh, "load_volume_surge_base_years", return_value=3
        ):
            self.assertNotIn("长期基准年数已变更", check()[1])

    def test_webhook_configs_are_owner_scoped(self) -> None:
        import daily_refresh

        first = daily_refresh.add_webhook_config(
            "owner-a",
            "https://oapi.dingtalk.com/robot/send?access_token=a",
            note="甲",
        )
        daily_refresh.add_webhook_config(
            "owner-b", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=b"
        )
        self.assertEqual(first["kind"], "dingtalk")
        self.assertEqual(first["keyword"], "底部放量标的")
        self.assertEqual(
            [item["id"] for item in daily_refresh.list_webhook_configs("owner-a")],
            [first["id"]],
        )
        self.assertEqual(len(daily_refresh.list_webhook_configs(is_admin=True)), 2)
        self.assertFalse(daily_refresh.delete_webhook_config(first["id"], "owner-b"))
        self.assertTrue(daily_refresh.delete_webhook_config(first["id"], "owner-a"))
        self.assertEqual(daily_refresh.list_webhook_configs("owner-a"), [])

    def test_duplicate_webhook_rejected(self) -> None:
        import daily_refresh

        url = "https://sctapi.ftqq.com/SCT123.send"
        daily_refresh.add_webhook_config("owner-a", url)
        with self.assertRaises(ValueError):
            daily_refresh.add_webhook_config("owner-b", url)

    def test_stored_webhook_config_is_used_as_target(self) -> None:
        import daily_refresh

        url = "https://oapi.dingtalk.com/robot/send?access_token=stored"
        daily_refresh.add_webhook_config("owner-a", url)
        env = {
            "DINGTALK_WEBHOOK": "",
            "DINGTALK_WEBHOOKS": "",
            "WECOM_WEBHOOKS": "",
        }
        with patch.dict(os.environ, env), patch.object(
            daily_refresh.requests, "post", return_value=self.ok_response()
        ) as post:
            sent = daily_refresh.notify_bottom_volume(self.pool, date(2026, 12, 11), 3)
        self.assertTrue(sent)
        post.assert_called_once()
        self.assertEqual(post.call_args[0][0], url)

    def test_force_nonce_is_consumed_once(self) -> None:
        import daily_refresh

        with tempfile.TemporaryDirectory() as directory:
            nonce_path = Path(directory) / "force_nonces.json"
            claim_dir = Path(directory) / "force_nonce_claims"
            with patch.object(
                daily_refresh, "FORCE_NONCE_PATH", nonce_path
            ), patch.object(daily_refresh, "FORCE_NONCE_CLAIM_DIR", claim_dir):
                self.assertFalse(daily_refresh.force_request_consumed("run-1"))
                self.assertTrue(daily_refresh.claim_force_request("run-1"))
                self.assertFalse(daily_refresh.claim_force_request("run-1"))
                self.assertTrue(daily_refresh.force_request_consumed("run-1"))
                self.assertFalse(daily_refresh.force_request_consumed("run-2"))
                self.assertTrue(daily_refresh.claim_force_request("run-2"))

    def test_force_nonce_claim_is_atomic(self) -> None:
        import daily_refresh

        with tempfile.TemporaryDirectory() as directory:
            nonce_path = Path(directory) / "force_nonces.json"
            claim_dir = Path(directory) / "force_nonce_claims"
            with patch.object(
                daily_refresh, "FORCE_NONCE_PATH", nonce_path
            ), patch.object(daily_refresh, "FORCE_NONCE_CLAIM_DIR", claim_dir):
                with ThreadPoolExecutor(max_workers=8) as executor:
                    results = list(
                        executor.map(
                            lambda _: daily_refresh.claim_force_request("run-concurrent"),
                            range(8),
                        )
                    )
                self.assertEqual(sum(bool(item) for item in results), 1)

    def test_config_value_prefers_environment_over_streamlit_secrets(self) -> None:
        import daily_refresh

        with patch.dict(
            os.environ, {"DINGTALK_WEBHOOKS": "https://from-env.example"}, clear=False
        ), patch(
            "streamlit.secrets", {"DINGTALK_WEBHOOKS": "https://from-secrets.example"}
        ):
            self.assertEqual(
                daily_refresh._config_value("DINGTALK_WEBHOOKS"),
                "https://from-env.example",
            )

    def test_runtime_webhook_configs_are_read_only_sources(self) -> None:
        import daily_refresh

        dingtalk = "https://oapi.dingtalk.com/robot/send?access_token=from-env"
        wecom = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=from-env"
        env = {
            "NOTIFY_ENABLED": "true",
            "DINGTALK_ENABLED": "true",
            "WECOM_ENABLED": "true",
            "DINGTALK_WEBHOOK": "",
            "DINGTALK_WEBHOOKS": dingtalk,
            "WECOM_WEBHOOKS": wecom,
        }
        with patch.dict(os.environ, env, clear=False), patch("streamlit.secrets", {}):
            configs = daily_refresh.runtime_webhook_configs()
        self.assertEqual(
            [(item["kind"], item["webhook"]) for item in configs],
            [("dingtalk", dingtalk), ("wecom", wecom)],
        )
        self.assertTrue(all(item["source"] == "环境变量 / Secrets" for item in configs))

    def test_notification_targets_read_streamlit_secrets(self) -> None:
        import daily_refresh

        url = "https://oapi.dingtalk.com/robot/send?access_token=from-secrets"
        env = {
            "DINGTALK_WEBHOOK": "",
            "DINGTALK_WEBHOOKS": "",
            "WECOM_WEBHOOKS": "",
        }
        with patch.dict(os.environ, env, clear=False), patch(
            "streamlit.secrets", {"DINGTALK_WEBHOOKS": url}
        ), patch.object(
            daily_refresh.requests, "post", return_value=self.ok_response()
        ) as post:
            sent = daily_refresh.notify_bottom_volume(self.pool, date(2026, 12, 11), 3)
        self.assertTrue(sent)
        post.assert_called_once()
        self.assertEqual(post.call_args[0][0], url)

    def test_serverchan_config_posts_form_payload(self) -> None:
        import daily_refresh

        url = "https://sctapi.ftqq.com/SCT456.send"
        daily_refresh.add_webhook_config("owner-a", url)
        env = {
            "DINGTALK_WEBHOOK": "",
            "DINGTALK_WEBHOOKS": "",
            "WECOM_WEBHOOKS": "",
        }
        with patch.dict(os.environ, env), patch.object(
            daily_refresh.requests, "post", return_value=self.ok_response()
        ) as post:
            sent = daily_refresh.notify_bottom_volume(self.pool, date(2026, 12, 11), 3)
        self.assertTrue(sent)
        args, kwargs = post.call_args
        self.assertEqual(args[0], url)
        self.assertIn("data", kwargs)
        self.assertNotIn("json", kwargs)
        self.assertIn("底部放量标的", kwargs["data"]["title"])
        self.assertIn("600001.SH", kwargs["data"]["desp"])


class DailyRefreshTriggerTests(unittest.TestCase):
    def setUp(self) -> None:
        import daily_refresh

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        patcher = patch.object(
            daily_refresh,
            "STATUS_PATH",
            Path(temp_dir.name) / "daily_refresh_status.json",
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.status_path = daily_refresh.STATUS_PATH

    def write_status(self, finished_at: str, *, skipped: bool = False) -> None:
        self.status_path.write_text(
            json.dumps(
                {
                    "finished_at": finished_at,
                    "skipped": skipped,
                    "results": [],
                }
            ),
            encoding="utf-8",
        )

    def test_completed_today_by_beijing_time(self) -> None:
        import daily_refresh

        today = daily_refresh.beijing_today()
        self.write_status(f"{today.isoformat()}T08:00:00+00:00")
        self.assertTrue(daily_refresh.daily_refresh_completed_on(today))
        self.assertFalse(
            daily_refresh.daily_refresh_completed_on(
                date.fromordinal(today.toordinal() - 1)
            )
        )

    def test_skipped_status_does_not_count_as_completed(self) -> None:
        import daily_refresh

        today = daily_refresh.beijing_today()
        self.write_status(f"{today.isoformat()}T08:00:00+00:00", skipped=True)
        self.assertFalse(daily_refresh.daily_refresh_completed_on(today))

    def test_missing_or_invalid_status_does_not_count_as_completed(self) -> None:
        import daily_refresh

        today = daily_refresh.beijing_today()
        self.assertFalse(daily_refresh.daily_refresh_completed_on(today))
        self.status_path.write_text("not json", encoding="utf-8")
        self.assertFalse(daily_refresh.daily_refresh_completed_on(today))


if __name__ == "__main__":
    unittest.main()
