"""书籍数据模型与分块器。

移植自 Android 版 book/Book.kt 与 book/SpeechChunk.kt。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field


def new_id() -> str:
    return uuid.uuid4().hex


def _int_or(v, default: int = 0) -> int:
    """宽容转 int：None / NaN / 非法字符串回退默认值。"""
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _float_or(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


@dataclass
class Sentence:
    """一句话在章节全文里的位置。"""

    text: str
    start: int
    end: int

    def to_json(self) -> list:
        return [self.text, self.start, self.end]

    @staticmethod
    def from_json(arr: list) -> "Sentence":
        return Sentence(text=str(arr[0]), start=int(arr[1]), end=int(arr[2]))


@dataclass
class Chapter:
    title: str
    text: str
    sentences: list[Sentence] = field(default_factory=list)

    def sentence_at(self, offset: int) -> int:
        if not self.sentences:
            return 0
        lo, hi = 0, len(self.sentences) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.sentences[mid].start <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def to_json(self) -> dict:
        return {
            "title": self.title,
            "text": self.text,
            "sentences": [s.to_json() for s in self.sentences],
        }

    @staticmethod
    def from_json(o: dict) -> "Chapter":
        return Chapter(
            title=o.get("title", "正文"),
            text=o.get("text", ""),
            sentences=[Sentence.from_json(s) for s in o.get("sentences", [])],
        )


@dataclass
class Book:
    id: str
    title: str
    author: str
    format: str
    source_name: str
    cover_path: str | None
    added_at: int
    chapters: list[Chapter] = field(default_factory=list)
    source_hash: str = ""

    @property
    def total_chars(self) -> int:
        return sum(len(c.text) for c in self.chapters)

    def chars_before(self, index: int) -> int:
        n = 0
        for i in range(max(0, min(index, len(self.chapters)))):
            n += len(self.chapters[i].text)
        return n

    def percent(self, chapter: int, sentence: int) -> int:
        if self.total_chars <= 0:
            return 0
        if chapter < 0 or chapter >= len(self.chapters):
            return 0
        c = self.chapters[chapter]
        if sentence < 0 or sentence >= len(c.sentences):
            return 0
        at_end = chapter == len(self.chapters) - 1 and sentence >= len(c.sentences) - 1
        chars = self.chars_before(chapter) + (len(c.text) if at_end else c.sentences[sentence].start)
        return max(0, min(100, chars * 100 // self.total_chars))

    def sentence(self, chapter: int, sentence: int) -> Sentence | None:
        if 0 <= chapter < len(self.chapters):
            sents = self.chapters[chapter].sentences
            if 0 <= sentence < len(sents):
                return sents[sentence]
        return None

    def to_info(self) -> "BookInfo":
        return BookInfo(
            id=self.id,
            title=self.title,
            author=self.author,
            format=self.format,
            cover_path=self.cover_path,
            chapter_count=len(self.chapters),
            total_chars=self.total_chars,
            added_at=self.added_at,
            source_hash=self.source_hash,
        )

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "author": self.author,
            "format": self.format,
            "sourceName": self.source_name,
            "coverPath": self.cover_path or "",
            "addedAt": self.added_at,
            "sourceHash": self.source_hash,
            "chapters": [c.to_json() for c in self.chapters],
        }

    @staticmethod
    def from_json(o: dict) -> "Book":
        return Book(
            id=o.get("id", ""),
            title=o.get("title") or "未命名",
            author=o.get("author", ""),
            format=o.get("format", ""),
            source_name=o.get("sourceName", ""),
            cover_path=o.get("coverPath") or None,
            added_at=int(o.get("addedAt") or time_ms()),
            chapters=[Chapter.from_json(c) for c in o.get("chapters", [])],
            source_hash=o.get("sourceHash", ""),
        )


@dataclass
class BookInfo:
    id: str
    title: str
    author: str
    format: str
    cover_path: str | None
    chapter_count: int
    total_chars: int
    added_at: int
    source_hash: str = ""

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "author": self.author,
            "format": self.format,
            "cover": self.cover_path or "",
            "chapters": self.chapter_count,
            "chars": self.total_chars,
            "addedAt": self.added_at,
            "sourceHash": self.source_hash,
        }


@dataclass
class Position:
    chapter: int = 0
    sentence: int = 0
    fraction: float = 0.0
    updated_at: int = 0
    percent: int = 0
    char_offset: int = -1

    def to_json(self) -> dict:
        return {
            "c": self.chapter,
            "s": self.sentence,
            "f": self.fraction,
            "pc": self.percent,
            "co": self.char_offset,
            "t": self.updated_at,
        }

    @staticmethod
    def from_json(o: dict) -> "Position":
        return Position(
            chapter=_int_or(o.get("c"), 0),
            sentence=_int_or(o.get("s"), 0),
            fraction=_float_or(o.get("f"), 0.0),
            updated_at=_int_or(o.get("t"), 0),
            percent=_int_or(o.get("pc"), 0),
            char_offset=_int_or(o.get("co"), -1),
        )


@dataclass
class Bookmark:
    id: str
    book_id: str
    chapter: int
    sentence: int
    chapter_title: str
    note: str
    created_at: int

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "book": self.book_id,
            "c": self.chapter,
            "s": self.sentence,
            "title": self.chapter_title,
            "note": self.note,
            "t": self.created_at,
        }

    @staticmethod
    def from_json(o: dict) -> "Bookmark":
        return Bookmark(
            id=o.get("id", ""),
            book_id=o.get("book", ""),
            chapter=int(o.get("c", 0)),
            sentence=int(o.get("s", 0)),
            chapter_title=o.get("title", ""),
            note=o.get("note", ""),
            created_at=int(o.get("t", 0)),
        )


@dataclass
class SpeechChunk:
    """一次 TTS 请求的文字范围。

    只存章节内的字符区间，不复制正文；[index_in_chapter] 从 0 开始，
    用于缓存/归档命名；全局播放序号由列表下标决定。
    """

    chapter_index: int
    index_in_chapter: int
    start_char: int
    end_char: int
    start_sentence: int
    end_sentence: int

    def text(self, book: Book) -> str:
        if self.chapter_index < 0 or self.chapter_index >= len(book.chapters):
            return ""
        text = book.chapters[self.chapter_index].text
        s = max(0, min(self.start_char, len(text)))
        e = max(s, min(self.end_char, len(text)))
        return text[s:e]

    def to_json(self) -> dict:
        return {
            "chapter": self.chapter_index,
            "index": self.index_in_chapter,
            "start": self.start_char,
            "end": self.end_char,
            "ss": self.start_sentence,
            "se": self.end_sentence,
        }


class SpeechChunker:
    """把整本书切成扁平的 chunk 列表，顺序即播放顺序。"""

    FIRST_CHUNK_MAX = 80  # 每章第一块上限：先快速开口

    @classmethod
    def build(cls, book: Book, max_chars: int) -> list[SpeechChunk]:
        limit = max(40, min(max_chars, 5000))
        out: list[SpeechChunk] = []
        for ci, chapter in enumerate(book.chapters):
            sentences = chapter.sentences
            if not sentences:
                continue
            si = 0
            index = 0
            while si < len(sentences):
                first = sentences[si]
                cap = min(limit, cls.FIRST_CHUNK_MAX) if index == 0 else limit
                sj = si + 1
                end = first.end
                while sj < len(sentences):
                    candidate = sentences[sj].end - first.start
                    if candidate > cap:
                        break
                    end = sentences[sj].end
                    sj += 1
                out.append(
                    SpeechChunk(
                        chapter_index=ci,
                        index_in_chapter=index,
                        start_char=max(0, min(first.start, len(chapter.text))),
                        end_char=max(0, min(end, len(chapter.text))),
                        start_sentence=si,
                        end_sentence=sj - 1,
                    )
                )
                si = sj
                index += 1
        return out


def time_ms() -> int:
    """Android System.currentTimeMillis() 的等价物。"""
    import time

    return int(time.time() * 1000)