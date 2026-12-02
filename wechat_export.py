"""管理员「输出公众号内容」：把选定图表与表格导出为 Markdown + PNG。

图片复用页面已有的 Altair 图表，通过 vl-convert-python 保存为 PNG。
Markdown 中图片占位格式为 ``![图名](图名.png)``，图片名同名于图表名。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import altair as alt
import pandas as pd

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = PROJECT_DIR / "data" / "export" / "wechat"
MARKDOWN_NAME = "公众号内容.md"


def safe_filename(name: str) -> str:
    """清洗文件名，保留中文，替换 Windows/URL 非法字符。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(name)).strip().strip("_")
    return cleaned or "未命名"


def _dataframe_values(frame: pd.DataFrame) -> dict[str, list[dict[str, Any]]]:
    """把 DataFrame 转为 Vega-Lite 可直接内联的 values。"""
    clean = frame.astype(object).where(pd.notna(frame), None)
    records = json.loads(json.dumps(clean.to_dict(orient="records"), default=str))
    return {"values": records}


def prepare_chart(chart: alt.Chart | None, *, width: int | None = None) -> alt.Chart | None:
    """把页面图表规格转成可离线 PNG 渲染的规格：内联数据、固定宽度、剥离 config。"""
    if chart is None:
        return None
    spec = chart.to_dict()
    for key in ("config", "$schema"):
        spec.pop(key, None)
    datasets = spec.pop("datasets", None) or {}
    data = spec.get("data")
    if isinstance(data, dict) and "values" in data:
        spec["data"] = data
    elif isinstance(data, dict) and isinstance(data.get("name"), str) and data["name"] in datasets:
        spec["data"] = {"values": datasets[data["name"]]}
    else:
        frame = getattr(chart, "data", None)
        spec["data"] = (
            _dataframe_values(frame) if isinstance(frame, pd.DataFrame) and not frame.empty
            else {"values": []}
        )
    if width is not None:
        spec["width"] = int(width)
    return alt.Chart.from_dict(spec)


def _cell(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = str(value)
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def frame_to_markdown(frame: pd.DataFrame, max_rows: int = 50) -> str:
    """不依赖 tabulate 的 Markdown 表格转换。"""
    if frame is None or frame.empty:
        return "_（无数据）_"
    shown = frame.copy()
    truncated = False
    if max_rows and len(shown) > max_rows:
        shown = shown.head(max_rows)
        truncated = True
    columns = [str(column) for column in shown.columns]
    lines = [
        "| " + " | ".join(columns) + " |",
        "|" + "|".join(["---"] * len(columns)) + "|",
    ]
    for row in shown.itertuples(index=False, name=None):
        lines.append("| " + " | ".join(_cell(value) for value in row) + " |")
    if truncated:
        lines.append(f"_（仅展示前 {max_rows} 行，共 {len(frame)} 行）_")
    return "\n".join(lines)


def export_blocks(
    blocks: list[dict[str, Any]],
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    markdown_name: str = MARKDOWN_NAME,
) -> dict[str, Any]:
    """按块导出 Markdown 与图片。

    block.kind 支持：heading / text / image / table。
    image 块需提供 ``name`` 与 ``chart``，table 块需提供 ``frame``。
    """
    target = Path(output_dir)
    target.mkdir(parents=True, exist_ok=True)
    for stale in target.glob("*.png"):
        stale.unlink()

    lines: list[str] = ["# 公众号内容", ""]
    images: list[str] = []
    for block in blocks:
        kind = str(block.get("kind", ""))
        if kind == "heading":
            lines.append(f"## {block.get('title', '')}")
        elif kind == "text":
            lines.append(str(block.get("content", "")))
        elif kind == "image":
            name = str(block.get("name", "未命名"))
            chart = block.get("chart")
            if chart is None:
                continue
            filename = f"{safe_filename(name)}.png"
            chart.save(str(target / filename), format="png", scale=2)
            lines.append(f"![{name}]({filename})")
            images.append(filename)
        elif kind == "table":
            lines.append(
                frame_to_markdown(block.get("frame"), max_rows=int(block.get("max_rows", 50)))
            )
        lines.append("")

    markdown_path = target / markdown_name
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    return {
        "markdown": str(markdown_path),
        "images": images,
        "blocks": len(blocks),
    }
