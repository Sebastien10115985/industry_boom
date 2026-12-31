# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""公众号导出模块的单元测试。"""

from __future__ import annotations

import base64
import tempfile
import unittest
from datetime import date
from pathlib import Path

import altair as alt
import pandas as pd

import wechat_export


class WechatExportTests(unittest.TestCase):
    def test_bottom_volume_note_uses_full_watchlist_scope(self):
        self.assertIn("全部观察库标的", wechat_export.BOTTOM_VOLUME_NOTE)
        self.assertIn("已排除 ST", wechat_export.BOTTOM_VOLUME_NOTE)
        self.assertNotIn("综合得分大于 60", wechat_export.BOTTOM_VOLUME_NOTE)

    def test_safe_filename_translates_chinese_to_english(self):
        self.assertEqual(wechat_export.safe_filename("牛熊游标卡尺"), "regime-gauge")
        self.assertEqual(
            wechat_export.safe_filename("原始指标走势-M1-M2同比剪刀差"),
            "indicator-m1-m2-gap",
        )
        self.assertEqual(
            wechat_export.safe_filename("通缩指数原始指标-全国规模以上工业产能利用率"),
            "deflation-capacity-utilization",
        )
        self.assertEqual(wechat_export.safe_filename("原油分值曲线"), "crude-oil-score")
        self.assertEqual(wechat_export.safe_filename(""), "image")

    def test_filter_brief_blocks_removes_low_frequency_sections(self):
        blocks = [
            {"kind": "heading", "title": "风险预警"},
            {"kind": "image", "name": "牛熊游标卡尺"},
            {"kind": "heading", "title": "当日五指数明细", "level": 3},
            {"kind": "table", "frame": pd.DataFrame({"a": [1]})},
            {"kind": "image", "name": "沪深300期货指数IF主力K线与成交量"},
            {"kind": "heading", "title": "流动性分析"},
            {"kind": "heading", "title": "原始指标走势", "level": 3},
            {"kind": "heading", "title": "银行间存款7天回购利率DR007", "level": 4},
            {"kind": "image", "name": "原始指标走势-银行间存款7天回购利率DR007"},
            {"kind": "heading", "title": "两融余额与同比", "level": 4},
            {"kind": "image", "name": "原始指标走势-两融余额与同比"},
            {"kind": "heading", "title": "通缩指数", "level": 3},
            {"kind": "image", "name": "通缩指数曲线"},
            {"kind": "heading", "title": "行业景气与详情"},
            {"kind": "heading", "title": "海关数据"},
            {"kind": "heading", "title": "国税数据"},
            {"kind": "heading", "title": "大宗商品价格"},
            {"kind": "image", "name": "原油分值曲线"},
            {"kind": "heading", "title": "观察库"},
            {"kind": "heading", "title": "A股换手率", "level": 3},
            {"kind": "image", "name": "A股总换手率历史"},
            {"kind": "heading", "title": "公网地址"},
            {"kind": "heading", "title": "免责声明"},
        ]
        result = wechat_export.filter_brief_blocks(blocks)
        titles = [str(block.get("title") or block.get("name") or "") for block in result]
        self.assertNotIn("当日五指数明细", titles)
        self.assertIn("原始指标走势-两融余额与同比", titles)
        self.assertIn("两融余额与同比", titles)
        self.assertNotIn("原始指标走势-银行间存款7天回购利率DR007", titles)
        self.assertNotIn("银行间存款7天回购利率DR007", titles)
        self.assertNotIn("通缩指数", titles)
        self.assertNotIn("行业景气与详情", titles)
        self.assertNotIn("海关数据", titles)
        self.assertNotIn("国税数据", titles)
        self.assertIn("A股换手率", titles)
        self.assertIn("A股总换手率历史", titles)
        self.assertIn("大宗商品价格", titles)
        self.assertIn("公网地址", titles)

    def test_filter_brief_blocks_drops_prosperity_customs_tax_without_deflation(self):
        """通缩指数已从全量导出移除，快讯须直接按「行业景气与详情」剔除后三块。"""
        blocks = [
            {"kind": "heading", "title": "风险预警"},
            {"kind": "heading", "title": "流动性分析"},
            {"kind": "heading", "title": "行业景气与详情"},
            {"kind": "text", "content": "行业景气度说明"},
            {"kind": "heading", "title": "景气排名表", "level": 3},
            {"kind": "table", "frame": pd.DataFrame({"a": [1]})},
            {"kind": "heading", "title": "海关数据"},
            {"kind": "text", "content": "海关说明"},
            {"kind": "heading", "title": "国税数据"},
            {"kind": "text", "content": "国税说明"},
            {"kind": "heading", "title": "大宗商品价格"},
            {"kind": "heading", "title": "观察库"},
            {"kind": "heading", "title": "收阳放量观察", "level": 3},
            {"kind": "heading", "title": "收阳观察", "level": 3},
            {"kind": "heading", "title": "公网地址"},
            {"kind": "heading", "title": "免责声明"},
        ]
        result = wechat_export.filter_brief_blocks(blocks)
        titles = [str(block.get("title") or block.get("name") or "") for block in result]
        for removed in ("行业景气与详情", "行业景气度说明", "景气排名表", "海关数据", "海关说明", "国税数据", "国税说明"):
            self.assertNotIn(removed, titles)
        self.assertIn("大宗商品价格", titles)
        self.assertIn("观察库", titles)
        self.assertIn("收阳放量观察", titles)
        self.assertIn("收阳观察", titles)
        self.assertNotIn("通缩指数", titles)
        self.assertEqual(len(result), 8)

    def test_dated_names_use_yyyymmdd(self):
        day = date(2026, 12, 3)
        self.assertEqual(wechat_export.dated_folder_name(day), "gzh20261203")
        self.assertEqual(
            wechat_export.dated_markdown_name(day),
            "A股牛熊-行业景气度-重点出口商品-流动性分析数据-20261203.md",
        )

    def test_wechat_observation_sections_are_grouped_before_public_url(self):
        app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
            encoding="utf-8"
        )
        export_block = app_source.split("def _export_wechat_content", 1)[1].split(
            "\nwith st.sidebar:", 1
        )[0]
        ordered_fragments = (
            '"title": "大宗商品价格"',
            '"title": "观察库"',
            '"title": "收阳放量观察"',
            '"收阳放量观察标的池"',
            "可在部署的公网环境上配置webhook，每日接收推送消息。",
            '"title": "收阳观察"',
            '"收阳观察标的池"',
            '"title": "A股换手率"',
            '"A股总换手率历史"',
            '"A股每日换手率"',
            '"title": "公网地址"',
        )
        positions = [export_block.index(fragment) for fragment in ordered_fragments]
        self.assertEqual(positions, sorted(positions))
        self.assertIn(
            'blocks.append({"kind": "heading", "title": "观察库"})', export_block
        )
        self.assertIn(
            "可在部署的公网环境上配置webhook，每日接收推送消息。", export_block
        )
        self.assertIn('"kind": "note"', export_block)
        # 「收阳观察」两块与「A股换手率」仅股票快讯版本保留，全面数据版本偏宏观不含
        brief_section = export_block.split('if version == "brief":', 1)[1].split(
            "# ---- 公网地址 ----", 1
        )[0]
        self.assertIn('"title": "收阳观察"', brief_section)
        self.assertIn('"收阳观察标的池"', brief_section)
        self.assertIn('"title": "A股换手率"', brief_section)
        self.assertIn('"A股总换手率历史"', brief_section)
        self.assertIn('"A股每日换手率"', brief_section)
        self.assertEqual(export_block.count('"title": "A股换手率"'), 1)

    def test_export_controls_live_in_form_to_avoid_full_rerun(self):
        app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
            encoding="utf-8"
        )
        sidebar = app_source.split("\nwith st.sidebar:", 2)[-1]
        self.assertIn('with st.form("wechat_export_form"):', sidebar)
        self.assertIn('st.radio(', sidebar)
        self.assertIn('key="wechat_export_version"', sidebar)
        self.assertIn('st.form_submit_button(', sidebar)
        self.assertIn("if export_submitted:", sidebar)
        self.assertNotIn('st.button("输出公众号内容"', sidebar)
        self.assertLess(
            sidebar.index('with st.form("wechat_export_form"):'),
            sidebar.index('st.form_submit_button('),
        )
        self.assertLess(
            sidebar.index('key="wechat_export_version"'),
            sidebar.index('st.form_submit_button('),
        )

    def test_liquidity_balance_yoy_chart_uses_bars_lines_and_dual_axes(self):
        index = pd.date_range("2026-01-31", periods=3, freq="ME")
        balance = pd.Series([300.0, 310.0, 320.0], index=index)
        yoy = pd.Series([7.0, 7.2, 7.1], index=index)
        chart = wechat_export.build_liquidity_balance_yoy_chart(
            balance,
            yoy,
            balance_name="M2余额",
            yoy_name="M2同比增速",
            monthly=True,
        )
        spec = chart.to_dict()
        self.assertEqual(spec["resolve"]["scale"]["y"], "independent")
        self.assertEqual(spec["layer"][0]["mark"]["type"], "bar")
        self.assertEqual(spec["layer"][1]["mark"]["type"], "line")
        self.assertEqual(spec["layer"][0]["encoding"]["y"]["field"], "balance")
        self.assertEqual(spec["layer"][1]["encoding"]["y"]["field"], "yoy")
        self.assertEqual(spec["layer"][0]["encoding"]["y"]["axis"]["orient"], "left")
        self.assertEqual(spec["layer"][1]["encoding"]["y"]["axis"]["orient"], "right")
        self.assertEqual(spec["layer"][0]["encoding"]["x"]["axis"]["format"], "%Y-%m")
        data = spec.get("data") or {}
        datasets = spec.get("datasets") or {}
        values = data.get("values") if "values" in data else datasets.get(data.get("name"), [])
        self.assertEqual(len(values), 3)
        prepared = wechat_export.prepare_chart(chart, width=900).to_dict()
        self.assertEqual(prepared["width"], 900)
        self.assertEqual(prepared["resolve"]["scale"]["y"], "independent")

        weekly_chart = wechat_export.build_liquidity_balance_yoy_chart(
            balance,
            yoy,
            balance_name="两融余额",
            yoy_name="两融余额同比",
        )
        weekly_axis = weekly_chart.to_dict()["layer"][0]["encoding"]["x"]["axis"]
        self.assertEqual(weekly_axis["title"], "日期")
        self.assertNotIn("format", weekly_axis)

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

    def test_prepare_chart_keeps_visible_title(self):
        frame = pd.DataFrame({"x": [1, 2], "y": [2, 1]})
        chart = (
            alt.Chart(frame)
            .mark_line()
            .encode(x="x:Q", y="y:Q")
            .properties(
                title=alt.TitleParams(text="原油分值曲线", anchor="start", fontSize=16)
            )
        )
        title = wechat_export.prepare_chart(chart, width=900).to_dict().get("title")
        text = title.get("text") if isinstance(title, dict) else title
        self.assertEqual(text, "原油分值曲线")

    def test_commodity_score_series_and_note(self):
        self.assertEqual(
            [item["code"] for item in wechat_export.COMMODITY_SCORE_SERIES],
            ["SC0", "CU0", "AU0", "AG0", "LC0"],
        )
        note = wechat_export.COMMODITY_SCORE_NOTE
        self.assertIn("200p − 100", note)
        self.assertIn("250 个交易日", note)
        self.assertIn("深灰虚线", note)

    def test_customs_export_note(self):
        self.assertEqual(
            wechat_export.CUSTOMS_EXPORT_NOTE,
            "海关总署月度公报出口商品数据，9种重点商品累计金额同比走势图。",
        )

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

    def test_liquidity_component_notes_include_z_definition(self):
        notes = wechat_export.LIQUIDITY_COMPONENT_NOTES
        self.assertEqual(len(notes), 4)
        joined = "\n".join(notes)
        for fragment in (
            "Z = (x − 滚动均值) / 滚动标准差",
            "68% / 95% / 99.7%",
            "不是概率或分位数",
            "52 周（最少 26 周）",
            "36 个月（最少 18 个月）",
            "长期利率增速，下同。",
        ):
            self.assertIn(fragment, joined)

    def test_format_weight_note_compacts_table(self):
        frame = pd.DataFrame(
            {
                "指标": ["银行间存款7天回购利率DR007", "M2同比增速"],
                "权重": ["15%", "12%"],
            }
        )
        note = wechat_export.format_weight_note(frame)
        self.assertIn("银行间存款7天回购利率DR007 15%", note)
        self.assertIn("M2同比增速 12%", note)
        self.assertIn("绝对权重", note)
        self.assertNotIn("| 指标 | 权重 |", note)
        self.assertEqual(wechat_export.format_weight_note(None), "暂无权重数据。")

    def test_bottom_volume_note_and_columns(self):
        note = wechat_export.BOTTOM_VOLUME_NOTE
        for fragment in ("40 个交易日", "250 日新低", "15 个交易日", "55%", "10 个交易日", "15%", "近 3 日", "成交额代理"):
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
                "近15日收阳占比": [0.6],
                "近10日阳阴成交额比": [1.25],
                "近3日较前3日放量": [1.35],
                "数据日期": ["2026-12-04"],
            }
        )
        result = wechat_export.format_bottom_volume_frame(frame)
        self.assertEqual(list(result.columns), list(wechat_export.BOTTOM_VOLUME_TABLE_COLUMNS))
        self.assertEqual(result.iloc[0]["综合得分"], "88.00")
        self.assertEqual(result.iloc[0]["近15日收阳占比"], "60.0%")
        self.assertEqual(result.iloc[0]["近10日阳阴成交额比"], "1.25")
        self.assertEqual(result.iloc[0]["近3日较前3日放量"], "1.35")
        self.assertTrue(wechat_export.format_bottom_volume_frame(None).empty)

    def test_bullish_candle_note_and_columns(self):
        note = wechat_export.BULLISH_CANDLE_NOTE
        for fragment in ("15 个交易日", "收阳线占比大于 70%", "研究 K 线", "风险自担"):
            self.assertIn(fragment, note)
        self.assertNotIn("ST", note)
        self.assertNotIn("基准", note)
        columns = list(wechat_export.BULLISH_CANDLE_TABLE_COLUMNS)
        self.assertEqual(columns[:3], ["证券代码", "公司名称", "三级行业"])
        self.assertEqual(columns.index("收阳线天数"), columns.index("综合得分") + 1)

    def test_format_bullish_candle_frame_formats_values(self):
        frame = pd.DataFrame(
            {
                "证券代码": ["600001.SH", "000002.SZ"],
                "公司名称": ["甲", "乙"],
                "三级行业": ["行业A", "行业B"],
                "综合得分": [88.0, 76.5],
                "收阳线天数": [13, 11],
                "数据日期": ["2026-12-11"] * 2,
                "模型": ["成长", "价值"],
            }
        )
        result = wechat_export.format_bullish_candle_frame(frame)
        self.assertEqual(list(result.columns), list(wechat_export.BULLISH_CANDLE_TABLE_COLUMNS))
        self.assertEqual(result.iloc[0]["综合得分"], "88.00")
        self.assertEqual(result.iloc[0]["收阳线天数"], "13")
        self.assertEqual(result.iloc[1]["收阳线天数"], "11")
        self.assertTrue(wechat_export.format_bullish_candle_frame(None).empty)

    def test_bullish_candle_frame_renders_as_cards(self):
        frame = pd.DataFrame(
            [
                {
                    "证券代码": "600001.SH",
                    "公司名称": "甲",
                    "三级行业": "行业A",
                    "综合得分": 88.0,
                    "收阳线天数": 13,
                    "数据日期": "2026-12-11",
                }
            ]
        )
        html = wechat_export.frame_to_html(wechat_export.format_bullish_candle_frame(frame))
        self.assertNotIn("<table", html)
        self.assertEqual(html.count('<section style="'), 1)
        self.assertIn("公司名称 甲", html)
        self.assertIn("收阳线天数 13", html)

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

    def test_frame_to_html_escapes_and_limits_rows(self):
        frame = pd.DataFrame(
            {
                "名称": ["<b>A&B</b>", "换行\n测试", "第三行"],
                "数值": [1, 2, 3],
            }
        )
        html = wechat_export.frame_to_html(frame, max_rows=2)
        self.assertIn("<table", html)
        self.assertIn("&lt;b&gt;A&amp;B&lt;/b&gt;", html)
        self.assertIn("换行<br>测试", html)
        self.assertIn("仅展示前 2 行，共 3 行", html)
        self.assertNotIn("第三行", html)

    def test_frame_to_html_keeps_narrow_table_without_fixed_widths(self):
        frame = pd.DataFrame(
            {
                "工业增加值增长率（最新月）": [1.2, 3.4],
                "景气度": [80.0, 70.0],
                "状态": ["牛市", "震荡"],
            }
        )
        html = wechat_export.frame_to_html(frame)
        self.assertTrue(html.startswith('<table style="'))
        for fragment in (
            "width:100%",
            "max-width:100%",
            "table-layout:fixed",
            "word-break:break-word",
            "overflow-wrap:anywhere",
            "white-space:normal",
        ):
            self.assertIn(fragment, html)
        self.assertNotIn("white-space:nowrap", html)
        self.assertNotIn("data-colwidth", html)
        self.assertNotIn("data-ignore-width", html)
        self.assertNotIn("overflow-x:auto", html)
        self.assertNotRegex(html, r'width:\d+px')
        self.assertNotRegex(html, r'<th style="[^"]*width:')

    @staticmethod
    def _wide_frame(rows: int = 2) -> pd.DataFrame:
        names = ["计算机、通信和其他电子设备制造业", "专用设备制造业"][:rows]
        return pd.DataFrame(
            {
                "统计行业大类": names + ["其他行业"] * (rows - len(names)),
                "景气度": [80.0] * rows,
                "营业收入（亿元）": [1234.5] * rows,
                "营收增长率（最新月）": [12.3] * rows,
                "利润增长率（最新月）": [45.6] * rows,
                "工业增加值增长率（最新月）": [7.8] * rows,
            }
        )

    def test_frame_to_html_converts_wide_table_to_cards(self):
        html = wechat_export.frame_to_html(self._wide_frame())
        self.assertNotIn("<table", html)
        self.assertNotIn("data-colwidth", html)
        self.assertNotIn("data-ignore-width", html)
        self.assertEqual(html.count('<section style="'), 2)
        self.assertIn("计算机、通信和其他电子设备制造业", html)
        self.assertIn("景气度 80.0", html)
        self.assertIn("工业增加值增长率（最新月） 7.8", html)
        self.assertIn("word-break:break-word", html)

    def test_frame_to_html_limits_card_rows(self):
        html = wechat_export.frame_to_html(self._wide_frame(rows=3), max_rows=2)
        self.assertNotIn("<table", html)
        self.assertEqual(html.count('<section style="'), 2)
        self.assertIn("仅展示前 2 行，共 3 行", html)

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
            {"kind": "table", "frame": self._wide_frame()},
        ]
        with tempfile.TemporaryDirectory() as directory:
            result = wechat_export.export_blocks(blocks, output_dir=directory)
            markdown_path = Path(result["markdown"])
            content = markdown_path.read_text(encoding="utf-8")
            self.assertTrue((Path(directory) / "history-score.png").exists())
            self.assertIn("![历史综合分曲线](history-score.png)", content)
            self.assertIn("说明文字", content)
            self.assertIn("| 指标 | 值 |", content)
            self.assertEqual(len(result["images"]), 1)

            html_path = Path(result["html"])
            self.assertEqual(html_path, markdown_path.with_suffix(".html"))
            html = html_path.read_text(encoding="utf-8")
            self.assertTrue(html.startswith("<!doctype html>"))
            self.assertIn("风险预警</h2>", html)
            self.assertIn("说明文字", html)
            self.assertEqual(html.count("<table"), 1)
            self.assertIn("计算机、通信和其他电子设备制造业", html)
            self.assertNotIn("data-ignore-width", html)
            self.assertNotIn("data-colwidth", html)
            self.assertIn("data:image/png;base64,", html)
            self.assertIn('alt="历史综合分曲线"', html)

            wp_path = Path(result["wordpress_html"])
            self.assertEqual(wp_path, markdown_path.with_suffix(".wp.html"))
            wp_html = wp_path.read_text(encoding="utf-8")
            self.assertNotIn("<!doctype html>", wp_html)
            self.assertNotIn("data:image/png;base64,", wp_html)
            self.assertIn("风险预警</h2>", wp_html)
            self.assertIn("说明文字", wp_html)
            self.assertEqual(wp_html.count("<table"), 1)
            self.assertIn("计算机、通信和其他电子设备制造业", wp_html)
            self.assertNotIn("data-ignore-width", wp_html)
            self.assertNotIn("data-colwidth", wp_html)
            expected_src = (
                f'{wechat_export.wordpress_url_prefix_for()}/'
                'history-score.png'
            )
            self.assertIn(f'src="{expected_src}"', wp_html)

    def test_wordpress_url_prefix_for_uses_date_paths(self):
        self.assertEqual(
            wechat_export.wordpress_url_prefix_for(date(2026, 12, 18)),
            "https://yunchengsoft.cn/wp-content/uploads/2026/12",
        )
        self.assertEqual(
            wechat_export.wordpress_url_prefix_for(date(2027, 1, 5)),
            "https://yunchengsoft.cn/wp-content/uploads/2027/01",
        )

    def test_export_blocks_empty_prefix_keeps_relative_filename(self):
        chart = (
            alt.Chart(pd.DataFrame({"x": [1], "y": [1]}))
            .mark_line()
            .encode(x="x:Q", y="y:Q")
        )
        with tempfile.TemporaryDirectory() as directory:
            result = wechat_export.export_blocks(
                [{"kind": "image", "name": "曲线", "chart": chart}],
                output_dir=directory,
                wordpress_url_prefix="",
            )
            wp_html = Path(result["wordpress_html"]).read_text(encoding="utf-8")
            self.assertIn('src="curve.png"', wp_html)

    def test_export_blocks_wordpress_url_prefix(self):
        chart = (
            alt.Chart(pd.DataFrame({"x": [1], "y": [1]}))
            .mark_line()
            .encode(x="x:Q", y="y:Q")
        )
        with tempfile.TemporaryDirectory() as directory:
            result = wechat_export.export_blocks(
                [{"kind": "image", "name": "曲线", "chart": chart}],
                output_dir=directory,
                wordpress_url_prefix="https://example.cn/uploads/2026/12/",
            )
            wp_html = Path(result["wordpress_html"]).read_text(encoding="utf-8")
            self.assertIn(
                'src="https://example.cn/uploads/2026/12/curve.png"',
                wp_html,
            )

    def test_export_blocks_generates_oversea_html(self):
        chart = (
            alt.Chart(pd.DataFrame({"x": [1], "y": [1]}))
            .mark_line()
            .encode(x="x:Q", y="y:Q")
        )
        with tempfile.TemporaryDirectory() as directory:
            result = wechat_export.export_blocks(
                [{"kind": "image", "name": "曲线", "chart": chart}],
                output_dir=directory,
            )
            oversea_path = Path(result["wordpress_html_oversea"])
            self.assertIn(".oversea.wp.html", oversea_path.name)
            oversea_html = oversea_path.read_text(encoding="utf-8")
            self.assertIn(
                'src="https://oversea.yunchengsoft.cn/wp-content/uploads/', oversea_html
            )
            self.assertIn('/curve.png"', oversea_html)
            # 国内版不受影响
            wp_html = Path(result["wordpress_html"]).read_text(encoding="utf-8")
            self.assertIn('src="https://yunchengsoft.cn/wp-content/uploads/', wp_html)

    def test_export_blocks_copies_raw_image(self):
        png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
        )
        with tempfile.TemporaryDirectory() as directory:
            source_dir = Path(directory) / "source"
            source_dir.mkdir()
            source = source_dir / "qr.png"
            source.write_bytes(png_bytes)
            result = wechat_export.export_blocks(
                [
                    {
                        "kind": "raw_image",
                        "name": "开发者微信二维码",
                        "path": str(source),
                    }
                ],
                output_dir=directory,
            )
            content = Path(result["markdown"]).read_text(encoding="utf-8")
            html = Path(result["html"]).read_text(encoding="utf-8")
            self.assertTrue((Path(directory) / "wechat-qr.png").exists())
            self.assertIn("![开发者微信二维码](wechat-qr.png)", content)
            self.assertIn('alt="开发者微信二维码"', html)
            self.assertEqual(result["images"], ["wechat-qr.png"])

    def test_export_blocks_batch_tag_avoids_duplicate_names(self):
        chart = (
            alt.Chart(pd.DataFrame({"x": [1], "y": [1]}))
            .mark_line()
            .encode(x="x:Q", y="y:Q")
        )
        with tempfile.TemporaryDirectory() as directory:
            result = wechat_export.export_blocks(
                [{"kind": "image", "name": "曲线", "chart": chart}],
                output_dir=directory,
                batch_tag="20261218_0905",
                wordpress_url_prefix="https://example.cn/uploads/2026/12",
            )
            self.assertTrue((Path(directory) / "curve_20261218_0905.png").exists())
            self.assertEqual(result["images"], ["curve_20261218_0905.png"])
            wp_html = Path(result["wordpress_html"]).read_text(encoding="utf-8")
            self.assertIn(
                "src=\"https://example.cn/uploads/2026/12/"
                "curve_20261218_0905.png\"",
                wp_html,
            )

    def test_export_blocks_renders_subheadings(self):
        blocks = [
            {"kind": "heading", "title": "流动性分析"},
            {"kind": "heading", "title": "成分参数及权重", "level": 3},
        ]
        with tempfile.TemporaryDirectory() as directory:
            result = wechat_export.export_blocks(
                blocks, output_dir=directory, markdown_name="subheading.md"
            )
            content = Path(result["markdown"]).read_text(encoding="utf-8")
            self.assertIn("## 流动性分析", content)
            self.assertIn("### 成分参数及权重", content)
            html = Path(result["html"]).read_text(encoding="utf-8")
            self.assertIn("流动性分析</h2>", html)
            self.assertIn("成分参数及权重</h3>", html)

    def test_export_blocks_renders_chart_titles_before_images(self):
        chart = (
            alt.Chart(pd.DataFrame({"x": [1, 2], "y": [2, 1]}))
            .mark_line()
            .encode(x="x:Q", y="y:Q")
        )
        blocks = [
            {"kind": "heading", "title": "原始指标走势", "level": 3},
            {"kind": "heading", "title": "银行间存款7天回购利率DR007", "level": 4},
            {
                "kind": "image",
                "name": "原始指标走势-银行间存款7天回购利率DR007",
                "chart": chart,
            },
        ]
        with tempfile.TemporaryDirectory() as directory:
            result = wechat_export.export_blocks(
                blocks, output_dir=directory, markdown_name="chart-title.md"
            )
            content = Path(result["markdown"]).read_text(encoding="utf-8")
            self.assertIn("### 原始指标走势", content)
            self.assertIn("#### 银行间存款7天回购利率DR007", content)
            self.assertLess(
                content.index("#### 银行间存款7天回购利率DR007"),
                content.index("![原始指标走势-银行间存款7天回购利率DR007]"),
            )
            html = Path(result["html"]).read_text(encoding="utf-8")
            self.assertIn("银行间存款7天回购利率DR007</h4>", html)
            self.assertLess(
                html.index("银行间存款7天回购利率DR007</h4>"),
                html.index('alt="原始指标走势-银行间存款7天回购利率DR007"'),
            )
            for key in ("wordpress_html", "wordpress_html_oversea"):
                output = Path(result[key]).read_text(encoding="utf-8")
                self.assertIn("银行间存款7天回购利率DR007</h4>", output)
                self.assertLess(
                    output.index("银行间存款7天回购利率DR007</h4>"),
                    output.index("indicator-dr007.png"),
                )

    def test_app_export_adds_titles_to_liquidity_images(self):
        app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
            encoding="utf-8"
        )
        export_block = app_source.split("def _export_wechat_content", 1)[1].split(
            "\nwith st.sidebar:", 1
        )[0]
        self.assertIn('title=label)', export_block)
        self.assertIn('add_image(f"原始指标走势-{label}", prepared, title=label)', export_block)
        self.assertNotIn('add_image(f"通缩指数原始指标-', export_block)
        self.assertIn('"level": 4', export_block)
        self.assertIn(
            'markdown_name = f"A股快讯-收阳放量-连续收阳观察池-{export_day.strftime(\'%Y%m%d\')}.md"',
            export_block,
        )
        public_url = app_source.split("PUBLIC_URL_TEXT = (", 1)[1].split("\n)", 1)[0]
        self.assertIn("官网：https://oversea.yunchengsoft.cn/", public_url)
        self.assertIn("阅读原文", public_url)

    def test_if_chart_uses_stock_app_red_green_for_candles_and_volume(self):
        app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
            encoding="utf-8"
        )
        chart_block = app_source.split('IF_UP_COLOR = "#ff0000"', 1)[1].split(
            "if_chart = alt.vconcat", 1
        )[0]
        self.assertIn('IF_DOWN_COLOR = "#00a000"', chart_block)
        self.assertEqual(chart_block.count("color=if_candle_color()"), 3)
        self.assertIn("alt.datum.close >= alt.datum.open", chart_block)
        self.assertNotIn('mark_bar(color="#9fb3c8")', chart_block)
        self.assertNotIn('alt.value("#e05a4e")', chart_block)

    def test_export_blocks_styles_disclaimer(self):
        with tempfile.TemporaryDirectory() as directory:
            result = wechat_export.export_blocks(
                [{"kind": "disclaimer", "content": "免责声明内容"}],
                output_dir=directory,
                markdown_name="disclaimer.md",
            )
            content = Path(result["markdown"]).read_text(encoding="utf-8")
            html = Path(result["html"]).read_text(encoding="utf-8")
            wp_html = Path(result["wordpress_html"]).read_text(encoding="utf-8")
            self.assertIn("**免责声明内容**", content)
            for output in (html, wp_html):
                self.assertIn("background-color:#fff8e6", output)
                self.assertIn("border-left:4px solid #f59e0b", output)
                self.assertIn("font-size:12px", output)
                self.assertIn("font-weight:700", output)
                self.assertIn('<section style="margin:12px 0;', output)
                self.assertIn('<span style="background-color:#fff8e6', output)
                self.assertIn("免责声明内容</span>", output)
                self.assertNotIn("<div", output)

    def test_export_blocks_styles_note_as_small_grey_text(self):
        with tempfile.TemporaryDirectory() as directory:
            result = wechat_export.export_blocks(
                [{"kind": "note", "content": "方法与阈值说明"}],
                output_dir=directory,
                markdown_name="note.md",
            )
            content = Path(result["markdown"]).read_text(encoding="utf-8")
            html = Path(result["html"]).read_text(encoding="utf-8")
            wp_html = Path(result["wordpress_html"]).read_text(encoding="utf-8")
            self.assertIn("方法与阈值说明", content)
            for output in (html, wp_html):
                self.assertIn("font-size:12px", output)
                self.assertIn("color:#9ca3af", output)
                self.assertIn("方法与阈值说明</p>", output)

    def test_export_blocks_removes_stale_html_and_png(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "stale.html").write_text("旧文件", encoding="utf-8")
            (target / "stale.png").write_bytes(b"old")
            result = wechat_export.export_blocks(
                [], output_dir=directory, markdown_name="empty.md"
            )
            self.assertEqual(result["html"], str(target / "empty.html"))
            self.assertFalse((target / "stale.html").exists())
            self.assertFalse((target / "stale.png").exists())
            self.assertTrue((target / "empty.html").exists())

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
            self.assertEqual(
                Path(result["html"]), target / f"{Path(markdown_name).stem}.html"
            )
            self.assertTrue((target / "curve.png").exists())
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

    def test_customs_cache_status_requires_complete_latest_month(self):
        from customs_provider import CUSTOMS_EXPORT_ITEMS

        names = [name for name, _ in CUSTOMS_EXPORT_ITEMS]
        frame = pd.DataFrame(
            {
                "month": ["2026-11"] * len(names),
                "commodity_cn": names,
                "export_month_amount_yi": [1.0] * len(names),
                "export_cum_amount_yi": [10.0] * len(names),
                "export_cum_yoy_pct": [2.0] * len(names),
            }
        )
        stale, detail = wechat_export.customs_cache_status(
            frame.iloc[:12], today=date(2026, 12, 20)
        )
        self.assertTrue(stale)
        self.assertIn("12/21", detail)
        self.assertIn("完整月报待补更", detail)

        stale, detail = wechat_export.customs_cache_status(frame, today=date(2026, 12, 20))
        self.assertFalse(stale)
        self.assertIn("21/21", detail)

        frame.loc[0, "export_cum_yoy_pct"] = float("nan")
        stale, detail = wechat_export.customs_cache_status(frame, today=date(2026, 12, 20))
        self.assertTrue(stale)
        self.assertIn("20/21", detail)

    def test_nbs_cache_status_requires_profit_in_latest_month(self):
        from prosperity import PRIMARY_STAT_INDUSTRIES

        names = list(PRIMARY_STAT_INDUSTRIES)
        frame = pd.DataFrame(
            {
                "month": ["2026-11"] * len(names),
                "stat_industry": names,
                "industry_value_added_yoy": [5.0] * len(names),
                "profit_yoy": [float("nan")] * len(names),
            }
        )
        # 利润发布日前只要求月份到位
        stale, detail = wechat_export.nbs_cache_status(frame, today=date(2026, 12, 20))
        self.assertFalse(stale)
        self.assertIn("待 27 日", detail)

        # 利润发布日后，仅有增加值不算完整更新
        stale, detail = wechat_export.nbs_cache_status(frame, today=date(2026, 12, 28))
        self.assertTrue(stale)
        self.assertIn("月底利润月报待补更", detail)

        # 利润补齐（允许个别行业不可比）后视为完整
        frame.loc[: len(names) - 2, "profit_yoy"] = 3.0
        stale, detail = wechat_export.nbs_cache_status(frame, today=date(2026, 12, 28))
        self.assertFalse(stale)
        self.assertIn(f"{len(names) - 1}/{len(names)}", detail)

        # 月份本身落后时仍判陈旧
        stale, _ = wechat_export.nbs_cache_status(frame, today=date(2027, 1, 28))
        self.assertTrue(stale)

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

    def test_refresh_force_updates_even_fresh_sources(self):
        calls: list[str] = []

        def fail_check():
            raise AssertionError("force 模式不应执行新鲜度检查")

        sources = [
            {
                "name": "A",
                "check": lambda: (False, "本地截至 2026-12-11"),
                "update": lambda: calls.append("A"),
            },
            {"name": "B", "check": fail_check, "update": lambda: calls.append("B")},
        ]
        results = wechat_export.refresh_stale_sources(sources, force=True)
        self.assertEqual(calls, ["A", "B"])
        self.assertEqual([item["status"] for item in results], ["updated", "updated"])
        self.assertIn("强制刷新", results[0]["detail"])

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
