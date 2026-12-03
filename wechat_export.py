"""管理员「输出公众号内容」：把选定图表与表格导出为 Markdown + PNG。

图片复用页面已有的 Altair 图表，通过 vl-convert-python 保存为 PNG。
Markdown 中图片占位格式为 ``![图名](图名.png)``，图片名同名于图表名。
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import altair as alt
import pandas as pd

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = PROJECT_DIR / "data" / "export" / "wechat"
MARKDOWN_PREFIX = "A股牛熊-行业景气度-重点出口商品-流动性分析数据"


def dated_folder_name(day: date | None = None) -> str:
    """归档目录名，例如 gzh20261203。"""
    return f"gzh{(day or date.today()).strftime('%Y%m%d')}"


def dated_markdown_name(day: date | None = None) -> str:
    """带日期的 Markdown 文件名。"""
    return f"{MARKDOWN_PREFIX}-{(day or date.today()).strftime('%Y%m%d')}.md"


def previous_business_day(day: date | None = None) -> date:
    """返回今天之前最近一个工作日（仅排除周末，法定假日由更新函数自行处理）。"""
    cursor = (day or date.today()) - timedelta(days=1)
    while cursor.weekday() >= 5:
        cursor -= timedelta(days=1)
    return cursor


def expected_report_month(day: date | None = None, *, release_day: int = 10) -> str:
    """按官方通常发布日推算应已发布的最新月份，如 YYYY-MM。"""
    today = day or date.today()
    first = today.replace(day=1)
    latest = first - timedelta(days=1)
    if today.day < release_day:
        latest = latest.replace(day=1) - timedelta(days=1)
    return latest.strftime("%Y-%m")


def _latest_day_text(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    try:
        stamp = pd.Timestamp(value)
    except (TypeError, ValueError):
        return ""
    return "" if pd.isna(stamp) else stamp.date().isoformat()


def _latest_month_text(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    match = re.search(r"(\d{4})-(\d{1,2})", str(value))
    return f"{match.group(1)}-{int(match.group(2)):02d}" if match else ""


def daily_cache_status(latest: Any, *, today: date | None = None) -> tuple[bool, str]:
    """日频缓存是否至少覆盖最后一个工作日；返回 (是否陈旧, 说明)。"""
    expected = previous_business_day(today).isoformat()
    current = _latest_day_text(latest)
    if not current:
        return True, f"本地无缓存，应至少至 {expected}"
    if current < expected:
        return True, f"本地截至 {current}，应至少至 {expected}"
    return False, f"本地截至 {current}"


def monthly_cache_status(
    latest: Any, *, release_day: int = 10, today: date | None = None
) -> tuple[bool, str]:
    """月频缓存是否覆盖官方通常已发布的最新月份；返回 (是否陈旧, 说明)。"""
    expected = expected_report_month(today, release_day=release_day)
    current = _latest_month_text(latest)
    if not current:
        return True, f"本地无缓存，应至少至 {expected}"
    if current < expected:
        return True, f"本地截至 {current}，应至少至 {expected}"
    return False, f"本地截至 {current}"


def refresh_stale_sources(sources: list[dict[str, Any]]) -> list[dict[str, str]]:
    """逐源校验，只对陈旧数据调用更新函数；单个源失败不影响其它源。

    每个 source 需提供 ``name``、``check``（返回 ``(是否陈旧, 说明)``），
    陈旧时还需提供 ``update``。返回结果中的 ``status`` 为
    ``current`` / ``updated`` / ``updated_stale`` / ``failed``。
    """
    results: list[dict[str, str]] = []
    for source in sources:
        name = str(source.get("name", "未命名数据源"))
        try:
            stale, detail = source["check"]()
        except Exception as exc:  # noqa: BLE001 - 校验失败不能阻断导出
            results.append(
                {"name": name, "status": "failed", "detail": f"校验失败（沿用缓存）：{exc}"}
            )
            continue
        if not stale:
            results.append({"name": name, "status": "current", "detail": str(detail)})
            continue
        update = source.get("update")
        if update is None:
            results.append(
                {"name": name, "status": "failed", "detail": f"{detail}；未提供更新方法，沿用缓存"}
            )
            continue
        try:
            update()
        except Exception as exc:  # noqa: BLE001 - 单个源失败不能阻断导出
            results.append(
                {"name": name, "status": "failed", "detail": f"{detail}；更新失败（沿用缓存）：{exc}"}
            )
            continue
        try:
            still_stale, after_detail = source["check"]()
        except Exception as exc:  # noqa: BLE001
            results.append(
                {"name": name, "status": "updated", "detail": f"{detail}；已更新，复核失败：{exc}"}
            )
            continue
        suffix = "（更新后仍未到最新周期）" if still_stale else ""
        results.append(
            {
                "name": name,
                "status": "updated_stale" if still_stale else "updated",
                "detail": f"{detail}；更新后：{after_detail}{suffix}",
            }
        )
    return results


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
    markdown_name: str | None = None,
    subdir: str | None = None,
) -> dict[str, Any]:
    """按块导出 Markdown 与图片。

    block.kind 支持：heading / text / image / table。
    image 块需提供 ``name`` 与 ``chart``，table 块需提供 ``frame``。
    ``subdir`` 用于按日期归档，图片与 Markdown 均写入该子目录。
    """
    md_name = markdown_name or dated_markdown_name()
    target = Path(output_dir)
    if subdir:
        target = target / safe_filename(str(subdir))
    target.mkdir(parents=True, exist_ok=True)
    for stale in target.glob("*.png"):
        stale.unlink()

    lines: list[str] = [f"# {Path(md_name).stem}", ""]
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

    markdown_path = target / md_name
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    return {
        "markdown": str(markdown_path),
        "images": images,
        "blocks": len(blocks),
    }
