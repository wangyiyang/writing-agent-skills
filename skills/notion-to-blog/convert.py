#!/usr/bin/env python3
"""
notion-to-blog — 将 Notion 页面转换为 Jekyll 博客文章

用法:
    ./convert.py <page-uuid-or-url>
    ./convert.py f13de733-01f7-4039-94c4-4210f6604a28
    ./convert.py "https://www.notion.so/...f13de73301f7403994c44210f6604a28..."

环境变量:
    NOTION_API_TOKEN   Notion API token（或 ~/.config/notion/api_key）
    BLOG_ROOT          Jekyll 博客根目录（必须，不含 _config.yml 则报错）
"""

import os
import re
import sys
import json
import subprocess
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlparse

# ─── 配置 ──────────────────────────────────────────────────────────
TOKEN = os.environ.get("NOTION_API_TOKEN")
if not TOKEN:
    token_file = Path.home() / ".config" / "notion" / "api_key"
    if token_file.exists():
        TOKEN = token_file.read_text().strip()

assert TOKEN, "❌ NOTION_API_TOKEN 未设置"

BLOG_ROOT = Path(os.environ.get("BLOG_ROOT", ""))
if not BLOG_ROOT.is_dir():
    raise SystemExit("❌ BLOG_ROOT 未设置或不是有效目录")
if not (BLOG_ROOT / "_config.yml").exists():
    raise SystemExit(f"❌ {BLOG_ROOT}/_config.yml 不存在，BLOG_ROOT 指向的不是 Jekyll 博客根目录")

NOTION_VERSION = "2022-06-28"
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Notion-Version": NOTION_VERSION,
}


def _load_site_url() -> str:
    """从 _config.yml 读取站点 url，用于生成图片绝对路径"""
    m = re.search(r'^url:\s*(\S+)',
                  (BLOG_ROOT / "_config.yml").read_text(encoding="utf-8"),
                  re.MULTILINE)
    assert m, "❌ _config.yml 中未找到 url 配置"
    return m.group(1).rstrip('/')


SITE_URL = _load_site_url()


# ─── 工具函数 ──────────────────────────────────────────────────────
def info(msg):    print(f"ℹ️  {msg}")
def ok(msg):      print(f"✅ {msg}")
def die(msg):     print(f"❌ {msg}", file=sys.stderr); sys.exit(1)

def notion_get(path: str) -> dict:
    """调用 Notion REST API GET"""
    url = f"https://api.notion.com/v1/{path.lstrip('/')}"
    r = subprocess.run(
        ["curl", "-sf", "-H", f"Authorization: Bearer {TOKEN}",
         "-H", f"Notion-Version: {NOTION_VERSION}", url],
        capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        die(f"API 请求失败: {url}\n{r.stderr}")
    return json.loads(r.stdout)

def notion_get_text(path: str) -> str:
    """调用 Notion API 并返回 markdown 文本"""
    url = f"https://api.notion.com/v1/{path.lstrip('/')}/markdown"
    r = subprocess.run(
        ["curl", "-sf", "-H", f"Authorization: Bearer {TOKEN}",
         "-H", f"Notion-Version: {NOTION_VERSION}", url],
        capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        die(f"Markdown API 请求失败: {url}\n{r.stderr}")
    result = json.loads(r.stdout)
    if result.get("truncated"):
        die("Notion 返回的 Markdown 已截断，停止转换")
    if result.get("unknown_block_ids"):
        die("Notion 存在无法转换的正文块，停止转换")
    return result["markdown"]

def extract_page_id(input_str: str) -> str:
    """从 URL 或 UUID 中提取标准 UUID 格式的页面 ID"""
    # 已经是 UUID 格式
    if re.match(r'^[a-f0-9\-]{36}$', input_str.lower()):
        return input_str.lower()
    # 32 位 hex
    m = re.search(r'[a-f0-9]{32}', input_str.lower())
    if m:
        raw = m.group()
        return f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"
    die(f"无法从输入提取页面 ID: {input_str}")

def image_type(path: Path) -> str:
    with path.open("rb") as image:
        header = image.read(12)
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if header.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if header[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "webp"
    return ""


def download_file(url: str, dest: Path):
    """下载图片并按真实格式命名，返回 (success, size, filename)。"""
    r = subprocess.run(
        ["curl", "-sfL", "--proto", "=http,https", "--proto-redir", "=http,https",
         "-o", str(dest), "-w", "%{size_download}", url],
        capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        return False, 0, ""
    try:
        size = int(r.stdout)
        if size <= 0 or not dest.is_file() or dest.stat().st_size != size:
            return False, 0, ""
        ext = image_type(dest)
        if not ext:
            return False, 0, ""
        final = dest.with_suffix(f".{ext}")
        dest.rename(final)
        return True, size, final.name
    except (ValueError, OSError):
        return False, 0, ""

def write_post(post_file: Path, content: str):
    fd, temp_name = tempfile.mkstemp(prefix=f".{post_file.name}.", dir=str(post_file.parent))
    try:
        if post_file.exists():
            mode = post_file.stat().st_mode & 0o777
        else:
            mask = os.umask(0)
            os.umask(mask)
            mode = 0o666 & ~mask
        os.chmod(temp_name, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            fd = -1
            output.write(content)
        os.replace(temp_name, post_file)
    finally:
        if fd != -1:
            os.close(fd)
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def valid_image_url(url: str) -> bool:
    try:
        parts = urlparse(url)
        return (parts.scheme in ("http", "https") and bool(parts.hostname)
                and not parts.username and not parts.password
                and not any(char.isspace() for char in url))
    except ValueError:
        return False


def closing_delimiter(text: str, start: int, opening: str, closing: str):
    depth = 1
    index = start + 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == opening:
            depth += 1
        elif text[index] == closing:
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def hide_inline_code(line: str) -> str:
    masked = list(line)
    index = 0
    while index < len(line):
        if line[index] == "\\":
            index += 2
            continue
        if line[index] != "`":
            index += 1
            continue
        end = index
        while end < len(line) and line[end] == "`":
            end += 1
        pattern = r'(?<!`)`{' + str(end - index) + r'}(?!`)'
        match = re.search(pattern, line[end:])
        if match:
            close = end + match.end()
            masked[index:close] = " " * (close - index)
            index = close
        else:
            index = end
    return ''.join(masked)


def hide_fenced_code(text: str) -> str:
    lines = []
    fence = None
    for line in text.splitlines(keepends=True):
        match = re.match(r'^[ \t]{0,3}(?:>[ \t]?)*[ \t]{0,3}(`{3,}|~{3,})', line)
        if match:
            marker = match.group(1)
            if fence is None:
                fence = (marker[0], len(marker))
            elif marker[0] == fence[0] and len(marker) >= fence[1]:
                fence = None
            lines.append(" " * len(line))
        else:
            lines.append(" " * len(line) if fence else hide_inline_code(line))
    return ''.join(lines)


def image_refs(text: str) -> list:
    refs = []
    position = 0
    visible = hide_fenced_code(text)
    while True:
        marker = visible.find("![", position)
        if marker == -1:
            return refs
        escape = marker - 1
        while escape >= 0 and visible[escape] == "\\":
            escape -= 1
        if (marker - escape - 1) % 2:
            position = marker + 2
            continue
        alt_end = closing_delimiter(visible, marker + 1, "[", "]")
        if alt_end is None or visible[alt_end + 1:alt_end + 2] != "(":
            die("无法解析正文图片的 Markdown 格式")
        url_end = closing_delimiter(visible, alt_end + 1, "(", ")")
        if url_end is None:
            die("无法解析正文图片的 Markdown 地址")
        url_start = alt_end + 2
        url = re.sub(r'\\([()\\])', r'\1', text[url_start:url_end])
        if not valid_image_url(url):
            die("正文图片不是可下载的 HTTP 地址")
        refs.append((url_start, url_end, url))
        position = url_end + 1


def replace_body_images(body: str, urls: list, filenames: list, image_base: str) -> str:
    refs = image_refs(body)
    if [ref[2] for ref in refs] != urls or len(refs) != len(filenames):
        die("正文图片与下载列表不一致")
    for index in range(len(refs) - 1, -1, -1):
        start, end, _ = refs[index]
        body = body[:start] + f"{image_base}/{filenames[index]}" + body[end:]
    return body


def gen_slug(title: str) -> str:
    """从标题生成 slug"""
    eng = re.findall(r'[a-zA-Z]+', title)
    if eng:
        slug = '-'.join(eng).lower()[:60]
    else:
        slug = title[:12]
    slug = re.sub(r'[^a-zA-Z0-9\-]', '-', slug)
    slug = re.sub(r'-+', '-', slug).strip('-')
    return slug or "post"


# ═══════════════════════════════════════════════════════════════════
#  主流程
# ═══════════════════════════════════════════════════════════════════

# ─── 步骤 1: 解析输入 ─────────────────────────────────────────
page_id = extract_page_id(sys.argv[1] if len(sys.argv) > 1 else "")
info(f"页面 ID: {page_id}")

# ─── 步骤 2: 获取页面属性 ─────────────────────────────────────
info("获取页面属性...")
page = notion_get(f"pages/{page_id}")
props = page["properties"]
cover_files = props.get("封面图", {}).get("files", [])
cover_file = cover_files[0] if cover_files else page.get("cover")
cover_url = ""
if cover_file:
    cover_url = cover_file.get(cover_file.get("type"), {}).get("url", "")
    if not valid_image_url(cover_url):
        die("封面图附件不是可下载的 HTTP 地址")

# 判断是 page 还是 database（查找 type==title 的属性，兼容中文键名）
def _find_title_prop(props) -> tuple:
    """返回 (key, value) 或 None"""
    for k, v in props.items():
        if v.get("type") == "title":
            txt = ''.join(t.get("plain_text", "") for t in v.get("title", []))
            return k, txt
    return None, None

title_key, title = _find_title_prop(props)
if title_key is None:
    db_check = notion_get(f"databases/{page_id}")
    die(f"这是 database 而非 page。请先查询其子页面:\n"
        f"  POST https://api.notion.com/v1/databases/{page_id}/query")

categories = []
description = ""
pub_date = ""

for name, val in props.items():
    t = val.get("type", "")
    if t == "multi_select" and ("系列" in name or "标签" in name):
        categories = [s["name"] for s in val.get("multi_select", [])]
    elif t == "rich_text" and ("摘要" in name or "观点" in name):
        description = ''.join(t.get("plain_text", "") for t in val.get("rich_text", []))
    elif t == "date" and "发布" in name:
        d = val.get("date")
        if d and d.get("start"):
            pub_date = d["start"]

if not pub_date:
    from datetime import date
    pub_date = date.today().isoformat()

ok(f"标题: {title}")
ok(f"分类: {categories}")
ok(f"发布日期: {pub_date}")

# ─── 步骤 3: 生成文件名和目录 ─────────────────────────────────
slug = gen_slug(title)
post_file = BLOG_ROOT / "_posts" / f"{pub_date}-{slug}.md"
img_dir = BLOG_ROOT / "images" / "posts" / f"{pub_date}-{slug}"

info(f"文章文件: {post_file}")
info(f"图片目录: {img_dir}")

# ─── 步骤 4: 获取 Markdown 内容 ───────────────────────────────
info("获取 Markdown 内容...")
markdown = notion_get_text(f"pages/{page_id}")
ok(f"Markdown 已获取 ({len(markdown)} 字符)")

# ─── 步骤 5: 提取图片 URL ────────────────────────────────────
info("提取图片 URL...")

lines = markdown.split('\n')
img_urls = [ref[2] for ref in image_refs(markdown)]

if not img_urls and not cover_url:
    info("未找到任何图片 URL，跳过图片处理")

# ─── 步骤 6: 下载图片 ─────────────────────────────────────────
temp_images = None
body_filenames = []
if img_urls or cover_url:
    info(f"发现 {len(img_urls)} 张正文图片" + ("和 1 张封面" if cover_url else ""))
    info("下载配图...")
    img_dir.parent.mkdir(parents=True, exist_ok=True)
    temp_images = tempfile.TemporaryDirectory(prefix=".notion-to-blog-", dir=str(img_dir.parent))
    staging_dir = Path(temp_images.name) / "new"
    staging_dir.mkdir()

    if cover_url:
        success, size, cover_name = download_file(cover_url, staging_dir / "cover.tmp")
        if not success:
            die("封面图下载失败或格式不受支持")
        info(f"  封面: {cover_name} ({size} bytes)")

    for i, url in enumerate(img_urls):
        success, size, filename = download_file(url, staging_dir / f"{i+1:02d}.tmp")
        if not success:
            die(f"正文配图 [{i+1}/{len(img_urls)}] 下载失败或格式不受支持")
        body_filenames.append(filename)
        info(f"  [{i+1}/{len(img_urls)}] {filename} ({size} bytes)")

    ok(f"配图下载完成 ({len(img_urls)} 张)")

    info("允许相同图片被多次引用")

# ─── 步骤 7: 处理 Notion 特有标记并替换图片路径 ─────────────
info("处理 Notion 标记并替换图片路径...")

cleaned = []
for line in lines:
    stripped = line.strip()

    # 移除 <callout> 标签
    if stripped.startswith("<callout") or stripped == "</callout>":
        continue
    # 清理 callout/quote 内容前的制表符
    if stripped.startswith(">"):
        line = line.lstrip("\t").lstrip()
    # <empty-block/> → 空行
    if stripped == "<empty-block/>":
        cleaned.append("")
        continue
    cleaned.append(line)

body = '\n'.join(cleaned)
body = replace_body_images(body, img_urls, body_filenames,
                           f"{SITE_URL}/images/posts/{pub_date}-{slug}")
if cover_url:
    body = f"![封面]({SITE_URL}/images/posts/{pub_date}-{slug}/{cover_name})\n\n" + body
# 确保 blockquote（> 行）后紧跟非空行、且非 > 行时，中间插入空行
# 防止 kramdown 将后续内容吞入引用块
body = re.sub(r'^(>.*)\n(?!>|\s*$)', r'\1\n\n', body, flags=re.MULTILINE)
img_replaced = body.count("/images/posts/")
if img_replaced:
    info(f"已替换 {img_replaced} 张图片路径")

# ─── 步骤 8: 组装 Front Matter 并写入 ────────────────────────
keywords = ", ".join(categories)
if description:
    short_desc = description[:200]
else:
    short_desc = title

front_matter = f"""---
layout: post
title: "{title}"
categories: [{', '.join(categories)}]
description: "{short_desc}"
keywords: {keywords}
mermaid: false
sequence: false
flow: false
mathjax: false
mindmap: false
mindmap2: false
---

"""

if temp_images:
    backup_dir = Path(temp_images.name) / "previous"
    had_images = img_dir.exists()
    if had_images:
        img_dir.rename(backup_dir)
    try:
        staging_dir.rename(img_dir)
        write_post(post_file, front_matter + body)
    except Exception:
        if img_dir.exists():
            img_dir.rename(staging_dir)
        if had_images:
            backup_dir.rename(img_dir)
        raise
    finally:
        temp_images.cleanup()
else:
    write_post(post_file, front_matter + body)
ok(f"文章已生成: {post_file}")
if img_urls or cover_url:
    ok(f"配图位置: {img_dir}/")

# ─── 步骤 9: 构建验证 ─────────────────────────────────────────
print("\n🔨 构建验证...")
r = subprocess.run(
    ["bundle", "exec", "jekyll", "build"],
    cwd=BLOG_ROOT,
    capture_output=True, text=True, timeout=120)
# 只输出最后几行
last_lines = [l for l in r.stdout.split('\n') if l.strip()][-5:]
print('\n'.join(last_lines))
if r.returncode == 0:
    ok("构建成功")
else:
    die(f"构建失败:\n{r.stderr}")

# ─── 完成 ─────────────────────────────────────────────────────
if img_urls or cover_url:
    print(f"""
📋 已自动完成所有步骤。确认无误后推送:
   git add -- _posts/{pub_date}-{slug}.md images/posts/{pub_date}-{slug}/
   git commit -m "feat: 新增博客文章「{title}」"
   git push origin master
""")
else:
    print(f"""
📋 已自动完成所有步骤。确认无误后推送:
   git add -- _posts/{pub_date}-{slug}.md
   git commit -m "feat: 新增博客文章「{title}」"
   git push origin master
""")
