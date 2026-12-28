"""书库存储：索引 / 导入 / 进度 / 书签。

移植自 Android 版 book/BookStore.kt。SharedPreferences → JSON 文件：
  books/<id>.json     解析后的正文（章节 + 句子区间）
  sources/<id>.<ext>  原始文件，便于以后重新解析
  covers/<id>.img     封面
  books/index.json    轻量索引（不加载正文就能显示书架）
  progress.json       每本书的播放进度
  bookmarks.json      书签
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time

from . import parser as book_parser
from .models import Book, BookInfo, Bookmark, Position, new_id, time_ms
from .settings import data_dir



def _xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


def _svg_cover(title: str, author: str = "") -> bytes:
    """为无封面书籍（TXT/MD 等）生成纯 SVG 封面（不依赖 PIL）。"""
    title = (title or "未命名").strip()
    h = 0
    for ch in title:
        h = (h * 31 + ord(ch)) % 360
    h2 = (h + 42) % 360
    chars = list(title)
    first = _xml_escape(chars[0] if chars else "书")
    # 最多 3 行、每行约 8 个字，超出用省略号
    max_chars = 24
    shown = title if len(chars) <= max_chars else title[:max_chars - 1] + "…"
    n_chars = len(shown)
    if n_chars <= 8:
        lines = [shown]
    else:
        per_line = min(8, (n_chars + 2) // 3)
        lines = [shown[i:i + per_line] for i in range(0, n_chars, per_line)][:3]
    line_h = 46 if len(lines) <= 2 else 40
    font = 34 if len(lines) <= 1 else (30 if len(lines) == 2 else 26)
    y0 = 330
    spans = []
    for i, line in enumerate(lines):
        spans.append(
            f'<text x="200" y="{y0 + i * line_h}" text-anchor="middle" '
            f'font-size="{font}" font-weight="700" fill="#eef4fb" '
            f'font-family="-apple-system,BlinkMacSystemFont,\'Segoe UI\',sans-serif">'
            f'{_xml_escape(line)}</text>')
    author_el = ""
    if author.strip():
        author_el = (
            f'<text x="200" y="525" text-anchor="middle" font-size="18" '
            f'fill="#b7c7d9" font-family="-apple-system,BlinkMacSystemFont,\'Segoe UI\',sans-serif">'
            f'{_xml_escape(author.strip())}</text>')
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="400" height="560" viewBox="0 0 400 560">
<defs>
<linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="hsl({h} 36% 27%)"/>
<stop offset="1" stop-color="hsl({h2} 42% 13%)"/>
</linearGradient>
</defs>
<rect width="400" height="560" fill="url(#g)"/>
<text x="200" y="300" text-anchor="middle" font-size="290" font-weight="800"
 fill="rgba(255,255,255,0.10)"
 font-family="-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif">{first}</text>
<rect x="60" y="56" width="52" height="5" rx="2.5" fill="hsl({h} 70% 65%)"/>
{chr(10).join(spans)}
{author_el}
</svg>
"""
    return svg.encode("utf-8")


def _is_svg_cover(path: str | None) -> bool:
    if not path:
        return False
    try:
        with open(path, "rb") as f:
            head = f.read(64).lstrip()
        return head.startswith(b"<svg")
    except OSError:
        return False

class StoreError(Exception):
    pass


class DuplicateBookError(StoreError):
    """导入的文件与书架中已有书籍的源文件完全相同（SHA-1）。"""

    def __init__(self, book: BookInfo):
        self.book = book
        super().__init__(f"已存在《{book.title}》（相同文件已导入）")


def _file_sha1(path: str) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class BookStore:

    def __init__(self, root: str | None = None):
        self.root = root or os.path.join(data_dir(), "audiobook")
        self.books_dir = os.path.join(self.root, "books")
        self.sources_dir = os.path.join(self.root, "sources")
        self.covers_dir = os.path.join(self.root, "covers")
        self.index_file = os.path.join(self.books_dir, "index.json")
        self.progress_file = os.path.join(self.root, "progress.json")
        self.bookmarks_file = os.path.join(self.root, "bookmarks.json")
        self.stats_file = os.path.join(self.root, "stats.json")
        for d in (self.books_dir, self.sources_dir, self.covers_dir):
            os.makedirs(d, exist_ok=True)
        # RLock：delete() 持锁时会调 _remove_progress()（也要拿锁）
        self._lock = threading.RLock()
        # progress.json 进程内缓存（plan.md 1.6）：library() 排序 / progress() /
        # all_progress() 共用；按 mtime+size 失效，save/remove 时显式清空。
        self._progress_cache: tuple | None = None
        self._migrate_legacy_layouts()

    def _migrate_legacy_layouts(self) -> None:
        """一次性修复旧版分块偏移错位的已导入书籍（保留书签/进度/ID）。"""
        try:
            names = os.listdir(self.books_dir)
        except OSError:
            return
        for fn in names:
            if fn == "index.json" or not fn.endswith(".json"):
                continue
            path = os.path.join(self.books_dir, fn)
            raw = self._read_json(path)
            if not isinstance(raw, dict):
                continue
            book = Book.from_json(raw)
            changed = False
            for ch in book.chapters:
                if book_parser.repair_chapter_offsets(ch):
                    changed = True
            if changed:
                self.save(book)

    # ---------------- 索引 ----------------

    def _read_json(self, path: str):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return None

    def _write_json(self, path: str, obj) -> None:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)

    def library(self) -> list[BookInfo]:
        raw = self._read_json(self.index_file)
        if not isinstance(raw, list):
            return []
        out: list[BookInfo] = []
        for o in raw:
            if not isinstance(o, dict):
                continue
            out.append(BookInfo(
                id=o.get("id", ""),
                title=o.get("title") or "未命名",
                author=o.get("author", ""),
                format=o.get("format", ""),
                cover_path=o.get("cover") or None,
                chapter_count=int(o.get("chapters", 0)),
                total_chars=int(o.get("chars", 0)),
                added_at=int(o.get("addedAt", 0)),
                source_hash=o.get("sourceHash", ""),
            ))
        allp = self.all_progress()  # 一次读取，排序不再逐本重读 progress.json
        out.sort(key=lambda b: self._sort_key(b, allp), reverse=True)
        return out

    def _sort_key(self, b: BookInfo, allp: dict[str, Position]) -> int:
        p = allp.get(b.id)
        return p.updated_at if p and p.updated_at > 0 else b.added_at

    def _write_index(self, infos: list[BookInfo]) -> None:
        self._write_json(self.index_file, [i.to_json() for i in infos])

    # ---------------- 导入 ----------------

    def find_by_hash(self, source_hash: str) -> BookInfo | None:
        """按源文件 SHA-1 在书库中查找已有书籍（索引里记录 sourceHash）。"""
        if not source_hash:
            return None
        for info in self.library():
            if info.source_hash and info.source_hash == source_hash:
                return info
        return None

    def import_file(self, src_path: str, name: str, mime: str = "") -> Book:
        """同步执行；调用方放线程池。相同源文件（SHA-1）重复导入抛 DuplicateBookError。"""
        source_hash = _file_sha1(src_path)
        dup = self.find_by_hash(source_hash)
        if dup is not None:
            raise DuplicateBookError(dup)
        book_id = new_id()
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else "bin"
        source = os.path.join(self.sources_dir, f"{book_id}.{ext}")
        shutil.copyfile(src_path, source)
        if os.path.getsize(source) == 0:
            os.remove(source)
            raise StoreError("文件为空")
        try:
            parsed = book_parser.parse_file(source, name, mime)
        except book_parser.ParseError as e:
            os.remove(source)
            raise StoreError(str(e)) from e
        except Exception as e:
            os.remove(source)
            raise StoreError(f"解析失败: {e}") from e
        if not parsed.chapters or all(not c.paragraphs for c in parsed.chapters):
            os.remove(source)
            raise StoreError("没有解析出文字（可能是扫描版 PDF）")
        cover_path = None
        if parsed.cover_bytes:
            cover_path = os.path.join(self.covers_dir, f"{book_id}.img")
            try:
                with open(cover_path, "wb") as f:
                    f.write(parsed.cover_bytes)
            except OSError:
                cover_path = None
        else:
            # TXT/MD 等无内嵌封面：生成书名 SVG 封面（纯 Python，无额外依赖）
            cover_path = self._write_svg_cover(book_id, parsed.title, parsed.author)
        book = parsed.to_book(book_id, name, cover_path, time_ms())
        book.source_hash = source_hash
        self.save(book)
        return book

    def update_meta(self, book_id: str, title: str | None = None,
                    author: str | None = None) -> Book | None:
        """修改书名/作者（保留 ID、正文、进度、书签）。书不存在返回 None。"""
        with self._lock:
            book = self.load(book_id)
            if book is None:
                return None
            if title is not None and title.strip():
                book.title = title.strip()
            if author is not None:
                book.author = author.strip()
            # 自动生成的 SVG 封面随书名/作者更新
            if _is_svg_cover(book.cover_path):
                new_cover = self._write_svg_cover(book.id, book.title, book.author)
                if new_cover:
                    book.cover_path = new_cover
            self.save(book)
            return book

    def _write_svg_cover(self, book_id: str, title: str, author: str = "") -> str | None:
        path = os.path.join(self.covers_dir, f"{book_id}.img")
        try:
            with open(path, "wb") as f:
                f.write(_svg_cover(title, author))
            return path
        except OSError:
            return None

    def reparse(self, book_id: str) -> Book:
        """用 sources/ 里的原始文件重新解析正文（保留 ID、书名/作者、添加时间、进度、书签）。"""
        with self._lock:
            old = self.load(book_id)
            if old is None:
                raise StoreError("书籍不存在")
            src = self.source_file(book_id)
            if src is None:
                raise StoreError("找不到原始文件，无法重新解析")
            name = old.source_name or os.path.basename(src)
            try:
                parsed = book_parser.parse_file(src, name, "")
            except book_parser.ParseError as e:
                raise StoreError(str(e)) from e
            except Exception as e:
                raise StoreError(f"解析失败: {e}") from e
            if not parsed.chapters or all(not c.paragraphs for c in parsed.chapters):
                raise StoreError("没有解析出文字（可能是扫描版 PDF）")
            cover_path = old.cover_path
            if parsed.cover_bytes:
                cover_path = os.path.join(self.covers_dir, f"{book_id}.img")
                try:
                    with open(cover_path, "wb") as f:
                        f.write(parsed.cover_bytes)
                except OSError:
                    cover_path = old.cover_path
            elif not cover_path or _is_svg_cover(cover_path):
                cover_path = self._write_svg_cover(
                    book_id, old.title.strip() or parsed.title,
                    old.author.strip() or parsed.author) or old.cover_path
            new_book = parsed.to_book(book_id, name, cover_path, old.added_at)
            new_book.source_hash = old.source_hash or _file_sha1(src)
            # 保留用户可见的元数据（书名/作者可能是手动改过的）
            if old.title.strip():
                new_book.title = old.title
            if old.author.strip():
                new_book.author = old.author
            self.save(new_book)
            return new_book

    # ---------------- 读写正文 ----------------

    def save(self, book: Book) -> None:
        with self._lock:
            dest = os.path.join(self.books_dir, f"{book.id}.json")
            self._write_json(dest, book.to_json())
            infos = [i for i in self.library() if i.id != book.id]
            infos.insert(0, book.to_info())
            self._write_index(infos)

    def load(self, book_id: str) -> Book | None:
        f = os.path.join(self.books_dir, f"{book_id}.json")
        if not os.path.exists(f):
            return None
        o = self._read_json(f)
        if not isinstance(o, dict):
            return None
        return Book.from_json(o)

    def cover_file(self, book_id: str) -> str | None:
        f = os.path.join(self.covers_dir, f"{book_id}.img")
        return f if os.path.exists(f) else None

    def source_file(self, book_id: str) -> str | None:
        try:
            for fn in os.listdir(self.sources_dir):
                if fn.startswith(f"{book_id}."):
                    return os.path.join(self.sources_dir, fn)
        except OSError:
            pass
        return None

    def delete(self, book_id: str) -> None:
        with self._lock:
            try:
                os.remove(os.path.join(self.books_dir, f"{book_id}.json"))
            except OSError:
                pass
            try:
                for fn in os.listdir(self.sources_dir):
                    if fn.startswith(f"{book_id}."):
                        os.remove(os.path.join(self.sources_dir, fn))
            except OSError:
                pass
            try:
                os.remove(os.path.join(self.covers_dir, f"{book_id}.img"))
            except OSError:
                pass
            self._write_index([i for i in self.library() if i.id != book_id])
            self._remove_progress(book_id)
            self._save_bookmarks([b for b in self.bookmarks() if b.book_id != book_id])

    # ---------------- 进度 ----------------

    def _progress_raw(self) -> dict:
        """progress.json 进程内缓存读取（mtime+size 变化即重读）。

        library() 排序、progress()、all_progress() 共用；写入方
        save_progress/_remove_progress 会显式清空缓存。
        """
        try:
            st = os.stat(self.progress_file)
            key: tuple = (st.st_mtime_ns, st.st_size)
        except OSError:
            key = ("missing", 0)
        with self._lock:
            if self._progress_cache is not None and self._progress_cache[0] == key:
                return self._progress_cache[1]
        raw = self._read_json(self.progress_file)
        out: dict = raw if isinstance(raw, dict) else {}
        with self._lock:
            self._progress_cache = (key, out)
        return out

    def progress(self, book_id: str) -> Position:
        o = self._progress_raw().get(f"p_{book_id}")
        if not isinstance(o, dict):
            return Position()
        return Position.from_json(o)

    def all_progress(self) -> dict[str, Position]:
        """一次读出全部进度（书架批量渲染用，避免 N+1 请求）。"""
        out: dict[str, Position] = {}
        for k, o in self._progress_raw().items():
            if not k.startswith("p_") or not isinstance(o, dict):
                continue
            out[k[2:]] = Position.from_json(o)
        return out

    def save_progress(self, book_id: str, pos: Position) -> None:
        with self._lock:
            raw = self._read_json(self.progress_file)
            if not isinstance(raw, dict):
                raw = {}
            pos.updated_at = time_ms()
            raw[f"p_{book_id}"] = pos.to_json()
            self._write_json(self.progress_file, raw)
            self._progress_cache = None  # 显式失效（mtime 粒度可能不够细）

    # ---------------- 收听统计 ----------------

    def add_listen_ms(self, book_id: str, ms: int) -> None:
        """累计收听时长：每书累计 + 每日累计（stats.json）。"""
        if not book_id or ms <= 0:
            return
        with self._lock:
            raw = self._read_json(self.stats_file)
            if not isinstance(raw, dict):
                raw = {}
            books = raw.get("books") if isinstance(raw.get("books"), dict) else {}
            days = raw.get("days") if isinstance(raw.get("days"), dict) else {}
            books[book_id] = int(books.get(book_id, 0)) + int(ms)
            day = time.strftime("%Y-%m-%d")
            days[day] = int(days.get(day, 0)) + int(ms)
            # 只保留最近 90 天
            for k in sorted(days.keys())[:-90]:
                days.pop(k, None)
            raw["books"] = books
            raw["days"] = days
            self._write_json(self.stats_file, raw)

    def listen_stats(self) -> dict:
        raw = self._read_json(self.stats_file)
        if not isinstance(raw, dict):
            raw = {}
        books = raw.get("books") if isinstance(raw.get("books"), dict) else {}
        days = raw.get("days") if isinstance(raw.get("days"), dict) else {}
        today = time.strftime("%Y-%m-%d")
        return {
            "todayMs": int(days.get(today, 0)),
            "totalMs": sum(int(v) for v in books.values()),
            "books": {str(k): int(v) for k, v in books.items()},
            "days": {str(k): int(v) for k, v in days.items()},
        }

    def _remove_progress(self, book_id: str) -> None:
        with self._lock:
            raw = self._read_json(self.progress_file)
            if isinstance(raw, dict) and f"p_{book_id}" in raw:
                del raw[f"p_{book_id}"]
                self._write_json(self.progress_file, raw)
                self._progress_cache = None

    # ---------------- 书签 ----------------

    def bookmarks(self, book_id: str | None = None) -> list[Bookmark]:
        raw = self._read_json(self.bookmarks_file)
        if not isinstance(raw, list):
            return []
        out = [Bookmark.from_json(o) for o in raw if isinstance(o, dict)]
        if book_id:
            out = [b for b in out if b.book_id == book_id]
        out.sort(key=lambda b: b.created_at, reverse=True)
        return out

    def _save_bookmarks(self, items: list[Bookmark]) -> None:
        self._write_json(self.bookmarks_file, [b.to_json() for b in items])

    def add_bookmark(self, book_id: str, chapter: int, sentence: int,
                     chapter_title: str, note: str) -> Bookmark:
        with self._lock:
            b = Bookmark(
                id=new_id(),
                book_id=book_id,
                chapter=chapter,
                sentence=sentence,
                chapter_title=chapter_title,
                note=(note or "").strip(),
                created_at=time_ms(),
            )
            self._save_bookmarks(self.bookmarks() + [b])
            return b

    def delete_bookmark(self, bookmark_id: str) -> None:
        with self._lock:
            self._save_bookmarks([b for b in self.bookmarks() if b.id != bookmark_id])