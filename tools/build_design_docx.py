# -*- coding: utf-8 -*-
"""从 doc/design.md 生成软件著作权登记用的《详细设计说明书》docx。

用法：
    .venv/Scripts/python.exe tools/build_design_docx.py

流程：
    1. 生成/更新 doc/figures/ 下的结构图、流程图与运行输出示例图；
    2. 用 pandoc 把 design.md 转成 docx；
    3. 用 python-docx 注入软著鉴别材料要求的版式：
       A4 纵向、页眉（软件全称 + 版本号）、右上角连续页码（PAGE 域）、
       中文宋体 / 西文 Times New Roman、图片宽度限制。

改完 design.md 后重新执行本脚本即可，不需要手工调整 Word 版式。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "doc"
FIG = DOC / "figures"
MD = DOC / "design.md"
OUT = DOC / "详细设计文档.docx"
TMP_NAME = "_design_pandoc_tmp.docx"
TMP = DOC / TMP_NAME
SOFTWARE = "行业景气度、出口商品和货币流动性分析系统V1.0"

FONT_PATH = "C:/Windows/Fonts/simhei.ttf"
BLUE = "#2F5597"
DARK = "#1F3864"
GREY = "#666666"
LIGHT = "#EDF3FB"


# --------------------------------------------------------------------------
# 1. 图片
# --------------------------------------------------------------------------

def _font(size: int):
    from PIL import ImageFont
    return ImageFont.truetype(FONT_PATH, size)


def _tw(draw, text, font) -> int:
    return draw.textbbox((0, 0), text, font=font)[2]


def _wrap(draw, text, font, max_width):
    lines = []
    for para in text.split("\n"):
        cur = ""
        for ch in para:
            if cur and _tw(draw, cur + ch, font) > max_width:
                lines.append(cur)
                cur = ch
            else:
                cur += ch
        lines.append(cur)
    return lines


def _title(draw, width, text, sub=None):
    f = _font(30)
    draw.text(((width - _tw(draw, text, f)) / 2, 20), text, font=f, fill=DARK)
    if sub:
        fs = _font(16)
        draw.text(((width - _tw(draw, sub, fs)) / 2, 66), sub, font=fs, fill=GREY)


def _down_arrow(draw, x, y0, y1):
    draw.line((x, y0, x, y1 - 10), fill=BLUE, width=3)
    draw.polygon([(x - 8, y1 - 12), (x + 8, y1 - 12), (x, y1)], fill=BLUE)


def _right_arrow(draw, x0, x1, y):
    draw.line((x0, y, x1 - 10, y), fill=BLUE, width=3)
    draw.polygon([(x1 - 12, y - 8), (x1 - 12, y + 8), (x1, y)], fill=BLUE)


def _box(draw, rect, text, fs=20, fill=LIGHT, line=BLUE):
    x0, y0, x1, y1 = rect
    draw.rounded_rectangle(rect, radius=8, fill=fill, outline=line, width=2)
    f = _font(fs)
    lines = _wrap(draw, text, f, x1 - x0 - 24)
    lh = fs + 8
    y = y0 + (y1 - y0 - len(lines) * lh) / 2
    for s in lines:
        draw.text((x0 + (x1 - x0 - _tw(draw, s, f)) / 2, y), s, font=f, fill=DARK)
        y += lh


def _save(img, name):
    img.save(FIG / name, dpi=(150, 150))


def fig_architecture():
    """图 2-1 系统总体架构。"""
    from PIL import Image, ImageDraw
    W, H = 1200, 900
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    _title(d, W, "图 2-1 系统总体架构", "外部数据源 → 系统内部六层 → 展示与导出")
    layers = [
        ("表现层", "Streamlit 页签、侧栏参数、管理员入口"),
        ("应用编排层", "app.py 渲染函数、app_utils.py、admin_auth.py"),
        ("计算与评分层", "ranking.py、prosperity.py、liquidity.py、bull_bear/、catalyst.py"),
        ("数据获取层", "cninfo_provider.py、customs_provider.py、nbs_provider.py、liquidity_sources.py"),
        ("持久化层", "catalog/、data/ 下 CSV、JSON、XLSX 与随包备份"),
        ("调度与导出层", "daily_refresh.py、wechat_export.py、online_cli.py"),
    ]
    x0, x1, y, h, gap = 110, 1090, 112, 100, 18
    for i, (name, comps) in enumerate(layers):
        d.rounded_rectangle((x0, y, x1, y + h), radius=8, fill="#F7FAFE", outline=BLUE, width=2)
        d.rectangle((x0 + 1, y + 1, x0 + 250, y + h - 1), fill="#DCE9F9")
        d.line((x0 + 250, y, x0 + 250, y + h), fill=BLUE, width=2)
        f = _font(24)
        d.text((x0 + 125 - _tw(d, name, f) / 2, y + h / 2 - 16), name, font=f, fill=DARK)
        f2 = _font(17)
        lines = _wrap(d, comps, f2, x1 - x0 - 290)
        yy = y + (h - len(lines) * 25) / 2
        for s in lines:
            d.text((x0 + 272, yy), s, font=f2, fill="#333333")
            yy += 25
        if i < len(layers) - 1:
            _down_arrow(d, W / 2, y + h + 2, y + h + gap + 2)
        y += h + gap
    note = "说明：外部数据源仅提供公开数据；系统内部各层通过函数调用与本地文件衔接，不依赖数据库服务。"
    d.text((60, H - 36), note, font=_font(15), fill=GREY)
    _save(img, "01_总体架构图.png")


def fig_dataflow():
    """图 2-2 系统数据流向。"""
    from PIL import Image, ImageDraw
    W, H = 1200, 480
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    _title(d, W, "图 2-2 系统数据流向", "缓存优先、失败回退、导出前校验")
    boxes = [
        "公开数据源\n公告 / 统计 / 行情",
        "采集与刷新\nprovider / 调度",
        "本地缓存\nCSV / JSON / XLSX",
        "计算与评分\n排名 / 景气 / 流动性",
        "页面与命令行\n十个页签 / CLI",
        "导出与归档\nMD / PNG / HTML",
    ]
    x, w, gap, y, h = 45, 170, 18, 150, 115
    for i, text in enumerate(boxes):
        _box(d, (x, y, x + w, y + h), text, fs=17)
        if i < len(boxes) - 1:
            _right_arrow(d, x + w + 3, x + w + gap - 3, y + h / 2)
        x += w + gap
    d.line((1045, 300, 215, 300), fill="#C00000", width=2)
    d.polygon([(215, 292), (215, 308), (200, 300)], fill="#C00000")
    d.text((300, 310), "失败或数据陈旧时沿用上一次有效缓存，并在状态文件中记录原因", font=_font(16), fill="#C00000")
    note = "页面默认只读缓存；仅在用户显式触发或后台刷新任务运行时访问外部数据源。"
    d.text((60, H - 62), note, font=_font(15), fill=GREY)
    note2 = "导出前逐源校验缓存覆盖的最新周期，通过后才组装内容块并生成归档文件。"
    d.text((60, H - 36), note2, font=_font(15), fill=GREY)
    _save(img, "02_数据流向图.png")


def fig_modules():
    """图 2-3 模块结构。"""
    from PIL import Image, ImageDraw
    W, H = 1200, 800
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    _title(d, W, "图 2-3 模块结构", "按职责分组，运行时与维护阶段分离")
    _box(d, (330, 82, 870, 132), "行业景气度、出口商品和货币流动性分析系统 V1.0", fs=21, fill="#DCE9F9")
    groups = [
        ("应用与界面", "app.py\nlauncher.py\napp_utils.py\nadmin_auth.py\nmacro_risk.py"),
        ("行业基础与目录", "public_industry_taxonomy.py\nindustry_match.py\nindustry_catalog.py\nsw_constituents.py"),
        ("公告财报与流水线", "cninfo_provider.py\nfinancial_extract.py\ndata_io.py\nindustry_pipeline.py\ndisclosure_pipeline.py"),
        ("评分与指数", "ranking.py\nprosperity.py\nliquidity.py\nbull_bear/\ncatalyst.py"),
        ("数据获取与缓存", "nbs_provider.py\ncustoms_provider.py\nliquidity_sources.py\nregime_provider.py\ncffex_provider.py"),
        ("调度与导出", "daily_refresh.py\nwechat_export.py\nonline_cli.py\ncli.py\ntools/"),
    ]
    w, h, gx, gy = 360, 255, 30, 175
    for i, (name, comps) in enumerate(groups):
        col, row = i % 3, i // 3
        x0 = gx + col * (w + 30)
        y0 = gy + row * (h + 30)
        d.line((600, 132, x0 + w / 2, y0), fill="#9DB7D9", width=2)
        d.rounded_rectangle((x0, y0, x0 + w, y0 + h), radius=8, fill="#F7FAFE", outline=BLUE, width=2)
        d.rectangle((x0 + 1, y0 + 1, x0 + w - 1, y0 + 40), fill="#DCE9F9")
        f = _font(19)
        d.text((x0 + w / 2 - _tw(d, name, f) / 2, y0 + 9), name, font=f, fill=DARK)
        f2 = _font(15)
        yy = y0 + 55
        for s in comps.split("\n"):
            d.text((x0 + 18, yy), "· " + s, font=f2, fill="#333333")
            yy += 34
    d.text((60, H - 30), "说明：工具脚本仅在维护阶段使用，不参与页面运行；箭头表示职责归属，不表示调用顺序。",
           font=_font(14), fill=GREY)
    _save(img, "03_模块结构图.png")


def fig_scoring():
    """图 3-1 横截面评分处理流程。"""
    from PIL import Image, ImageDraw
    W, H = 900, 1180
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    _title(d, W, "图 3-1 横截面评分处理流程", "三级行业 × 模型类型分组内的加权百分位评分")
    steps = [
        "输入：财报明细、信息截止日、报告期、观察数量、最低完整度、模型权重",
        "归一化：字段别名映射、类型转换、行业名称与模型类型补全",
        "去重：按公司与报告期仲裁，保留公告日最新的修订记录",
        "点时快照：按公告日截取不晚于截止日的公告与财务数据集合",
        "分组：在“三级行业 × 模型类型”分组内按指标从小到大排序",
        "单指标评分：分组内百分位映射为 0—100 分，缺失按 50 分中性值计入",
        "加权合成：按模型权重表加权，得到原始综合分 S_raw",
        "完整度折扣：S = S_raw × (0.8 + 0.2 × C)，C 为已有指标权重之和",
        "输出：行业排名、观察库、模型权重说明表，可导出 Excel",
    ]
    x, w, y, h, gap = 120, 660, 100, 92, 32
    for i, text in enumerate(steps):
        _box(d, (x, y, x + w, y + h), text, fs=17)
        if i < len(steps) - 1:
            _down_arrow(d, W / 2, y + h + 2, y + h + gap + 2)
        y += h + gap
    d.text((60, H - 34), "说明：默认完整度低于 60% 的公司不参与排名；观察库取行业内前 20 名且综合得分大于 60 的公司。",
           font=_font(14), fill=GREY)
    _save(img, "04_评分流程图.png")


EXPORT_IMAGES = [
    ("历史综合分曲线.png", "05_风险预警输出示例.png"),
    ("流动性三条曲线.png", "06_流动性输出示例.png"),
    ("单行业景气趋势.png", "07_行业景气输出示例.png"),
    ("海关重点出口商品累计金额同比曲线.png", "08_出口商品输出示例.png"),
]


def build_figures():
    FIG.mkdir(parents=True, exist_ok=True)
    fig_architecture()
    fig_dataflow()
    fig_modules()
    fig_scoring()
    src = ROOT / "data/export/wechat/gzh20261208"
    for src_name, dst_name in EXPORT_IMAGES:
        s = src / src_name
        if s.exists():
            shutil.copy2(s, FIG / dst_name)
        elif not (FIG / dst_name).exists():
            raise FileNotFoundError(f"缺少运行输出示例图：{s}")
    print(f"[1/3] 图片已就绪：{FIG} 共 {len(list(FIG.glob('*.png')))} 张")


# --------------------------------------------------------------------------
# 2. pandoc 转换
# --------------------------------------------------------------------------

def find_pandoc() -> str:
    p = shutil.which("pandoc")
    if p:
        return p
    for c in (Path.home() / "AppData/Local/Pandoc/pandoc.exe",
              Path("C:/Program Files/Pandoc/pandoc.exe")):
        if c.exists():
            return str(c)
    raise RuntimeError("未找到 pandoc，请先安装或把 pandoc 加入 PATH")


def convert():
    cmd = [find_pandoc(), MD.name, "-o", TMP_NAME, "-f", "gfm", "-t", "docx"]
    subprocess.run(cmd, cwd=DOC, check=True)
    print("[2/3] pandoc 转换完成")


# --------------------------------------------------------------------------
# 3. 版式后处理（软著鉴别材料规范）
# --------------------------------------------------------------------------

def _set_cjk(rpr, ascii_font="Times New Roman", cjk="宋体"):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    rf = rpr.find(qn("w:rFonts"))
    if rf is None:
        rf = OxmlElement("w:rFonts")
        rpr.insert(0, rf)
    for key in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
        rf.attrib.pop(qn("w:" + key), None)
    rf.set(qn("w:ascii"), ascii_font)
    rf.set(qn("w:hAnsi"), ascii_font)
    rf.set(qn("w:eastAsia"), cjk)
    rf.set(qn("w:cs"), ascii_font)


def _header_run_font(run, size=9):
    from docx.shared import Pt
    run.font.name = "宋体"
    run.font.size = Pt(size)
    _set_cjk(run._element.get_or_add_rPr(), "宋体", "宋体")


def _add_page_field(paragraph):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    r = paragraph.add_run()
    fc = OxmlElement("w:fldChar")
    fc.set(qn("w:fldCharType"), "begin")
    r._r.append(fc)
    r = paragraph.add_run()
    it = OxmlElement("w:instrText")
    it.set(qn("xml:space"), "preserve")
    it.text = " PAGE "
    r._r.append(it)
    r = paragraph.add_run()
    fc = OxmlElement("w:fldChar")
    fc.set(qn("w:fldCharType"), "end")
    r._r.append(fc)


def postprocess():
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.text import WD_TAB_ALIGNMENT
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, Twips

    doc = Document(TMP)

    # A4 纵向，页边距与《完整源码.docx》保持一致
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.PORTRAIT
    sec.page_width = Twips(11907)   # A4 21.0 cm
    sec.page_height = Twips(16839)  # A4 29.7 cm
    sec.top_margin = Twips(850)
    sec.bottom_margin = Twips(850)
    sec.left_margin = Twips(850)
    sec.right_margin = Twips(850)
    sec.header_distance = Twips(425)
    sec.footer_distance = Twips(425)

    # 页眉：左侧软件全称 + 版本号，右侧“第 X 页”（PAGE 域，连续页码）
    hdr = sec.header
    hdr.is_linked_to_previous = False
    p = hdr.paragraphs[0]
    p.text = ""
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    usable = sec.page_width.twips - sec.left_margin.twips - sec.right_margin.twips
    p.paragraph_format.tab_stops.add_tab_stop(Twips(usable), WD_TAB_ALIGNMENT.RIGHT)
    r = p.add_run(SOFTWARE)
    _header_run_font(r)
    p.add_run("\t")
    r = p.add_run("第 ")
    _header_run_font(r)
    _add_page_field(p)
    r = p.add_run(" 页")
    _header_run_font(r)

    # 字体：西文 Times New Roman，中文宋体，正文 12pt（小四，不小于五号）
    styles_el = doc.styles.element
    dd = styles_el.find(qn("w:docDefaults"))
    if dd is not None:
        rpr = dd.find(qn("w:rPrDefault"))
        if rpr is not None:
            rpr = rpr.find(qn("w:rPr"))
            if rpr is not None:
                _set_cjk(rpr)
    for style in doc.styles:
        try:
            rpr = style.element.get_or_add_rPr()
            _set_cjk(rpr)
            if style.name == "Normal":
                sz = rpr.find(qn("w:sz"))
                if sz is None:
                    from docx.oxml import OxmlElement
                    sz = OxmlElement("w:sz")
                    rpr.append(sz)
                sz.set(qn("w:val"), "24")  # 12pt
        except Exception:
            pass

    # 压缩段后间距，保证每页行数不少于 30 行（软著鉴别材料硬性要求）
    from docx.oxml import OxmlElement
    if dd is not None:
        ppr = dd.find(qn("w:pPrDefault"))
        if ppr is not None:
            ppr = ppr.find(qn("w:pPr"))
            if ppr is not None:
                sp = ppr.find(qn("w:spacing"))
                if sp is None:
                    sp = OxmlElement("w:spacing")
                    ppr.append(sp)
                sp.set(qn("w:after"), "100")
    for style_name in ("Normal", "Body Text", "First Paragraph"):
        try:
            ppr = doc.styles[style_name].element.get_or_add_pPr()
            sp = ppr.find(qn("w:spacing"))
            if sp is None:
                sp = OxmlElement("w:spacing")
                ppr.append(sp)
            sp.set(qn("w:before"), "0")
            sp.set(qn("w:after"), "100")
        except Exception:
            pass

    # 图片宽度不超过 A4 版心，保持纵横比
    max_w = Cm(16)
    for shape in doc.inline_shapes:
        if shape.width > max_w:
            ratio = shape.height / shape.width
            shape.width = max_w
            shape.height = int(max_w * ratio)

    doc.save(OUT)
    print(f"[3/3] 版式注入完成 -> {OUT}")


def verify():
    import re
    import zipfile
    z = zipfile.ZipFile(OUT)
    names = z.namelist()
    doc = z.read("word/document.xml").decode("utf-8")
    hdr = [n for n in names if re.match(r"word/header\d*\.xml", n)]
    head_txt = "".join(z.read(hdr[0]).decode("utf-8") for _ in [0]) if hdr else ""
    print("--- 生成结果校验 ---")
    print("页眉文件:", hdr)
    print("页眉含 PAGE 域:", "PAGE" in head_txt)
    print("页眉含软件全称:", SOFTWARE in head_txt)
    pgsz = re.search(r'<w:pgSz[^>]*w:w="(\d+)"[^>]*w:h="(\d+)"', doc)
    print("页面尺寸(twips):", pgsz.groups() if pgsz else "未找到", "（A4 应为 11907/16839）")
    print("图片数:", len([n for n in names if n.startswith("word/media/")]))
    print("表格数:", len(re.findall(r"<w:tbl[ >]", doc)))
    print("页码域字段数:", len(re.findall(r"<w:instrText[^>]*>\s*PAGE", head_txt)))


def main():
    if not MD.exists():
        raise FileNotFoundError(MD)
    build_figures()
    convert()
    try:
        postprocess()
        verify()
    finally:
        if TMP.exists():
            TMP.unlink()


if __name__ == "__main__":
    main()
