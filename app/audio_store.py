"""音频元数据、chunk 缓存与播放归档。

移植自 Android 版 tts/BookAudioStore.kt（AudioMeta + BookAudioStore + SessionArchive）。

目录布局（数据目录 audio/ 下）：
  books/<bookId>/chunks/<hash>.audio   句子块缓存，永不自动删除
  books/<bookId>/audio/<model>/...     每次播放/暂停一个可听的归档文件
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import threading
import time
from dataclasses import dataclass


@dataclass
class AudioInfo:
    content_type: str
    pcm: bool
    sample_rate: int
    channels: int
    bits: int
    duration_ms: int
    data_offset: int
    data_length: int


def _le16(b: bytes, p: int) -> int:
    return (b[p] & 0xFF) | ((b[p + 1] & 0xFF) << 8)


def _le32(b: bytes, p: int) -> int:
    return (b[p] & 0xFF) | ((b[p + 1] & 0xFF) << 8) | ((b[p + 2] & 0xFF) << 16) | ((b[p + 3] & 0xFF) << 24)


class AudioMeta:

    @staticmethod
    def is_pcm(content_type: str) -> bool:
        t = content_type.lower()
        return "pcm" in t or "l16" in t or "wav" in t or "wave" in t

    @staticmethod
    def is_wav(b: bytes) -> bool:
        return len(b) >= 12 and b[:4] == b"RIFF"

    @staticmethod
    def inspect(content_type: str, b: bytes) -> AudioInfo:
        t = content_type.lower()
        if AudioMeta.is_wav(b):
            return AudioMeta._inspect_wav(content_type, b)
        if AudioMeta.is_pcm(content_type):
            m = re.search(r"rate=(\d+)", content_type)
            rate = int(m.group(1)) if m else 24000
            m = re.search(r"channels=(\d+)", content_type)
            channels = max(1, min(2, int(m.group(1)))) if m else 1
            bits = 16
            ms = len(b) * 1000 // (rate * channels * (bits // 8))
            return AudioInfo(content_type, True, rate, channels, bits, ms, 0, len(b))
        if "mpeg" in t or "mp3" in t:
            ms = len(b) * 8 * 1000 // 128_000
        else:
            ms = 0
        return AudioInfo(content_type, False, 0, 1, 16, ms, 0, len(b))

    @staticmethod
    def _inspect_wav(content_type: str, b: bytes) -> AudioInfo:
        rate, channels, bits = 24000, 1, 16
        data_offset, data_length = 44, max(0, len(b) - 44)
        p = 12
        while p + 8 <= len(b):
            chunk_id = b[p:p + 4].decode("ascii", errors="replace")
            size = _le32(b, p + 4)
            body = p + 8
            if chunk_id == "fmt " and body + 16 <= len(b):
                channels = max(1, min(8, _le16(b, body + 2)))
                r = _le32(b, body + 4)
                if 8000 <= r <= 192000:
                    rate = r
                bt = _le16(b, body + 14)
                if 8 <= bt <= 32:
                    bits = bt
            if chunk_id == "data":
                data_offset = body
                data_length = max(0, min(size, len(b) - body))
                break
            step = 8 + size + (size & 1)
            if step <= 0 or p + step <= p:
                break
            p += step
        frame = max(1, channels * (bits // 8))
        ms = data_length * 1000 // (rate * frame)
        return AudioInfo(content_type, True, rate, channels, bits, ms, data_offset, data_length)

    @staticmethod
    def pcm_bytes(content_type: str, b: bytes) -> bytes:
        if not AudioMeta.is_wav(b):
            return b
        info = AudioMeta._inspect_wav(content_type, b)
        end = max(0, min(info.data_offset + info.data_length, len(b)))
        if not (0 <= info.data_offset < end):
            return b
        return b[info.data_offset:end]

    @staticmethod
    def wrap_wav(content_type: str, b: bytes) -> bytes:
        """PCM → 标准 WAV（给浏览器 decodeAudioData 用）。WAV 原样返回。"""
        if AudioMeta.is_wav(b):
            return b
        if not AudioMeta.is_pcm(content_type):
            return b
        # 从 content_type 解析参数
        m = re.search(r"rate=(\d+)", content_type)
        rate = int(m.group(1)) if m else 24000
        m = re.search(r"channels=(\d+)", content_type)
        channels = max(1, min(2, int(m.group(1)))) if m else 1
        bits = 16
        data_len = len(b)
        out = bytearray()
        out += b"RIFF"
        out += struct.pack("<I", 36 + data_len)
        out += b"WAVE"
        out += b"fmt "
        out += struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * channels * (bits // 8),
                           channels * (bits // 8), bits)
        out += b"data"
        out += struct.pack("<I", data_len)
        out += b
        return bytes(out)


def safe_name(s: str) -> str:
    s = (s or "").strip() or "unknown"
    s = re.sub(r"[\\/:*?\"<>|\s]+", "_", s)
    s = s.strip("_.")
    return (s[:60] or "unknown")


@dataclass
class ChunkMeta:
    content_type: str
    duration_ms: int
    sample_rate: int
    channels: int
    bits: int
    pcm: bool
    chapter_index: int
    index_in_chapter: int
    start_char: int
    end_char: int


class BookAudioStore:

    def __init__(self, root: str):
        self.root = root
        self._lock = threading.Lock()
        # total_bytes 缓存：/api/state 每 2s 轮询，不能每次都 os.walk 整棵音频树。
        # TTL 30s + 写操作（put/clear_chunks）失效；/api/storage 用 max_age=0 强制真算。
        self._bytes_cache: int | None = None
        self._bytes_cache_at: float = 0.0
        self._cache_lock = threading.Lock()

    def _invalidate_bytes_cache(self) -> None:
        with self._cache_lock:
            self._bytes_cache = None

    def chunk_key(self, base_url: str, model: str, voice: str, text: str) -> str:
        raw = f"{base_url}|{model}|{voice}|{text}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    def chunk_dir(self, book_id: str) -> str:
        d = os.path.join(self.root, "books", book_id, "chunks")
        os.makedirs(d, exist_ok=True)
        return d

    def get(self, book_id: str, key: str) -> tuple[str, bytes, AudioInfo] | None:
        d = self.chunk_dir(book_id)
        audio_path = os.path.join(d, f"{key}.audio")
        meta_path = os.path.join(d, f"{key}.json")
        if not (os.path.exists(audio_path) and os.path.exists(meta_path)):
            return None
        try:
            with open(audio_path, "rb") as f:
                b = f.read()
            if not b:
                return None
            with open(meta_path, encoding="utf-8") as f:
                o = json.load(f)
            content_type = o.get("type", "audio/pcm;rate=24000;channels=1")
            return content_type, b, AudioMeta.inspect(content_type, b)
        except (OSError, json.JSONDecodeError):
            return None

    def put(self, book_id: str, key: str, content_type: str, b: bytes, chunk: ChunkMeta) -> None:
        if not b:
            return
        d = self.chunk_dir(book_id)
        try:
            with open(os.path.join(d, f"{key}.audio.tmp"), "wb") as f:
                f.write(b)
            meta = {
                "type": content_type,
                "durationMs": chunk.duration_ms,
                "rate": chunk.sample_rate,
                "channels": chunk.channels,
                "bits": chunk.bits,
                "pcm": chunk.pcm,
                "chapter": chunk.chapter_index,
                "index": chunk.index_in_chapter,
                "start": chunk.start_char,
                "end": chunk.end_char,
            }
            with open(os.path.join(d, f"{key}.json.tmp"), "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False)
            os.replace(os.path.join(d, f"{key}.audio.tmp"), os.path.join(d, f"{key}.audio"))
            os.replace(os.path.join(d, f"{key}.json.tmp"), os.path.join(d, f"{key}.json"))
            self._invalidate_bytes_cache()
        except OSError:
            pass

    def list_cached(self, book_id: str) -> dict[str, dict]:
        """一次 listdir 列出本书全部「完整缓存」chunk：key → meta dict。

        只读 .json（小文件），绝不读 .audio（大文件）——chunk_manifest 只需
        cached 标记/时长/类型，不需要音频字节（见 plan.md 1.4）。
        完整 = .audio 与 .json 同时存在（与 get() 的判定一致）。
        """
        d = os.path.join(self.root, "books", book_id, "chunks")
        try:
            names = os.listdir(d)
        except OSError:
            return {}
        audio_keys = {fn[:-6] for fn in names if fn.endswith(".audio")}
        out: dict[str, dict] = {}
        for fn in names:
            if not fn.endswith(".json"):
                continue
            key = fn[:-5]
            if key not in audio_keys:
                continue
            try:
                with open(os.path.join(d, fn), encoding="utf-8") as f:
                    o = json.load(f)
                if isinstance(o, dict):
                    out[key] = o
            except (OSError, json.JSONDecodeError):
                pass
        return out

    def total_bytes(self, max_age: float = 30.0) -> int:
        """音频目录总字节数。默认 30s 缓存（state 轮询用）；max_age=0 强制重算（storage 页用）。"""
        with self._cache_lock:
            if (self._bytes_cache is not None
                    and max_age >= 0
                    and (time.monotonic() - self._bytes_cache_at) < max_age):
                return self._bytes_cache
        total = 0
        for dirpath, _dirnames, filenames in os.walk(self.root):
            for fn in filenames:
                try:
                    total += os.path.getsize(os.path.join(dirpath, fn))
                except OSError:
                    pass
        with self._cache_lock:
            self._bytes_cache = total
            self._bytes_cache_at = time.monotonic()
        return total

    def clear_chunks(self, book_id: str | None = None) -> int:
        """清空 chunk 缓存（不动归档）。返回删除的字节数。"""
        removed = 0
        bases = [os.path.join(self.root, "books", book_id)] if book_id else \
            [os.path.join(self.root, "books", d) for d in os.listdir(os.path.join(self.root, "books"))
             if os.path.isdir(os.path.join(self.root, "books", d))] if os.path.isdir(os.path.join(self.root, "books")) else []
        for base in bases:
            cdir = os.path.join(base, "chunks")
            if not os.path.isdir(cdir):
                continue
            for fn in os.listdir(cdir):
                p = os.path.join(cdir, fn)
                try:
                    removed += os.path.getsize(p)
                    os.remove(p)
                except OSError:
                    pass
        self._invalidate_bytes_cache()
        return removed

    def archive_dir(self, book_id: str, model: str) -> str:
        d = os.path.join(self.root, "books", book_id, "audio", safe_name(model))
        os.makedirs(d, exist_ok=True)
        return d

    def list_archives(self, book_id: str) -> list[dict]:
        out = []
        base = os.path.join(self.root, "books", book_id, "audio")
        if not os.path.isdir(base):
            return out
        for model_dir in sorted(os.listdir(base)):
            mdir = os.path.join(base, model_dir)
            if not os.path.isdir(mdir):
                continue
            for fn in sorted(os.listdir(mdir), reverse=True):
                p = os.path.join(mdir, fn)
                if os.path.isfile(p):
                    st = os.stat(p)
                    out.append({
                        "model": model_dir,
                        "name": fn,
                        "size": st.st_size,
                        "mtime": int(st.st_mtime * 1000),
                    })
        return out

    def archive_path(self, book_id: str, name: str) -> str | None:
        name = os.path.basename(name or "")
        if not name or name in (".", ".."):
            return None
        base = os.path.join(self.root, "books", book_id, "audio")
        if not os.path.isdir(base):
            return None
        for model_dir in os.listdir(base):
            p = os.path.join(base, model_dir, name)
            if os.path.isfile(p):
                return p
        return None

    def delete_archive(self, book_id: str, name: str) -> bool:
        """删除单个归档文件（只接受 basename，限制在本书 audio/ 一层 model 目录内）。"""
        path = self.archive_path(book_id, name)
        if path is None:
            return False
        try:
            os.remove(path)
        except OSError:
            return False
        try:
            parent = os.path.dirname(path)
            if not os.listdir(parent):
                os.rmdir(parent)
        except OSError:
            pass
        self._invalidate_bytes_cache()
        return True

    def new_archive(self, book_id: str, model: str, label: str, info: AudioInfo) -> "SessionArchive":
        d = self.archive_dir(book_id, model)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        prefix = safe_name(label)[:40] or "audiobook"
        ct = info.content_type.lower()
        if info.pcm:
            ext = "wav"
        elif "mpeg" in ct or "mp3" in ct:
            ext = "mp3"
        elif "aac" in ct or "mp4" in ct:
            ext = "m4a"
        else:
            ext = "bin"
        f = os.path.join(d, f"{prefix}-session-{stamp}.{ext}")
        n = 2
        while os.path.exists(f):
            f = os.path.join(d, f"{prefix}-session-{stamp}-{n}.{ext}")
            n += 1
        return SessionArchive(f, info, info.pcm)


class SessionArchive:
    """一次播放/暂停周期对应一个归档文件。

    PCM/WAV 写标准 WAV 头并 append 数据；压缩格式直接 append 字节。
    """

    def __init__(self, path: str, info: AudioInfo, wav: bool):
        self.path = path
        self.info = info
        self.wav = wav
        self._data_bytes = 0
        self._closed = False
        self._lock = threading.Lock()
        if wav:
            with open(path, "wb") as f:
                pass
            self._write_header()

    def compatible(self, entry_info: AudioInfo) -> bool:
        if self.wav != entry_info.pcm:
            return False
        if not self.wav:
            return True
        return (entry_info.sample_rate == self.info.sample_rate
                and entry_info.channels == self.info.channels
                and entry_info.bits == self.info.bits)

    def append(self, content_type: str, b: bytes) -> None:
        with self._lock:
            if self._closed or not b:
                return
            if self.wav:
                pcm = AudioMeta.pcm_bytes(content_type, b)
                with open(self.path, "ab") as f:
                    f.seek(0, os.SEEK_END)
                    f.write(pcm)
                self._data_bytes += len(pcm)
                self._write_header()
            else:
                with open(self.path, "ab") as f:
                    f.write(b)
                self._data_bytes += len(b)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self.wav:
                self._write_header()

    def _write_header(self) -> None:
        try:
            with open(self.path, "r+b") as f:
                f.seek(0)
                byte_rate = self.info.sample_rate * self.info.channels * (self.info.bits // 8)
                block_align = self.info.channels * (self.info.bits // 8)
                f.write(b"RIFF")
                f.write(struct.pack("<I", 36 + self._data_bytes))
                f.write(b"WAVE")
                f.write(b"fmt ")
                f.write(struct.pack("<IHHIIHH", 16, 1, self.info.channels,
                                    self.info.sample_rate, byte_rate, block_align, self.info.bits))
                f.write(b"data")
                f.write(struct.pack("<I", self._data_bytes))
        except OSError:
            pass