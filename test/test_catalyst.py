# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""消息催化页的纯技术模块单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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


if __name__ == "__main__":
    unittest.main()
