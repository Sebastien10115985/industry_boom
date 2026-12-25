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


def make_candle_daily(
    opens: list[float],
    closes: list[float],
    lows: list[float],
    volumes: list[float],
) -> pd.DataFrame:
    """构造带明确开高低收与成交量的日线帧（收阳/收阴可精确控制）。"""
    dates = pd.date_range("2026-01-01", periods=len(closes), freq="D")
    return pd.DataFrame(
        {
            "date": dates,
            "open": opens,
            "high": [max(o, c) + 1.0 for o, c in zip(opens, closes)],
            "low": lows,
            "close": closes,
            "volume": volumes,
            "hold": [100] * len(closes),
            "settle": closes,
        }
    ).set_index("date")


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

    def test_expected_watch_daily_date_uses_same_day_after_close(self):
        from datetime import datetime, timezone as dt_timezone

        # 北京时间 12-22 周二 16:17（UTC 08:17）盘后：应覆盖当日
        after_close = datetime(2026, 12, 22, 8, 17, tzinfo=dt_timezone.utc)
        self.assertEqual(catalyst.expected_watch_daily_date(after_close), date(2026, 12, 22))
        # 北京时间 12-22 10:00（UTC 02:00）盘中：按上一工作日
        intraday = datetime(2026, 12, 22, 2, 0, tzinfo=dt_timezone.utc)
        self.assertEqual(catalyst.expected_watch_daily_date(intraday), date(2026, 12, 21))
        # 周一盘前：回退到上周五
        monday_morning = datetime(2026, 12, 21, 1, 0, tzinfo=dt_timezone.utc)
        self.assertEqual(catalyst.expected_watch_daily_date(monday_morning), date(2026, 12, 18))

    def test_load_watch_daily_refreshes_to_same_day_after_close(self):
        from datetime import datetime, timezone as dt_timezone

        cached = make_daily([10.0, 11.0]).set_index("date")
        # 缓存截至 12-21，盘后需要覆盖 12-22，应触发联网刷新
        fresh = cached.copy()
        fresh.index = pd.DatetimeIndex(["2026-12-21", "2026-12-22"])
        after_close = datetime(2026, 12, 22, 8, 17, tzinfo=dt_timezone.utc)
        with patch.object(catalyst, "load_daily", return_value=cached), patch.object(
            catalyst,
            "load_or_fetch_daily",
            side_effect=[(cached, "cache", ""), (fresh, "akshare", "")],
        ) as fetch, patch.object(catalyst, "expected_watch_daily_date", return_value=date(2026, 12, 22)):
            result = catalyst.load_watch_daily("601857.SH")
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(fetch.call_args.kwargs.get("force_refresh"), True)
        self.assertEqual(result.index[-1].date(), date(2026, 12, 22))

    def test_load_watch_daily_retries_when_upstream_lags(self):
        """盘后联网首次仍只返回前一日时继续重试，直到覆盖目标日期。"""
        stale = make_daily([10.0, 11.0]).set_index("date")
        stale.index = pd.DatetimeIndex(["2026-12-20", "2026-12-21"])
        fresh = stale.copy()
        fresh.index = pd.DatetimeIndex(["2026-12-20", "2026-12-22"])
        warnings: list[str] = []
        with patch.object(catalyst, "load_daily", return_value=stale), patch.object(
            catalyst,
            "load_or_fetch_daily",
            side_effect=[
                (stale, "cache", ""),
                (stale, "akshare", ""),
                (fresh, "akshare", ""),
            ],
        ) as fetch, patch.object(
            catalyst, "expected_watch_daily_date", return_value=date(2026, 12, 22)
        ), patch.object(catalyst.time, "sleep"):
            result = catalyst.load_watch_daily("601857.SH", warnings)
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(result.index[-1].date(), date(2026, 12, 22))
        self.assertEqual(warnings, [])

    def test_load_watch_daily_warns_when_upstream_never_publishes(self):
        """上游始终未发布目标日期时记录警告，不把滞后数据当成当日结果。"""
        stale = make_daily([10.0, 11.0]).set_index("date")
        stale.index = pd.DatetimeIndex(["2026-12-20", "2026-12-21"])
        warnings: list[str] = []
        with patch.object(catalyst, "load_daily", return_value=stale), patch.object(
            catalyst,
            "load_or_fetch_daily",
            return_value=(stale, "akshare", ""),
        ), patch.object(
            catalyst, "expected_watch_daily_date", return_value=date(2026, 12, 22)
        ), patch.object(catalyst.time, "sleep"):
            result = catalyst.load_watch_daily("601857.SH", warnings)
        self.assertEqual(result.index[-1].date(), date(2026, 12, 21))
        self.assertEqual(len(warnings), 1)
        self.assertIn("上游日线尚未覆盖 2026-12-22", warnings[0])

    def test_ensure_watch_daily_source_ready_waits_for_publish(self):
        """抽样探测过半覆盖目标日期后即就绪；全滞后时返回未就绪说明。"""
        stale = make_daily([10.0, 11.0]).set_index("date")
        stale.index = pd.DatetimeIndex(["2026-12-20", "2026-12-21"])
        fresh = stale.copy()
        fresh.index = pd.DatetimeIndex(["2026-12-20", "2026-12-22"])
        codes = ["601001.SH", "601002.SH", "601003.SH"]
        with patch.object(
            catalyst,
            "fetch_stock_daily",
            side_effect=[stale, stale, stale, fresh, fresh, fresh],
        ), patch.object(catalyst.time, "sleep") as sleep:
            ready, message = catalyst.ensure_watch_daily_source_ready(
                codes, expected=date(2026, 12, 22), probes=3, rounds=3, poll_seconds=1
            )
        self.assertTrue(ready)
        self.assertIn("3/3", message)
        self.assertEqual(sleep.call_count, 1)

        with patch.object(catalyst, "fetch_stock_daily", return_value=stale), patch.object(
            catalyst.time, "sleep"
        ) as sleep:
            ready, message = catalyst.ensure_watch_daily_source_ready(
                codes, expected=date(2026, 12, 22), probes=3, rounds=2, poll_seconds=1
            )
        self.assertFalse(ready)
        self.assertIn("上游日线尚未发布 2026-12-22", message)
        self.assertEqual(sleep.call_count, 1)

    def test_observation_pool_cache_status_tracks_expected_day(self):
        from datetime import datetime, timezone as dt_timezone

        after_close = datetime(2026, 12, 22, 8, 17, tzinfo=dt_timezone.utc)
        stale, detail = catalyst.observation_pool_cache_status("2026-12-21", now=after_close)
        self.assertTrue(stale)
        self.assertIn("应至少至 2026-12-22", detail)
        fresh, _ = catalyst.observation_pool_cache_status("2026-12-22", now=after_close)
        self.assertFalse(fresh)

    def test_pool_cache_as_of_uses_actual_data_date(self):
        """扫描日与数据日不一致时，缓存 as_of 取「数据日期」最大值而非扫描日。"""
        from datetime import datetime, timezone as dt_timezone

        pool = pd.DataFrame(
            [
                {"证券代码": "600001.SH", "数据日期": "2026-12-21"},
                {"证券代码": "600002.SH", "数据日期": "2026-12-22"},
            ]
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bullish_candle_pool.json"
            catalyst.save_bullish_candle_cache(
                pool, [], scanned=2, as_of="2026-12-23", path=path
            )
            cached = catalyst.load_bullish_candle_cache(path)
        self.assertEqual(cached["as_of"], "2026-12-22")
        # 12-23 盘后应覆盖 12-23，缓存实际只到 12-22，判为陈旧以触发补扫
        after_close = datetime(2026, 12, 23, 8, 17, tzinfo=dt_timezone.utc)
        stale, detail = catalyst.observation_pool_cache_status(
            cached["as_of"], now=after_close
        )
        self.assertTrue(stale)
        self.assertIn("应至少至 2026-12-23", detail)

    def test_pool_cache_as_of_falls_back_to_scan_date_when_empty(self):
        empty = pd.DataFrame(columns=list(catalyst.BULLISH_CANDLE_RESULT_COLUMNS))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bullish_candle_pool.json"
            catalyst.save_bullish_candle_cache(
                empty, [], scanned=2, as_of="2026-12-23", path=path
            )
            cached = catalyst.load_bullish_candle_cache(path)
        self.assertEqual(cached["as_of"], "2026-12-23")


class V8WarmupTests(unittest.TestCase):
    def test_warmup_initializes_v8_once(self):
        fake = Mock()
        with patch.dict("sys.modules", {"py_mini_racer": fake}), patch.object(
            catalyst, "_V8_WARMUP_DONE", False
        ):
            catalyst._ensure_v8_ready()
            catalyst._ensure_v8_ready()
        fake.MiniRacer.assert_called_once_with()

    def test_parallel_scans_warm_up_before_thread_pool(self):
        watchlist = pd.DataFrame(
            [{"company_id": "600000.SH", "company_name": "浦发银行", "weighted_score": 1.0}]
        )
        with patch.object(catalyst, "_ensure_v8_ready") as warm, patch.object(
            catalyst, "bullish_candle_signal", return_value=None
        ), patch.object(catalyst, "bottom_volume_signal", return_value=None):
            catalyst.screen_bullish_candles(
                watchlist, daily_loader=lambda code: pd.DataFrame(), max_workers=4
            )
            catalyst.screen_bottom_volume(
                watchlist, daily_loader=lambda code: pd.DataFrame(), max_workers=4
            )
            catalyst.screen_bullish_candles(
                watchlist, daily_loader=lambda code: pd.DataFrame(), max_workers=1
            )
        self.assertEqual(warm.call_count, 2)


class BottomVolumeTests(unittest.TestCase):
    @staticmethod
    def candidate_daily() -> pd.DataFrame:
        """近 300 日：240 日缓跌后 60 日横盘筑底，末 15 日 9 阳 6 阴且阳日放量。"""
        closes = [200.0 - index * 0.6 for index in range(240)] + [50.0] * 60
        lows = [value - 1.0 for value in closes[:240]] + [49.0] * 60
        opens = closes[:]
        volumes = [1000.0] * 300
        # 末 15 日：9 阳 6 阴（占比 60% > 55%），阳日均额显著高于阴日均额，近 3 日放量
        tail_up = [True, False, True, False, True,
                   True, False, True, False, True, False, True, False, True, True]
        tail_volumes = [1000.0] * 5 + [2000.0, 1000.0, 2000.0, 1000.0, 2000.0,
                                       1000.0, 2000.0, 1000.0, 3000.0, 3000.0]
        for offset, is_up in enumerate(tail_up):
            idx = 285 + offset
            opens[idx] = 50.0 if is_up else 51.0
            closes[idx] = 51.0 if is_up else 50.0
            volumes[idx] = tail_volumes[offset]
        return make_candle_daily(opens, closes, lows, volumes)

    def test_stock_source_symbol_conversion(self):
        self.assertEqual(catalyst.stock_source_symbol("000612.SZ"), "sz000612")
        self.assertEqual(catalyst.stock_source_symbol("600938.SH"), "sh600938")
        self.assertEqual(catalyst.stock_source_symbol("830001"), "bj830001")
        self.assertEqual(catalyst.stock_source_symbol("300750"), "sz300750")

    def test_bottom_volume_signal_accepts_all_new_criteria(self):
        signal = catalyst.bottom_volume_signal(self.candidate_daily())
        self.assertIsNotNone(signal)
        self.assertAlmostEqual(signal["近15日收阳占比"], 0.6)
        self.assertGreater(signal["近10日阳阴成交额比"], 1.15)
        self.assertGreater(signal["近3日较前3日放量"], 1.0)
        self.assertNotIn("最新价", signal)
        self.assertNotIn("筑底交易日", signal)
        self.assertNotIn("近3日日均成交额(亿元)", signal)

    def test_bottom_volume_signal_ignores_price_quantile(self):
        """价格分位标准已移除：高位但满足其余口径的标的仍应命中。"""
        base = self.candidate_daily()
        high = base.copy()
        # 整体抬高价格到 250 日高位（保证近 40 日仍不创 250 日新低）
        for column in ("open", "close", "high", "low"):
            high[column] = high[column] + 1000.0
        signal = catalyst.bottom_volume_signal(high)
        self.assertIsNotNone(signal)

    def test_bottom_volume_signal_rejects_short_bottom_low_up_ratio(self):
        base = self.candidate_daily()
        short_bottom = base.copy()
        short_bottom.iloc[-5, short_bottom.columns.get_loc("low")] = 48.0
        self.assertIsNone(catalyst.bottom_volume_signal(short_bottom))

        # 末 15 日改为 8 阳 7 阴（占比 53.3% ≤ 55%）
        low_up = base.copy()
        for idx in range(285, 300):
            is_up = idx < 293
            low_up.iloc[idx, low_up.columns.get_loc("open")] = 50.0 if is_up else 51.0
            low_up.iloc[idx, low_up.columns.get_loc("close")] = 51.0 if is_up else 50.0
        self.assertIsNone(catalyst.bottom_volume_signal(low_up))

    def test_bottom_volume_signal_rejects_weak_up_down_amount_edge(self):
        """收阳日均额未高出收阴日均额 15% 时拒绝。"""
        base = self.candidate_daily()
        flat_amount = base.copy()
        flat_amount["volume"] = 1000.0
        self.assertIsNone(catalyst.bottom_volume_signal(flat_amount))

        marginal = base.copy()
        # 收阳日量 1150、收阴日量 1000 → 阳阴比 1.15，未严格大于 15%
        for idx in range(285, 300):
            row = base.iloc[idx]
            is_up = row["close"] > row["open"]
            marginal.iloc[idx, marginal.columns.get_loc("volume")] = 1150.0 if is_up else 1000.0
        self.assertIsNone(catalyst.bottom_volume_signal(marginal))

    def test_bottom_volume_signal_rejects_no_recent3_expansion(self):
        """近 3 日成交额均值未大于前 3 日均值时拒绝。"""
        base = self.candidate_daily()
        no_expand = base.copy()
        for idx in range(297, 300):
            row = base.iloc[idx]
            is_up = row["close"] > row["open"]
            no_expand.iloc[idx, no_expand.columns.get_loc("volume")] = 2000.0 if is_up else 1000.0
        self.assertIsNone(catalyst.bottom_volume_signal(no_expand))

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
                    "近15日收阳占比": 0.6,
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


class BullishCandleTests(unittest.TestCase):
    @staticmethod
    def candle_daily(up_count: int, days: int = 15) -> pd.DataFrame:
        """末尾 up_count 根为阳线（收盘 > 开盘），其余为阴线。"""
        closes = [9.0] * (days - up_count) + [11.0] * up_count
        frame = make_volume_daily(closes, [value - 1.0 for value in closes], [1000.0] * days)
        frame["open"] = [10.0] * days
        return frame

    def test_defaults_and_result_columns(self):
        self.assertEqual(
            (catalyst.BULLISH_CANDLE_RECENT_DAYS, catalyst.BULLISH_CANDLE_MIN_UP_RATIO),
            (15, 0.70),
        )
        columns = list(catalyst.BULLISH_CANDLE_RESULT_COLUMNS)
        self.assertEqual(columns.index("收阳线天数"), columns.index("综合得分") + 1)
        self.assertEqual(columns[-1], "数据日期")

    def test_signal_applies_strict_70_percent_threshold(self):
        signal = catalyst.bullish_candle_signal(self.candle_daily(11))
        self.assertEqual(signal["收阳线天数"], 11)
        self.assertEqual(signal["数据日期"], "2026-01-15")
        self.assertEqual(catalyst.bullish_candle_signal(self.candle_daily(15))["收阳线天数"], 15)
        self.assertIsNone(catalyst.bullish_candle_signal(self.candle_daily(10)))

    def test_signal_requires_full_window_and_only_uses_recent_days(self):
        self.assertIsNone(catalyst.bullish_candle_signal(self.candle_daily(9, 10)))
        closes = [11.0] * 15 + [9.0] * 15
        frame = make_volume_daily(closes, [value - 1.0 for value in closes], [1000.0] * 30)
        frame["open"] = [10.0] * 30
        self.assertIsNone(catalyst.bullish_candle_signal(frame))

    def test_signal_accepts_custom_window_and_ratio(self):
        signal = catalyst.bullish_candle_signal(
            self.candle_daily(8, 10), recent_days=10, min_up_ratio=0.70
        )
        self.assertEqual(signal["收阳线天数"], 8)
        self.assertIsNone(
            catalyst.bullish_candle_signal(
                self.candle_daily(7, 10), recent_days=10, min_up_ratio=0.70
            )
        )

    def test_screen_bullish_candles_excludes_st_sorts_and_reports_failures(self):
        watchlist = pd.DataFrame(
            {
                "company_id": ["600001.SH", "000002.SZ", "300003.SZ", "600004.SH"],
                "company_name": ["甲", "乙", "*ST建艺", "丙"],
                "weighted_score": [88.0, 77.0, 99.0, 60.0],
                "industry_l3_name": ["行业A"] * 4,
                "rank_model_label": ["成长"] * 4,
            }
        )
        loaded: list[str] = []

        def loader(code: str) -> pd.DataFrame:
            loaded.append(code)
            if code == "600004.SH":
                raise RuntimeError("网络失败")
            return self.candle_daily(12 if code == "600001.SH" else 10)

        progress: list[tuple[int, int]] = []
        result, failures = catalyst.screen_bullish_candles(
            watchlist,
            daily_loader=loader,
            progress=lambda done, total: progress.append((done, total)),
            max_workers=1,
        )
        self.assertEqual(result["证券代码"].tolist(), ["600001.SH"])
        self.assertEqual(result.iloc[0]["收阳线天数"], 12)
        self.assertEqual(list(result.columns), list(catalyst.BULLISH_CANDLE_RESULT_COLUMNS))
        self.assertEqual(loaded, ["600001.SH", "000002.SZ", "600004.SH"])
        self.assertEqual(progress, [(1, 3), (2, 3), (3, 3)])
        self.assertTrue(any("网络失败" in item for item in failures))

    def test_bullish_candle_cache_roundtrip_and_st_filter(self):
        pool = pd.DataFrame(
            [
                {"证券代码": "600001.SH", "公司名称": "甲", "收阳线天数": 13},
                {"证券代码": "600002.SH", "公司名称": "ST龙元", "收阳线天数": 15},
            ]
        )
        universe = pd.DataFrame(
            [
                {"company_id": "600001.SH", "company_name": "甲"},
                {"company_id": "600002.SH", "company_name": "ST龙元"},
            ]
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bullish_candle_pool.json"
            saved = catalyst.save_bullish_candle_cache(
                pool,
                ["300003.SZ 数据不足"],
                scanned=3,
                as_of="2026-12-11",
                universe=universe,
                path=path,
            )
            self.assertEqual(saved, path)
            cached = catalyst.load_bullish_candle_cache(path)
            self.assertIsNone(catalyst.load_bullish_candle_cache(Path(directory) / "missing.json"))
        self.assertIsNotNone(cached)
        self.assertEqual(cached["scanned"], 3)
        self.assertEqual(cached["matched"], 1)
        self.assertEqual(cached["as_of"], "2026-12-11")
        self.assertEqual(cached["failed"], ["300003.SZ 数据不足"])
        self.assertEqual(cached["pool"]["证券代码"].tolist(), ["600001.SH"])
        self.assertEqual(cached["pool"]["收阳线天数"].tolist(), [13])
        self.assertEqual(
            list(cached["pool"].columns), list(catalyst.BULLISH_CANDLE_RESULT_COLUMNS)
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

    def test_recent_listing_amount_signal_applies_1b_threshold(self):
        liquid = make_volume_daily(
            [10.0] * 20, [9.0] * 20, [200_000_000.0] * 20
        )
        signal = catalyst.recent_listing_amount_signal(liquid)
        self.assertIsNotNone(signal)
        self.assertAlmostEqual(signal["近20日日均成交额(亿元)"], 20.0)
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
        liquid = make_volume_daily([10.0] * 20, [9.0] * 20, [200_000_000.0] * 20)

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
        # 消息测试与真实收阳观察缓存解耦；合并场景单独覆盖。
        bullish_patcher = patch.object(
            daily_refresh, "load_bullish_candle_cache", return_value=None
        )
        bullish_patcher.start()
        self.addCleanup(bullish_patcher.stop)
        self.pool = pd.DataFrame(
            [
                {
                    "证券代码": "600001.SH",
                    "公司名称": "甲",
                    "三级行业": "数字芯片设计",
                    "综合得分": 88.0,
                    "近15日收阳占比": 0.6,
                    "近10日阳阴成交额比": 1.45,
                    "近3日较前3日放量": 1.60,
                },
                {
                    "证券代码": "600002.SZ",
                    "公司名称": "乙",
                    "三级行业": "白酒",
                    "综合得分": 76.5,
                    "近15日收阳占比": 0.6,
                    "近10日阳阴成交额比": 1.25,
                    "近3日较前3日放量": 1.30,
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
            keyword="收阳放量标的",
            max_items=1,
        )
        self.assertIn("收阳放量标的｜2026-12-11", text)
        self.assertIn("命中 2 只（扫描 3 只）", text)
        self.assertIn("甲｜数字芯片设计", text)
        self.assertNotIn("600001.SH", text)
        self.assertIn("综合得分 88.00", text)
        self.assertIn("近15日收阳 60.0%", text)
        self.assertIn("阳阴成交额比 1.45", text)
        self.assertIn("近3日放量 1.60", text)
        self.assertNotIn("600002.SZ", text)
        self.assertIn("仅展示前 1 只", text)

    def test_build_bottom_volume_text_drops_markdown_heading(self) -> None:
        from daily_refresh import build_bottom_volume_text

        text = build_bottom_volume_text(
            self.pool, date(2026, 12, 11), scanned=3, keyword="收阳放量标的", max_items=1
        )
        self.assertTrue(text.startswith("收阳放量标的｜2026-12-11"))
        self.assertNotIn("###", text)

    def test_notify_bottom_volume_posts_once_with_markdown_payload(self) -> None:
        import daily_refresh

        env = {
            "NOTIFY_ENABLED": "true",
            "DINGTALK_ENABLED": "true",
            "DINGTALK_WEBHOOKS": "https://oapi.dingtalk.com/robot/send?access_token=test",
            "DINGTALK_KEYWORD": "收阳放量标的",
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
        self.assertIn("收阳放量标的", kwargs["json"]["markdown"]["text"])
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
            "DINGTALK_KEYWORD": "收阳放量标的",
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
        self.assertTrue(all("收阳放量标的" in json.dumps(item, ensure_ascii=False) for item in payloads))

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
                    "近15日收阳占比": 0.6,
                    "近10日阳阴成交额比": 1.45,
                    "近3日较前3日放量": 1.60,
                },
                {
                    "证券代码": "600002.SH",
                    "公司名称": "甲",
                    "综合得分": 76.5,
                    "近15日收阳占比": 0.6,
                    "近10日阳阴成交额比": 1.25,
                    "近3日较前3日放量": 1.30,
                },
            ]
        )
        env = {
            "NOTIFY_ENABLED": "true",
            "DINGTALK_ENABLED": "true",
            "DINGTALK_WEBHOOKS": "https://oapi.dingtalk.com/robot/send?access_token=test",
            "DINGTALK_KEYWORD": "收阳放量标的",
            "WECOM_WEBHOOKS": "",
        }
        with patch.dict(os.environ, env), patch.object(
            daily_refresh.requests, "post", return_value=self.ok_response()
        ) as post:
            self.assertTrue(daily_refresh.notify_bottom_volume(pool, date(2026, 12, 11), 3))
            text = post.call_args[1]["json"]["markdown"]["text"]
            self.assertIn("甲", text)
            self.assertNotIn("ST龙元", text)
            self.assertNotIn("600001.SH", text)
            self.assertNotIn("600002.SH", text)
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
        self.assertIn("甲", text)
        self.assertNotIn("600002.SH", text)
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
    def bullish_cache() -> dict:
        return {
            "as_of": "2026-12-11",
            "pool": pd.DataFrame(
                [
                    {"证券代码": "000408.SZ", "公司名称": "藏格矿业", "三级行业": "钾肥", "收阳线天数": 13},
                    {"证券代码": "600001.SH", "公司名称": "ST龙元", "三级行业": "基础建设", "收阳线天数": 15},
                ]
            ),
        }

    def test_build_bullish_candle_section_handles_missing_and_empty_cache(self) -> None:
        from daily_refresh import build_bullish_candle_section

        self.assertIn("暂无扫描结果", build_bullish_candle_section(None))
        self.assertIn(
            "本次无符合条件标的",
            build_bullish_candle_section({"as_of": "2026-12-11", "pool": pd.DataFrame()}),
        )

    def test_build_bullish_candle_section_labels_up_days(self) -> None:
        from daily_refresh import build_bullish_candle_section

        text = build_bullish_candle_section(self.bullish_cache(), max_items=2)
        self.assertIn("收阳观察（2026-12-11）：命中 1 只", text)
        self.assertIn("藏格矿业｜钾肥｜收阳线 13/15", text)
        self.assertNotIn("000408.SZ", text)
        self.assertNotIn("ST龙元", text)

    def test_build_bottom_volume_message_merges_bullish_section(self) -> None:
        import daily_refresh

        with patch.object(
            daily_refresh, "load_bullish_candle_cache", return_value=self.bullish_cache()
        ):
            text = daily_refresh.build_bottom_volume_message(
                self.pool, date(2026, 12, 11), scanned=3, max_items=1
            )
        self.assertTrue(text.startswith("### 收阳放量标的｜2026-12-11"))
        self.assertIn("收阳观察（2026-12-11）：命中 1 只", text)
        self.assertIn("藏格矿业｜钾肥", text)
        self.assertIn("收阳线 13/15", text)
        self.assertNotIn("ST龙元", text)
        self.assertIn("仅展示前 1 只", text)
        self.assertEqual(text.count("###"), 1)

    def test_notify_bottom_volume_posts_one_merged_message_when_only_bullish_hits(self) -> None:
        import daily_refresh

        env = {
            "NOTIFY_ENABLED": "true",
            "DINGTALK_ENABLED": "true",
            "DINGTALK_WEBHOOKS": "https://oapi.dingtalk.com/robot/send?access_token=test",
            "DINGTALK_KEYWORD": "收阳放量标的",
            "WECOM_WEBHOOKS": "",
        }
        with patch.dict(os.environ, env), patch.object(
            daily_refresh, "load_bullish_candle_cache", return_value=self.bullish_cache()
        ), patch.object(
            daily_refresh.requests, "post", return_value=self.ok_response()
        ) as post:
            self.assertTrue(
                daily_refresh.notify_bottom_volume(pd.DataFrame(), date(2026, 12, 11), 3)
            )
        post.assert_called_once()
        payload = post.call_args[1]["json"]["markdown"]
        self.assertIn("收阳放量标的", payload["title"])
        self.assertIn("收阳放量标的：命中 0 只", payload["text"])
        self.assertIn("收阳观察", payload["text"])
        self.assertIn("藏格矿业｜钾肥", payload["text"])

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
            daily_refresh, "load_bullish_candle_cache", return_value=empty
        ), patch.object(daily_refresh.requests, "post") as post:
            self.assertFalse(
                daily_refresh.notify_bottom_volume(pd.DataFrame(), date(2026, 12, 11), 3)
            )
        post.assert_not_called()

    def test_refresh_bullish_candles_saves_cache_without_notifying(self) -> None:
        import daily_refresh

        universe = pd.DataFrame([{"company_id": "600001.SH"}])
        with patch.object(
            daily_refresh, "_bullish_candle_source", return_value=universe
        ), patch.object(
            daily_refresh, "screen_bullish_candles", return_value=(self.pool, [])
        ) as screen, patch.object(
            daily_refresh, "save_bullish_candle_cache"
        ) as save, patch.object(
            daily_refresh, "notify_bottom_volume"
        ) as notify:
            daily_refresh.refresh_bullish_candles(date(2026, 12, 11))
        screen.assert_called_once()
        save.assert_called_once()
        self.assertEqual(save.call_args[1]["as_of"], "2026-12-11")
        self.assertEqual(save.call_args[1]["scanned"], 1)
        notify.assert_not_called()

    def test_build_sources_scans_bullish_before_bottom_volume(self) -> None:
        import daily_refresh

        sources = daily_refresh._build_sources(date(2026, 12, 11), None)
        names = [item["name"] for item in sources]
        self.assertLess(names.index("收阳观察扫描"), names.index("收阳放量观察扫描"))
        bullish = sources[names.index("收阳观察扫描")]
        self.assertEqual(bullish["check"](), (True, "本地无收阳观察扫描缓存"))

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
        self.assertEqual(first["keyword"], "收阳放量标的")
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
        self.assertIn("收阳放量标的", kwargs["data"]["title"])
        self.assertIn("甲｜数字芯片设计", kwargs["data"]["desp"])
        self.assertNotIn("600001.SH", kwargs["data"]["desp"])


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


class SWConstituentsScheduleTests(unittest.TestCase):
    def test_check_runs_once_per_day(self) -> None:
        import daily_refresh

        today = date(2026, 12, 22)
        with patch.object(daily_refresh, "_sw_snapshot_date", return_value="2026-11-12"):
            stale, _ = daily_refresh.sw_constituents_check(today=today)
            self.assertTrue(stale)
        with patch.object(daily_refresh, "_sw_snapshot_date", return_value=""):
            stale, _ = daily_refresh.sw_constituents_check(today=today)
            self.assertTrue(stale)
        with patch.object(daily_refresh, "_sw_snapshot_date", return_value="2026-12-22"):
            stale, _ = daily_refresh.sw_constituents_check(today=today)
            self.assertFalse(stale)  # 同日重跑不重复抓取
        with patch.object(daily_refresh, "_sw_snapshot_date", return_value="2026-12-21"):
            stale, _ = daily_refresh.sw_constituents_check(today=today)
            self.assertTrue(stale)

    def test_refresh_runs_freeze_then_research_merge(self) -> None:
        import daily_refresh

        with patch.object(daily_refresh.subprocess, "run") as run:
            daily_refresh.refresh_sw_constituents()
        self.assertEqual(run.call_count, 2)
        first = run.call_args_list[0].args[0]
        second = run.call_args_list[1].args[0]
        self.assertIn("--all", first)
        self.assertIn("--sleep", first)
        self.assertIn("--snapshot", second)
        self.assertEqual(
            run.call_args_list[0].kwargs["timeout"],
            daily_refresh.SW_CONSTITUENTS_TIMEOUT_SECONDS,
        )

    def test_build_sources_runs_constituents_last(self) -> None:
        import daily_refresh

        sources = daily_refresh._build_sources(date(2026, 12, 15), None)
        last = sources[-1]
        self.assertEqual(last["name"], "申万三级行业成份股（每日）")
        self.assertEqual(last["update"], daily_refresh.refresh_sw_constituents)
        with patch.object(daily_refresh, "_sw_snapshot_date", return_value="2026-11-12"):
            stale, _ = last["check"]()
        self.assertTrue(stale)

    def test_build_sources_includes_daily_turnover(self) -> None:
        import daily_refresh

        sources = daily_refresh._build_sources(date(2026, 12, 22), None)
        names = [item["name"] for item in sources]
        turnover = sources[names.index("A股每日换手率")]
        with patch.object(
            daily_refresh, "load_cached_daily_turnover",
            return_value=pd.DataFrame({"date": ["2026-12-22"]}),
        ):
            stale, _ = turnover["check"]()
        self.assertFalse(stale)
        with patch.object(
            daily_refresh, "load_cached_daily_turnover",
            return_value=pd.DataFrame(columns=["date", "turnover_rate", "amount_yi", "market_cap_yi"]),
        ):
            stale, _ = turnover["check"]()
        self.assertTrue(stale)


class InternalSchedulerTests(unittest.TestCase):
    """云端内嵌定时调度：固定每天 17 点、测试防护与单例。"""

    def setUp(self):
        import daily_refresh

        self.daily_refresh = daily_refresh
        daily_refresh._scheduler_started = False
        daily_refresh._scheduler_thread = None
        daily_refresh._scheduler_last_run = ""

    def tearDown(self):
        self.daily_refresh._scheduler_started = False
        self.daily_refresh._scheduler_thread = None
        self.daily_refresh._scheduler_last_run = ""

    def test_scheduler_status_reports_state(self):
        dr = self.daily_refresh
        status = dr.scheduler_status()
        self.assertTrue(status["running_under_tests"])
        self.assertFalse(status["started"])
        self.assertFalse(status["thread_alive"])
        self.assertGreater(status["next_run_in_seconds"], 0)
        self.assertIn("17:00", status["schedule"])
        self.assertTrue(status["beijing_now"])
        self.assertEqual(status["last_run"], "（本进程内尚未触发）")

    def test_seconds_until_next_run_before_17(self):
        from datetime import datetime

        dr = self.daily_refresh
        now = datetime(2026, 12, 24, 9, 0, tzinfo=dr.BEIJING_TZ)
        self.assertAlmostEqual(dr._seconds_until_next_run(now), 8 * 3600)

    def test_seconds_until_next_run_just_before_17(self):
        from datetime import datetime

        dr = self.daily_refresh
        now = datetime(2026, 12, 24, 16, 59, tzinfo=dr.BEIJING_TZ)
        self.assertAlmostEqual(dr._seconds_until_next_run(now), 60)

    def test_seconds_until_next_run_after_17_rolls_to_next_day(self):
        from datetime import datetime

        dr = self.daily_refresh
        now = datetime(2026, 12, 24, 17, 20, tzinfo=dr.BEIJING_TZ)
        expected = (
            datetime(2026, 12, 25, 17, 0, tzinfo=dr.BEIJING_TZ) - now
        ).total_seconds()
        self.assertAlmostEqual(dr._seconds_until_next_run(now), expected)

    def test_scheduler_skipped_under_tests(self):
        dr = self.daily_refresh
        # 当前就在 unittest 中运行，_running_under_tests() 为 True，应直接跳过
        self.assertTrue(dr._running_under_tests())
        self.assertFalse(dr.start_background_scheduler())
        self.assertFalse(dr._scheduler_started)

    def test_scheduler_singleton_starts_single_thread(self):
        dr = self.daily_refresh
        with patch.object(dr, "_running_under_tests", return_value=False):
            with patch.object(dr.threading, "Thread") as thread_cls:
                instance = thread_cls.return_value
                self.assertTrue(dr.start_background_scheduler())
                self.assertTrue(dr.start_background_scheduler())
                self.assertEqual(thread_cls.call_count, 1)
                instance.start.assert_called_once()
                self.assertTrue(dr._scheduler_started)

    def test_run_refresh_safely_invokes_main_once(self):
        dr = self.daily_refresh
        with patch.object(dr, "main") as mock_main:
            dr._run_refresh_safely()
            mock_main.assert_called_once()

    def test_run_refresh_safely_swallows_exception(self):
        dr = self.daily_refresh
        with patch.object(dr, "main", side_effect=RuntimeError("boom")):
            dr._run_refresh_safely()  # 不应抛出，避免守护线程退出

    def test_run_refresh_safely_skips_when_locked(self):
        dr = self.daily_refresh
        dr._refresh_run_lock.acquire()
        try:
            with patch.object(dr, "main") as mock_main:
                dr._run_refresh_safely()
                mock_main.assert_not_called()
        finally:
            dr._refresh_run_lock.release()


if __name__ == "__main__":
    unittest.main()