# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

import daily_refresh
from app_utils import apply_display_units, sort_by_metric
from cninfo_provider import ReportRecord, report_period_from_title
from disclosure_pipeline import rank_online_financials
from financial_extract import extract_financial_metrics
from industry_catalog import freeze_catalog, load_catalog
from industry_match import (
    builtin_industry_frame,
    match_industry_name,
    normalize_industry_name,
    search_industries,
)
from public_industry_taxonomy import SW_L3_INDUSTRIES
from industry_catalog import freeze_catalog
from user_commands import parse_update_command


class OnlinePipelineTests(unittest.TestCase):
    def test_freeze_catalog_selects_market_cap_seeds(self) -> None:
        export = pd.DataFrame(
            {
                "三级行业ID": ["I1", "I1", "I1", "I2"],
                "三级行业名称": ["软件", "软件", "软件", "银行"],
                "证券代码": ["A.SZ", "B.SZ", "C.SZ", "D.SH"],
                "证券简称": ["A", "B", "C", "D"],
                "总市值": [100, 300, 200, 500],
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog, constituents = freeze_catalog(
                export,
                effective_date="2026-10-31",
                seed_count=2,
                catalog_path=root / "catalog.csv",
                constituents_path=root / "constituents.csv",
                metadata_path=root / "metadata.json",
            )
        self.assertEqual(len(catalog), 2)
        self.assertEqual(catalog.set_index("industry_l3_id").loc["I1", "model_type"], "growth")
        seeds = set(constituents.loc[constituents["is_seed"], "company_id"])
        self.assertEqual(seeds, {"B.SZ", "C.SZ", "D.SH"})

    def test_builtin_taxonomy_is_usable_without_wind(self) -> None:
        frame = builtin_industry_frame()
        self.assertGreaterEqual(len(frame), 300)
        self.assertEqual(frame["industry_l3_id"].is_unique, True)
        self.assertTrue(frame["industry_l3_name"].str.len().gt(0).all())
        self.assertEqual(frame["industry_l1_name"].nunique(), 31)
        self.assertEqual(len(SW_L3_INDUSTRIES), len(frame))
        catalog = load_catalog()
        self.assertFalse(catalog.empty)
        self.assertTrue(
            catalog["model_type"]
            .isin(
                {
                    "general",
                    "growth",
                    "quality",
                    "cyclical",
                    "scale",
                    "bank",
                    "securities",
                    "insurance",
                    "innovative_drug",
                }
            )
            .all()
        )

    def test_semantic_fuzzy_industry_matching(self) -> None:
        self.assertEqual(normalize_industry_name("种子(申万三级行业)"), "种子")
        exact = match_industry_name("种子")
        self.assertEqual(exact["industry_l3_name"], "种子")
        self.assertEqual(exact["match_score"], 1.0)
        self.assertIn(match_industry_name("白酒")["industry_l3_name"], {"白酒", "白酒Ⅲ"})
        self.assertEqual(match_industry_name("半导体设备")["industry_l3_name"], "半导体设备")
        unknown = match_industry_name("不存在的行业名称XYZ")
        self.assertEqual(unknown["match_method"], "unmatched")
        self.assertEqual(unknown["industry_l3_id"], "")

    def test_search_industries_always_returns_scores(self) -> None:
        keyword = search_industries("半导体", limit=10)
        self.assertIn("match_score", keyword.columns)
        self.assertGreaterEqual(float(keyword.iloc[0]["match_score"]), 0.6)
        self.assertTrue(keyword.iloc[0]["industry_l3_name"].startswith("半导体"))
        self.assertIn("match_score", search_industries("", limit=5).columns)

    def test_freeze_catalog_from_industry_names_only(self) -> None:
        export = pd.DataFrame(
            {
                "三级行业名称": ["种子", "种子", "生猪养殖"],
                "证券代码": ["A.SZ", "B.SZ", "C.SZ"],
                "证券简称": ["A", "B", "C"],
                "总市值": [10, 30, 20],
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog, constituents = freeze_catalog(
                export,
                effective_date="2026-10-31",
                seed_count=1,
                catalog_path=root / "catalog.csv",
                constituents_path=root / "constituents.csv",
                metadata_path=root / "metadata.json",
            )
        self.assertEqual(len(catalog), 2)
        self.assertTrue(catalog["industry_l3_id"].ne("").all())
        self.assertEqual(int(constituents["is_seed"].sum()), 2)

    def test_report_title_to_period(self) -> None:
        self.assertEqual(
            report_period_from_title("某公司2026年第三季度报告"),
            ("2026-09-30", "第三季度"),
        )
        self.assertIsNone(report_period_from_title("关于三季度业绩的提示性公告"))

    def test_extract_statement_metrics(self) -> None:
        report = ReportRecord(
            company_id="000001.SZ",
            company_name="示例公司",
            announcement_id="A1",
            announcement_date="2026-10-30",
            report_period="2026-09-30",
            report_type="第三季度",
            title="示例公司2026年第三季度报告",
            pdf_url="https://static.cninfo.com.cn/demo.pdf",
        )
        statement = """
合并年初到报告期末利润表
单位：元
一、营业总收入 1,200.00 1,000.00
其中：营业收入 1,200.00 1,000.00
其中：营业成本 720.00 650.00
归属于母公司所有者的净利润 120.00 100.00
"""
        with patch("financial_extract._extract_pages", return_value=[statement]):
            result = extract_financial_metrics(b"%PDF-demo", report)
        self.assertAlmostEqual(result["revenue"], 1200.0)
        self.assertAlmostEqual(result["net_profit"], 120.0)
        self.assertAlmostEqual(result["revenue_yoy"], 0.20)
        self.assertAlmostEqual(result["profit_yoy"], 0.20)
        self.assertAlmostEqual(result["gross_margin"], 0.40)
        self.assertFalse(result["needs_review"])

    def test_extract_overseas_revenue_and_profit_shares(self) -> None:
        report = ReportRecord(
            company_id="300274.SZ",
            company_name="示例股份",
            announcement_id="A-OVERSEAS",
            announcement_date="2026-04-01",
            report_period="2025-12-31",
            report_type="年度",
            title="示例股份2025年年度报告",
            pdf_url="https://static.cninfo.com.cn/demo-overseas.pdf",
        )
        statement = """
合并利润表
单位：元
一、营业总收入 1,000 800
其中：营业收入 1,000 800
其中：营业成本 600 500
归属于母公司所有者的净利润 100 80
"""
        region = """
单位：元
营业收入 营业成本
中国大陆 400 300
海外地区（包括中国
港澳台） 600 320
合计 1,000 620
"""
        with patch("financial_extract._extract_pages", return_value=[statement, region]):
            result = extract_financial_metrics(b"%PDF-demo", report)
        self.assertAlmostEqual(result["overseas_revenue"], 600.0)
        self.assertAlmostEqual(result["overseas_profit"], 280.0)
        self.assertAlmostEqual(result["overseas_revenue_share"], 0.60)
        self.assertAlmostEqual(result["overseas_profit_share"], 280.0 / 380.0)
        self.assertFalse(result["needs_review"])

    def test_extract_ignores_overseas_shareholder_rows(self) -> None:
        """股东表里的「境外上市外资股」不能当成海外收入。"""
        report = ReportRecord(
            company_id="001246.SZ",
            company_name="示例资源",
            announcement_id="A-OVERSEAS-NOISE",
            announcement_date="2026-10-29",
            report_period="2026-09-30",
            report_type="第三季度",
            title="示例资源2026年三季度报告",
            pdf_url="https://static.cninfo.com.cn/demo-overseas-noise.pdf",
        )
        statement = """
合并利润表
单位：元
一、营业总收入 1,000 800
其中：营业收入 1,000 800
其中：营业成本 600 500
归属于母公司所有者的净利润 100 80
"""
        shareholder_table = """
单位：股
前 10 名股东持股情况
宁波扬承企业管理合伙企业合计持有本公司 13,060,000 股股份，其中 12,860,000 股为人民币普通股份、200,000 股为境外上市外资股。
"""
        with patch("financial_extract._extract_pages", return_value=[statement, shareholder_table]):
            result = extract_financial_metrics(b"%PDF-demo", report)
        self.assertTrue(np.isnan(result["overseas_revenue"]))
        self.assertTrue(np.isnan(result["overseas_revenue_share"]))
        self.assertTrue(np.isnan(result["overseas_profit_share"]))

    def test_extract_ignores_overseas_listing_narrative_next_page(self) -> None:
        """「发行境外上市」后的应收账款不能覆盖上一页真实分地区行。"""
        report = ReportRecord(
            company_id="002747.SZ",
            company_name="埃斯顿",
            announcement_id="A-OVERSEAS-LISTING",
            announcement_date="2026-08-21",
            report_period="2026-06-30",
            report_type="半年度",
            title="埃斯顿2026年半年度报告",
            pdf_url="https://static.cninfo.com.cn/demo-overseas-listing.pdf",
        )
        statement = """
合并利润表
单位：元
一、营业总收入 2,577.5 2,548.6
其中：营业收入 2,577.5 2,548.6
其中：营业成本 1,757.5 1,844.2
归属于母公司所有者的净利润 161.3 6.7
"""
        region = """
单位：元
营业收入 营业成本 毛利率
分地区
境内 1,641.0 1,124.2 31.49%
境外 936.5 633.4 32.37%
四、非主营业务分析
"""
        narrative = """
发行境外上市
应收账款 2,201.2 20.99% 1,906.0
"""
        with patch("financial_extract._extract_pages", return_value=[statement, region, narrative]):
            result = extract_financial_metrics(b"%PDF-demo", report)
        self.assertAlmostEqual(result["overseas_revenue"], 936.5)
        self.assertAlmostEqual(result["overseas_revenue_share"], 936.5 / 2577.5, places=5)
        self.assertLess(result["overseas_revenue_share"], 0.40)

    def test_extract_keeps_region_row_after_wrapped_prose(self) -> None:
        """换行汉字归一化后，行文末字不能把真实分地区行当成叙述行删掉。"""
        report = ReportRecord(
            company_id="603799.SH",
            company_name="示例材料",
            announcement_id="A-OVERSEAS-WRAP",
            announcement_date="2026-04-08",
            report_period="2025-12-31",
            report_type="年度",
            title="示例材料2025年年度报告",
            pdf_url="https://static.cninfo.com.cn/demo-overseas-wrap.pdf",
        )
        statement = """
合并利润表
单位：元
一、营业总收入 1,000 800
其中：营业收入 1,000 800
其中：营业成本 600 500
归属于母公司所有者的净利润 100 80
"""
        region = """
单位：元
营业收入 营业成本 毛利率
境内 400 300 25.00%
主营业务分行业情况
毛利率比上年增减 增加4.70个
百分点
境外 600 320 46.67%
合计 1,000 620
"""
        with patch("financial_extract._extract_pages", return_value=[statement, region]):
            result = extract_financial_metrics(b"%PDF-demo", report)
        self.assertAlmostEqual(result["overseas_revenue"], 600.0)
        self.assertAlmostEqual(result["overseas_revenue_share"], 0.60)

    def test_extract_ignores_external_sales_for_600862(self) -> None:
        """中航高科「对外销售」是全公司对外销售，不能当成海外营收。"""
        report = ReportRecord(
            company_id="600862.SH",
            company_name="中航高科",
            announcement_id="A-OVERSEAS-600862",
            announcement_date="2026-03-14",
            report_period="2025-12-31",
            report_type="年度",
            title="中航高科2025年年度报告",
            pdf_url="https://static.cninfo.com.cn/demo-600862.pdf",
        )
        statement = """
合并利润表
单位：元
一、营业总收入 5,007,841,402.15 5,072,195,000.00
其中：营业收入 5,007,841,402.15 5,072,195,000.00
其中：营业成本 3,124,943,113.36 3,180,000,000.00
归属于母公司所有者的净利润 1,030,822,682.94 1,156,000,000.00
"""
        region = """
单位：万元 币种：人民币
主营业务分地区情况
分地区 营业收入 营业成本 毛利率（%）
境内销售 476,967.18 297,311.95 37.67 -2.32 -0.44 -1.18
境外销售 15,791.56 9,007.01 42.96 43.37 9.39 17.71
主营业务分销售模式情况
销售模式 营业收入 营业成本 毛利率（%）
对外销售 492,758.74 306,318.96 37.84 -1.31 -0.17 减少 0.71
个百分点
"""
        with patch("financial_extract._extract_pages", return_value=[statement, "", "", region]):
            result = extract_financial_metrics(b"%PDF-demo", report)
        self.assertAlmostEqual(result["revenue"], 5_007_841_402.15)
        self.assertAlmostEqual(result["overseas_revenue"], 157_915_600.0)
        self.assertAlmostEqual(result["overseas_revenue_share"], 0.0315336664, places=8)
        self.assertAlmostEqual(result["overseas_profit"], 67_845_500.0)
        self.assertAlmostEqual(result["overseas_profit_share"], 0.0360324782, places=8)

    def test_extract_uses_region_table_amount_for_300083(self) -> None:
        """创世纪境外收入取分地区表，不能拿营业总收入金额当海外金额。"""
        report = ReportRecord(
            company_id="300083.SZ",
            company_name="创世纪",
            announcement_id="A-OVERSEAS-300083",
            announcement_date="2026-03-31",
            report_period="2025-12-31",
            report_type="年度",
            title="创世纪2025年年度报告",
            pdf_url="https://static.cninfo.com.cn/demo-300083.pdf",
        )
        statement = """
合并利润表
单位：元
一、营业总收入 5,320,296,624.98 4,605,307,394.86
其中：营业收入 5,320,296,624.98 4,605,307,394.86
其中：营业成本 3,994,998,271.27 3,547,000,000.00
归属于母公司所有者的净利润 143,252,612.46 237,287,414.49
"""
        region = """
单位：元 币种：人民币
分地区 营业收入 营业成本 毛利率（%）
境内 4,929,689,492.06 3,738,436,133.40 24.16 12.09 10.30 1.23
境外 390,607,132.92 256,562,137.87 34.32 88.26 67.59 8.10
"""
        with patch("financial_extract._extract_pages", return_value=[statement, "", "", region]):
            result = extract_financial_metrics(b"%PDF-demo", report)
        self.assertAlmostEqual(result["revenue"], 5_320_296_624.98)
        self.assertAlmostEqual(result["overseas_revenue"], 390_607_132.92)
        self.assertAlmostEqual(result["overseas_revenue_share"], 0.0734182999, places=8)
        self.assertAlmostEqual(result["overseas_profit"], 134_044_995.05)
        self.assertAlmostEqual(result["overseas_profit_share"], 0.1011432593, places=8)

    def test_extract_rejects_tiny_overseas_revenue(self) -> None:
        """海外金额 96.41 元不能相对 96.41 亿元营收算成 100%。"""
        report = ReportRecord(
            company_id="603271.SH",
            company_name="永杰新材",
            announcement_id="A-OVERSEAS-TINY",
            announcement_date="2026-03-31",
            report_period="2025-12-31",
            report_type="年度",
            title="永杰新材2025年年度报告",
            pdf_url="https://static.cninfo.com.cn/demo-tiny-overseas.pdf",
        )
        statement = """
合并利润表
单位：元
一、营业总收入 9,641,060,941.74 8,111,357,795.24
其中：营业收入 9,641,060,941.74 8,111,357,795.24
其中：营业成本 8,759,418,000.49 7,403,195,952.88
归属于母公司所有者的净利润 415,271,234.11 318,781,000.00
"""
        region = """
单位：元 币种：人民币
营业收入 营业成本
境外 96.41 92.26
"""
        with patch("financial_extract._extract_pages", return_value=[statement, "", "", region]):
            result = extract_financial_metrics(b"%PDF-demo", report)
        self.assertTrue(np.isnan(result["overseas_revenue"]))
        self.assertTrue(np.isnan(result["overseas_revenue_share"]))

    def test_extract_rejects_overseas_profit_far_above_net_profit(self) -> None:
        """海外毛利远超归母净利润时，说明金额列取错，不能参与占比计算。"""
        report = ReportRecord(
            company_id="000002.SZ",
            company_name="示例股份",
            announcement_id="A-OVERSEAS-PROFIT",
            announcement_date="2026-04-01",
            report_period="2025-12-31",
            report_type="年度",
            title="示例股份2025年年度报告",
            pdf_url="https://static.cninfo.com.cn/demo-overseas-profit.pdf",
        )
        statement = """
合并利润表
单位：元
一、营业总收入 1,000 800
其中：营业收入 1,000 800
其中：营业成本 700 650
归属于母公司所有者的净利润 10 8
"""
        region = """
单位：元
营业收入 营业成本
境外 800 0
"""
        with patch("financial_extract._extract_pages", return_value=[statement, "", "", region]):
            result = extract_financial_metrics(b"%PDF-demo", report)
        self.assertTrue(np.isnan(result["overseas_profit"]))
        self.assertTrue(np.isnan(result["overseas_profit_share"]))

    def test_extract_skips_note_reference_column(self) -> None:
        """利润表科目后常跟附注列（如「七、61」），不能把它当金额。"""
        report = ReportRecord(
            company_id="603501.SH",
            company_name="示例集团",
            announcement_id="A2",
            announcement_date="2026-08-25",
            report_period="2026-06-30",
            report_type="半年报",
            title="示例集团2026年半年度报告",
            pdf_url="https://static.cninfo.com.cn/demo2.pdf",
        )
        statement = """
合并利润表
2026 年 1—6 月
单位：元 币种：人民币
项目 附注 2026 年半年度 2025 年半年度
一、营业总收入 14,024,560,916.08 13,955,815,139.72
其中：营业收入 七、61 14,024,560,916.08 13,955,815,139.72
二、营业总成本 12,197,987,377.26 11,686,967,104.49
其中：营业成本 七、61 9,988,691,327.59 9,702,120,251.97
归属于母公司所有者的净利润 1,219,762,603.08 2,027,226,387.11
"""
        with patch("financial_extract._extract_pages", return_value=[statement]):
            result = extract_financial_metrics(b"%PDF-demo", report)
        self.assertAlmostEqual(result["revenue"], 14_024_560_916.08)
        self.assertAlmostEqual(result["net_profit"], 1_219_762_603.08)
        self.assertAlmostEqual(result["gross_margin"], 0.287771, places=5)

    def test_gross_margin_is_not_derived_from_a_wrong_cost(self) -> None:
        """营业成本抽错成极小值时，毛利率宁可留空也不要给出接近 100% 的数。"""
        report = ReportRecord(
            company_id="000002.SZ",
            company_name="示例二",
            announcement_id="A3",
            announcement_date="2026-08-25",
            report_period="2026-06-30",
            report_type="半年报",
            title="示例二2026年半年度报告",
            pdf_url="https://static.cninfo.com.cn/demo3.pdf",
        )
        statement = """
合并利润表
单位：元
一、营业总收入 14,024,560,916.08 13,955,815,139.72
其中：营业成本 61 9,988,691,327.59
归属于母公司所有者的净利润 1,219,762,603.08 2,027,226,387.11
"""
        with patch("financial_extract._extract_pages", return_value=[statement]):
            result = extract_financial_metrics(b"%PDF-demo", report)
        self.assertTrue(np.isnan(result["gross_margin"]))
        self.assertLess(result["extraction_confidence"], 1.0)

    def test_overseas_columns_sort_and_format(self) -> None:
        frame = pd.DataFrame(
            {
                "company_name": ["A", "B", "C"],
                "overseas_revenue_share": [0.10, 0.80, np.nan],
                "overseas_profit_share": [0.20, 0.70, 0.30],
                "overseas_revenue": [2e7, 9.36e8, np.nan],
                "overseas_profit": [1e6, 1.88e8, 3e7],
            }
        )
        ordered = sort_by_metric(frame, "overseas_revenue_share")
        self.assertEqual(list(ordered["company_name"]), ["B", "A", "C"])
        shown = apply_display_units(
            ordered.rename(
                columns={
                    "overseas_revenue_share": "海外营收占比(海外营收金额)",
                    "overseas_profit_share": "海外利润占比(海外利润)",
                    "overseas_revenue": "海外营收金额(元)",
                    "overseas_profit": "海外利润金额(元)",
                }
            )
        )
        self.assertEqual(
            list(shown["海外营收占比(海外营收金额)"]),
            [" 80.00%(9.36亿)", " 10.00%(2.00千万)", ""],
        )
        self.assertEqual(
            list(shown["海外利润占比(海外利润)"]),
            [" 70.00%(1.88亿)", " 20.00%(100.00万)", " 30.00%(3.00千万)"],
        )
        self.assertNotIn("海外营收金额(元)", shown.columns)
        self.assertNotIn("海外利润金额(元)", shown.columns)

    def test_overseas_ratio_text_sorts_by_numeric_value(self) -> None:
        """表头点击排序时，8.07% 不能因字典序排在 77.58% 前面。"""
        frame = pd.DataFrame(
            {
                "company_name": ["海螺水泥", "山推股份", "永杰新材"],
                "海外营收占比(海外营收金额)": [
                    "  8.07%(297.88万)",
                    " 77.58%(64.22亿)",
                    "100.00%(96.41元)",
                ],
            }
        )
        ordered = sort_by_metric(frame, "海外营收占比(海外营收金额)")
        self.assertEqual(
            list(ordered["company_name"]), ["永杰新材", "山推股份", "海螺水泥"]
        )

    def test_daily_sources_exclude_market_caps_and_financials(self) -> None:
        """每日刷新固定不拉取财报与个股市值行情。"""
        sources = daily_refresh._build_sources(daily_refresh.date.today(), object())
        names = [str(item["name"]) for item in sources]
        self.assertNotIn("个股市值行情", names)
        self.assertFalse(any("财报" in name for name in names))
        self.assertIn("收阳观察扫描", names)
        self.assertIn("申万三级行业成份股（每日）", names)
        self.assertIn("A股每日换手率", names)
        self.assertEqual(len(names), 10)

    def test_force_does_not_refresh_all_sources_by_default(self) -> None:
        """工作流 force 只跳过调度限制，不强制重刷每个数据源。"""
        with (
            patch.object(daily_refresh, "load_catalyst_config", return_value=object()),
            patch.object(daily_refresh, "refresh_stale_sources", return_value=[]) as refresh,
            patch.object(daily_refresh, "_write_status"),
        ):
            self.assertEqual(daily_refresh.main(force=True, force_sources=False), 0)
        self.assertFalse(refresh.call_args.kwargs["force"])

    def test_force_sources_keeps_full_refresh(self) -> None:
        """显式 force_sources 仍保留全量刷新能力。"""
        with (
            patch.object(daily_refresh, "load_catalyst_config", return_value=object()),
            patch.object(daily_refresh, "refresh_stale_sources", return_value=[]) as refresh,
            patch.object(daily_refresh, "_write_status"),
        ):
            self.assertEqual(daily_refresh.main(force=True, force_sources=True), 0)
        self.assertTrue(refresh.call_args.kwargs["force"])

    def test_overseas_amount_column_missing_falls_back_to_ratio(self) -> None:
        """没有金额辅助列时仍只展示百分比，兼容行业明细等不含金额的表。"""
        shown = apply_display_units(
            pd.DataFrame({"海外营收占比(海外营收金额)": [0.3633, np.nan]})
        )
        self.assertEqual(list(shown["海外营收占比(海外营收金额)"]), [" 36.33%", ""])

    def test_parse_chinese_update_commands(self) -> None:
        seed = parse_update_command("更新知名公司 截止 2026-10-31")
        self.assertEqual(seed.scope, "seed")
        self.assertEqual(seed.as_of_date, "2026-10-31")
        company = parse_update_command("更新公司 600000.SH 000001.SZ", "2026-10-31")
        self.assertEqual(company.company_ids, ["600000.SH", "000001.SZ"])

    def test_financial_reports_fall_back_as_one_peer_group(self) -> None:
        data = pd.DataFrame(
            {
                "company_id": ["A.SH", "B.SH"],
                "company_name": ["A银行", "B银行"],
                "industry_l3_id": ["BANK", "BANK"],
                "industry_l3_name": ["银行", "银行"],
                "model_type": ["bank", "bank"],
                "report_period": ["2026-09-30", "2026-09-30"],
                "announcement_date": ["2026-10-20", "2026-10-21"],
                "revenue": [120.0, 100.0],
                "net_profit": [20.0, 10.0],
                "revenue_yoy": [0.20, 0.10],
                "profit_yoy": [0.30, 0.05],
            }
        )
        period, ranking = rank_online_financials(data, "2026-10-31")
        self.assertEqual(period, pd.Timestamp("2026-09-30"))
        self.assertEqual(set(ranking["rank_model"]), {"financial_report"})
        self.assertTrue(ranking["eligible"].all())
        self.assertTrue(ranking["model_fallback_reason"].str.contains("专业指标覆盖不足").all())


if __name__ == "__main__":
    unittest.main()
