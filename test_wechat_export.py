"""公众号导出模块的单元测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import altair as alt
import pandas as pd

import wechat_export


class WechatExportTests(unittest.TestCase):
    def test_safe_filename_keeps_chinese_and_replaces_illegal_chars(self):
        self.assertEqual(
            wechat_export.safe_filename('牛熊/曲线:2026?'), "牛熊_曲线_2026"
        )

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


if __name__ == "__main__":
    unittest.main()
