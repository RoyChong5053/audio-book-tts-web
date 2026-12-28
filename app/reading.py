"""服务端朗读服务：chunk 预取、按需合成、播放归档、进度持久化。

移植自 Android 版 player/ReadingController.kt 的服务端部分。
Web 版的播放/高亮在浏览器（Web Audio），服务端负责：
  - 打开书时后台预取（领先播放进度最多 prefetch_minutes 分钟的音频）
  - 并行 worker + 在途分配（plannedBufferMs 计入在途估算）
  - 每块最多无限次退避重试，只有配置错误/4xx 才判致命
  - 浏览器播放到某块时把它 append 进本次播放周期的归档文件
  - 浏览器上报进度（含 charOffset，大块可从中段恢复）
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field

from .audio_store import AudioInfo, AudioMeta, BookAudioStore, ChunkMeta, SessionArchive
from .models import Book, BookInfo, Position, SpeechChunk, SpeechChunker
from .settings import AppSettings, SettingsStore, format_of
from .store import BookStore
from .tts import Canceller, TtsError, synthesize

RETRY_BACKOFF_BASE_MS = 1000
RETRY_BACKOFF_MAX_MS = 10_000
PREFETCH_WORKERS = 2  # 与手机 App 一致：2 路并行预取，配合 one-api 渠道分流


def estimate_chunk_ms(chunk: SpeechChunk) -> int:
    """不依赖合成的时长估算：约 90ms/字。"""
    length = max(0, chunk.end_char - chunk.start_char)
    return max(800, length * 90)


def entry_duration_ms(content_type: str, size: int, chunk: SpeechChunk, known_ms: int = 0) -> int:
    """与 Android entryDurationMs 一致：已知时长优先，opus 按码率，其余按字数估。"""
    if known_ms > 0:
        return known_ms
    t = (content_type or "").lower()
    if ("ogg" in t or "opus" in t) and size > 0:
        return max(400, size // 4)
    return estimate_chunk_ms(chunk)


@dataclass
class ChunkInfo:
    """下发给浏览器的 chunk 清单项。"""

    index: int
    chapter: int
    index_in_chapter: int
    start_char: int
    end_char: int
    start_sentence: int
    end_sentence: int
    key: str
    cached: bool
    duration_ms: int
    content_type: str
    has_text: bool

    def to_json(self) -> dict:
        return {
            "index": self.index,
            "cindex": self.index_in_chapter,
            "chapter": self.chapter,
            "start": self.start_char,
            "end": self.end_char,
            "ss": self.start_sentence,
            "se": self.end_sentence,
            "key": self.key,
            "cached": self.cached,
            "durationMs": self.duration_ms,
            "type": self.content_type,
            "hasText": self.has_text,
        }


@dataclass
class _Session:
    """一次「打开某本书」的会话；epoch 变化即作废。"""

    epoch: int
    book_id: str
    start_chunk: int
    frontier_chunk: int = 0          # 浏览器正在播的 chunk
    synth_index: int = 0             # 已完成的连续前缀
    next_fetch: int = 0              # 在途分配指针
    completed: set = field(default_factory=set)
    in_flight: set = field(default_factory=set)
    durations: dict = field(default_factory=dict)  # idx -> ms（合成完才知道真值）
    cancellers: list = field(default_factory=list)
    # RLock：_fetch_chunk 持 sess.lock 时会调 _advance_synth_index（同一把锁）
    lock: threading.RLock = field(default_factory=threading.RLock)


class ReadingService:

    def __init__(self, store: BookStore, settings: SettingsStore, audio: BookAudioStore):
        self.store = store
        self.settings = settings
        self.audio = audio
        self._lock = threading.RLock()
        self._epoch = 0
        self._session: _Session | None = None
        self._book: Book | None = None
        self._chunks: list[SpeechChunk] = []
        self._book_id: str | None = None
        self._playing = False            # 浏览器上报
        self._error: str | None = None
        self._trouble = False            # 最近有 chunk 在重试
        self._archive: SessionArchive | None = None
        self._archive_label = ""
        self._played: set[int] = set()   # 本会话已归档的 chunk
        self._synth_locks: dict[str, threading.Lock] = {}
        self._workers: list[threading.Thread] = []
        self._frontier_sentence = 0
        self._frontier_fraction = 0.0
        self._frontier_percent = 0
        self._frontier_char_offset = -1
        self._cmds: list[str] = []  # CLI 下发的命令，前端轮询 state 时取走
        self._last_report_at = 0.0   # 收听统计：上次 report_progress 的墙钟时间

    # ---------------- 对外 ----------------

    def state(self) -> dict:
        with self._lock:
            s = self._session
            cfg = self.settings.get().tts
            buffered = self._buffered_ahead_ms()
            target = self._target_preload_ms()
            book = self._book
            chapter_title = ""
            chapter_count = 0
            sentence_count = 0
            if book and s:
                if 0 <= s.frontier_chunk < len(self._chunks):
                    ch = self._chunks[s.frontier_chunk].chapter_index
                    if 0 <= ch < len(book.chapters):
                        chapter_title = book.chapters[ch].title
                        chapter_count = len(book.chapters)
                        sentence_count = len(book.chapters[ch].sentences)
            return {
                "bookId": self._book_id,
                "bookTitle": book.title if book else "",
                "chapterIndex": self._chunks[s.frontier_chunk].chapter_index if (s and 0 <= s.frontier_chunk < len(self._chunks)) else 0,
                "chapterTitle": chapter_title,
                "chapterCount": chapter_count,
                "sentenceIndex": self._frontier_sentence,
                "sentenceCount": sentence_count,
                "playing": self._playing,
                "prefetching": bool(s and (s.next_fetch <= s.start_chunk or self._planned_buffer_ms(s) < self._target_preload_ms())) and s.next_fetch < len(self._chunks),
                "retrying": self._trouble,
                "error": self._error,
                "bufferedAheadMs": buffered,
                "preloadTargetMs": target,
                "chunkIndex": s.frontier_chunk if s else 0,
                "chunkCount": len(self._chunks),
                "configured": cfg.configured,
                "cacheBytes": self.audio.total_bytes(),
                "archiveOpen": self._archive is not None,
                "cmds": self.take_cmds(),
            }

    def push_cmd(self, name: str) -> None:
        with self._lock:
            self._cmds.append(name)

    def take_cmds(self) -> list[str]:
        with self._lock:
            out = self._cmds
            self._cmds = []
            return out

    def chunk_manifest(self, book_id: str) -> list[ChunkInfo]:
        """某本书全部 chunk 的清单（含缓存 key 与命中状态）。

        缓存命中判定 = 一次 listdir + 只读 .json meta，绝不读 .audio 字节
        （manifest 不需要字节；读字节是 1.4 修复前的主要开销）。
        """
        book = self._ensure_book(book_id)
        cfg = self.settings.get().tts
        cached_meta = self.audio.list_cached(book_id)
        out: list[ChunkInfo] = []
        for i, chunk in enumerate(self._chunks):
            text = chunk.text(book).strip()
            key = self.audio.chunk_key(cfg.base_url, cfg.model, cfg.voice, text)
            meta = cached_meta.get(key)
            if meta is not None:
                content_type = str(meta.get("type", ""))
                # meta 里的精确时长优先；缺失/为 0 时退回字数估算
                duration = int(meta.get("durationMs", 0) or 0) or estimate_chunk_ms(chunk)
                cached = True
            else:
                content_type = ""
                duration = estimate_chunk_ms(chunk) if text else 0
                cached = False
            out.append(ChunkInfo(
                index=i,
                chapter=chunk.chapter_index,
                index_in_chapter=chunk.index_in_chapter,
                start_char=chunk.start_char,
                end_char=chunk.end_char,
                start_sentence=chunk.start_sentence,
                end_sentence=chunk.end_sentence,
                key=key,
                cached=cached,
                duration_ms=duration,
                content_type=content_type,
                has_text=bool(text),
            ))
        return out

    def open_book(self, book_id: str, chapter: int = -1, sentence: int = -1,
                  char_offset: int = -1, auto_play: bool = False) -> dict:
        """打开一本书：加载、切块、从进度/指定位置开始预取。"""
        with self._lock:
            book = self.store.load(book_id)
            if book is None:
                raise ValueError("书籍文件不存在")
            self._book = book
            self._book_id = book_id
            self._rebuild_chunks(book)

            # 起始位置：显式指定 > 保存的进度
            pos = self.store.progress(book_id)
            if chapter < 0:
                chapter = pos.chapter
                sentence = pos.sentence
                if char_offset < 0:
                    char_offset = pos.char_offset
            start_chunk, _frac = self._resolve_start(book, chapter, sentence, char_offset)

            self._stop_session()
            self._epoch += 1
            sess = _Session(epoch=self._epoch, book_id=book_id,
                            start_chunk=start_chunk, frontier_chunk=start_chunk)
            sess.synth_index = start_chunk
            sess.next_fetch = start_chunk
            self._session = sess
            self._error = None
            self._trouble = False
            self._frontier_sentence = sentence
            self._frontier_fraction = 0.0
            self._frontier_percent = book.percent(chapter, sentence)
            self._frontier_char_offset = char_offset
            self._playing = False
            self._ensure_workers()
            return self.state()

    def play(self, chapter: int = -1, sentence: int = -1, char_offset: int = -1) -> dict:
        """开始播放：定位 + 打开归档。浏览器随后自己调度音频。"""
        with self._lock:
            if self._book is None or self._session is None:
                raise ValueError("没有打开的书")
            if chapter >= 0:
                self._move_to(chapter, sentence, char_offset)
            self._playing = True
            self._error = None
            self._last_report_at = time.time()
            self._open_archive()
            return self.state()

    def pause(self) -> dict:
        with self._lock:
            self._playing = False
            self._last_report_at = 0.0
            self._close_archive()
            return self.state()

    def stop(self) -> dict:
        with self._lock:
            self._playing = False
            self._last_report_at = 0.0
            self._close_archive()
            self._stop_session()
            self._session = None
            self._book = None
            self._book_id = None
            self._chunks = []
            return self.state()

    def report_progress(self, chapter: int, sentence: int, fraction: float,
                        char_offset: int, percent: int) -> None:
        """浏览器节流上报（约 3.5s 一次）：保存进度 + 推进 frontier。"""
        with self._lock:
            if self._book is None or self._session is None:
                return
            self._frontier_sentence = sentence
            self._frontier_fraction = fraction
            self._frontier_percent = percent
            self._frontier_char_offset = char_offset
            pos = Position(
                chapter=chapter,
                sentence=sentence,
                fraction=fraction,
                percent=percent,
                char_offset=char_offset,
            )
            self.store.save_progress(self._book_id, pos)
            # 收听统计：按两次上报的墙钟差累计（封顶 15s，防后台挂起后误加）
            now = time.time()
            if self._playing:
                last = self._last_report_at
                if last > 0:
                    delta_ms = int(max(0.0, min(now - last, 15.0)) * 1000)
                    if delta_ms > 0:
                        self.store.add_listen_ms(self._book_id, delta_ms)
                self._last_report_at = now

    def chunk_played(self, chunk_index: int) -> None:
        """浏览器确认「这块开始播了」：append 进归档 + 推进 frontier。"""
        with self._lock:
            if self._session is None or self._book is None:
                return
            self._session.frontier_chunk = max(self._session.frontier_chunk, chunk_index)
            if chunk_index in self._played:
                return
            if self._archive is None:
                return
            chunk = self._chunks[chunk_index] if 0 <= chunk_index < len(self._chunks) else None
            if chunk is None:
                return
            cfg = self.settings.get().tts
            text = chunk.text(self._book).strip()
            if not text:
                self._played.add(chunk_index)
                return
            key = self.audio.chunk_key(cfg.base_url, cfg.model, cfg.voice, text)
            entry = self.audio.get(self._book_id, key)
            if entry is None:
                return
            content_type, data, info = entry
            if not self._archive.compatible(info):
                return
            self._archive.append(content_type, data)
            self._played.add(chunk_index)

    # ---------------- 音频服务 ----------------

    def get_audio(self, book_id: str, key: str) -> tuple[str, bytes] | None:
        """取 chunk 音频：缓存命中直接给；没有则按需合成（同 key 去重）。"""
        entry = self.audio.get(book_id, key)
        if entry:
            return entry[0], entry[1]
        # 按需合成：必须知道这本书的哪块对应这个 key
        with self._lock:
            book = self._book if self._book_id == book_id else self.store.load(book_id)
            if book is None:
                return None
            chunk = self._chunk_by_key(book, key)
            cfg = self.settings.get().tts
        if chunk is None:
            return None
        text = chunk.text(book).strip()
        if not text:
            return None
        lock = self._synth_lock(key)
        with lock:
            entry = self.audio.get(book_id, key)
            if entry:
                return entry[0], entry[1]
            if not cfg.configured:
                return None
            fmt = format_of(cfg.format).request_value
            audio = synthesize(
                base=cfg.base_url, key=cfg.api_key, model=cfg.model, voice=cfg.voice,
                text=text, read_timeout_sec=cfg.timeout_sec, response_format=fmt,
            )
            info = AudioMeta.inspect(audio.content_type, audio.data)
            duration = entry_duration_ms(audio.content_type, len(audio.data), chunk, info.duration_ms)
            self.audio.put(book_id, key, audio.content_type, audio.data, ChunkMeta(
                content_type=audio.content_type,
                duration_ms=duration,
                sample_rate=info.sample_rate,
                channels=info.channels,
                bits=info.bits,
                pcm=info.pcm,
                chapter_index=chunk.chapter_index,
                index_in_chapter=chunk.index_in_chapter,
                start_char=chunk.start_char,
                end_char=chunk.end_char,
            ))
            return audio.content_type, audio.data

    def _synth_lock(self, key: str) -> threading.Lock:
        with self._lock:
            lock = self._synth_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._synth_locks[key] = lock
                if len(self._synth_locks) > 512:
                    self._synth_locks.clear()
                    self._synth_locks[key] = lock
            return lock

    def _chunk_by_key(self, book: Book, key: str) -> SpeechChunk | None:
        cfg = self.settings.get().tts
        chunks = self._chunks if self._book is book and self._chunks else \
            SpeechChunker.build(book, self.settings.get().chunk_max_chars())
        for chunk in chunks:
            text = chunk.text(book).strip()
            if text and self.audio.chunk_key(cfg.base_url, cfg.model, cfg.voice, text) == key:
                return chunk
        return None

    # ---------------- 内部 ----------------

    def _ensure_book(self, book_id: str) -> Book:
        with self._lock:
            if self._book is not None and self._book_id == book_id:
                return self._book
            book = self.store.load(book_id)
            if book is None:
                raise ValueError("书籍文件不存在")
            if self._book_id != book_id:
                # 换书：停掉旧会话
                self._stop_session()
                self._close_archive()
                self._epoch += 1
                self._book = book
                self._book_id = book_id
                self._rebuild_chunks(book)
                sess = _Session(epoch=self._epoch, book_id=book_id, start_chunk=0)
                self._session = sess
                self._ensure_workers()
            return book

    def _rebuild_chunks(self, book: Book) -> None:
        self._chunks = SpeechChunker.build(book, self.settings.get().chunk_max_chars())

    def _resolve_start(self, book: Book, chapter: int, sentence: int,
                       char_offset: int) -> tuple[int, float]:
        """把（章，句，字符偏移）解析成 chunk 下标。"""
        if not self._chunks:
            return 0, 0.0
        chapter = max(0, min(chapter, len(book.chapters) - 1))
        ch = book.chapters[chapter]
        if char_offset >= 0:
            # 字符偏移 → 句 → chunk
            s_idx = ch.sentence_at(char_offset)
            return self._chunk_for_sentence(chapter, s_idx)[0], 0.0
        s_idx = max(0, min(sentence, max(0, len(ch.sentences) - 1)))
        return self._chunk_for_sentence(chapter, s_idx)[0], 0.0

    def _chunk_for_sentence(self, chapter: int, sentence: int) -> tuple[int, float]:
        """句 → (chunk 下标, 块内 fraction)。找不到返回 (-1, 0)。"""
        for i, chunk in enumerate(self._chunks):
            if chunk.chapter_index == chapter and \
                    chunk.start_sentence <= sentence <= chunk.end_sentence:
                if chunk.end_sentence == chunk.start_sentence:
                    return i, 0.0
                frac = (sentence - chunk.start_sentence) / (chunk.end_sentence - chunk.start_sentence)
                return i, frac
        # 句子在块边界外：找最近的块
        best = -1
        for i, chunk in enumerate(self._chunks):
            if chunk.chapter_index == chapter:
                if best < 0 or abs(chunk.start_sentence - sentence) < abs(self._chunks[best].start_sentence - sentence):
                    best = i
        return best, 0.0

    def _move_to(self, chapter: int, sentence: int, char_offset: int) -> None:
        if self._book is None or self._session is None:
            return
        chapter = max(0, min(chapter, len(self._book.chapters) - 1))
        start_chunk, _ = self._resolve_start(self._book, chapter, sentence, char_offset)
        if start_chunk < 0:
            return
        sess = self._session
        with sess.lock:
            sess.frontier_chunk = start_chunk
            # 往前跳：丢弃前面的完成状态；往后跳：从新位置重新攒（缓存命中很快）
            sess.synth_index = start_chunk
            sess.next_fetch = max(sess.next_fetch, start_chunk)
            sess.completed = {i for i in sess.completed if i >= start_chunk}
        self._played = {i for i in self._played if i >= start_chunk}
        # 归档跟位置走：换位置后旧归档作废（Android 也是暂停/切位置即收档）
        self._close_archive()

    def _target_preload_ms(self) -> int:
        minutes = max(1, min(60, self.settings.get().prefetch_minutes))
        return minutes * 60_000

    def _buffered_ahead_ms(self) -> int:
        with self._lock:
            s = self._session
            if s is None:
                return 0
            ms = 0
            with s.lock:
                for i in range(s.synth_index, max(s.next_fetch, s.synth_index)):
                    ms += s.durations.get(i) or self._estimate_at(i)
            return ms

    def _estimate_at(self, idx: int) -> int:
        if 0 <= idx < len(self._chunks):
            return estimate_chunk_ms(self._chunks[idx])
        return 0

    # ---------------- 归档 ----------------

    def _open_archive(self) -> None:
        if self._archive is not None or self._book is None or self._book_id is None:
            return
        # 用当前（或下一块）已缓存 chunk 的格式决定归档类型
        cfg = self.settings.get().tts
        s = self._session
        start = s.frontier_chunk if s else 0
        for i in range(start, min(start + 8, len(self._chunks))):
            chunk = self._chunks[i]
            text = chunk.text(self._book).strip()
            if not text:
                continue
            key = self.audio.chunk_key(cfg.base_url, cfg.model, cfg.voice, text)
            entry = self.audio.get(self._book_id, key)
            if entry:
                content_type, _data, info = entry
                self._archive = self.audio.new_archive(
                    self._book_id, cfg.model, self._book.title, info)
                self._archive_label = self._book.title
                return

    def _close_archive(self) -> None:
        if self._archive is not None:
            self._archive.close()
            self._archive = None
        self._played = set()

    # ---------------- 预取 worker ----------------
    # worker 是长驻线程：没有会话时睡觉，有会话时领任务。
    # 会话切换靠 epoch/session 对象判断，不需要反复起停线程。

    def _ensure_workers(self) -> None:
        alive = [t for t in self._workers if t.is_alive()]
        self._workers = alive
        for _ in range(max(0, PREFETCH_WORKERS - len(alive))):
            t = threading.Thread(target=self._worker, daemon=True, name="abook-prefetch")
            t.start()
            self._workers.append(t)

    def _stop_session(self) -> None:
        with self._lock:
            s = self._session
            if s is not None:
                with s.lock:
                    for c in list(s.cancellers):
                        c.cancel()
            self._session = None

    def _worker(self) -> None:
        while True:
            sess = self._session
            if sess is None:
                time.sleep(0.5)
                continue
            idx = self._next_fetch_index(sess)
            if idx is None:
                time.sleep(1.0)
                continue
            try:
                self._fetch_chunk_with_retry(sess, idx)
            except Exception as e:
                with self._lock:
                    if self._session is sess:
                        self._error = str(e)

    def _next_fetch_index(self, sess: _Session) -> int | None:
        with sess.lock:
            if self._session is not sess:
                return None
            if sess.next_fetch >= len(self._chunks):
                return None
            if sess.next_fetch > sess.start_chunk and self._planned_buffer_ms(sess) >= self._target_preload_ms():
                return None
            idx = sess.next_fetch
            sess.next_fetch = idx + 1
            sess.in_flight.add(idx)
            return idx

    def _planned_buffer_ms(self, sess: _Session) -> int:
        ms = 0
        for i in range(sess.synth_index, sess.next_fetch):
            ms += sess.durations.get(i) or self._estimate_at(i)
        return ms

    def _fetch_chunk_with_retry(self, sess: _Session, idx: int) -> None:
        attempt = 0
        while self._session is sess:
            chunk = self._chunks[idx] if idx < len(self._chunks) else None
            if chunk is None or self._book is None:
                with sess.lock:
                    sess.in_flight.discard(idx)
                    sess.completed.add(idx)
                    self._advance_synth_index(sess)
                return
            canceller = Canceller()
            with sess.lock:
                sess.cancellers.append(canceller)
            try:
                self._fetch_chunk(sess, idx, chunk, canceller)
                with self._lock:
                    if self._trouble and self._session is sess:
                        self._trouble = False
                return
            except TtsError as e:
                if self._session is not sess:
                    return
                if self._is_fatal_error(str(e)):
                    with self._lock:
                        if self._session is sess:
                            self._error = str(e)
                    with sess.lock:
                        sess.in_flight.discard(idx)
                    return
                attempt += 1
                with self._lock:
                    if self._session is sess:
                        self._trouble = True
                backoff = min(RETRY_BACKOFF_BASE_MS * attempt, RETRY_BACKOFF_MAX_MS) / 1000
                time.sleep(backoff)
            except Exception as e:
                if self._session is not sess:
                    return
                attempt += 1
                with self._lock:
                    if self._session is sess:
                        self._trouble = True
                backoff = min(RETRY_BACKOFF_BASE_MS * attempt, RETRY_BACKOFF_MAX_MS) / 1000
                time.sleep(backoff)
            finally:
                with sess.lock:
                    if canceller in sess.cancellers:
                        sess.cancellers.remove(canceller)

    def _fetch_chunk(self, sess: _Session, idx: int, chunk, canceller: Canceller) -> None:
        book = self._book
        if book is None:
            return
        text = chunk.text(book).strip()
        cfg = self.settings.get().tts
        if not text:
            with sess.lock:
                sess.in_flight.discard(idx)
                sess.completed.add(idx)
                sess.durations[idx] = 0
                self._advance_synth_index(sess)
            return
        if not cfg.configured:
            raise TtsError("请先在设置里配置 TTS 服务")
        key = self.audio.chunk_key(cfg.base_url, cfg.model, cfg.voice, text)
        entry = self.audio.get(sess.book_id, key)
        if entry is None:
            if self._session is not sess:
                return
            fmt = format_of(cfg.format).request_value
            audio = synthesize(
                base=cfg.base_url, key=cfg.api_key, model=cfg.model, voice=cfg.voice,
                text=text, read_timeout_sec=cfg.timeout_sec,
                canceller=canceller, response_format=fmt,
            )
            if self._session is not sess:
                return
            info = AudioMeta.inspect(audio.content_type, audio.data)
            duration = entry_duration_ms(audio.content_type, len(audio.data), chunk, info.duration_ms)
            self.audio.put(sess.book_id, key, audio.content_type, audio.data, ChunkMeta(
                content_type=audio.content_type,
                duration_ms=duration,
                sample_rate=info.sample_rate,
                channels=info.channels,
                bits=info.bits,
                pcm=info.pcm,
                chapter_index=chunk.chapter_index,
                index_in_chapter=chunk.index_in_chapter,
                start_char=chunk.start_char,
                end_char=chunk.end_char,
            ))
            entry = (audio.content_type, audio.data, info)
        with sess.lock:
            sess.in_flight.discard(idx)
            sess.completed.add(idx)
            if entry:
                sess.durations[idx] = entry[2].duration_ms or estimate_chunk_ms(chunk)
            self._advance_synth_index(sess)

    def _advance_synth_index(self, sess: _Session) -> None:
        with sess.lock:
            while sess.synth_index in sess.completed:
                sess.completed.discard(sess.synth_index)
                sess.synth_index += 1

    @staticmethod
    def _is_fatal_error(msg: str) -> bool:
        if "请先在设置里配置 TTS 服务" in msg or "TTS Base URL 为空" in msg or "TTS Model 为空" in msg:
            return True
        import re
        m = re.search(r"TTS HTTP (\d{3})", msg)
        if not m:
            return False
        code = int(m.group(1))
        # 408/409/429 可重试；其余 4xx 视为配置/请求错误
        return 400 <= code <= 499 and code not in (408, 409, 429)