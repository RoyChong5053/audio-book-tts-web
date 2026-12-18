"""书籍解析：TXT / Markdown / HTML / EPUB / PDF。

移植自 Android 版 parse/BookParser.kt。Jsoup → BeautifulSoup，
PdfBox → pypdf，DOM XML → xml.etree（去命名空间模拟 namespace-aware=false）。
"""

from __future__ import annotations

import io
import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

from .models import Book, Chapter, Sentence

CHAPTER_RE = re.compile(
    r"^(第\s*[0-9零一二三四五六七八九十百千万两〇]+\s*[章节卷回部篇集].{0,60}"
    r"|Chapter\s+[0-9IVXLCDMivxlcdm]+.{0,60}"
    r"|CHAPTER\s+.{0,60}"
    r"|(序章|楔子|引子|前言|序言|后记|尾声|番外|终章).{0,40})$",
    re.IGNORECASE,
)

SECTION_RE = re.compile(
    r"^(Abstract|Introduction|Conclusion|References|Acknowledg(e)?ments"
    r"|[0-9]+(\.[0-9]+)*\s+[A-Z][^。！？]{0,60})$",
    re.IGNORECASE,
)

PAGE_NUMBER_RE = re.compile(r"^\s*[-–—]?\s*[0-9]{1,4}\s*[-–—]?\s*$")
CJK_SPACE_RE = re.compile(r"(?<=[\u4e00-\u9fff\u3000-\u303f])\s+(?=[\u4e00-\u9fff\u3000-\u303f])")

SENTENCE_ENDS = "。！？!?；;…"
CLOSING_BRACKETS = "”’\"'）)】》」』]"
COMMA_CUTS = "，,、：:"
STRONG_ENDS = "。！？；;"
LATIN_ENDS = ".!?"
CJK_PUNCT = "，。！？；：、）》”’"

PARSE_ERROR = "PARSE_ERROR"


@dataclass
class ParsedChapter:
    title: str
    paragraphs: list[str] = field(default_factory=list)


@dataclass
class ParsedBook:
    title: str
    author: str
    format: str
    cover_bytes: bytes | None
    chapters: list[ParsedChapter]

    def to_book(self, book_id: str, source_name: str, cover_path: str | None, added_at: int) -> Book:
        chapters: list[Chapter] = []
        for pc in self.chapters:
            builder = ChapterBuilder(pc.title)
            for p in pc.paragraphs:
                builder.add_paragraph(p)
            ch = builder.build()
            if ch.sentences:
                chapters.append(ch)
        title = self.title.strip() or source_name.rsplit(".", 1)[0].strip() or "未命名"
        if not chapters:
            chapters = [Chapter("正文", "", [])]
        return Book(
            id=book_id,
            title=title,
            author=self.author,
            format=self.format,
            source_name=source_name,
            cover_path=cover_path,
            added_at=added_at,
            chapters=chapters,
        )


class ParseError(Exception):
    pass


# ---------------- 编码 ----------------

def decode_bytes(data: bytes) -> str:
    if data[:3] == b"\xef\xbb\xbf":
        return data[3:].decode("utf-8", errors="replace")
    if data[:2] == b"\xff\xfe":
        return data[2:].decode("utf-16-le", errors="replace")
    if data[:2] == b"\xfe\xff":
        return data[2:].decode("utf-16-be", errors="replace")
    try:
        return data.decode("utf-8")  # 严格模式
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("gb18030")
    except UnicodeDecodeError:
        return data.decode("utf-8", errors="replace")


# ---------------- 入口 ----------------

def parse_file(path: str, name: str, mime: str = "") -> ParsedBook:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    stem = name.rsplit(".", 1)[0].strip() if "." in name else (name.strip() or "未命名")
    with open(path, "rb") as f:
        data = f.read()
    return parse_bytes(data, name, stem, ext, mime)


def parse_bytes(data: bytes, name: str, stem: str, ext: str, mime: str = "") -> ParsedBook:
    ext = (ext or "").lower().lstrip(".")
    if ext == "pdf" or "pdf" in mime or data[:5] == b"%PDF-":
        return parse_pdf(data, stem)
    if ext == "epub" or "epub" in mime or data[:4] == b"PK\x03\x04":
        # EPUB 也是 zip；非 EPUB 的 zip 会在这里报 ParseError
        return parse_epub(data, stem)
    if ext in ("html", "htm", "xhtml") or "html" in mime:
        return parse_html(decode_bytes(data), stem)
    if ext in ("md", "markdown") or "markdown" in mime:
        return parse_markdown(decode_bytes(data), stem)
    return parse_text(decode_bytes(data), stem)


# ---------------- 纯文本 / Markdown ----------------

def parse_text(text: str, stem: str) -> ParsedBook:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    paras: list[tuple[str, bool]] = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        paras.append((line, is_heading(line)))
    chapters = build_chapters(paras, "正文")
    return ParsedBook(stem, "", "txt", None, chapters)


def parse_markdown(md: str, stem: str) -> ParsedBook:
    text = md.replace("\r\n", "\n").replace("\r", "\n")
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end > 0:
            text = text[end + 4:]
    lines = text.split("\n")
    paras: list[tuple[str, bool]] = []
    in_fence = False
    for raw in lines:
        trimmed = raw.strip()
        if trimmed.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            if trimmed:
                paras.append((trimmed, False))
            continue
        if not trimmed:
            continue
        heading = trimmed.startswith("#")
        cleaned = strip_markdown(trimmed)
        if not cleaned.strip():
            continue
        paras.append((cleaned, heading or is_heading(cleaned)))
    chapters = build_chapters(paras, "正文")
    title = stem
    for t, h in paras:
        if h:
            title = t.lstrip("# ").strip() or stem
            break
    return ParsedBook(title, "", "md", None, chapters)


def strip_markdown(s: str) -> str:
    t = s
    t = re.sub(r"^#{1,6}\s*", "", t)
    t = re.sub(r"!\[([^]]*)]\([^)]*\)", r"\1", t)
    t = re.sub(r"\[([^]]*)]\([^)]*\)", r"\1", t)
    t = re.sub(r"`{1,3}", "", t)
    t = re.sub(r"(\*\*|__)(.*?)\1", r"\2", t)
    t = re.sub(r"(\*|_)(.*?)\1", r"\2", t)
    t = re.sub(r"^\s*>\s?", "", t)
    t = re.sub(r"^\s*([-*+]|\d+[.)])\s+", "", t)
    t = re.sub(r"^\s*[-*_]{3,}\s*$", "", t)
    t = re.sub(r"<[^>]+>", "", t)
    return t.strip()


# ---------------- HTML / EPUB ----------------

def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def parse_html(html: str, stem: str) -> ParsedBook:
    doc = _soup(html)
    for tag in doc.select("script,style,noscript,iframe,svg"):
        tag.decompose()
    sections = html_sections(doc, stem)
    title = (doc.title.get_text() if doc.title else "").strip() or stem
    chapters = [ParsedChapter(sec["title"].strip() or stem, sec["paragraphs"])
                for sec in sections if sec["paragraphs"]]
    if not chapters:
        body = doc.body.get_text() if doc.body else ""
        if body.strip():
            chapters = [ParsedChapter(stem, [body.strip()])]
    return ParsedBook(title, "", "html", None, chapters)


def _block_text(el) -> str:
    t = el.get_text() or ""
    if not t.strip():
        t = el.get_text(" ") or ""
    t = t.replace("\u00a0", " ")
    t = re.sub(r"[\t\x0b\f\r]+", " ", t)
    t = re.sub(r" {2,}", " ", t)
    return t.strip()


def _is_nested_block(el) -> bool:
    """Jsoup 版：跳过嵌套在 h1-4/p/blockquote 里的元素。"""
    for parent in el.parents:
        name = getattr(parent, "name", None)
        if name in ("h1", "h2", "h3", "h4", "p", "blockquote"):
            return True
        if name in ("script", "style"):
            break
    return False


def html_sections(doc: BeautifulSoup, fallback: str) -> list[dict]:
    out: list[dict] = []
    cur_title = fallback
    cur: list[str] = []

    def flush():
        nonlocal cur
        if cur:
            out.append({"title": cur_title, "paragraphs": cur})
            cur = []

    for el in doc.select("h1,h2,h3,h4,p,blockquote,pre"):
        if _is_nested_block(el):
            continue
        text = _block_text(el)
        if not text:
            continue
        name = el.name or ""
        if name.startswith("h") and len(name) == 2:
            flush()
            cur_title = text[:80]
        else:
            cur.append(text)
    flush()
    if not out:
        body = doc.body.get_text() if doc.body else ""
        if body.strip():
            out.append({"title": fallback, "paragraphs": [body.strip()]})
    return out


def _xml_root(data: bytes) -> ET.Element:
    """去命名空间解析（模拟 Android 的 namespaceAware=false）。"""
    root = ET.fromstring(data)
    for el in root.iter():
        if isinstance(el.tag, str) and el.tag.startswith("{"):
            el.tag = el.tag.split("}", 1)[1]
    return root


def _join_path(dir_: str, href: str) -> str:
    if href.startswith("/"):
        return href.lstrip("/")
    if not dir_:
        return href
    return f"{dir_}/{href}"


def _normalize_zip_path(path: str) -> str:
    parts: list[str] = []
    for p in path.replace("\\", "/").split("/"):
        if p in ("", "."):
            continue
        if p == "..":
            if parts:
                parts.pop()
        else:
            parts.append(p)
    return "/".join(parts)


def parse_epub(data: bytes, stem: str) -> ParsedBook:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ParseError("不是有效的 EPUB（无法打开 zip）")
    with zf:
        entries: dict[str, bytes] = {}
        for info in zf.infolist():
            if not info.is_dir() and info.file_size < 30_000_000:
                try:
                    entries[info.filename] = zf.read(info)
                except (OSError, RuntimeError):
                    continue

        container_key = next((k for k in entries if k.endswith("META-INF/container.xml")), None)
        if container_key is None:
            raise ParseError("不是有效的 EPUB：缺少 container.xml")
        try:
            container = _xml_root(entries[container_key])
        except ET.ParseError:
            raise ParseError("EPUB container.xml 解析失败")
        rootfile = container.find(".//rootfile")
        if rootfile is None:
            raise ParseError("EPUB 缺少 rootfile")
        opf_path = _normalize_zip_path(rootfile.get("full-path", ""))
        if opf_path not in entries:
            raise ParseError(f"EPUB 缺少 OPF：{opf_path}")
        opf_dir = opf_path.rsplit("/", 1)[0] if "/" in opf_path else ""
        try:
            opf = _xml_root(entries[opf_path])
        except ET.ParseError:
            raise ParseError(f"EPUB OPF 解析失败：{opf_path}")

        title = stem
        t_el = opf.find(".//title")
        if t_el is not None and t_el.text and t_el.text.strip():
            title = t_el.text.strip()
        creator_el = opf.find(".//creator")
        author = (creator_el.text or "").strip() if creator_el is not None else ""

        # manifest: id -> (href, type, props)
        manifest: dict[str, tuple[str, str, str]] = {}
        cover_href: str | None = None
        cover_id_from_meta: str | None = None
        for el in opf.iter("item"):
            item_id = el.get("id", "")
            href = _normalize_zip_path(_join_path(opf_dir, el.get("href", "")))
            mime_type = el.get("media-type", "")
            props = el.get("properties", "")
            manifest[item_id] = (href, mime_type, props)
            if "cover-image" in props:
                cover_href = href
        for el in opf.iter("meta"):
            if (el.get("name") or "").lower() == "cover":
                cover_id_from_meta = el.get("content")
        if cover_href is None and cover_id_from_meta:
            cover_href = manifest.get(cover_id_from_meta, ("", "", ""))[0] or None
        cover_bytes = entries.get(cover_href) if cover_href else None

        # spine
        spine_items: list[tuple[str, str, str]] = []
        for el in opf.iter("itemref"):
            item = manifest.get(el.get("idref", ""))
            if item:
                spine_items.append(item)

        # 目录：EPUB3 nav 或 EPUB2 ncx
        toc: dict[str, str] = {}
        nav_item = next(((h, t, p) for h, t, p in manifest.values() if "nav" in p.split()), None)
        ncx_item = next(((h, t, p) for h, t, p in manifest.values() if "dtbncx" in t), None)
        if nav_item:
            try:
                nav = _soup(entries[nav_item[0]].decode("utf-8", errors="replace"))
                nav_dir = nav_item[0].rsplit("/", 1)[0] if "/" in nav_item[0] else ""
                for a in nav.select("a[href]"):
                    href = _normalize_zip_path(
                        _join_path(nav_dir, (a.get("href") or "").split("#")[0])
                    )
                    label = a.get_text().strip()
                    if label and href not in toc:
                        toc[href] = label
            except Exception:
                pass
        elif ncx_item:
            try:
                ncx = _xml_root(entries[ncx_item[0]])
                ncx_dir = ncx_item[0].rsplit("/", 1)[0] if "/" in ncx_item[0] else ""
                for p in ncx.iter("navPoint"):
                    text_el = p.find("text")
                    label = (text_el.text or "").strip() if text_el is not None else ""
                    content_el = p.find("content")
                    src = (content_el.get("src", "") if content_el is not None else "").split("#")[0]
                    href = _normalize_zip_path(_join_path(ncx_dir, src))
                    if label and src and href not in toc:
                        toc[href] = label
            except Exception:
                pass

        chapters: list[ParsedChapter] = []
        for idx, (href, mime_type, _props) in enumerate(spine_items):
            if not ("html" in mime_type or "xml" in mime_type):
                continue
            raw = entries.get(href)
            if raw is None:
                continue
            doc = _soup(raw.decode("utf-8", errors="replace"))
            for tag in doc.select("script,style,noscript,iframe,svg"):
                tag.decompose()
            secs = html_sections(doc, toc.get(href, f"第 {idx + 1} 章"))
            if not secs:
                continue
            first_title = (
                toc.get(href)
                or next((s["title"] for s in secs if s["title"].strip()), None)
                or f"第 {idx + 1} 章"
            )
            paras: list[str] = []
            for s in secs:
                paras.extend(s["paragraphs"])
            if paras:
                chapters.append(ParsedChapter(first_title, paras))
        if not chapters:
            raise ParseError("EPUB 里没有解析出正文")
        return ParsedBook(title, author, "epub", cover_bytes, chapters)


# ---------------- PDF ----------------

def parse_pdf(data: bytes, stem: str) -> ParsedBook:
    try:
        from pypdf import PdfReader
    except ImportError:
        raise ParseError("缺少 pypdf，无法解析 PDF")
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as e:
        raise ParseError(f"PDF 打开失败：{e}")

    title = stem
    author = ""
    try:
        meta = reader.metadata or {}
        t = (meta.get("/Title") or "").strip()
        if t:
            title = t
        author = (meta.get("/Author") or "").strip()
    except Exception:
        pass

    pages: list[str] = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:
            pages.append("")

    total_chars = sum(len(p.strip()) for p in pages)
    if pages and total_chars < len(pages) * 15:
        raise ParseError("PDF 没有可用文字层（可能是扫描版，需要 OCR）")

    # 页眉页脚：多数页面顶部/底部重复出现的短行
    repeated: dict[str, int] = {}
    for page in pages:
        lines = [l.strip() for l in page.split("\n") if l.strip()]
        for line in lines[:2] + lines[-2:]:
            if len(line) <= 80:
                repeated[line] = repeated.get(line, 0) + 1
    threshold = max(3, len(pages) * 2 // 3)
    margin_lines = {line for line, n in repeated.items() if n >= threshold}

    paragraphs: list[str] = []
    for page in pages:
        lines = [l.strip() for l in page.split("\n") if l.strip()]
        lines = [l for l in lines
                 if not PAGE_NUMBER_RE.match(l) and l not in margin_lines]
        paragraphs.extend(flow_pdf_lines(lines))

    paras_with_heading = [(p, is_heading(p)) for p in paragraphs]
    if any(h for _, h in paras_with_heading):
        chapters = build_chapters(paras_with_heading, "正文")
    else:
        chapters = chunk_paragraphs(paragraphs, 9000)
    if not chapters:
        raise ParseError("PDF 没有解析出正文")
    return ParsedBook(title, author, "pdf", None, chapters)


def _is_cjk(ch: str) -> bool:
    if not ch:
        return False
    cp = ord(ch)
    return 0x4E00 <= cp <= 0x9FFF or 0x3000 <= cp <= 0x303F or 0xFF00 <= cp <= 0xFFEF


def flow_pdf_lines(lines: list[str]) -> list[str]:
    """把 PDF 的硬换行重新接成段落。"""
    if not lines:
        return []
    lengths = sorted(len(l) for l in lines)
    median = max(20, lengths[len(lengths) // 2]) if lengths else 40
    out: list[str] = []
    cur: list[str] = []

    def flush():
        nonlocal cur
        t = "".join(cur).strip()
        if t:
            out.append(t)
        cur = []

    for raw in lines:
        line = re.sub(r" {2,}", " ", raw).strip()
        if not line:
            flush()
            continue
        if is_heading(line):
            flush()
            out.append(line)
            continue
        if cur:
            a = cur[-1][-1] if cur[-1] else ""
            b = line[0]
            if a == "-" and b.isalpha():
                # 英文断词：state-of- + the-art → state-of-the-art
                cur[-1] = cur[-1][:-1]
            else:
                sep = "" if (_is_cjk(a) or _is_cjk(b) or a in CJK_PUNCT or b in CJK_PUNCT) else " "
                cur[-1] = cur[-1] + sep
        cur.append(line)
        end = line[-1] if line else " "
        strong_end = end in STRONG_ENDS
        latin_end = end in LATIN_ENDS
        if strong_end or (latin_end and len(line) < median * 0.9):
            flush()
    flush()
    return out


# ---------------- 通用切章 / 切句 ----------------

def is_heading(line: str) -> bool:
    t = line.strip()
    if not t or len(t) > 70:
        return False
    if CHAPTER_RE.match(t):
        return True
    if t.startswith("#") and len(t) <= 70:
        return True
    if SECTION_RE.match(t):
        return True
    return False


def build_chapters(paras: list[tuple[str, bool]], fallback_title: str) -> list[ParsedChapter]:
    """有章节标题就按标题切；没有就按约 9000 字在段落边界自动分节。"""
    if not any(h for _, h in paras):
        return chunk_paragraphs([p for p, _ in paras], 9000, fallback_title)
    chapters: list[ParsedChapter] = []
    title = fallback_title
    cur: list[str] = []

    def flush():
        nonlocal cur
        if cur:
            chapters.append(ParsedChapter(title.strip() or fallback_title, list(cur)))
            cur = []

    for text, heading in paras:
        if heading:
            flush()
            title = text.strip()
        else:
            cur.append(text)
    flush()
    return chapters


def chunk_paragraphs(paras: list[str], max_chars: int, fallback_title: str = "正文") -> list[ParsedChapter]:
    out: list[ParsedChapter] = []
    cur: list[str] = []
    chars = 0
    n = 1

    def flush():
        nonlocal cur, chars, n
        if cur:
            out.append(ParsedChapter(fallback_title if n == 1 else f"第 {n} 节", list(cur)))
            n += 1
            cur = []
            chars = 0

    for p in paras:
        if chars > 0 and chars + len(p) > max_chars:
            flush()
        cur.append(p)
        chars += len(p)
    flush()
    return out


class ChapterBuilder:
    """逐步拼出一个章节的全文与句子区间。"""

    def __init__(self, title: str):
        self.title = title
        self._parts: list[str] = []  # 各段原文，build 时以 "\n\n" 连接
        self._sentences: list[Sentence] = []

    def add_paragraph(self, raw: str) -> None:
        p = raw.replace("\u00a0", " ")
        p = re.sub(r"[\t\x0b\f\r]+", " ", p)
        p = re.sub(r" {2,}", " ", p)
        p = CJK_SPACE_RE.sub("", p)
        p = p.strip()
        if not p:
            return
        # 当前全文长度 = 已存各段长度之和 + 段间及新前缀的 "\n\n" 总数
        base = sum(len(x) for x in self._parts) + (2 * len(self._parts) if self._parts else 0)
        self._parts.append(p)
        for s, e in split_sentence_ranges(p):
            s0, e0 = s, e
            while s0 < e0 and p[s0].isspace():
                s0 += 1
            while e0 > s0 and p[e0 - 1].isspace():
                e0 -= 1
            if e0 > s0:
                self._sentences.append(Sentence(p[s0:e0], base + s0, base + e0))

    def build(self) -> Chapter:
        return Chapter(self.title, "\n\n".join(self._parts), self._sentences)


def split_sentence_ranges(p: str) -> list[tuple[int, int]]:
    """句子切分：优先在 。！？；… 处断，超长再退到逗号，最后硬切。

    返回 [start, end) 区间，保留原文，方便高亮定位。
    """
    out: list[tuple[int, int]] = []
    n = len(p)
    start = 0
    i = 0

    def emit(end_exclusive: int):
        nonlocal start
        s, e = start, end_exclusive
        while s < e and p[s].isspace():
            s += 1
        while e > s and p[e - 1].isspace():
            e -= 1
        if e > s:
            out.append((s, e))
        start = end_exclusive

    while i < n:
        c = p[i]
        if c == "\n":
            emit(i)
            i += 1
            continue
        if c in SENTENCE_ENDS:
            j = i + 1
            while j < n and p[j] in SENTENCE_ENDS:
                j += 1
            while j < n and p[j] in CLOSING_BRACKETS:
                j += 1
            emit(j)
            i = j
            continue
        if i - start >= 100:
            # 超长：在最近一个逗号处断，找不到就硬切
            cut = -1
            for k in range(i, start + 40 - 1, -1):
                if p[k] in COMMA_CUTS:
                    cut = k + 1
                    break
            if cut <= start:
                cut = i
            emit(cut)
            i = cut
            continue
        i += 1
    if start < n:
        emit(n)
    return out


def is_chapter_layout_ok(ch: Chapter) -> bool:
    """章节每个句子的 [start, end) 切片是否与句子文本一致。"""
    if not ch.text:
        return True
    if not ch.sentences:
        return False
    return all(
        ch.text[s.start:s.end] == s.text
        for s in ch.sentences
    )


def repair_chapter_offsets(ch: Chapter) -> bool:
    """修复旧版 ChapterBuilder 的段落偏移错位（段间被写成 4 个换行、偏移只按 2 个算）。

    旧数据里正文是 p0 + "\\n\\n\\n\\n" + p1 + ...，句子文本本身正确但区间整体错位，
    导致 TTS 按区间切片时每段开头/结尾被切掉若干字。这里把段间收敛回 "\\n\\n"，
    再按与 ChapterBuilder 相同的规则重算全部句子区间。
    返回是否做了修复。
    """
    if is_chapter_layout_ok(ch):
        return False
    text = re.sub(r"\n{3,}", "\n\n", ch.text) if ch.text else ""
    if not text.strip():
        return False
    sentences: list[Sentence] = []
    offset = 0
    for idx, p in enumerate(text.split("\n\n")):
        if idx:
            offset += 2
        for s, e in split_sentence_ranges(p):
            while s < e and p[s].isspace():
                s += 1
            while e > s and p[e - 1].isspace():
                e -= 1
            if e > s:
                sentences.append(Sentence(p[s:e], offset + s, offset + e))
        offset += len(p)
    ch.text = text
    ch.sentences = sentences
    return True