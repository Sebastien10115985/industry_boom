# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from customs_provider import (
    CustomsError,
    find_major_exports_links,
    import_customs_article,
    load_customs,
    match_tracked_items,
    merge_customs,
    month_from_exports_title,
    parse_major_exports,
)
from tools.import_customs_html_dir import (
    _is_rmb_export_sheet,
    parse_cn_table,
    parse_cn_xls,
)

ARTICLE_HTML = """
<html><head><title>(5) China's Major Exports by Quantity and Value, Oct 2026 (in CNY)</title></head>
<body>
<p>(5) China's Major Exports by Quantity and Value, Oct 2026 (in CNY) 2026/11/10</p>
<p>Unit: CNY 100 Million</p>
<table>
<tr><td>Commodity</td><td>Quantity Unit</td><td>10 Quantity</td><td>10 Value</td>
<td>1-10 Quantity</td><td>1-10 Value</td><td>1-10 Total, 2025 Quantity</td>
<td>1-10 Total, 2025 Value</td><td>Year-On-Year(%) Quantity</td><td>Year-On-Year(%) Value</td></tr>
<tr><td>Quantity</td><td></td><td>Value</td><td></td><td>Value</td><td></td><td>Value</td><td></td><td>Value</td><td></td></tr>
<tr><td>Rare-earth ore, metals, compounds</td><td>Ton</td><td>4,386.0</td><td>5.6</td><td>48,097.2</td><td>40.1</td><td>52,699.1</td><td>28.6</td><td>-8.7</td><td>40.2</td></tr>
<tr><td>Mechanical and electrical products</td><td>-</td><td>-</td><td>18,813.8</td><td>-</td><td>168,079.6</td><td>-</td><td>134,238.3</td><td>-</td><td>25.2</td></tr>
<tr><td>Electronic integrated circuits</td><td>100 Million PCS</td><td>268.1</td><td>2,677.8</td><td>3,020.3</td><td>23,380.8</td><td>2,926.4</td><td>11,582.6</td><td>3.2</td><td>101.9</td></tr>
<tr><td>Note: 1. "Agricultural products" refers to ...</td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td></tr>
</table>
</body></html>
"""

LISTING_HTML = """
<table>
<tr><td>(4) China's Total Export &amp; Import Values by Country/Region (in CNY)</td>
<td><span>Oct.</span><a href=http://english.customs.gov.cn/Statics/aaa.html> Sep.</a></td></tr>
<tr><td>(5) China's Major Exports by Quantity and Value (in CNY)</td>
<td><span>Jan.</span><a href=http://english.customs.gov.cn/Statics/bbb.html> Feb.</a>
<a href=http://english.customs.gov.cn/Statics/ccc.html> Oct.</a><span>Nov.</span><span>Dec.</span></td></tr>
<tr><td>(5) China's Major Exports by Quantity and Value (in USD)</td>
<td><a href=http://english.customs.gov.cn/Statics/ddd.html> Oct.</a></td></tr>
</table>
"""


class MonthFromTitleTests(unittest.TestCase):
    def test_parses_month_and_year(self):
        self.assertEqual(month_from_exports_title("(5) China's Major Exports by Quantity and Value, Oct 2026 (in CNY)"), "2026-10")
        self.assertEqual(month_from_exports_title("(5) China's Major Exports by Quantity and Value, Mar. 2025 (in CNY)"), "2025-03")

    def test_rejects_unparsable_title(self):
        with self.assertRaises(CustomsError):
            month_from_exports_title("no month here")


class FindLinksTests(unittest.TestCase):
    def test_only_cny_row_and_published_months(self):
        links = find_major_exports_links(LISTING_HTML)
        self.assertEqual(set(links), {"Feb", "Oct"})
        self.assertEqual(links["Oct"], "http://english.customs.gov.cn/Statics/ccc.html")

    def test_missing_section_raises(self):
        with self.assertRaises(CustomsError):
            find_major_exports_links("<html><body>empty</body></html>")


class ParseArticleTests(unittest.TestCase):
    def test_parses_month_and_items(self):
        month, items = parse_major_exports(ARTICLE_HTML)
        self.assertEqual(month, "2026-10")
        self.assertEqual(items["Electronic integrated circuits"], (2677.8, 23380.8, 101.9))
        self.assertEqual(items["Rare-earth ore, metals, compounds"], (5.6, 40.1, 40.2))
        self.assertEqual(items["Mechanical and electrical products"], (18813.8, 168079.6, 25.2))
        self.assertNotIn("Note: 1", items)

    def test_match_tracked_items(self):
        _, items = parse_major_exports(ARTICLE_HTML)
        matched = match_tracked_items(items)
        self.assertIn("稀土", matched)
        self.assertIn("集成电路", matched)
        self.assertNotIn("机电产品", matched)
        self.assertEqual(matched["集成电路"][1], 2677.8)

    def test_match_missing_item_raises(self):
        with self.assertRaises(CustomsError):
            match_tracked_items({"Unknown product": (1.0, 2.0, 3.0)}, strict=True)

    def test_match_missing_item_skipped_by_default(self):
        matched = match_tracked_items({"Unknown product": (1.0, 2.0, 3.0)})
        self.assertEqual(matched, {})

    def test_wind_industry_map_covers_all_items(self):
        from customs_provider import CUSTOMS_EXPORT_ITEMS, WIND_INDUSTRY_MAP

        self.assertEqual(
            {name for name, _ in CUSTOMS_EXPORT_ITEMS}, set(WIND_INDUSTRY_MAP)
        )
        for mapping in WIND_INDUSTRY_MAP.values():
            self.assertTrue(mapping.strip())


class MergeAndImportTests(unittest.TestCase):
    def test_merge_prefers_latest_non_null(self):
        base = {
            "month": "2026-10",
            "commodity_cn": "稀土",
            "commodity_en": "Rare-earth",
            "export_month_amount_yi": 5.6,
            "export_cum_amount_yi": 40.1,
            "export_cum_yoy_pct": 40.2,
            "source_url": "",
            "fetched_at": "t1",
        }
        old = {**base, "export_cum_yoy_pct": 30.0}
        merged = merge_customs(__import__("pandas").DataFrame([old]), __import__("pandas").DataFrame([base]))
        self.assertEqual(len(merged), 1)
        self.assertEqual(float(merged.iloc[0]["export_cum_yoy_pct"]), 40.2)

    def test_import_article_roundtrip(self):
        import pandas as pd

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        path = Path(temp_dir.name) / "customs.csv"
        frame = import_customs_article(ARTICLE_HTML, path=path)
        self.assertTrue((frame["month"] == "2026-10").all())
        loaded = load_customs(path)
        self.assertFalse(loaded.empty)
        self.assertIn("集成电路", set(loaded[loaded["month"] == "2026-10"]["commodity_cn"]))
        pd.testing.assert_frame_equal(
            frame.astype({"source_url": "object"}).fillna(""),
            loaded.astype({"source_url": "object"}).fillna(""),
        )

    def test_import_bad_article_raises_and_keeps_store(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        path = Path(temp_dir.name) / "customs.csv"
        before = load_customs(path)
        with self.assertRaises(CustomsError):
            import_customs_article("<html>no table</html>", path=path)
        after = load_customs(path)
        self.assertTrue(before.equals(after))


class ChineseTableUnitTests(unittest.TestCase):
    TABLE = """
    <table>
    <tr><td>单位：万元人民币</td></tr>
    <tr><td>商品名称</td><td>计量单位</td><td>7月</td><td>1至7月累计</td></tr>
    <tr><td>数量</td><td>金额</td><td>数量</td><td>金额</td><td>数量</td><td>金额</td><td>数量</td><td>金额</td><td>数量</td><td>金额</td></tr>
    <tr><td>稀土</td><td>吨</td><td>1</td><td>275,141</td><td>2</td><td>1,434,640</td><td>3</td><td>4</td><td>5</td><td>-4.7</td></tr>
    </table>
    """

    def test_unit_in_renminbi_wanyuan_row_is_scaled(self):
        matched = parse_cn_table(self.TABLE)
        _, month_value, cum_value, yoy = matched["稀土"]
        self.assertAlmostEqual(month_value, 27.5141, places=4)
        self.assertAlmostEqual(cum_value, 143.464, places=4)
        self.assertAlmostEqual(yoy, -4.7, places=4)

    def test_rare_earth_ignores_broader_products_row(self):
        aggregate = (
            "<tr><td>稀土及其制品</td><td>吨</td><td>1</td><td>307,615</td>"
            "<td>2</td><td>2,973,959</td><td>3</td><td>4</td><td>5</td><td>33.5</td></tr>"
        )
        html = self.TABLE.replace("<tr><td>稀土</td>", aggregate + "<tr><td>稀土</td>")
        matched = parse_cn_table(html)
        row_name, month_value, cum_value, yoy = matched["稀土"]
        self.assertEqual(row_name, "稀土")
        self.assertAlmostEqual(month_value, 27.5141, places=4)
        self.assertAlmostEqual(cum_value, 143.464, places=4)
        self.assertAlmostEqual(yoy, -4.7, places=4)

    def test_usd_table_is_rejected(self):
        html = self.TABLE.replace("单位：万元人民币", "金额单位：万美元")
        with self.assertRaises(CustomsError):
            parse_cn_table(html)


class ChineseXlsUnitTests(unittest.TestCase):
    SHEET = "M119RMB（5）全国出口重点商品量值表"

    def _write_book(self, path: Path, unit: str, month_value: float, cum_value: float, yoy: float) -> None:
        rows = [
            [None] * 11,
            [None, "（5）2026年11月全国出口重点商品量值表（人民币值）"] + [None] * 9,
            [None, f"单位：{unit}"] + [None] * 9,
            [None, "商品名称", "计量单位", "11月", None, "1至11月累计", None,
             "2025年1至11月累计", None, "累计比去年同期±%", None],
            [None, None, None, "数量", "金额", "数量", "金额", "数量", "金额", "数量", "金额"],
            [None, "汽车（包括底盘）", "-", None, month_value, None, cum_value, None, None, None, yoy],
        ]
        with pd.ExcelWriter(path, engine="openpyxl") as writer:
            pd.DataFrame(rows).to_excel(writer, sheet_name=self.SHEET, header=False, index=False)

    def test_sheet_name_recognition_accepts_old_and_new_layouts(self):
        self.assertTrue(_is_rmb_export_sheet("出口主要商品量值表（人民币值）"))
        self.assertTrue(_is_rmb_export_sheet(self.SHEET))
        self.assertFalse(_is_rmb_export_sheet("M119USD（5）全国出口重点商品量值表"))

    def test_parse_xls_with_yi_unit_keeps_yi_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "2026-11.xlsx"
            self._write_book(path, "亿元人民币", 1000.0, 9000.0, 45.6)
            matched = parse_cn_xls(path)
        _, month_value, cum_value, yoy = matched["汽车"]
        self.assertAlmostEqual(month_value, 1000.0)
        self.assertAlmostEqual(cum_value, 9000.0)
        self.assertAlmostEqual(yoy, 45.6)

    def test_parse_xls_with_wan_unit_scales_to_yi(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "2026-10.xlsx"
            self._write_book(path, "万元人民币", 10_000_000.0, 90_000_000.0, 45.6)
            matched = parse_cn_xls(path)
        _, month_value, cum_value, yoy = matched["汽车"]
        self.assertAlmostEqual(month_value, 1000.0)
        self.assertAlmostEqual(cum_value, 9000.0)
        self.assertAlmostEqual(yoy, 45.6)


if __name__ == "__main__":
    unittest.main()
