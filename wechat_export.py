# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""管理员「输出公众号内容」：把选定图表与表格导出为 Markdown + PNG + 自包含 HTML。

图片复用页面已有的 Altair 图表，通过 vl-convert-python 保存为 PNG。
Markdown 中图片占位格式为 ``![图名](图名.png)``，图片名同名于图表名。
HTML 把同一批 PNG 以 Base64 data URI 内嵌，浏览器打开后可整页复制到公众号后台。
"""

from __future__ import annotations

import base64
import json
import math
import re
import shutil
from datetime import date, timedelta
from html import escape as html_escape
from pathlib import Path
from typing import Any
from urllib.parse import quote

import altair as alt
import pandas as pd

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = PROJECT_DIR / "data" / "export" / "wechat"
MARKDOWN_PREFIX = "A股牛熊-行业景气度-重点出口商品-流动性分析数据"

# WordPress 站点媒体库地址：导出 .wp.html 时默认给图片加上完整 URL，
# 直接粘贴即可显示，无需再手动替换文件名。年月按导出日期动态生成。
WORDPRESS_SITE_URL = "https://yunchengsoft.cn"
WORDPRESS_OVERSEA_SITE_URL = "https://oversea.yunchengsoft.cn"


def wordpress_url_prefix_for(day: date | None = None) -> str:
    """按日期返回媒体库上传目录的完整 URL 前缀（年/月动态生成）。"""
    day = day or date.today()
    return f"{WORDPRESS_SITE_URL}/wp-content/uploads/{day.year}/{day.month:02d}"


def oversea_wordpress_url_prefix_for(day: date | None = None) -> str:
    """海外站媒体库上传目录的完整 URL 前缀。"""
    day = day or date.today()
    return f"{WORDPRESS_OVERSEA_SITE_URL}/wp-content/uploads/{day.year}/{day.month:02d}"

# 公众号大宗商品分值曲线：顺序与用户口径一致，图形直接复用项目页面。
COMMODITY_SCORE_SERIES = (
    {"code": "SC0", "name": "原油"},
    {"code": "CU0", "name": "铜"},
    {"code": "AU0", "name": "黄金"},
    {"code": "AG0", "name": "白银"},
    {"code": "LC0", "name": "碳酸锂"},
)

COMMODITY_SCORE_NOTE = (
    "本节图片把原油、铜、金、银、碳酸锂的日线收盘价"
    "在滚动窗口内换算为百分位 p，再线性映射为 score = 200p − 100，取值 −100~100；"
    "默认窗口 250 个交易日，参数按项目配置执行。分值表示价格相对自身历史区间的位置，"
    ">80 为深牛、>50 为牛、−50~50 为震荡、<−50 为熊、<−80 为深熊；"
    "背景色对应五档状态，深灰虚线为阈值线。导出前会按最近工作日校验并补齐日线；"
    "分值只适合同一品种纵向比较，不同品种之间不可直接横向比较。"
)

CUSTOMS_EXPORT_NOTE = "海关总署月度公报出口商品数据，9种重点商品累计金额同比走势图。"

IF_EXPORT_NOTE = (
    "图注：沪深300股指期货（IF）主力连续日K线与成交量。"
    "来自中金所官网历史数据包，按每日成交量最大的 IF 合约作为主力；"
    "上方K线红涨绿跌，影线、实体与下方成交量柱同色（收阳红、收阴绿），黄色实线为60日EMA。"
    "成交额按日汇总该主力合约。"
)

# 公众号景气排名表只保留这六列，顺序与用户口径一致；页面展示列不受影响。
PROSPERITY_EXPORT_COLUMNS = (
    "统计行业大类",
    "景气度",
    "营业收入（亿元）",
    "营收增长率（最新月）",
    "利润增长率（最新月）",
    "工业增加值增长率（最新月）",
)

BOTTOM_VOLUME_NOTE = (
    "收阳放量观察扫描全部观察库标的（命中行业排名），不受页面 60 分展示阈值与行业筛选影响；"
    "已排除 ST、*ST 等风险警示标的。"
    "筛选口径：近 40 个交易日（约两个月）未创 250 日新低；"
    "近 15 个交易日收阳线占比 > 55%；"
    "近 10 个交易日收阳日成交额均值 > 收阴日均值 15% 以上；"
    "近 3 日成交额均值 > 前 3 日均值（成交额代理＝收盘价 × 成交量）。"
    "命中的股票作为投机观察标的池列出。"
)

# 流动性成分表注释：页面与公众号共用，避免两处口径不一致。
LIQUIDITY_COMPONENT_NOTES = (
    "当前值（表中「最新值」）为最近一期原始值：DR007、两融余额同比为 %，两融余额为亿元。",
    "Z值为同向化后的滚动标准化值：Z = (x − 滚动均值) / 滚动标准差，"
    "标准差按样本口径计算（ddof=1）。正值为相对自身历史偏宽松，负值为偏紧；"
    "标准差为 0 时显示「—」。",
    "统计含义：当前观测值距离其参考窗口均值有多少个标准差。"
    "若近似正态分布，|Z|≤1 / 2 / 3 分别覆盖约 68% / 95% / 99.7% 的常见波动；"
    "但金融序列不严格正态，Z值更宜理解为相对最近自身历史的偏离程度，"
    "不是概率或分位数。",
    "滚动周期：周度指标用 52 周（最少 26 周），月度指标用 36 个月（最少 18 个月）。"
    "长期利率增速，下同。",
)

BULLISH_CANDLE_NOTE = (
    "近 15 个交易日收阳线占比大于 70%；"
    "是否有短期投机机会，请自行研究 K 线，风险自担。"
)

BOTTOM_VOLUME_TABLE_COLUMNS = (
    "证券代码",
    "公司名称",
    "三级行业",
    "综合得分",
    "近15日收阳占比",
    "近10日阳阴成交额比",
    "近3日较前3日放量",
    "数据日期",
)

BULLISH_CANDLE_TABLE_COLUMNS = (
    "证券代码",
    "公司名称",
    "三级行业",
    "综合得分",
    "收阳线天数",
    "数据日期",
)


def build_liquidity_balance_yoy_chart(
    balance: pd.Series,
    yoy: pd.Series,
    *,
    balance_name: str,
    yoy_name: str,
    balance_unit: str = "万亿元",
    monthly: bool = False,
    width: int | str = "container",
    height: int = 520,
) -> alt.Chart:
    """余额柱状图与同比折线双轴叠加，页面与公众号导出共用。"""
    balance = pd.to_numeric(balance, errors="coerce").sort_index()
    yoy = pd.to_numeric(yoy, errors="coerce").sort_index()
    frame = pd.concat(
        [balance.rename("balance"), yoy.rename("yoy")], axis=1
    ).dropna(how="all").reset_index()
    frame.columns = ["date", "balance", "yoy"]
    date_title = "月份" if monthly else "日期"
    x_axis_args = {
        "title": date_title,
        "labelAngle": -30,
        "labelFontSize": 11,
        "titleFontSize": 12,
        "tickCount": 8,
    }
    if monthly:
        x_axis_args["format"] = "%Y-%m"
    x_axis = alt.Axis(**x_axis_args)
    balance_title = f"{balance_name}（{balance_unit}）"
    yoy_title = f"{yoy_name}（%）"
    base = alt.Chart(frame).encode(
        x=alt.X("date:T", axis=x_axis),
        tooltip=[
            alt.Tooltip(
                "date:T",
                title=date_title,
                format="%Y-%m" if monthly else "%Y-%m-%d",
            ),
            alt.Tooltip("balance:Q", title=balance_title, format=",.2f"),
            alt.Tooltip("yoy:Q", title=yoy_title, format="+.2f"),
        ],
    )
    bars = base.mark_bar(color="#93c5fd", opacity=0.8).encode(
        y=alt.Y(
            "balance:Q",
            title=balance_title,
            axis=alt.Axis(
                orient="left",
                titleColor="#2563eb",
                labelColor="#2563eb",
                tickCount=6,
            ),
        )
    )
    line = base.mark_line(color="#dc2626", strokeWidth=2.5).encode(
        y=alt.Y(
            "yoy:Q",
            title=yoy_title,
            axis=alt.Axis(
                orient="right",
                titleColor="#dc2626",
                labelColor="#dc2626",
                tickCount=6,
            ),
        )
    )
    return (
        alt.layer(bars, line)
        .resolve_scale(y="independent")
        .properties(width=width, height=height)
        .configure_view(stroke=None)
    )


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


def customs_cache_status(
    frame: pd.DataFrame | None, *, release_day: int = 18, today: date | None = None
) -> tuple[bool, str]:
    """海关缓存须同时满足最新月份和该月全部跟踪商品数值有效。"""
    from customs_provider import CUSTOMS_EXPORT_ITEMS

    latest = frame["month"].max() if frame is not None and not frame.empty else None
    stale, detail = monthly_cache_status(latest, release_day=release_day, today=today)
    if stale:
        return stale, detail
    current = _latest_month_text(latest)
    rows = frame[frame["month"].map(_latest_month_text) == current]
    required = {name for name, _ in CUSTOMS_EXPORT_ITEMS}
    value_columns = ("export_month_amount_yi", "export_cum_amount_yi", "export_cum_yoy_pct")
    covered: set[str] = set()
    for row in rows.to_dict("records"):
        name = str(row.get("commodity_cn", ""))
        try:
            valid = all(math.isfinite(float(row.get(column))) for column in value_columns)
        except (TypeError, ValueError):
            valid = False
        if name in required and valid:
            covered.add(name)
    total = len(required)
    if len(covered) < total:
        return True, f"{detail}，但 {current} 仅 {len(covered)}/{total} 项有效商品，完整月报待补更"
    return False, f"{detail}，{current} 有效商品 {len(covered)}/{total}"


def nbs_cache_status(
    frame: pd.DataFrame | None,
    *,
    release_day: int = 15,
    profit_release_day: int = 27,
    today: date | None = None,
) -> tuple[bool, str]:
    """统计局景气缓存须同时覆盖最新月份与该月的利润增长率。

    工业增加值约在次月 15 日发布，工业企业利润总额同比约在 27 日发布；
    只有最新月份的利润也已入库，该月才算完整更新。利润发布日之前仅要求
    月份到位，避免尚未发布时反复触发刷新。
    """
    from prosperity import PRIMARY_STAT_INDUSTRIES

    current_day = today or date.today()
    latest = frame["month"].max() if frame is not None and not frame.empty else None
    stale, detail = monthly_cache_status(latest, release_day=release_day, today=current_day)
    if stale:
        return stale, detail
    current = _latest_month_text(latest)
    if current_day.day < profit_release_day:
        return False, f"{detail}，利润月报待 {profit_release_day} 日左右发布"
    rows = frame[frame["month"].map(_latest_month_text) == current]
    required = set(PRIMARY_STAT_INDUSTRIES)
    covered: set[str] = set()
    for row in rows.to_dict("records"):
        name = str(row.get("stat_industry", ""))
        if name not in required:
            continue
        try:
            valid = math.isfinite(float(row.get("profit_yoy")))
        except (TypeError, ValueError):
            valid = False
        if valid:
            covered.add(name)
    total = len(required)
    minimum = math.ceil(total * 0.8)
    if len(covered) < minimum:
        return (
            True,
            f"{detail}，但 {current} 仅 {len(covered)}/{total} 个主要行业有利润数据，月底利润月报待补更",
        )
    return False, f"{detail}，{current} 利润覆盖 {len(covered)}/{total} 个主要行业"


def refresh_stale_sources(
    sources: list[dict[str, Any]], *, force: bool = False
) -> list[dict[str, str]]:
    """逐源校验，只对陈旧数据调用更新函数；单个源失败不影响其它源。

    每个 source 需提供 ``name``、``check``（返回 ``(是否陈旧, 说明)``），
    陈旧时还需提供 ``update``。返回结果中的 ``status`` 为
    ``current`` / ``updated`` / ``updated_stale`` / ``failed``。
    ``force=True`` 时跳过新鲜度检查，强制调用每个数据源的 ``update``。
    """
    results: list[dict[str, str]] = []
    for source in sources:
        name = str(source.get("name", "未命名数据源"))
        if force:
            stale, detail = True, "强制刷新（跳过新鲜度检查）"
        else:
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


# 中文图片名 -> 简洁英文（按最长优先替换；未覆盖的中文会被剥离为 ASCII 空串）
_IMAGE_EN_NAMES = {
    # 前缀 / 后缀
    "原始指标走势": "indicator",
    "通缩指数原始指标": "deflation",
    "累计金额与同比": "cumulative-yoy",
    "累计金额同比曲线": "yoy",
    "分值曲线": "score",
    "曲线": "curve",
    # 静态图名
    "开发者微信二维码": "wechat-qr",
    "牛熊游标卡尺": "regime-gauge",
    "历史综合分曲线": "history-score",
    "沪深300期货指数IF主力K线与成交量": "if-futures",
    "流动性三条曲线": "liquidity-index",
    "通缩指数曲线": "deflation-index",
    "单行业景气趋势": "industry-trend",
    "海关重点出口商品累计金额同比曲线": "customs-export-yoy",
    "A股总换手率历史": "a-share-turnover-history",
    "A股每日换手率": "a-share-daily-turnover",
    # 流动性指标
    "银行间存款7天回购利率DR007": "dr007",
    "十年期国债收益率": "bond-10y",
    "三十年期国债收益率": "bond-30y",
    "两融余额与同比": "margin-balance-yoy",
    "两融余额同比": "margin-balance-yoy",
    "两融余额": "margin-balance",
    "M1-M2同比剪刀差": "m1-m2-gap",
    "M1-M2 同比剪刀差": "m1-m2-gap",
    "M2余额与同比增速": "m2-balance-yoy",
    "M2余额": "m2-balance",
    "M2同比增速": "m2-yoy",
    "社会融资规模存量与同比": "social-financing",
    "社会融资规模存量": "social-financing-stock",
    "社融存量同比": "social-financing-yoy",
    "PSL余额与同比": "psl-balance-yoy",
    "PSL余额同比": "psl-balance-yoy",
    "PSL抵押补充贷款余额": "psl-balance",
    "PSL净新增/净偿还": "psl-net",
    # 通缩指标
    "CPI 与核心 CPI 当月同比": "cpi-yoy",
    "PPI 当月同比": "ppi-yoy",
    "PMI 出厂价格指数": "pmi-ex-factory-price",
    "M1 同比增速": "m1-yoy",
    "M1同比增速": "m1-yoy",
    "GDP 平减指数同比": "gdp-deflator",
    "实际利率": "real-rate",
    "工业产能利用率": "capacity-utilization",
    "城镇调查失业率": "urban-unemployment-rate",
    # 税种
    "国内增值税": "vat",
    "企业所得税": "cit",
    "国内消费税": "consumption-tax",
    "个人所得税": "iit",
    "证券交易印花税": "stock-stamp-duty",
    "契税": "deed-tax",
    # 商品
    "原油": "crude-oil",
    "碳酸锂": "lithium-carbonate",
    "黄金": "gold",
    "白银": "silver",
    "铜": "copper",
}

_EN_NAMES_BY_LENGTH = sorted(_IMAGE_EN_NAMES.items(), key=lambda item: -len(item[0]))


def safe_filename(name: str) -> str:
    """把中文图片名转成简洁英文、去特殊字符、连字符连接。

    WordPress 上传时会把中文文件名去掉/改写，导致文章 src 里的中文名对不上
    媒体库实际地址。这里用内置的中英对照表翻译，未覆盖的中文直接剥离，
    最终得到纯 ASCII 文件名，避免被改写。
    """
    text = str(name)
    for chinese, english in _EN_NAMES_BY_LENGTH:
        text = text.replace(chinese, f" {english} ")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return slug or "image"


def _dataframe_values(frame: pd.DataFrame) -> dict[str, list[dict[str, Any]]]:
    """把 DataFrame 转为 Vega-Lite 可直接内联的 values。"""
    clean = frame.astype(object).where(pd.notna(frame), None)
    records = json.loads(json.dumps(clean.to_dict(orient="records"), default=str))
    return {"values": records}


def _inline_named_datasets(node: Any, datasets: dict[str, Any]) -> bool:
    """递归把 layer/vconcat 子节点里的命名数据替换为内联 values。"""
    replaced = False
    if isinstance(node, dict):
        data = node.get("data")
        if (
            isinstance(data, dict)
            and isinstance(data.get("name"), str)
            and data["name"] in datasets
        ):
            node["data"] = {"values": datasets[data["name"]]}
            replaced = True
        for value in node.values():
            replaced = _inline_named_datasets(value, datasets) or replaced
    elif isinstance(node, list):
        for item in node:
            replaced = _inline_named_datasets(item, datasets) or replaced
    return replaced


def _has_inline_values(node: Any) -> bool:
    """规格中是否已有可直接渲染的 values（含子节点）。"""
    if isinstance(node, dict):
        data = node.get("data")
        if isinstance(data, dict) and "values" in data:
            return True
        return any(_has_inline_values(value) for value in node.values())
    if isinstance(node, list):
        return any(_has_inline_values(item) for item in node)
    return False


def prepare_chart(chart: alt.Chart | None, *, width: int | None = None) -> alt.Chart | None:
    """把页面图表规格转成可离线 PNG 渲染的规格：内联数据、固定宽度、剥离 config。"""
    if chart is None:
        return None
    previous_transformer = alt.data_transformers.active
    # 长历史分值曲线可能超过 5000 行，序列化阶段先放开 Altair 默认上限。
    alt.data_transformers.enable("default", max_rows=None)
    try:
        spec = chart.to_dict()
    finally:
        alt.data_transformers.enable(previous_transformer)
    for key in ("config", "$schema"):
        spec.pop(key, None)
    datasets = spec.pop("datasets", None) or {}
    _inline_named_datasets(spec, datasets)
    if not _has_inline_values(spec):
        frame = getattr(chart, "data", None)
        spec["data"] = (
            _dataframe_values(frame) if isinstance(frame, pd.DataFrame) and not frame.empty
            else {"values": []}
        )
    elif isinstance(spec.get("data"), dict) and "values" not in spec["data"]:
        # 分层图各子节点已内联数据，去掉顶层失效的命名引用。
        spec.pop("data", None)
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


def prosperity_export_frame(frame: pd.DataFrame | None) -> pd.DataFrame | None:
    """把页面景气排名表整理为公众号导出的六列，不改动原始页面表格。"""
    if frame is None:
        return None
    return frame.reindex(columns=PROSPERITY_EXPORT_COLUMNS).copy()


def format_weight_note(frame: pd.DataFrame | None) -> str:
    """把成分参数及权重表压成紧凑的文档注释。"""
    if frame is None or getattr(frame, "empty", False):
        return "暂无权重数据。"
    pairs: list[str] = []
    for _, row in frame.iterrows():
        label = str(row.get("指标", "")).strip()
        weight = str(row.get("权重", "")).strip()
        if label and weight and weight != "nan":
            pairs.append(f"{label} {weight}")
    if not pairs:
        return "暂无权重数据。"
    return (
        "、".join(pairs)
        + "。权重为在流动性总指数中的绝对权重；某组指标缺失时按现有指标归一化补位。"
    )


def _format_number(value: Any, spec: str) -> str:
    number = pd.to_numeric(value, errors="coerce")
    return "" if pd.isna(number) else format(float(number), spec)


def format_bottom_volume_frame(frame: pd.DataFrame | None) -> pd.DataFrame:
    """收阳放量标的池统一列顺序与显示格式。"""
    columns = list(BOTTOM_VOLUME_TABLE_COLUMNS)
    if frame is None or getattr(frame, "empty", False):
        return pd.DataFrame(columns=columns)
    shown = frame.reindex(columns=columns).copy()
    shown["综合得分"] = shown["综合得分"].map(lambda value: _format_number(value, ".2f"))
    shown["近15日收阳占比"] = shown["近15日收阳占比"].map(
        lambda value: _format_number(value, ".1%")
    )
    for column in ("近10日阳阴成交额比", "近3日较前3日放量"):
        shown[column] = shown[column].map(lambda value: _format_number(value, ".2f"))
    for column in columns:
        shown[column] = shown[column].map(
            lambda value: "" if pd.isna(value) else str(value)
        )
    return shown


def format_bullish_candle_frame(frame: pd.DataFrame | None) -> pd.DataFrame:
    """收阳观察标的池统一列顺序与显示格式，收阳线天数紧随个股之后。"""
    columns = list(BULLISH_CANDLE_TABLE_COLUMNS)
    if frame is None or getattr(frame, "empty", False):
        return pd.DataFrame(columns=columns)
    shown = frame.reindex(columns=columns).copy()
    shown["综合得分"] = shown["综合得分"].map(lambda value: _format_number(value, ".2f"))
    shown["收阳线天数"] = shown["收阳线天数"].map(
        lambda value: "" if pd.isna(value) else str(int(value))
    )
    for column in columns:
        shown[column] = shown[column].map(
            lambda value: "" if pd.isna(value) else str(value)
        )
    return shown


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


_HTML_BODY_STYLE = (
    "margin:0;padding:24px;background:#fff;color:#1f2937;"
    "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Microsoft YaHei',sans-serif;"
    "line-height:1.75;"
)
_HTML_H1_STYLE = "font-size:24px;line-height:1.4;margin:24px 0 16px;color:#111827;"
_HTML_H2_STYLE = (
    "font-size:20px;line-height:1.4;margin:28px 0 12px;padding-left:10px;"
    "border-left:4px solid #2563eb;color:#111827;"
)
_HTML_H3_STYLE = (
    "font-size:17px;line-height:1.4;margin:20px 0 8px;padding-left:8px;"
    "border-left:3px solid #60a5fa;color:#1f2937;"
)
# 图标题：对应页面每张原始指标图上方的加粗小标题。
_HTML_H4_STYLE = (
    "font-size:15px;font-weight:700;line-height:1.5;margin:16px 0 4px;"
    "color:#1f2937;"
)
_HTML_P_STYLE = "margin:10px 0;font-size:15px;word-break:break-word;"
# 注释式小字（如「估算方法与当前阈值」）：字号更小、浅灰，弱化成脚注观感
_HTML_NOTE_STYLE = (
    "margin:8px 0;font-size:12px;line-height:1.6;color:#9ca3af;"
    "word-break:break-word;overflow-wrap:anywhere;"
)
# 公众号粘贴会改写 <div> 并丢弃其内联样式；改用 section 容器 + span 文字高亮，
# 即使容器样式被剥掉，黄底高亮仍能随文字保留。
_HTML_DISCLAIMER_STYLE = (
    "margin:12px 0;padding:8px 12px;background-color:#fff8e6;"
    "border-left:4px solid #f59e0b;border-radius:6px;box-sizing:border-box;"
)
_HTML_DISCLAIMER_TEXT_STYLE = (
    "margin:0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC',"
    "'Microsoft YaHei',Arial,sans-serif;"
    "font-size:12px;font-weight:700;line-height:1.6;color:#7a4d00;"
    "word-break:break-word;overflow-wrap:anywhere;"
)
_HTML_DISCLAIMER_HIGHLIGHT_STYLE = "background-color:#fff8e6;color:#7a4d00;font-weight:700;"
_HTML_IMG_STYLE = "display:block;max-width:100%;height:auto;margin:14px 0;"
# 公众号 #1.4 width：编辑器会把 <th> 上的列宽固化为 px 的 data-colwidth，
# 宽表在手机端必然溢出；列数超过阈值时不再输出 <table>，改为纯文本卡片列表。
# 窄表也不设任何列宽，仅用百分比表宽 + 固定布局 + 可换行单元格。
HTML_TABLE_MAX_COLUMNS = 4
_HTML_TABLE_STYLE = (
    "width:100%;max-width:100%;border-collapse:collapse;margin:12px 0;"
    "font-size:12px;table-layout:fixed;box-sizing:border-box;"
)
_HTML_TH_STYLE = (
    "border:1px solid #d1d5db;padding:5px 4px;background:#f3f4f6;"
    "text-align:left;white-space:normal;word-break:break-word;overflow-wrap:anywhere;"
)
_HTML_TD_STYLE = (
    "border:1px solid #d1d5db;padding:5px 4px;vertical-align:top;"
    "white-space:normal;word-break:break-word;overflow-wrap:anywhere;"
)
_HTML_CARD_STYLE = (
    "margin:12px 0;padding:8px 10px;border:1px solid #d1d5db;"
    "border-radius:6px;box-sizing:border-box;"
)
_HTML_CARD_TITLE_STYLE = (
    "margin:0 0 4px;font-size:13px;font-weight:700;color:#111827;"
    "word-break:break-word;overflow-wrap:anywhere;"
)
_HTML_CARD_META_STYLE = (
    "margin:0;font-size:12px;color:#374151;"
    "word-break:break-word;overflow-wrap:anywhere;"
)


def _html_text(value: Any) -> str:
    text = html_escape(str(value), quote=False)
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")


def _frame_to_cards(shown: pd.DataFrame, columns: list[str]) -> str:
    """宽表改为卡片列表：首列作标题，其余列作「标签 值」文本，避开 table 列宽检测。"""
    cards = []
    for row in shown.itertuples(index=False, name=None):
        title = _html_text(row[0])
        meta = "；".join(
            f"{_html_text(column)} {_html_text(value)}"
            for column, value in zip(columns[1:], row[1:])
        )
        cards.append(
            f'<section style="{_HTML_CARD_STYLE}">'
            f'<p style="{_HTML_CARD_TITLE_STYLE}">{title}</p>'
            f'<p style="{_HTML_CARD_META_STYLE}">{meta}</p>'
            "</section>"
        )
    return "".join(cards)


def frame_to_html(frame: pd.DataFrame | None, max_rows: int = 50) -> str:
    """DataFrame 转公众号友好的 HTML：窄表保留响应式表格，宽表转为卡片列表。"""
    if frame is None or frame.empty:
        return f'<p style="{_HTML_P_STYLE}"><em>（无数据）</em></p>'
    shown = frame.copy()
    truncated = False
    if max_rows and len(shown) > max_rows:
        shown = shown.head(max_rows)
        truncated = True
    columns = [str(column) for column in shown.columns]
    if len(columns) > HTML_TABLE_MAX_COLUMNS:
        html = _frame_to_cards(shown, columns)
    else:
        header = "".join(
            f'<th style="{_HTML_TH_STYLE}">{html_escape(column)}</th>' for column in columns
        )
        rows = []
        for row in shown.itertuples(index=False, name=None):
            cells = "".join(f'<td style="{_HTML_TD_STYLE}">{_html_text(value)}</td>' for value in row)
            rows.append(f"<tr>{cells}</tr>")
        html = (
            f'<table style="{_HTML_TABLE_STYLE}">'
            f"<thead><tr>{header}</tr></thead><tbody>{''.join(rows)}</tbody></table>"
        )
    if truncated:
        html += (
            f'<p style="{_HTML_P_STYLE}"><em>'
            f"（仅展示前 {max_rows} 行，共 {len(frame)} 行）"
            "</em></p>"
        )
    return html


def filter_brief_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """股票快讯版本块过滤：剔除低频/长篇章节，只保留高频快讯内容。

    剔除：当日五指数明细表、行业景气与详情（含景气排名表与单行业景气趋势）、
    海关数据、国税数据、A股换手率小节；兼容旧版可能存在的通缩指数整节。
    原始指标走势仅保留「两融余额」一张图。
    """
    # 1. 原始指标走势：仅保留「两融余额」图及其图标题，没有则连同小节标题一并删除
    has_margin = any(
        block.get("kind") == "image"
        and str(block.get("name") or "").startswith("原始指标走势")
        and "两融余额" in str(block.get("name") or "")
        for block in blocks
    )
    filtered: list[dict[str, Any]] = []
    for block in blocks:
        kind = block.get("kind")
        name = str(block.get("name") or "")
        title = str(block.get("title") or "")
        if kind == "image" and name.startswith("原始指标走势") and "两融余额" not in name:
            # 图标题紧跟在图片之前，图片被过滤时一并删除，避免留下孤立标题
            if (
                filtered
                and filtered[-1].get("kind") == "heading"
                and int(filtered[-1].get("level", 2)) >= 4
            ):
                filtered.pop()
            continue
        if (
            kind == "heading"
            and title == "原始指标走势"
            and int(block.get("level", 2)) <= 3
            and not has_margin
        ):
            continue
        filtered.append(block)
    blocks = filtered

    # 2. 按标题整段跳过
    skip_until: str | None = None
    skip_next_table = False
    kept: list[dict[str, Any]] = []
    for block in blocks:
        kind = block.get("kind")
        title = str(block.get("title") or "")

        if skip_until is not None:
            # 图标题（level 4）不参与章节边界判断
            if (
                kind == "heading"
                and title == skip_until
                and int(block.get("level", 2)) <= 3
            ):
                skip_until = None
                kept.append(block)
            continue

        if skip_next_table:
            skip_next_table = False
            continue

        if kind == "heading":
            if title == "当日五指数明细":
                skip_next_table = True
                continue
            if title in (
                "行业景气与详情",
                "通缩指数",
                "通缩指数原始指标",
            ):
                skip_until = "大宗商品价格"
                continue
            if title == "A股换手率":
                skip_until = "公网地址"
                continue

        kept.append(block)
    return kept


def export_blocks(
    blocks: list[dict[str, Any]],
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    markdown_name: str | None = None,
    subdir: str | None = None,
    wordpress_url_prefix: str | None = None,
    batch_tag: str | None = None,
) -> dict[str, Any]:
    """按块导出 Markdown、PNG、自包含 HTML 与可直接粘贴到 WordPress 的 HTML。

    block.kind 支持：heading / text / note / disclaimer / image / raw_image / table。
    heading 块可用 ``level`` 指定层级（2 为章节，3 为子章节，4 为图标题，默认 2）。
    image 块需提供 ``name`` 与 ``chart``，raw_image 块需提供 ``name`` 与本地 PNG ``path``，
    table 块需提供 ``frame``。
    ``subdir`` 用于按日期归档；Markdown、PNG 与 HTML 均写入该子目录。
    HTML 与 Markdown 同名（扩展名 .html），图片用 Base64 data URI 内嵌，供公众号复制。
    同时生成同名 ``.wp.html``：去掉最外层 html/body 与标题，图片改为文件引用，
    可直接粘贴到 WordPress 后台「文章 → 写文章」的文本模式。
    ``wordpress_url_prefix`` 用于给图片引用加统一 URL 前缀（媒体库地址）。
    默认 ``None`` 会按当天日期自动生成站点媒体库前缀（年/月），粘贴到 WordPress
    即可显示图片；显式传 ``""`` 可关闭，改用相对文件名自行批量替换。
    ``batch_tag`` 用于给图片文件名加批次标识（如 ``20261218_0905``），同一月份
    多次导出也不会重名，从根本上避免 WordPress 自动追加 ``-1/-2/-3``。
    """
    if wordpress_url_prefix is None:
        wordpress_url_prefix = wordpress_url_prefix_for()
    md_name = markdown_name or dated_markdown_name()
    title = Path(md_name).stem
    target = Path(output_dir)
    if subdir:
        target = target / safe_filename(str(subdir))
    target.mkdir(parents=True, exist_ok=True)
    for pattern in ("*.png", "*.html"):
        for stale in target.glob(pattern):
            stale.unlink()

    lines: list[str] = [f"# {title}", ""]
    html_parts: list[str] = [
        "<!doctype html>",
        '<html lang="zh-CN">',
        "<head>",
        '<meta charset="utf-8">',
        f"<title>{html_escape(title)}</title>",
        "</head>",
        f'<body style="{_HTML_BODY_STYLE}">',
        '<article style="max-width:900px;margin:0 auto;">',
        f'<h1 style="{_HTML_H1_STYLE}">{html_escape(title)}</h1>',
    ]
    # WordPress 版：去掉最外层 html/body 与文章标题（标题在 WP 后台单独填写）。
    wp_html_parts: list[str] = []

    def wp_image_tag(filename: str, name: str) -> str:
        # 用占位符延迟到写文件阶段再替换成各站点前缀，一次导出生成国内/海外两版
        return f'<img src="@@WP_PREFIX@@{quote(filename)}" alt="{html_escape(name)}" style="{_HTML_IMG_STYLE}">'

    def tagged_filename(name: str) -> str:
        """按批次标识生成图片文件名，避免同月多次导出重名。"""
        base = safe_filename(name)
        return f"{base}_{batch_tag}" if batch_tag else base

    images: list[str] = []
    previous_transformer = alt.data_transformers.active
    # 导出图片已内联数据；放开 Altair 默认 5000 行限制，避免长历史分值曲线被截断。
    alt.data_transformers.enable("default", max_rows=None)
    try:
        for block in blocks:
            kind = str(block.get("kind", ""))
            if kind == "heading":
                heading = str(block.get("title", ""))
                level = int(block.get("level", 2))
                if level >= 4:
                    lines.append(f"#### {heading}")
                    tag = f'<h4 style="{_HTML_H4_STYLE}">{html_escape(heading)}</h4>'
                    html_parts.append(tag)
                    wp_html_parts.append(tag)
                elif level >= 3:
                    lines.append(f"### {heading}")
                    tag = f'<h3 style="{_HTML_H3_STYLE}">{html_escape(heading)}</h3>'
                    html_parts.append(tag)
                    wp_html_parts.append(tag)
                else:
                    lines.append(f"## {heading}")
                    tag = f'<h2 style="{_HTML_H2_STYLE}">{html_escape(heading)}</h2>'
                    html_parts.append(tag)
                    wp_html_parts.append(tag)
            elif kind in ("text", "note"):
                content = str(block.get("content", ""))
                lines.append(content)
                style = _HTML_NOTE_STYLE if kind == "note" else _HTML_P_STYLE
                tag = f'<p style="{style}">{_html_text(content)}</p>'
                html_parts.append(tag)
                wp_html_parts.append(tag)
            elif kind == "disclaimer":
                content = str(block.get("content", ""))
                lines.append(f"**{content}**")
                tag = (
                    f'<section style="{_HTML_DISCLAIMER_STYLE}">'
                    f'<p style="{_HTML_DISCLAIMER_TEXT_STYLE}">'
                    f'<span style="{_HTML_DISCLAIMER_HIGHLIGHT_STYLE}">'
                    f"{_html_text(content)}</span></p></section>"
                )
                html_parts.append(tag)
                wp_html_parts.append(tag)
            elif kind == "image":
                name = str(block.get("name", "未命名"))
                chart = block.get("chart")
                if chart is None:
                    continue
                filename = f"{tagged_filename(name)}.png"
                chart.save(str(target / filename), format="png", scale=2)
                encoded = base64.b64encode((target / filename).read_bytes()).decode("ascii")
                lines.append(f"![{name}]({filename})")
                html_parts.append(
                    f'<img src="data:image/png;base64,{encoded}" '
                    f'alt="{html_escape(name)}" style="{_HTML_IMG_STYLE}">'
                )
                wp_html_parts.append(wp_image_tag(filename, name))
                images.append(filename)
            elif kind == "raw_image":
                name = str(block.get("name", "未命名"))
                source = Path(str(block.get("path") or ""))
                if not source.exists():
                    continue
                filename = f"{tagged_filename(name)}.png"
                shutil.copyfile(source, target / filename)
                lines.append(f"![{name}]({filename})")
                encoded = base64.b64encode((target / filename).read_bytes()).decode("ascii")
                html_parts.append(
                    f'<img src="data:image/png;base64,{encoded}" '
                    f'alt="{html_escape(name)}" style="{_HTML_IMG_STYLE}">'
                )
                wp_html_parts.append(wp_image_tag(filename, name))
                images.append(filename)
            elif kind == "table":
                max_rows = int(block.get("max_rows", 50))
                frame = block.get("frame")
                lines.append(frame_to_markdown(frame, max_rows=max_rows))
                table_html = frame_to_html(frame, max_rows=max_rows)
                html_parts.append(table_html)
                wp_html_parts.append(table_html)
            lines.append("")
    finally:
        alt.data_transformers.enable(previous_transformer)

    html_parts.extend(["</article>", "</body>", "</html>"])
    markdown_path = target / md_name
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    html_path = target / f"{title}.html"
    html_path.write_text("\n".join(html_parts), encoding="utf-8")

    # WordPress 版：一次导出生成国内站 + 海外站两版，仅图片 URL 前缀不同。
    wp_body = "\n".join(wp_html_parts).strip()
    primary_slash = (wordpress_url_prefix.rstrip("/") + "/") if wordpress_url_prefix else ""
    oversea_slash = oversea_wordpress_url_prefix_for().rstrip("/") + "/"
    wp_html_path = target / f"{title}.wp.html"
    wp_html_path.write_text(wp_body.replace("@@WP_PREFIX@@", primary_slash), encoding="utf-8")
    wp_oversea_path = target / f"{title}.oversea.wp.html"
    wp_oversea_path.write_text(
        wp_body.replace("@@WP_PREFIX@@", oversea_slash), encoding="utf-8"
    )
    return {
        "markdown": str(markdown_path),
        "html": str(html_path),
        "wordpress_html": str(wp_html_path),
        "wordpress_html_oversea": str(wp_oversea_path),
        "images": images,
        "blocks": len(blocks),
    }
