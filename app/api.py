"""FastAPI 路由：书库 / 阅读 / 播放控制 / TTS 配置 / 存储管理。"""

from __future__ import annotations

import json
import os
import tempfile
import threading

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .audio_store import AudioMeta, BookAudioStore
from .models import Position
from .reading import ReadingService
from .settings import (CHUNK_PRESETS, THEMES, TTS_FORMATS, AppSettings,
                       SettingsStore, TtsProfile, data_dir)
from .store import BookStore, DuplicateBookError, StoreError, _is_svg_cover
from .tts import TtsError, list_models, synthesize

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")

_store: BookStore | None = None
_settings: SettingsStore | None = None
_audio: BookAudioStore | None = None
_reading: ReadingService | None = None
# RLock：get_reading() 持锁时会调 get_store()/get_settings()/get_audio()（同一把锁）
_init_lock = threading.RLock()


def get_store() -> BookStore:
    global _store
    with _init_lock:
        if _store is None:
            _store = BookStore()
        return _store


def get_settings() -> SettingsStore:
    global _settings
    with _init_lock:
        if _settings is None:
            _settings = SettingsStore()
        return _settings


def get_audio() -> BookAudioStore:
    global _audio
    with _init_lock:
        if _audio is None:
            _audio = BookAudioStore(os.path.join(data_dir(), "audio"))
        return _audio


def get_reading() -> ReadingService:
    global _reading
    with _init_lock:
        if _reading is None:
            _reading = ReadingService(get_store(), get_settings(), get_audio())
        return _reading


def _int_field(body: dict, key: str, default: int = -1) -> int:
    """宽容解析整数字段：缺失 / null / 非法值一律回退默认值（防客户端传 NaN→null）。"""
    v = body.get(key)
    if v is None:
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _float_field(body: dict, key: str, default: float = 0.0) -> float:
    v = body.get(key)
    if v is None:
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def create_app() -> FastAPI:
    app = FastAPI(title="听书 · AudioBook Web")
    register_routes(app)
    return app


def register_routes(app: FastAPI) -> None:

    # ---------------- 书库 ----------------

    @app.get("/api/library")
    def library():
        return [i.to_json() for i in get_store().library()]

    @app.post("/api/import")
    async def import_book(file: UploadFile):
        name = file.filename or "book"
        suffix = os.path.splitext(name)[1] or ".bin"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = tmp.name
            while chunk := await file.read(1 << 20):
                tmp.write(chunk)
        try:
            # 解析是同步 CPU/IO 密集操作（大 PDF/EPUB 可达数十秒），
            # 必须丢进线程池，否则阻塞 event loop 令所有请求（轮询/播放控制）卡死。
            book = await run_in_threadpool(
                get_store().import_file, tmp_path, name, file.content_type or "")
        except DuplicateBookError as e:
            # 相同源文件已导入：返回已有书籍 + duplicate 标记，前端提示并跳过
            info = e.book.to_json()
            info["duplicate"] = True
            return info
        except StoreError as e:
            raise HTTPException(400, str(e))
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        # 打开并预取，跟手机 App「导入后即可听」一致（同样放线程池）
        try:
            await run_in_threadpool(get_reading().open_book, book.id)
        except Exception:
            pass
        return book.to_info().to_json()

    @app.delete("/api/book/{book_id}")
    def delete_book(book_id: str):
        r = get_reading()
        if r.state().get("bookId") == book_id:
            r.stop()
        get_store().delete(book_id)
        return {"ok": True}

    @app.get("/api/book/{book_id}")
    def get_book(book_id: str):
        book = get_store().load(book_id)
        if book is None:
            raise HTTPException(404, "书籍不存在")
        return book.to_json()

    @app.patch("/api/book/{book_id}")
    def patch_book(book_id: str, body: dict):
        title = body.get("title")
        author = body.get("author")
        if title is not None and not isinstance(title, str):
            raise HTTPException(400, "title 必须是字符串")
        if author is not None and not isinstance(author, str):
            raise HTTPException(400, "author 必须是字符串")
        book = get_store().update_meta(book_id, title, author)
        if book is None:
            raise HTTPException(404, "书籍不存在")
        return book.to_info().to_json()

    @app.post("/api/book/{book_id}/reparse")
    async def reparse_book(book_id: str):
        # 解析是同步 CPU/IO 密集操作，丢线程池（同 /api/import）
        r = get_reading()
        if r.state().get("bookId") == book_id:
            r.stop()
        try:
            book = await run_in_threadpool(get_store().reparse, book_id)
        except StoreError as e:
            msg = str(e)
            raise HTTPException(404 if msg == "书籍不存在" else 400, msg)
        return book.to_info().to_json()

    @app.get("/api/book/{book_id}/cover")
    def get_cover(book_id: str):
        path = get_store().cover_file(book_id)
        if path is None:
            raise HTTPException(404)
        media = "image/svg+xml" if _is_svg_cover(path) else "image/jpeg"
        return FileResponse(path, media_type=media)

    @app.get("/api/book/{book_id}/chunks")
    def get_chunks(book_id: str):
        try:
            return [c.to_json() for c in get_reading().chunk_manifest(book_id)]
        except ValueError as e:
            raise HTTPException(404, str(e))

    # ---------------- 进度 / 书签 ----------------

    @app.get("/api/progress")
    def all_progress():
        """批量进度：一次返回 {bookId: Position}，书架渲染不再 N+1 请求。"""
        return {bid: p.to_json() for bid, p in get_store().all_progress().items()}

    @app.get("/api/progress/{book_id}")
    def get_progress(book_id: str):
        return get_store().progress(book_id).to_json()

    @app.put("/api/progress/{book_id}")
    def put_progress(book_id: str, pos: dict):
        get_store().save_progress(book_id, Position.from_json(pos))
        return {"ok": True}

    @app.get("/api/bookmarks")
    def list_bookmarks(bookId: str | None = None):
        return [b.to_json() for b in get_store().bookmarks(bookId)]

    @app.post("/api/bookmarks")
    def add_bookmark(body: dict):
        book_id = body.get("bookId") or ""
        if not isinstance(book_id, str) or get_store().load(book_id) is None:
            raise HTTPException(404, "书籍不存在")
        b = get_store().add_bookmark(
            book_id, _int_field(body, "chapter", 0),
            _int_field(body, "sentence", 0), str(body.get("chapterTitle") or ""),
            str(body.get("note") or ""),
        )
        return b.to_json()

    @app.delete("/api/bookmark/{bookmark_id}")
    def delete_bookmark(bookmark_id: str):
        get_store().delete_bookmark(bookmark_id)
        return {"ok": True}

    # ---------------- 播放控制 ----------------

    @app.post("/api/cmd")
    def push_cmd(body: dict):
        """CLI/快捷键下发的命令；前端轮询 /api/state 时取走执行。"""
        name = str(body.get("cmd", "")).strip()
        allowed = {"play", "pause", "toggle", "stop", "next", "prev", "nextch", "prevch"}
        if name not in allowed:
            raise HTTPException(400, f"未知命令: {name}")
        get_reading().push_cmd(name)
        return {"ok": True}

    @app.post("/api/import-path")
    def import_path(body: dict):
        """按服务器本地路径导入（abook CLI 用）。"""
        path = body.get("path", "")
        if not path or not os.path.isfile(path):
            raise HTTPException(400, "文件不存在")
        try:
            book = get_store().import_file(path, os.path.basename(path), "")
        except DuplicateBookError as e:
            info = e.book.to_json()
            info["duplicate"] = True
            return info
        except StoreError as e:
            raise HTTPException(400, str(e))
        try:
            get_reading().open_book(book.id)
        except Exception:
            pass
        return book.to_info().to_json()

    @app.get("/api/state")
    def state():
        return get_reading().state()

    @app.post("/api/open")
    def open_book(body: dict):
        book_id = body.get("bookId")
        if not book_id:
            raise HTTPException(400, "缺少 bookId")
        try:
            return get_reading().open_book(
                book_id,
                chapter=_int_field(body, "chapter"),
                sentence=_int_field(body, "sentence"),
                char_offset=_int_field(body, "charOffset"),
            )
        except ValueError as e:
            raise HTTPException(404, str(e))

    @app.post("/api/play")
    def play(body: dict):
        try:
            return get_reading().play(
                chapter=_int_field(body, "chapter"),
                sentence=_int_field(body, "sentence"),
                char_offset=_int_field(body, "charOffset"),
            )
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/pause")
    def pause():
        return get_reading().pause()

    @app.post("/api/stop")
    def stop():
        return get_reading().stop()

    @app.post("/api/report")
    def report(body: dict):
        """浏览器节流上报进度 + 当前播放的 chunk。"""
        r = get_reading()
        if body.get("chunkIndex") is not None:
            r.chunk_played(_int_field(body, "chunkIndex", 0))
        if "chapter" in body:
            r.report_progress(
                _int_field(body, "chapter", 0), _int_field(body, "sentence", 0),
                _float_field(body, "fraction", 0.0), _int_field(body, "charOffset", -1),
                _int_field(body, "percent", 0),
            )
        return r.state()

    @app.get("/api/audio/{book_id}/{key}")
    def audio_chunk(book_id: str, key: str):
        if not key or not all(c in "0123456789abcdef" for c in key.lower()):
            raise HTTPException(400, "非法 key")
        result = get_reading().get_audio(book_id, key)
        if result is None:
            raise HTTPException(404, "音频尚未合成")
        content_type, data = result
        if AudioMeta.is_wav(data):
            return Response(content=data, media_type="audio/wav")
        if AudioMeta.is_pcm(content_type):
            wav = AudioMeta.wrap_wav(content_type, data)
            return Response(content=wav, media_type="audio/wav")
        if "mpeg" in content_type or "mp3" in content_type:
            return Response(content=data, media_type="audio/mpeg")
        if "ogg" in content_type or "opus" in content_type:
            return Response(content=data, media_type="audio/ogg")
        if "flac" in content_type:
            return Response(content=data, media_type="audio/flac")
        return Response(content=data, media_type=content_type or "application/octet-stream")

    # ---------------- 设置 ----------------

    @app.get("/api/settings")
    def get_settings_route():
        return get_settings().get().to_public_json()

    @app.put("/api/settings")
    def put_settings(patch: dict):
        s = get_settings().update(patch)
        return s.to_public_json()

    @app.get("/api/meta")
    def meta():
        """前端渲染设置页用的枚举。"""
        return {
            "themes": [t.to_json() for t in THEMES],
            "chunkPresets": [{"id": p.id, "label": p.label, "chars": p.chars} for p in CHUNK_PRESETS],
            "formats": [{"id": f.id, "label": f.label, "value": f.request_value} for f in TTS_FORMATS],
            "defaults": {"base": "http://192.168.10.2:3000/v1", "model": "kokoro-tts", "voice": "zf_043"},
        }

    # ---------------- Profile ----------------

    @app.get("/api/profiles")
    def list_profiles():
        s = get_settings().get()
        return {"profiles": [p.to_public_json() for p in s.profiles], "active": s.active_profile}

    @app.post("/api/profiles")
    def add_profile(body: dict):
        st = get_settings()
        s = st.get()
        s.profiles.append(TtsProfile.from_json(body))
        st.save(s)
        return {"profiles": [p.to_public_json() for p in s.profiles], "active": s.active_profile}

    @app.put("/api/profiles/{idx}")
    def update_profile(idx: int, body: dict):
        st = get_settings()
        s = st.get()
        if not (0 <= idx < len(s.profiles)):
            raise HTTPException(404)
        # 前端拿不到 key（公开 JSON），key 字段缺失/为空时保留原值
        body = dict(body)
        if "key" not in body or not body["key"]:
            body["key"] = s.profiles[idx].api_key
        s.profiles[idx] = TtsProfile.from_json(body)
        st.save(s)
        return {"profiles": [p.to_public_json() for p in s.profiles], "active": s.active_profile}

    @app.delete("/api/profiles/{idx}")
    def delete_profile(idx: int):
        st = get_settings()
        s = st.get()
        if not (0 <= idx < len(s.profiles)) or len(s.profiles) <= 1:
            raise HTTPException(400, "至少保留一个 Profile")
        s.profiles.pop(idx)
        s.active_profile = max(0, min(s.active_profile, len(s.profiles) - 1))
        st.save(s)
        return {"profiles": [p.to_public_json() for p in s.profiles], "active": s.active_profile}

    @app.post("/api/profiles/{idx}/activate")
    def activate_profile(idx: int):
        st = get_settings()
        s = st.get()
        if not (0 <= idx < len(s.profiles)):
            raise HTTPException(404)
        s.active_profile = idx
        p = s.profiles[idx]
        s.tts.base_url = p.base_url
        s.tts.api_key = p.api_key
        s.tts.model = p.model
        s.tts.voice = p.voice
        st.save(s)
        return s.to_public_json()

    # ---------------- TTS 工具 ----------------

    @app.get("/api/models")
    def models():
        s = get_settings().get().tts
        try:
            ids = list_models(s.base_url, s.api_key)
        except TtsError as e:
            raise HTTPException(400, str(e))
        return {"models": ids}

    @app.post("/api/tts/test")
    def tts_test(body: dict):
        s = get_settings().get().tts
        text = (body.get("text") or "你好，这是一段测试。").strip()
        if not s.configured:
            raise HTTPException(400, "请先配置 TTS 服务")
        try:
            audio = synthesize(
                base=s.base_url, key=s.api_key, model=s.model, voice=s.voice,
                text=text, read_timeout_sec=s.timeout_sec,
                response_format="" if s.format == "auto" else s.format,
            )
        except TtsError as e:
            raise HTTPException(502, str(e))
        data = audio.data
        if AudioMeta.is_pcm(audio.content_type) and not AudioMeta.is_wav(data):
            data = AudioMeta.wrap_wav(audio.content_type, data)
            media = "audio/wav"
        elif AudioMeta.is_wav(data):
            media = "audio/wav"
        else:
            media = audio.content_type or "application/octet-stream"
        return Response(content=data, media_type=media,
                        headers={"X-Audio-Bytes": str(len(data))})

    # ---------------- 存储 ----------------

    @app.get("/api/stats")
    def stats():
        return get_store().listen_stats()

    @app.get("/api/storage")
    def storage():
        return {"bytes": get_audio().total_bytes(max_age=0), "path": get_audio().root}

    @app.post("/api/storage/clear")
    def storage_clear(body: dict):
        scope = body.get("scope", "chunks")
        book_id = body.get("bookId")
        removed = get_audio().clear_chunks(book_id if scope == "book" else None)
        return {"ok": True, "removedBytes": removed}

    @app.get("/api/archives/{book_id}")
    def archives(book_id: str):
        return get_audio().list_archives(book_id)

    @app.get("/api/archives/{book_id}/file")
    def archive_file(book_id: str, name: str, inline: int = 0):
        path = get_audio().archive_path(book_id, os.path.basename(name))
        if path is None:
            raise HTTPException(404)
        if inline:
            # 内联播放用：不设 attachment，媒体类型按后缀推断
            return FileResponse(path)
        return FileResponse(path, filename=name)

    @app.delete("/api/archives/{book_id}/file")
    def archive_delete(book_id: str, name: str):
        if not get_audio().delete_archive(book_id, name):
            raise HTTPException(404)
        return {"ok": True}

    # ---------------- 静态前端 ----------------

    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")