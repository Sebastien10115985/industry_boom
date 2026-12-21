# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import pandas as pd

from customs_provider import (
    CUSTOMS_EXPORT_ITEMS,
    CustomsError,
    find_major_exports_links,
    import_customs_article,
    load_customs,
    match_tracked_items,
    merge_customs,
    month_from_exports_title,
    parse_major_exports,
    save_customs,
    update_customs_cn_first,
)
from tools.import_customs_html_dir import (
    _is_rmb_export_sheet,
    customs_annual_url,
    discover_customs_xls_url,
    download_customs_xls,
    fetch_customs_html,
    find_customs_article_attachments,
    import_auto,
    import_dir,
    import_urls,
    month_from_file,
    parse_cn_table,
    parse_cn_xls,
    parse_customs_annual_links,
    resolve_auto_month,
    resolve_customs_xls_url,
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


class FakeResponse:
    def __init__(self, content: bytes, status_code: int = 200):
        self.content = content
        self.status_code = status_code


class FakeSession:
    def __init__(self, responses: dict[str, FakeResponse]):
        self.responses = responses
        self.calls: list[str] = []

    def get(self, url: str, **kwargs) -> FakeResponse:
        self.calls.append(url)
        return self.responses[url]


class CustomsUrlImportTests(unittest.TestCase):
    SHEET = "M119RMB（5）全国出口重点商品量值表"

    @classmethod
    def _write_report(
        cls,
        path: Path,
        names: list[str],
        *,
        offset: float = 0.0,
        title: str = "（5）2026年11月全国出口重点商品量值表（人民币值）",
    ) -> None:
        rows = [
            [None] * 11,
            [None, title] + [None] * 9,
            [None, "单位：亿元人民币"] + [None] * 9,
            [None, "商品名称", "计量单位", "11月", None, "1至11月累计", None,
             "2025年1至11月累计", None, "累计比去年同期±%", None],
            [None, None, None, "数量", "金额", "数量", "金额", "数量", "金额", "数量", "金额"],
        ]
        for index, name in enumerate(names, start=1):
            value = offset + index
            rows.append([None, name, "-", None, value, None, value * 10, None, None, None, value / 10])
        with pd.ExcelWriter(path, engine="openpyxl") as writer:
            pd.DataFrame(rows).to_excel(writer, sheet_name=cls.SHEET, header=False, index=False)

    @staticmethod
    def _seed(path: Path) -> None:
        records = []
        for month, name, value in (("2026-10", "稀土", 10.0), ("2026-11", "旧商品", 20.0)):
            records.append(
                {
                    "month": month,
                    "commodity_cn": name,
                    "commodity_en": name,
                    "export_month_amount_yi": value,
                    "export_cum_amount_yi": value * 10,
                    "export_cum_yoy_pct": value / 10,
                    "source_url": "old",
                    "fetched_at": "old",
                }
            )
        save_customs(pd.DataFrame(records), path)

    def test_resolve_direct_and_office_viewer_urls(self):
        direct = "http://www.customs.gov.cn/customs/attachDir/2026/12/2026121810041554183.xls"
        viewer = "https://view.officeapps.live.com/op/view.aspx?src=" + quote(direct, safe="")
        self.assertEqual(resolve_customs_xls_url(direct), direct)
        self.assertEqual(resolve_customs_xls_url(viewer), direct)
        invalid = (
            "https://example.com/customs/attachDir/2026/12/a.xls",
            direct + "?download=1",
            "https://view.officeapps.live.com/op/view.aspx?src=" + quote("https://example.com/a.xls", safe=""),
            "file:///C:/temp/a.xls",
        )
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(CustomsError):
                resolve_customs_xls_url(url)

    def test_download_validates_binary_header(self):
        url = "http://www.customs.gov.cn/customs/attachDir/2026/12/random.xls"
        header = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
        with tempfile.TemporaryDirectory() as directory:
            session = FakeSession({url: FakeResponse(header + b"payload")})
            path = download_customs_xls(url, directory, session=session)
            self.assertEqual(path.read_bytes(), header + b"payload")
            self.assertEqual(session.calls, [url])
        with tempfile.TemporaryDirectory() as directory:
            session = FakeSession({url: FakeResponse(b"<html>WAF challenge</html>")})
            with self.assertRaisesRegex(CustomsError, "HTML/WAF"):
                download_customs_xls(url, directory, session=session)
            self.assertFalse((Path(directory) / "random.xls").exists())

    def test_random_attachment_name_is_not_used_as_month(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "2026121810041554183.xlsx"
            self._write_report(path, ["稀土"], title="（5）全国出口重点商品量值表（人民币值）")
            self.assertIsNone(month_from_file(path))

    def test_partial_opt_in_then_complete_report_replaces_month(self):
        names = [name for name, _ in CUSTOMS_EXPORT_ITEMS]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            csv_path = root / "customs.csv"
            self._write_report(root / "partial.xlsx", ["稀土", "汽车"], offset=1)
            with self.assertRaisesRegex(CustomsError, "allow-partial"):
                import_dir(root, True, csv_path)
            self.assertFalse(csv_path.exists())

            partial = import_dir(root, True, csv_path, allow_partial=True)
            self.assertEqual(len(partial[partial["month"] == "2026-11"]), 2)
            self._write_report(root / "full.xlsx", names, offset=100)
            merged = import_dir(root, True, csv_path, allow_partial=True)
            current = merged[merged["month"] == "2026-11"]
            self.assertEqual(len(current), len(names))
            self.assertNotIn("旧商品", set(current["commodity_cn"]))
            rare_earth = current[current["commodity_cn"] == "稀土"].iloc[0]
            expected = 100 + names.index("稀土") + 1
            self.assertEqual(float(rare_earth["export_month_amount_yi"]), expected)
            self.assertTrue(csv_path.with_suffix(".csv.bak").exists())

    def test_url_import_complete_report_wins_in_either_order(self):
        names = [name for name, _ in CUSTOMS_EXPORT_ITEMS]
        partial_url = "http://www.customs.gov.cn/customs/attachDir/2026/12/partial.xlsx"
        full_url = "http://www.customs.gov.cn/customs/attachDir/2026/12/full.xlsx"
        viewer_url = "https://view.officeapps.live.com/op/view.aspx?src=" + quote(full_url, safe="")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write_report(root / "partial-source.xlsx", ["稀土", "汽车"], offset=1)
            self._write_report(root / "full-source.xlsx", names, offset=100)
            responses = {
                partial_url: FakeResponse((root / "partial-source.xlsx").read_bytes()),
                full_url: FakeResponse((root / "full-source.xlsx").read_bytes()),
            }
            outputs = []
            for index, urls in enumerate(([viewer_url, partial_url], [partial_url, full_url])):
                with self.subTest(order=index):
                    csv_path = root / f"customs-{index}.csv"
                    self._seed(csv_path)
                    merged = import_urls(
                        list(urls),
                        True,
                        csv_path,
                        allow_partial=True,
                        directory=root / f"downloads-{index}",
                        session=FakeSession(responses),
                    )
                    current = merged[merged["month"] == "2026-11"]
                    self.assertEqual(len(current), len(names))
                    self.assertEqual(set(current["source_url"]), {full_url})
                    self.assertNotIn("旧商品", set(current["commodity_cn"]))
                    previous = merged[merged["month"] == "2026-10"]
                    self.assertEqual(len(previous), 1)
                    self.assertEqual(float(previous.iloc[0]["export_month_amount_yi"]), 10.0)
                    outputs.append(merged.drop(columns=["fetched_at"]).reset_index(drop=True))
            pd.testing.assert_frame_equal(outputs[0], outputs[1])


ANNUAL_HTML = """
<html><body><table>
<tr><td>2026年统计月报目录</td></tr>
<tr>
  <td>（5）2026年人民币出口主要商品量值表</td>
  <td>
    <a href="202609/t20260918.html">9月</a>
    <a href='202610/t20261018.html'>10月</a>
    <a href="http://www.customs.gov.cn/customs/attachDir/2026/12/2026121810041554183.xls">11月</a>
  </td>
</tr>
<tr><td>（5）2026年美元出口主要商品量值表</td>
  <td><a href="202611/usd.html">11月</a></td></tr>
<tr><td>2026年进口主要商品量值表（人民币值）</td>
  <td><a href="202611/import.html">11月</a></td></tr>
<tr><td>（5）2026年出口主要商品量值表（贸易方式、人民币值）</td>
  <td><a href="202611/trade.html">11月</a></td></tr>
</table></body></html>
"""

ARTICLE_PAGE_HTML = """
<html><body>
<p>（5）2026年11月全国出口重点商品量值表（人民币值）</p>
<a href="/customs/attachDir/2026/12/2026121810041554183.xls">下载数据</a>
<a href="/customs/302249/other.html">其它资料</a>
</body></html>
"""


class CustomsAnnualUrlTests(unittest.TestCase):
    def test_url_uses_year_template(self):
        url = customs_annual_url(2026)
        self.assertTrue(url.startswith("http://www.customs.gov.cn/customs/"))
        self.assertTrue(url.endswith("/2026/index.html"))

    def test_invalid_year_raises(self):
        for year in (1999, 2100):
            with self.subTest(year=year), self.assertRaises(CustomsError):
                customs_annual_url(year)


class ResolveAutoMonthTests(unittest.TestCase):
    def test_full_month(self):
        self.assertEqual(resolve_auto_month(month="2026-11"), "2026-11")
        self.assertEqual(resolve_auto_month(month="2026-1"), "2026-01")

    def test_year_with_numeric_month(self):
        self.assertEqual(resolve_auto_month(2026, 11), "2026-11")
        self.assertEqual(resolve_auto_month(2026, "3"), "2026-03")
        self.assertEqual(resolve_auto_month(2026, "12"), "2026-12")

    def test_conflicting_year_raises(self):
        with self.assertRaises(CustomsError):
            resolve_auto_month(2025, "2026-11")

    def test_year_without_month_raises(self):
        with self.assertRaises(CustomsError):
            resolve_auto_month(year=2026)

    def test_bad_month_raises(self):
        for value in ("13", "0", "2026-13", "not-a-month"):
            with self.subTest(value=value), self.assertRaises(CustomsError):
                resolve_auto_month(month=value)

    def test_default_follows_18th_publish_rule(self):
        self.assertEqual(resolve_auto_month(today=date(2026, 12, 17)), "2026-10")
        self.assertEqual(resolve_auto_month(today=date(2026, 12, 18)), "2026-11")
        self.assertEqual(resolve_auto_month(today=date(2026, 12, 25)), "2026-11")
        self.assertEqual(resolve_auto_month(today=date(2026, 1, 17)), "2025-11")
        self.assertEqual(resolve_auto_month(today=date(2026, 1, 18)), "2025-12")


class ParseAnnualLinksTests(unittest.TestCase):
    BASE_URL = customs_annual_url(2026)

    def test_only_rmb_export_rows_are_collected(self):
        links = parse_customs_annual_links(ANNUAL_HTML, 2026, self.BASE_URL)
        self.assertEqual(
            links,
            {
                "2026-09": "http://www.customs.gov.cn/customs/302249/zfxxgk/fdzdgknr/302274/302277/2026/202609/t20260918.html",
                "2026-10": "http://www.customs.gov.cn/customs/302249/zfxxgk/fdzdgknr/302274/302277/2026/202610/t20261018.html",
                "2026-11": "http://www.customs.gov.cn/customs/attachDir/2026/12/2026121810041554183.xls",
            },
        )

    def test_mixed_currency_row_raises(self):
        html = ANNUAL_HTML.replace(
            "人民币出口主要商品量值表", "人民币/美元出口主要商品量值表", 1
        )
        with self.assertRaisesRegex(CustomsError, "人民币和美元"):
            parse_customs_annual_links(html, 2026, self.BASE_URL)

    def test_two_different_links_for_one_month_raises(self):
        html = ANNUAL_HTML.replace(
            'href="202609/t20260918.html">9月',
            'href="202609/t20260918.html">9月</a><a href="202609/other.html">9月',
            1,
        )
        with self.assertRaisesRegex(CustomsError, "多个不同链接"):
            parse_customs_annual_links(html, 2026, self.BASE_URL)

    def test_missing_target_row_raises(self):
        with self.assertRaisesRegex(CustomsError, "未找到"):
            parse_customs_annual_links("<html><body>empty</body></html>", 2026, self.BASE_URL)

    def test_non_customs_article_link_raises(self):
        html = ANNUAL_HTML.replace(
            'href="202609/t20260918.html"', 'href="https://example.com/evil.html"', 1
        )
        with self.assertRaisesRegex(CustomsError, "非海关文章地址"):
            parse_customs_annual_links(html, 2026, self.BASE_URL)


class FetchAndAttachmentsTests(unittest.TestCase):
    ANNUAL_URL = customs_annual_url(2026)
    ARTICLE_URL = (
        "http://www.customs.gov.cn/customs/302249/zfxxgk/fdzdgknr/"
        "302274/302277/2026/202611/t20261118.html"
    )
    DIRECT = "http://www.customs.gov.cn/customs/attachDir/2026/12/2026121810041554183.xls"

    def test_fetch_returns_body(self):
        session = FakeSession({self.ANNUAL_URL: FakeResponse(ANNUAL_HTML.encode("utf-8"))})
        self.assertIn("出口主要商品量值表", fetch_customs_html(self.ANNUAL_URL, session=session))

    def test_fetch_rejects_http_error_and_waf(self):
        session = FakeSession({self.ANNUAL_URL: FakeResponse(b"blocked", status_code=412)})
        with self.assertRaisesRegex(CustomsError, "HTTP 412"):
            fetch_customs_html(self.ANNUAL_URL, session=session)
        session = FakeSession({self.ANNUAL_URL: FakeResponse(b"<html>$_ts=challenge</html>")})
        with self.assertRaisesRegex(CustomsError, "WAF"):
            fetch_customs_html(self.ANNUAL_URL, session=session)
        session = FakeSession({self.ANNUAL_URL: FakeResponse(b"not html")})
        with self.assertRaisesRegex(CustomsError, "不是有效 HTML"):
            fetch_customs_html(self.ANNUAL_URL, session=session)

    def test_fetch_decodes_gb18030(self):
        body = '<html><body>出口主要商品量值表 人民币</body></html>'.encode("gb18030")
        session = FakeSession({self.ANNUAL_URL: FakeResponse(body)})
        self.assertIn("人民币", fetch_customs_html(self.ANNUAL_URL, session=session))

    def test_article_attachments_ignore_other_resources_and_dedupe(self):
        html = (
            f'<a href="{self.DIRECT}">一</a>'
            f'<a href="{self.DIRECT}">二</a>'
            '<a href="/customs/302249/other.html">资料</a>'
            '<script src="/static/app.js"></script>'
        )
        self.assertEqual(
            find_customs_article_attachments(html, self.ARTICLE_URL), [self.DIRECT]
        )

    def test_office_viewer_attachment_is_decoded(self):
        viewer = "https://view.officeapps.live.com/op/view.aspx?src=" + quote(self.DIRECT, safe="")
        html = f'<iframe src="{viewer}"></iframe>'
        self.assertEqual(find_customs_article_attachments(html, self.ARTICLE_URL), [self.DIRECT])


class DiscoverCustomsXlsUrlTests(unittest.TestCase):
    ANNUAL_URL = customs_annual_url(2026)
    DIRECT = "http://www.customs.gov.cn/customs/attachDir/2026/12/2026121810041554183.xls"
    ARTICLE_URL = (
        "http://www.customs.gov.cn/customs/302249/zfxxgk/fdzdgknr/"
        "302274/302277/2026/202611/t20261118.html"
    )

    def test_direct_xls_link_is_returned(self):
        session = FakeSession({self.ANNUAL_URL: FakeResponse(ANNUAL_HTML.encode("utf-8"))})
        self.assertEqual(discover_customs_xls_url("2026-11", session=session), self.DIRECT)

    def test_article_link_yields_single_attachment(self):
        annual = ANNUAL_HTML.replace(
            f'href="{self.DIRECT}"', f'href="{self.ARTICLE_URL}"', 1
        )
        session = FakeSession(
            {
                self.ANNUAL_URL: FakeResponse(annual.encode("utf-8")),
                self.ARTICLE_URL: FakeResponse(ARTICLE_PAGE_HTML.encode("utf-8")),
            }
        )
        self.assertEqual(discover_customs_xls_url("2026-11", session=session), self.DIRECT)

    def test_unpublished_month_raises(self):
        session = FakeSession({self.ANNUAL_URL: FakeResponse(ANNUAL_HTML.encode("utf-8"))})
        with self.assertRaisesRegex(CustomsError, "尚未发布"):
            discover_customs_xls_url("2026-12", session=session)

    def test_article_with_multiple_attachments_raises(self):
        annual = ANNUAL_HTML.replace(
            f'href="{self.DIRECT}"', f'href="{self.ARTICLE_URL}"', 1
        )
        article = ARTICLE_PAGE_HTML.replace(
            "</body>",
            '<a href="/customs/attachDir/2026/12/another.xls">另一个</a></body>',
        )
        session = FakeSession(
            {
                self.ANNUAL_URL: FakeResponse(annual.encode("utf-8")),
                self.ARTICLE_URL: FakeResponse(article.encode("utf-8")),
            }
        )
        with self.assertRaisesRegex(CustomsError, "只能包含一个"):
            discover_customs_xls_url("2026-11", session=session)


class ImportAutoTests(unittest.TestCase):
    SHEET = "M119RMB（5）全国出口重点商品量值表"
    ANNUAL_URL = customs_annual_url(2026)
    DIRECT = "http://www.customs.gov.cn/customs/attachDir/2026/12/2026121810041554183.xlsx"

    def _annual_html(self) -> str:
        return ANNUAL_HTML.replace(
            "2026121810041554183.xls", "2026121810041554183.xlsx", 1
        )

    def test_auto_discovers_downloads_and_imports(self):
        names = [name for name, _ in CUSTOMS_EXPORT_ITEMS]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "source.xlsx"
            CustomsUrlImportTests._write_report(report, names, offset=100)
            csv_path = root / "customs.csv"
            session = FakeSession(
                {
                    self.ANNUAL_URL: FakeResponse(self._annual_html().encode("utf-8")),
                    self.DIRECT: FakeResponse(report.read_bytes()),
                }
            )
            merged = import_auto(
                "2026-11",
                True,
                csv_path,
                directory=root / "downloads",
                session=session,
            )
            current = merged[merged["month"] == "2026-11"]
            self.assertEqual(len(current), len(names))
            self.assertEqual(set(current["source_url"]), {self.DIRECT})
            self.assertTrue(csv_path.exists())

    def test_wrong_attachment_month_is_rejected_without_writing(self):
        names = [name for name, _ in CUSTOMS_EXPORT_ITEMS]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "source.xlsx"
            CustomsUrlImportTests._write_report(
                report,
                names,
                title="（5）2026年10月全国出口重点商品量值表（人民币值）",
            )
            csv_path = root / "customs.csv"
            session = FakeSession(
                {
                    self.ANNUAL_URL: FakeResponse(self._annual_html().encode("utf-8")),
                    self.DIRECT: FakeResponse(report.read_bytes()),
                }
            )
            with self.assertRaisesRegex(CustomsError, "不符"):
                import_auto(
                    "2026-11",
                    True,
                    csv_path,
                    directory=root / "downloads",
                    session=session,
                )
            self.assertFalse(csv_path.exists())


class CnFirstFallbackTests(unittest.TestCase):
    def test_chinese_success_uses_cn_path(self):
        expected = pd.DataFrame([{"month": "2026-11", "commodity_cn": "稀土"}])
        with patch(
            "tools.import_customs_html_dir.import_auto", return_value=expected
        ) as cn, patch("customs_provider.update_customs") as en:
            result = update_customs_cn_first(today=date(2026, 12, 21))
        self.assertIs(result, expected)
        cn.assert_called_once()
        self.assertEqual(cn.call_args.args[0], "2026-11")
        self.assertIs(cn.call_args.args[1], True)
        en.assert_not_called()

    def test_chinese_failure_falls_back_to_english(self):
        expected = pd.DataFrame([{"month": "2026-11", "commodity_cn": "稀土"}])
        with patch(
            "tools.import_customs_html_dir.import_auto",
            side_effect=CustomsError("WAF challenge"),
        ) as cn, patch(
            "customs_provider.update_customs", return_value=expected
        ) as en:
            result = update_customs_cn_first(months=9, today=date(2026, 12, 21))
        self.assertIs(result, expected)
        cn.assert_called_once()
        en.assert_called_once()
        self.assertEqual(en.call_args.kwargs["months"], 9)

    def test_chinese_unexpected_error_also_falls_back(self):
        expected = pd.DataFrame([{"month": "2026-11"}])
        with patch(
            "tools.import_customs_html_dir.import_auto",
            side_effect=RuntimeError("boom"),
        ), patch("customs_provider.update_customs", return_value=expected) as en:
            result = update_customs_cn_first(today=date(2026, 12, 21))
        self.assertIs(result, expected)
        en.assert_called_once()


if __name__ == "__main__":
    unittest.main()
