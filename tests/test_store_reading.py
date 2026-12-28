"""store + reading：导入、进度、书签、朗读会话。"""

import os

import pytest

from app.models import Position
from app.reading import ReadingService, estimate_chunk_ms
from app.store import BookStore, StoreError


TXT = "第一章 开始\n\n第一段。第二句。\n\n第二章 结束\n\n最后一段。"


@pytest.fixture()
def book(store):
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write(TXT)
        p = f.name
    b = store.import_file(p, "测试.txt", "text/plain")
    os.remove(p)
    return b


class TestStore:

    def test_import_and_library(self, store, book):
        lib = store.library()
        assert len(lib) == 1
        assert lib[0].id == book.id
        assert lib[0].chapter_count == 2

    def test_load_roundtrip(self, store, book):
        loaded = store.load(book.id)
        assert loaded is not None
        assert loaded.title == book.title
        assert len(loaded.chapters) == len(book.chapters)

    def test_txt_generates_svg_cover_and_updates_on_rename(self, store, book):
        assert book.cover_path and os.path.exists(book.cover_path)
        data = open(book.cover_path, "rb").read().decode("utf-8")
        assert data.startswith("<svg")
        assert "测试" in data
        store.update_meta(book.id, title="新封面名", author="作者乙")
        data2 = open(book.cover_path, "rb").read().decode("utf-8")
        assert "新封面名" in data2 and "作者乙" in data2

    def test_duplicate_import_detected_by_hash(self, store):
        import tempfile
        from app.store import DuplicateBookError

        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            f.write(TXT)
            p = f.name
        try:
            b1 = store.import_file(p, "书.txt", "text/plain")
            assert b1.source_hash
            with pytest.raises(DuplicateBookError) as ei:
                store.import_file(p, "书副本.txt", "text/plain")
            assert ei.value.book.id == b1.id
            assert "已存在" in str(ei.value)
            # 重新解析后 source_hash 保留
            b2 = store.reparse(b1.id)
            assert b2.source_hash == b1.source_hash
        finally:
            os.remove(p)

    def test_migrates_legacy_chapter_offsets(self, data_dir):
        from app.models import Book, Chapter, Sentence

        store = BookStore()
        legacy = Book(
            id="legacy-book", title="旧书", author="", format="txt",
            source_name="旧书.txt", cover_path=None, added_at=1,
            chapters=[Chapter("第一章", "第一段。\n\n\n\n第二段。", [
                Sentence("第一段。", 0, 4),
                Sentence("第二段。", 6, 10),
            ])],
        )
        store.save(legacy)
        # 重新打开：启动时自动迁移旧偏移
        store2 = BookStore()
        fixed = store2.load("legacy-book")
        assert fixed is not None
        assert fixed.chapters[0].text == "第一段。\n\n第二段。"
        for s in fixed.chapters[0].sentences:
            assert fixed.chapters[0].text[s.start:s.end] == s.text

    def test_empty_file_rejected(self, store):
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("")
            p = f.name
        with pytest.raises(StoreError):
            store.import_file(p, "empty.txt", "text/plain")
        os.remove(p)

    def test_progress(self, store, book):
        store.save_progress(book.id, Position(chapter=1, sentence=0, percent=50, char_offset=3))
        pos = store.progress(book.id)
        assert pos.chapter == 1 and pos.percent == 50 and pos.char_offset == 3

    def test_all_progress_batch(self, store, book):
        # 无进度文件时返回空 dict
        assert store.all_progress() == {}
        store.save_progress(book.id, Position(chapter=1, sentence=2, percent=40, char_offset=9))
        all_p = store.all_progress()
        assert book.id in all_p
        assert all_p[book.id].chapter == 1 and all_p[book.id].sentence == 2

    def test_library_reads_progress_file_once(self, store, book, monkeypatch):
        """library() 排序只读一次 progress.json，不逐本重读（plan.md 1.6）。"""
        import tempfile

        # 再多导入 3 本，制造多本书场景
        paths = []
        for i in range(3):
            with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
                f.write(f"第一章 书{i}\n\n第{i}段。")
                paths.append(f.name)
            store.import_file(paths[-1], f"book{i}.txt", "text/plain")
        for p in paths:
            os.remove(p)
        store.save_progress(book.id, Position(chapter=0, sentence=1, percent=10))

        calls: list[str] = []
        real_read = store._read_json

        def counting(path):
            calls.append(path)
            return real_read(path)

        monkeypatch.setattr(store, "_read_json", counting)
        store.library()
        n = sum(1 for p in calls if p == store.progress_file)
        assert n == 1

    def test_progress_cache_invalidated_on_write(self, store, book):
        """save_progress 后缓存必须失效（mtime 粒度可能不够细）。"""
        store.progress(book.id)  # 填缓存（空）
        assert store.progress(book.id).percent == 0
        store.save_progress(book.id, Position(chapter=2, sentence=3, percent=77))
        pos = store.progress(book.id)
        assert pos.chapter == 2 and pos.percent == 77
        # 再读一次仍命中缓存且值正确
        assert store.progress(book.id).percent == 77

    def test_update_meta(self, store, book):
        got = store.update_meta(book.id, title="  新书名 ", author="新作者")
        assert got is not None
        assert got.title == "新书名" and got.author == "新作者"
        loaded = store.load(book.id)
        assert loaded.title == "新书名" and loaded.author == "新作者"
        assert store.library()[0].title == "新书名"
        # 空标题不覆盖；书不存在返回 None
        got2 = store.update_meta(book.id, title="  ", author="")
        assert got2.title == "新书名" and got2.author == ""
        assert store.update_meta("nope", title="x") is None

    def test_reparse_preserves_meta_progress_bookmarks(self, store, book):
        store.save_progress(book.id, Position(chapter=1, sentence=0, percent=60))
        store.add_bookmark(book.id, 0, 1, "第一章 开始", "笔记")
        store.update_meta(book.id, title="我的书", author="作者甲")
        # 修改 sources 里的原始文件（追加新章节），再重新解析
        src = store.source_file(book.id)
        assert src
        with open(src, "a", encoding="utf-8") as f:
            f.write("\n\n第三章 新章\n\n重新解析后多出来的内容。")
        new_book = store.reparse(book.id)
        assert new_book.id == book.id
        assert new_book.title == "我的书"
        assert new_book.author == "作者甲"
        assert len(new_book.chapters) == 3
        loaded = store.load(book.id)
        assert len(loaded.chapters) == 3
        assert store.progress(book.id).chapter == 1
        assert store.progress(book.id).percent == 60
        assert len(store.bookmarks(book.id)) == 1
        assert store.library()[0].title == "我的书"

    def test_reparse_missing_source(self, store, book):
        src = store.source_file(book.id)
        os.remove(src)
        with pytest.raises(StoreError):
            store.reparse(book.id)
        with pytest.raises(StoreError):
            store.reparse("no-such-book")

    def test_bookmarks(self, store, book):
        b = store.add_bookmark(book.id, 0, 1, "第一章 开始", "备注")
        assert len(store.bookmarks(book.id)) == 1
        store.delete_bookmark(b.id)
        assert len(store.bookmarks(book.id)) == 0

    def test_delete(self, store, book):
        store.add_bookmark(book.id, 0, 0, "t", "")
        store.save_progress(book.id, Position())
        store.delete(book.id)
        assert store.load(book.id) is None
        assert store.library() == []
        assert store.bookmarks(book.id) == []


class TestReading:

    def _service(self, store, settings, audio):
        s = settings.get()
        s.tts.base_url = "http://127.0.0.1:9/v1"  # 不可达端口：测试不打真实网络
        settings.save(s)
        return ReadingService(store, settings, audio)

    def test_listen_stats_accumulates(self, store, settings, audio, book):
        rs = self._service(store, settings, audio)
        try:
            rs.open_book(book.id)
            rs.play()
            rs._last_report_at -= 4.0  # 模拟 4 秒前的一次播放起点
            rs.report_progress(0, 0, 0.5, 0, 10)
            st = store.listen_stats()
            assert 3000 <= st["todayMs"] <= 5000
            assert st["books"][book.id] == st["todayMs"]
            # 暂停后不再累计
            rs.pause()
            before = store.listen_stats()["todayMs"]
            rs.report_progress(0, 0, 0.5, 0, 10)
            assert store.listen_stats()["todayMs"] == before
        finally:
            rs.stop()

    def test_open_and_state(self, store, settings, audio, book):
        rs = self._service(store, settings, audio)
        st = rs.open_book(book.id)
        assert st["bookId"] == book.id
        assert st["chunkCount"] >= 2
        assert st["chapterIndex"] == 0

    def test_play_pause(self, store, settings, audio, book):
        rs = self._service(store, settings, audio)
        rs.open_book(book.id)
        st = rs.play(chapter=0, sentence=0)
        assert st["playing"] is True
        st = rs.pause()
        assert st["playing"] is False

    def test_report_progress_persists(self, store, settings, audio, book):
        rs = self._service(store, settings, audio)
        rs.open_book(book.id)
        rs.report_progress(0, 1, 0.5, 12, 25)
        pos = store.progress(book.id)
        assert pos.chapter == 0 and pos.sentence == 1 and pos.char_offset == 12

    def test_chunk_played_dedupes(self, store, settings, audio, book):
        rs = self._service(store, settings, audio)
        rs.open_book(book.id)
        rs.play(chapter=0, sentence=0)
        # 没有缓存音频时 chunk_played 不应崩
        rs.chunk_played(0)
        rs.chunk_played(0)
        rs.pause()

    def test_manifest_keys(self, store, settings, audio, book):
        rs = self._service(store, settings, audio)
        manifest = rs.chunk_manifest(book.id)
        assert len(manifest) >= 2
        assert all(len(c.key) == 40 for c in manifest)
        # 同文本 → 同 key
        keys = [c.key for c in manifest]
        assert len(set(keys)) == len(keys)

    def test_manifest_uses_cached_meta(self, store, settings, audio, book):
        """chunk_manifest 命中缓存时用 meta 的精确时长，不读音频字节（plan.md 1.4）。"""
        from app.audio_store import ChunkMeta

        rs = self._service(store, settings, audio)
        cfg = settings.get().tts
        m0 = rs.chunk_manifest(book.id)  # 触发建块
        assert all(c.cached is False for c in m0)
        chunk = rs._chunks[0]
        text = chunk.text(book).strip()
        assert text
        key = audio.chunk_key(cfg.base_url, cfg.model, cfg.voice, text)
        data = b"\x00\x80" * 2400  # 0.05s pcm
        audio.put(book.id, key, "audio/pcm;rate=24000;channels=1", data, ChunkMeta(
            content_type="audio/pcm;rate=24000;channels=1", duration_ms=777,
            sample_rate=24000, channels=1, bits=16, pcm=True,
            chapter_index=chunk.chapter_index, index_in_chapter=chunk.index_in_chapter,
            start_char=chunk.start_char, end_char=chunk.end_char))
        m1 = rs.chunk_manifest(book.id)[0]
        assert m1.cached is True
        assert m1.duration_ms == 777  # meta 精确时长优先于字数估算
        assert m1.content_type == "audio/pcm;rate=24000;channels=1"

    def test_open_missing_book(self, store, settings, audio):
        rs = self._service(store, settings, audio)
        with pytest.raises(ValueError):
            rs.open_book("nope")

    def test_estimate(self):
        assert estimate_chunk_ms.__module__ == "app.reading"
        from app.models import SpeechChunk

        c = SpeechChunk(0, 0, 0, 80, 0, 2)
        assert estimate_chunk_ms(c) == 80 * 90