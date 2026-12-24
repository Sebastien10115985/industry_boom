# -*- coding: utf-8 -*-
"""把 Word 文档（.doc / .docx）转成可直接粘贴到 WordPress 的 HTML。

用法：
    python doc_to_wordpress.py 文档.doc
    python doc_to_wordpress.py 文档.docx --site https://yunchengsoft.cn
    python doc_to_wordpress.py 文档.docx --site https://yunchengsoft.cn --sites https://oversea.yunchengsoft.cn
    python doc_to_wordpress.py 文档.docx --site https://oversea.yunchengsoft.cn --out 文档.oversea.html

多站点：`--site` 为主站点（输出 <doc>.html），`--sites` 逗号分隔的额外站点
（输出 <doc>.<域名首段>.html，如 oversea）。图片只提取一次，各站点共用。

说明：
- 同时把文档里嵌入的图片按出现顺序提取到 `<输入文件同目录>/<输入文件名>-images/`，
  并在 HTML 里以完整媒体库地址引用（`<site>/wp-content/uploads/<month>/<文件名>`）。
- 输出 `<输入文件名>.html`，内容为纯正文片段（无 <html>/<head>/<body> 外壳），
  可直接粘进 WordPress 文本/代码编辑器或「自定义 HTML」块。

依赖：
- .docx：无第三方依赖（用标准库 zipfile + xml 解析）。
- .doc（旧 OLE2 格式）：需要 ``pip install olefile``；缺省时脚本会提示安装。

图片 src 与 WordPress「固定链接」设置无关；媒体库始终在 /wp-content/uploads/ 下。
若后台关闭了「按年/月组织上传」，图片实际落在 /wp-content/uploads/ 根目录，
把 --month 传空字符串即可（图片 src 变为不带月份目录）。
"""

from __future__ import annotations

import argparse
import html
import re
import struct
import zipfile
from datetime import date
from pathlib import Path
from urllib.parse import quote, urlparse
from xml.etree import ElementTree as ET


# ---------------- 通用 ----------------

def _find_all(data: bytes, sig: bytes) -> list[int]:
    out: list[int] = []
    start = 0
    while True:
        i = data.find(sig, start)
        if i < 0:
            break
        out.append(i)
        start = i + 1
    return out


def _img_tag(n: int, img_names: list[str], site: str, month: str) -> str:
    if n <= len(img_names):
        name = quote(img_names[n - 1])
        base = f"{site}/wp-content/uploads"
        url = f"{base}/{month}/{name}" if month else f"{base}/{name}"
        return f'<img src="{url}" alt="图 {n}"/>'
    return f'<img src="#" alt="图 {n}"/>'


def _img_placeholder(n: int) -> str:
    """图片占位符：模板先不写站点域名，最后按站点替换。"""
    return f"@@IMG{n}@@"


def _site_slug(site: str) -> str:
    """从站点地址取一个简短标识，用于额外站点的输出文件名。"""
    host = urlparse(site).hostname or site
    return host.split(".")[0]


def _ascii_slug(text: str) -> str:
    """把文档名转成 ASCII 安全前缀（去中文，保留字母数字与连字符）。

    WordPress 上传时会把中文文件名里的汉字去掉，导致 src 里的中文文件名对不上
    媒体库实际地址。这里统一用 ASCII 前缀，避免中文文件名被改写。
    """
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return s or "img"


def _render_template(template: str, img_names: list[str], site: str, month: str) -> str:
    """把模板里的 @@IMGn@@ 替换成指定站点的图片地址。"""
    def repl(m: re.Match) -> str:
        return _img_tag(int(m.group(1)), img_names, site, month)
    return re.sub(r"@@IMG(\d+)@@", repl, template)


def _linkify_urls(html: str) -> str:
    # 只在非属性位置给裸 URL 加链接（不碰 src="..."）
    return re.sub(
        r'(?<![="])(https?://[^\s<>"\'<>]+)',
        r'<a href="\1" target="_blank" rel="noopener">\1</a>',
        html,
    )


def _is_code(s: str) -> bool:
    s = s.strip()
    if not s:
        return False
    if re.match(r"^(#|\$|\]|\[|//|/\*)", s):
        return True
    if re.match(r"^(ip |docker |tunctl|modprobe|lsmod|ethtool|ifconfig|yum |apt )", s):
        return True
    if re.search(r"flags=|<(UP|BROADCAST|POINTOPOINT|NOARP|MULTICAST|RUNNING|PROMISC)", s):
        return True
    if re.search(
        r"\b(ether |RX packets|RX errors|TX packets|TX errors|inet6 |mtu |unspec "
        r"|txqueuelen|driver:|version:|firmware-version|expansion-rom-version|bus-info|supports-)",
        s,
    ):
        return True
    if re.match(r"^(RTNETLINK|Set |device interrupt|macvlan\s+\d|ipvlan\s+\d)", s):
        return True
    return False


def _is_listitem(s: str) -> bool:
    s = s.strip()
    # 形如 1.1 / 2.3.4 的多级编号通常是小节标题，不是有序列表项；
    # 若误判成 <ol><li>，WordPress 渲染时会自动补一层序号（1.1 -> 1.1.1）。
    if re.match(r"^\d{1,2}\.\d", s):
        return False
    return bool(re.match(r"^\d{1,2}[\.\．\)）、]\s*", s))


def _is_heading(s: str) -> bool:
    s = s.strip()
    if not s or len(s) > 28:
        return False
    if re.search(r"[。；，、：？！）】.…:;]$", s):
        return False
    if re.search(r"(://|=|flags|ether |packets|bytes |mtu |driver)", s):
        return False
    if _is_code(s):
        return False
    if re.match(r"^https?://", s):
        return False
    return True


# ---------------- .doc（旧 OLE2） ----------------

def _extract_doc_images(data: bytes) -> list[tuple[int, int, str]]:
    items: list[tuple[int, int, str]] = []
    for off in _find_all(data, b"\x89PNG\r\n\x1a\n"):
        end = data.find(b"IEND", off)
        items.append((off, end + 8 if end >= 0 else off + 1000, "png"))
    for off in _find_all(data, b"\xff\xd8\xff"):
        end = data.find(b"\xff\xd9", off + 3)
        items.append((off, end + 2 if end >= 0 else off + 1000, "jpg"))
    for off in _find_all(data, b"GIF8"):
        end = data.find(b"\x00\x3b", off + 4)
        items.append((off, end + 2 if end >= 0 else off + 1000, "gif"))
    items.sort()
    merged: list[tuple[int, int, str]] = []
    for start, end, ext in items:
        if merged and start < merged[-1][1]:
            continue
        merged.append((start, end, ext))
    return merged


def _extract_doc_text(wd: bytes) -> str:
    fc_min = struct.unpack_from("<I", wd, 0x18)[0]
    fc_mac = struct.unpack_from("<I", wd, 0x1C)[0]
    return wd[fc_min:fc_mac].decode("utf-16-le", errors="replace")


def _convert_doc(source: Path, img_prefix: str) -> tuple[str, list[str], Path]:
    """返回 (html 模板, 图片文件名列表, 图片目录)；图片处用 @@IMGn@@ 占位。"""
    try:
        import olefile
    except ImportError as exc:  # pragma: no cover
        raise SystemExit(
            "缺少 olefile 依赖，请先执行：pip install olefile（仅转换 .doc 需要；.docx 不需要）"
        ) from exc

    ole = olefile.OleFileIO(str(source))
    wd = ole.openstream("WordDocument").read()
    data = ole.openstream("Data").read()
    ole.close()

    text = _extract_doc_text(wd)
    images = _extract_doc_images(data)

    img_dir = source.parent / f"{source.stem}-images"
    img_dir.mkdir(parents=True, exist_ok=True)
    for _old in img_dir.glob("*"):
        if _old.is_file():
            _old.unlink()
    img_names: list[str] = []
    for i, (start, end, ext) in enumerate(images, 1):
        name = f"{img_prefix}-{i:02d}.{ext}"
        (img_dir / name).write_bytes(data[start:end])
        img_names.append(name)

    # 清理域代码与分页符
    text = re.sub(r"\x13[^\x14]*\x14", "", text).replace("\x15", "")
    text = text.replace("\x0c", "\r").replace("\x0b", " ")
    paras = text.split("\r")

    out: list[str] = []
    title_done = False
    code_buf: list[str] = []
    list_buf: list[str] = []
    img_n = 0

    def flush_code() -> None:
        if code_buf:
            out.append("<pre><code>" + "\n".join(code_buf) + "</code></pre>")
            code_buf.clear()

    def flush_list() -> None:
        if list_buf:
            out.append("<ol>\n" + "".join(f"<li>{x}</li>\n" for x in list_buf) + "</ol>")
            list_buf.clear()

    for p in paras:
        if "\x01" in p:
            flush_code(); flush_list()
            for part in re.split(r"(\x01)", p):
                if part == "\x01":
                    img_n += 1
                    out.append(_img_placeholder(img_n))
                elif part.strip():
                    out.append(f"<p>{part.strip()}</p>")
            continue
        s = p.strip()
        if not s:
            continue
        if _is_code(s):
            flush_list(); code_buf.append(s); continue
        if _is_listitem(s):
            flush_code(); list_buf.append(s); continue
        flush_code(); flush_list()
        if not title_done:
            out.append(f"<h1>{s}</h1>"); title_done = True
        elif _is_heading(s):
            out.append(f"<h2>{s}</h2>")
        else:
            out.append(f"<p>{s}</p>")
    flush_code(); flush_list()

    return _linkify_urls("\n".join(out)), img_names, img_dir


# ---------------- .docx（OOXML） ----------------

_NS_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_NS_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_NS_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _style_level(name: str | None) -> int:
    s = (name or "").lower()
    if not s:
        return 0
    if "title" in s:
        return 1
    if re.search(r"heading\s*1|标题\s*1", s):
        return 1
    if re.search(r"heading\s*2|标题\s*2", s):
        return 2
    if re.search(r"heading\s*3|标题\s*3", s):
        return 3
    if re.search(r"heading\s*4|标题\s*4", s):
        return 4
    return 0


def _style_is_code(name: str | None) -> bool:
    s = (name or "").lower()
    return "preformatted" in s or "code" in s or "源代码" in s


def _para_parts(p: ET.Element) -> list[tuple[str, str]]:
    """提取一个 <w:p> 里的文本与图片（按出现顺序）。"""
    parts: list[tuple[str, str]] = []
    for node in p.iter():
        tag = node.tag.split("}")[-1]
        if tag == "t":
            if node.text:
                parts.append(("text", node.text))
        elif tag == "blip":
            rid = node.get(f"{_NS_R}embed")
            if rid:
                parts.append(("img", rid))
    return parts


def _iter_block_children(container: ET.Element):
    """按文档顺序产出正文块（段落与表格），不深入表格内部，兼容内容控件。"""
    for child in container:
        tag = child.tag.split("}")[-1]
        if tag in ("p", "tbl"):
            yield tag, child
        elif tag in ("sdt", "sdtContent"):
            yield from _iter_block_children(child)


def _parse_table(tbl: ET.Element) -> list[list[dict]]:
    """把 <w:tbl> 解析成行列表；每格含段落列表与横向合并跨度。"""
    rows: list[list[dict]] = []
    for tr in tbl.findall(f"{_NS_W}tr"):
        cells: list[dict] = []
        for tc in tr.findall(f"{_NS_W}tc"):
            span = 1
            tcPr = tc.find(f"{_NS_W}tcPr")
            if tcPr is not None:
                gs = tcPr.find(f"{_NS_W}gridSpan")
                if gs is not None:
                    try:
                        span = max(1, int(gs.get(f"{_NS_W}val") or 1))
                    except ValueError:
                        span = 1
            paras = [parts for p in tc.findall(f"{_NS_W}p") if (parts := _para_parts(p))]
            cells.append({"paras": paras, "span": span})
        if cells:
            rows.append(cells)
    return rows


def _convert_docx(source: Path, img_prefix: str) -> tuple[str, list[str], Path]:
    """返回 (html 模板, 图片文件名列表, 图片目录)；图片处用 @@IMGn@@ 占位。"""
    with zipfile.ZipFile(source) as z:
        names = set(z.namelist())

        # 样式表：styleId -> 样式名（用于识别标题/代码样式）
        style_names: dict[str, str] = {}
        if "word/styles.xml" in names:
            try:
                styles_root = ET.fromstring(z.read("word/styles.xml"))
                for style_el in styles_root.iter(f"{_NS_W}style"):
                    sid = style_el.get(f"{_NS_W}styleId")
                    name_el = style_el.find(f"{_NS_W}name")
                    if sid is not None and name_el is not None:
                        style_names[sid] = name_el.get(f"{_NS_W}val") or ""
            except Exception:
                pass

        rels: dict[str, str] = {}
        if "word/_rels/document.xml.rels" in names:
            root = ET.fromstring(z.read("word/_rels/document.xml.rels"))
            for rel in root:
                rid = rel.get("Id")
                target = rel.get("Target", "")
                if rid and ("media" in target or "image" in target):
                    # 目标相对 word/ 目录，拼成完整 zip 路径
                    rels[rid] = "word/" + target.lstrip("/")

        doc = ET.fromstring(z.read("word/document.xml"))
        body = doc.find(f"{_NS_W}body")

        # 按文档顺序收集正文块：段落与表格分开，避免表格单元格被误判成标题
        blocks: list[tuple[str, object]] = []
        for tag, element in _iter_block_children(body):
            if tag == "p":
                style = None
                pPr = element.find(f"{_NS_W}pPr")
                if pPr is not None:
                    pStyle = pPr.find(f"{_NS_W}pStyle")
                    if pStyle is not None:
                        style = pStyle.get(f"{_NS_W}val")
                blocks.append(("p", {"style": style, "parts": _para_parts(element)}))
            else:
                blocks.append(("tbl", _parse_table(element)))

        # 按出现顺序收集图片字节（含表格内图片）
        images: list[tuple[str, bytes]] = []
        rid_to_index: dict[str, int] = {}

        def all_parts():
            for kind, block in blocks:
                if kind == "p":
                    yield from block["parts"]
                else:
                    for row in block:
                        for cell in row:
                            for para in cell["paras"]:
                                yield from para

        def resolve_image(rid: str) -> int | None:
            if rid in rid_to_index:
                return rid_to_index[rid]
            target = rels.get(rid)
            if not target or target not in names:
                return None
            blob = z.read(target)
            ext = Path(target).suffix.lstrip(".").lower() or "png"
            images.append((ext, blob))
            idx = len(images) - 1
            rid_to_index[rid] = idx
            return idx

        for kind, value in all_parts():
            if kind == "img":
                resolve_image(value)

    # 输出图片文件
    img_dir = source.parent / f"{source.stem}-images"
    img_dir.mkdir(parents=True, exist_ok=True)
    for _old in img_dir.glob("*"):
        if _old.is_file():
            _old.unlink()
    img_names: list[str] = []
    for i, (ext, blob) in enumerate(images, 1):
        name = f"{img_prefix}-{i:02d}.{ext}"
        (img_dir / name).write_bytes(blob)
        img_names.append(name)

    # 生成 HTML
    out: list[str] = []
    title_done = False
    code_buf: list[str] = []
    list_buf: list[str] = []
    img_n = 0

    def flush_code() -> None:
        if code_buf:
            out.append("<pre><code>" + "\n".join(code_buf) + "</code></pre>")
            code_buf.clear()

    def flush_list() -> None:
        if list_buf:
            out.append("<ol>\n" + "".join(f"<li>{x}</li>\n" for x in list_buf) + "</ol>")
            list_buf.clear()

    def render_parts(parts: list[tuple[str, str]]) -> str:
        """把段落 parts 渲染成 HTML 文本，图片按全局顺序转占位符。"""
        nonlocal img_n
        buf: list[str] = []
        for kind, value in parts:
            if kind == "text":
                buf.append(html.escape(value))
            elif rid_to_index.get(value) is not None:
                img_n += 1
                buf.append(_img_placeholder(img_n))
        return "".join(buf)

    def cell_html(cell: dict) -> str:
        rendered = [render_parts(para).strip() for para in cell["paras"]]
        return "<br/>".join(x for x in rendered if x)

    def cell_span(cell: dict) -> str:
        return f' colspan="{cell["span"]}"' if cell["span"] > 1 else ""

    def render_table(rows: list[list[dict]]) -> str:
        if not rows:
            return ""
        lines = ["<table>"]
        lines.append("<thead><tr>")
        for cell in rows[0]:
            lines.append(f"<th{cell_span(cell)}>{cell_html(cell)}</th>")
        lines.append("</tr></thead>")
        if len(rows) > 1:
            lines.append("<tbody>")
            for row in rows[1:]:
                lines.append("<tr>")
                for cell in row:
                    lines.append(f"<td{cell_span(cell)}>{cell_html(cell)}</td>")
                lines.append("</tr>")
            lines.append("</tbody>")
        lines.append("</table>")
        return "\n".join(lines)

    for kind, block in blocks:
        if kind == "tbl":
            flush_code(); flush_list()
            out.append(render_table(block))
            continue
        para = block
        text_parts = [t for k, t in para["parts"] if k == "text"]
        img_rids = [t for k, t in para["parts"] if k == "img"]
        full_text = "".join(text_parts).strip()

        if img_rids:
            flush_code(); flush_list()
            if full_text:
                out.append(f"<p>{html.escape(full_text)}</p>")
            for rid in img_rids:
                if rid_to_index.get(rid) is not None:
                    img_n += 1
                    out.append(_img_placeholder(img_n))
            continue

        if not full_text:
            continue

        style_name = style_names.get(para["style"])
        level = _style_level(style_name)
        # 显式标题样式优先于代码/列表判断，避免「1.1 小节标题」被当成列表项
        if level > 0:
            flush_code(); flush_list()
            if not title_done:
                out.append(f"<h1>{html.escape(full_text)}</h1>"); title_done = True
            else:
                out.append(f"<h{level}>{html.escape(full_text)}</h{level}>")
            continue
        if _style_is_code(style_name) or _is_code(full_text):
            flush_list(); code_buf.append(full_text); continue
        if _is_listitem(full_text):
            flush_code(); list_buf.append(full_text); continue
        flush_code(); flush_list()

        if not title_done:
            out.append(f"<h1>{html.escape(full_text)}</h1>"); title_done = True
        elif _is_heading(full_text):
            out.append(f"<h2>{html.escape(full_text)}</h2>")
        else:
            out.append(f"<p>{html.escape(full_text)}</p>")
    flush_code(); flush_list()

    return _linkify_urls("\n".join(out)), img_names, img_dir


# ---------------- 入口 ----------------

def convert(
    source: Path, sites: list[str], month: str, out: Path | None = None,
    img_prefix: str | None = None,
) -> list[Path]:
    # 只提取一次图片，生成站点无关的模板
    prefix = img_prefix or _ascii_slug(source.stem)
    if source.suffix.lower() == ".docx":
        template, img_names, img_dir = _convert_docx(source, prefix)
    else:
        template, img_names, img_dir = _convert_doc(source, prefix)

    print(f"输入: {source}")
    print(f"图片: {len(img_names)} 张 -> {img_dir}")

    outputs: list[Path] = []
    for index, site in enumerate(sites):
        html = _render_template(template, img_names, site, month)
        if index == 0:
            out_html = out or source.with_suffix(".html")
        else:
            slug = _site_slug(site) or f"site{index + 1}"
            out_html = source.with_suffix(f".{slug}.html")
        out_html.write_text(html, encoding="utf-8")
        outputs.append(out_html)
        print(f"输出[{site}]: {out_html}")
    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("doc", type=Path, help="待转换的 .doc / .docx 文件路径")
    parser.add_argument(
        "--site", default="https://yunchengsoft.cn",
        help="主站点地址（默认 https://yunchengsoft.cn），输出 <doc>.html",
    )
    parser.add_argument(
        "--sites", default="",
        help="额外站点地址，逗号分隔；每个站点各出一份 <doc>.<域名首段>.html，图片只提取一次",
    )
    parser.add_argument(
        "--month", default=None,
        help="媒体库月份目录，形如 2026/12；默认取当前年月；传空字符串则不带月份目录",
    )
    parser.add_argument(
        "--out", type=Path, default=None,
        help="主站点输出 HTML 文件路径（默认 <doc>.html）",
    )
    parser.add_argument(
        "--img-prefix", default=None,
        help="图片文件名前缀（默认取文档名的 ASCII 部分，如 dpdk、linux）；"
             "WordPress 会去掉中文文件名，用 ASCII 前缀可避免 src 对不上",
    )
    args = parser.parse_args()

    month = args.month
    if month is None:
        today = date.today()
        month = f"{today.year}/{today.month:02d}"
    month = month.strip("/")

    sites = [args.site.rstrip("/")]
    sites.extend(s.rstrip("/") for s in args.sites.split(",") if s.strip())
    convert(args.doc, sites, month, out=args.out, img_prefix=args.img_prefix)


if __name__ == "__main__":
    main()
