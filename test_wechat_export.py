"""公众号导出模块的单元测试。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

import altair as alt
import pandas as pd

import wechat_export


class WechatExportTests(unittest.TestCase):
    def test_safe_filename_keeps_chinese_and_replaces_illegal_chars(self):
        self.assertEqual(
            wechat_export.safe_filename('牛熊/曲线:2026?'), "牛熊_曲线_2026"
        )

    def test_dated_names_use_yyyymmdd(self):
        day = date(2026, 12, 3)
        self.assertEqual(wechat_export.dated_folder_name(day), "gzh20261203")
        self.assertEqual(
            wechat_export.dated_markdown_name(day),
            "A股牛熊-行业景气度-重点出口商品-流动性分析数据-20261203.md",
        )

    def test_prepare_chart_inlines_named_dataset_and_fixes_width(self):
        frame = pd.DataFrame(
            {
                "date": pd.to_datetime(["2026-01-01", "2026-02-01"]),
                "value": [1.0, 2.0],
            }
        )
        rendered = (
            alt.Chart(frame)
            .mark_line()
            .encode(x="date:T", y="value:Q")
            .properties(width="container", height=150)
        )
        mutated = alt.Chart.from_dict(rendered.to_dict())
        prepared = wechat_export.prepare_chart(mutated, width=640)
        spec = prepared.to_dict()
        self.assertEqual(spec.get("width"), 640)
        data = spec.get("data") or {}
        datasets = spec.get("datasets") or {}
        values = data.get("values") if "values" in data else datasets.get(data.get("name"), [])
        self.assertEqual(len(values), 2)
        self.assertIn("date", values[0])

    def test_commodity_score_series_and_note(self):
        self.assertEqual(
            [item["code"] for item in wechat_export.COMMODITY_SCORE_SERIES],
            ["SC0", "CU0", "AU0", "AG0", "LC0"],
        )
        note = wechat_export.COMMODITY_SCORE_NOTE
        self.assertIn("200p − 100", note)
        self.assertIn("250 个交易日", note)
        self.assertIn("深灰虚线", note)

    def test_prosperity_export_frame_keeps_only_requested_columns(self):
        frame = pd.DataFrame(
            {
                "景气度": [80.0],
                "统计行业大类": ["计算机、通信和其他电子设备制造业"],
                "景气度趋势": [[1.0, 2.0]],
                "营业收入（亿元）": [1234.5],
                "数据说明": ["很长的说明"],
                "营收增长率（最新月）": [12.3],
                "利润增长率（最新月）": [45.6],
                "工业增加值增长率（最新月）": [7.8],
                "有效月数": [6],
            }
        )
        result = wechat_export.prosperity_export_frame(frame)
        self.assertEqual(list(result.columns), list(wechat_export.PROSPERITY_EXPORT_COLUMNS))
        self.assertEqual(
            result.iloc[0]["统计行业大类"], "计算机、通信和其他电子设备制造业"
        )
        self.assertEqual(result.iloc[0]["营收增长率（最新月）"], 12.3)
        self.assertEqual(result.iloc[0]["工业增加值增长率（最新月）"], 7.8)
        self.assertNotIn("数据说明", result.columns)
        self.assertNotIn("景气度趋势", result.columns)
        self.assertIn("数据说明", frame.columns)
        self.assertIsNone(wechat_export.prosperity_export_frame(None))

    def test_bottom_volume_note_and_columns(self):
        note = wechat_export.BOTTOM_VOLUME_NOTE
        for fragment in ("250 个交易日", "15%", "40 个交易日", "成交额代理", "连续 3 日"):
            self.assertIn(fragment, note)
        self.assertEqual(
            list(wechat_export.BOTTOM_VOLUME_TABLE_COLUMNS)[:3],
            ["证券代码", "公司名称", "三级行业"],
        )

    def test_format_bottom_volume_frame_formats_values(self):
        frame = pd.DataFrame(
            {
                "证券代码": ["600001.SH"],
                "公司名称": ["甲"],
                "三级行业": ["行业A"],
                "综合得分": [88.0],
                "最新价": [50.0],
                "250日价格分位": [0.123],
                "筑底交易日": [59],
                "连续放量天数": [3],
                "近5日日均成交额(亿元)": [1.2345],
                "数据日期": ["2026-12-04"],
            }
        )
        result = wechat_export.format_bottom_volume_frame(frame)
        self.assertEqual(list(result.columns), list(wechat_export.BOTTOM_VOLUME_TABLE_COLUMNS))
        self.assertEqual(result.iloc[0]["综合得分"], "88.00")
        self.assertEqual(result.iloc[0]["最新价"], "50.00")
        self.assertEqual(result.iloc[0]["250日价格分位"], "12.3%")
        self.assertEqual(result.iloc[0]["筑底交易日"], "59")
        self.assertEqual(result.iloc[0]["连续放量天数"], "3")
        self.assertEqual(result.iloc[0]["近5日日均成交额(亿元)"], "1.23")
        self.assertTrue(wechat_export.format_bottom_volume_frame(None).empty)

    def test_build_bottom_volume_table_chart_serializes_cells(self):
        frame = pd.DataFrame(
            {
                "证券代码": ["600001.SH"],
                "公司名称": ["甲"],
                "综合得分": [88.0],
                "最新价": [50.0],
                "250日价格分位": [0.123],
                "筑底交易日": [59],
                "连续放量天数": [3],
                "近5日日均成交额(亿元)": [1.2345],
                "数据日期": ["2026-12-04"],
            }
        )
        chart = wechat_export.build_bottom_volume_table_chart(frame, max_rows=2)
        self.assertIsNotNone(chart)
        prepared = wechat_export.prepare_chart(chart, width=None)
        spec = prepared.to_dict()
        self.assertIn("text", str(spec.get("mark")))
        data = spec.get("data") or {}
        datasets = spec.get("datasets") or {}
        values = data.get("values") if "values" in data else datasets.get(data.get("name"), [])
        self.assertEqual(len(values), 2 * len(wechat_export.BOTTOM_VOLUME_TABLE_COLUMNS))
        self.assertTrue(any(cell["text"] == "证券代码" for cell in values))
        self.assertTrue(any(cell["text"] == "600001.SH" for cell in values))

    def test_prepare_chart_inlines_nested_layer_datasets(self):
        frame = pd.DataFrame(
            {
                "date": pd.to_datetime(["2026-12-01", "2026-12-02"]),
                "value": [1.0, 2.0],
            }
        )
        line = alt.Chart(frame).mark_line().encode(x="date:T", y="value:Q")
        point = alt.Chart(frame.tail(1)).mark_point().encode(x="date:T", y="value:Q")
        chart = alt.layer(line, point).properties(height=150)
        prepared = wechat_export.prepare_chart(chart, width=640)
        spec = prepared.to_dict()
        self.assertEqual(len(spec.get("layer", [])), 2)
        self.assertEqual(len(spec["layer"][0]["data"]["values"]), 2)
        self.assertEqual(len(spec["layer"][1]["data"]["values"]), 1)

    def test_frame_to_markdown_escapes_and_limits_rows(self):
        frame = pd.DataFrame(
            {
                "名称": ["A|B", "换行\n测试", "第三行"],
                "数值": [1, 2, 3],
            }
        )
        markdown = wechat_export.frame_to_markdown(frame, max_rows=2)
        self.assertIn("A\\|B", markdown)
        self.assertIn("换行 测试", markdown)
        self.assertIn("仅展示前 2 行", markdown)

    def test_export_blocks_writes_markdown_and_images(self):
        frame = pd.DataFrame({"指标": ["分数"], "值": [12.3]})
        chart = (
            alt.Chart(pd.DataFrame({"x": [1, 2], "y": [2, 1]}))
            .mark_line()
            .encode(x="x:Q", y="y:Q")
        )
        blocks = [
            {"kind": "heading", "title": "风险预警"},
            {"kind": "text", "content": "说明文字"},
            {"kind": "image", "name": "历史综合分曲线", "chart": chart},
            {"kind": "table", "frame": frame},
        ]
        with tempfile.TemporaryDirectory() as directory:
            result = wechat_export.export_blocks(blocks, output_dir=directory)
            markdown_path = Path(result["markdown"])
            content = markdown_path.read_text(encoding="utf-8")
            self.assertTrue((Path(directory) / "历史综合分曲线.png").exists())
            self.assertIn("![历史综合分曲线](历史综合分曲线.png)", content)
            self.assertIn("说明文字", content)
            self.assertIn("| 指标 | 值 |", content)
            self.assertEqual(len(result["images"]), 1)

    def test_export_blocks_writes_into_dated_subdir(self):
        day = date(2026, 12, 3)
        folder = wechat_export.dated_folder_name(day)
        markdown_name = wechat_export.dated_markdown_name(day)
        chart = alt.Chart(pd.DataFrame({"x": [1, 2], "y": [2, 1]})).mark_line().encode(
            x="x:Q", y="y:Q"
        )
        with tempfile.TemporaryDirectory() as directory:
            result = wechat_export.export_blocks(
                [{"kind": "image", "name": "曲线", "chart": chart}],
                output_dir=directory,
                subdir=folder,
                markdown_name=markdown_name,
            )
            target = Path(directory) / folder
            self.assertEqual(Path(result["markdown"]), target / markdown_name)
            self.assertTrue((target / "曲线.png").exists())
            content = (target / markdown_name).read_text(encoding="utf-8")
            self.assertTrue(content.startswith(f"# {Path(markdown_name).stem}"))


    def test_daily_cache_status_uses_previous_business_day(self):
        monday = date(2026, 12, 7)
        self.assertEqual(wechat_export.previous_business_day(monday), date(2026, 12, 4))
        self.assertEqual(wechat_export.previous_business_day(date(2026, 12, 5)), date(2026, 12, 4))
        stale, detail = wechat_export.daily_cache_status("2026-12-03", today=monday)
        self.assertTrue(stale)
        self.assertIn("2026-12-04", detail)
        stale, _ = wechat_export.daily_cache_status(pd.Timestamp("2026-12-04"), today=monday)
        self.assertFalse(stale)

    def test_monthly_cache_status_respects_release_day(self):
        late_day = date(2026, 12, 20)
        self.assertEqual(
            wechat_export.expected_report_month(late_day, release_day=18), "2026-11"
        )
        stale, detail = wechat_export.monthly_cache_status(
            "2026-10", release_day=18, today=late_day
        )
        self.assertTrue(stale)
        self.assertIn("2026-11", detail)
        stale, _ = wechat_export.monthly_cache_status(
            "2026-11-01", release_day=18, today=late_day
        )
        self.assertFalse(stale)
        stale, _ = wechat_export.monthly_cache_status(
            "2026-10", release_day=18, today=date(2026, 12, 3)
        )
        self.assertFalse(stale)

    def test_refresh_stale_sources_updates_only_stale_and_continues_on_failure(self):
        day = date(2026, 12, 7)
        state = {"latest": "2026-12-03"}
        calls: list[str] = []

        def stale_check():
            return wechat_export.daily_cache_status(state["latest"], today=day)

        def update_a():
            calls.append("A")
            state["latest"] = "2026-12-04"

        def update_c():
            calls.append("C")
            raise RuntimeError("网络失败")

        sources = [
            {"name": "A", "check": stale_check, "update": update_a},
            {"name": "B", "check": lambda: (False, "本地截至 2026-12-04"), "update": lambda: calls.append("B")},
            {"name": "C", "check": lambda: (True, "本地无缓存"), "update": update_c},
        ]
        results = wechat_export.refresh_stale_sources(sources)
        self.assertEqual(calls, ["A", "C"])
        self.assertEqual([item["status"] for item in results], ["updated", "current", "failed"])
        self.assertIn("更新后：本地截至 2026-12-04", results[0]["detail"])
        self.assertIn("沿用缓存", results[2]["detail"])
        self.assertIn("网络失败", results[2]["detail"])


    def test_refresh_marks_still_stale_source_as_attempted(self):
        sources = [
            {
                "name": "仍滞后",
                "check": lambda: (True, "本地截至 2026-11-27"),
                "update": lambda: None,
            }
        ]
        results = wechat_export.refresh_stale_sources(sources)
        self.assertEqual(results[0]["status"], "updated_stale")
        self.assertIn("仍未到最新周期", results[0]["detail"])


if __name__ == "__main__":
    unittest.main()
