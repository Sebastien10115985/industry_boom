#!/usr/bin/env python3
"""把 IndustryBoom 导出的 base64 内嵌图片 HTML 转成适合 WordPress 发布的 HTML。

用法：
    python tools/html_to_wordpress.py <导出html> [--url-prefix URL前缀]

输出：
    同目录下 <原名>.wp.html —— 可直接粘进 WordPress「文本」模式编辑器
    图片 src 从 data:image/...;base64,... 改为图片文件名。
    文件名通过图片内容的 MD5 与导出目录里的 PNG 精确匹配，避免 alt 命名差异导致错链。
    默认给图片加上站点媒体库完整 URL（按当天年/月），粘贴即可显示；
    --url-prefix "" 可关闭，改用相对文件名自行批量替换。
"""
import argparse
import base64
import hashlib
import re
from datetime import date
from pathlib import Path
from urllib.parse import quote

WORDPRESS_SITE_URL = "https://yunchengsoft.cn"


def default_url_prefix() -> str:
    """按当天日期生成站点媒体库 URL 前缀（年/月动态生成）。"""
    today = date.today()
    return f"{WORDPRESS_SITE_URL}/wp-content/uploads/{today.year}/{today.month:02d}"


def build_file_index(source: Path) -> dict[str, str]:
    """用内容 MD5 建立 图片哈希 -> 真实文件名 的索引。"""
    index: dict[str, str] = {}
    for path in source.parent.glob("*.png"):
        digest = hashlib.md5(path.read_bytes()).hexdigest()
        index[digest] = path.name
    return index


def convert(source: Path, url_prefix: str) -> Path:
    raw = source.read_text(encoding="utf-8")
    file_index = build_file_index(source)

    # 只保留 article 内部（去掉 html/head/body 外壳与外层 style）
    match = re.search(r"<article\b[^>]*>(.*?)</article>", raw, re.S | re.I)
    body = match.group(1) if match else raw
    body = re.sub(r"<h1\b[^>]*>.*?</h1>\s*", "", body, count=1, flags=re.S | re.I)

    stats = {"by_hash": 0, "by_alt": 0, "unmatched": 0}

    def replace_img(m: re.Match) -> str:
        tag = m.group(0)
        b64_match = re.search(r'src="data:image/[^;]+;base64,([^"]+)"', tag)
        if not b64_match:
            return tag

        data = base64.b64decode(b64_match.group(1))
        digest = hashlib.md5(data).hexdigest()

        if digest in file_index:
            filename = file_index[digest]
            stats["by_hash"] += 1
        else:
            alt_match = re.search(r'alt="([^"]*)"', tag)
            alt = alt_match.group(1) if alt_match else f"image_{stats['unmatched'] + 1:02d}"
            filename = alt.replace("/", "_") + ".png"
            stats["unmatched"] += 1

        quoted = quote(filename)
        url = f"{url_prefix}/{quoted}" if url_prefix else quoted
        return re.sub(r'src="data:image/[^;]+;base64,[^"]+"', f'src="{url}"', tag)

    body = re.sub(r"<img\b[^>]*>", replace_img, body, flags=re.I)

    out = source.with_name(source.stem + ".wp.html")
    out.write_text(body.strip(), encoding="utf-8")

    print(f"输出: {out}")
    print(
        f"图片: 内容哈希匹配 {stats['by_hash']} 张，alt 兜底 {stats['by_alt']} 张，"
        f"未匹配 {stats['unmatched']} 张"
    )
    print(f"体积: {source.stat().st_size / 1048576:.2f} MB -> {out.stat().st_size / 1024:.1f} KB")
    if url_prefix:
        print(f"图片前缀: {url_prefix}")
    else:
        print("提示: 图片用相对文件名，上传到媒体库后需把 src 换成媒体库 URL")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path, help="IndustryBoom 导出的 HTML 文件")
    parser.add_argument(
        "--url-prefix",
        default=None,
        help="图片 URL 前缀；默认按当天日期生成站点媒体库地址，传空字符串则关闭",
    )
    args = parser.parse_args()
    url_prefix = default_url_prefix() if args.url_prefix is None else args.url_prefix
    convert(args.html, url_prefix)


if __name__ == "__main__":
    main()
