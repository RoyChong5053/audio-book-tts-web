"""audio_store：chunk 缓存 / WAV 包装 / 归档。"""

import os
import struct

from app.audio_store import AudioMeta, BookAudioStore, ChunkMeta, safe_name


def pcm(seconds=0.1, rate=24000):
    return b"\x00\x80" * int(rate * seconds)


def chunk_meta(**kw):
    base = dict(content_type="audio/pcm;rate=24000;channels=1", duration_ms=100,
                sample_rate=24000, channels=1, bits=16, pcm=True,
                chapter_index=0, index_in_chapter=0, start_char=0, end_char=10)
    base.update(kw)
    return ChunkMeta(**base)


class TestAudioMeta:

    def test_inspect_pcm(self):
        info = AudioMeta.inspect("audio/pcm;rate=24000;channels=1", pcm(0.1))
        assert info.pcm and info.sample_rate == 24000
        assert abs(info.duration_ms - 100) <= 1

    def test_wrap_wav_roundtrip(self):
        data = pcm(0.05)
        wav = AudioMeta.wrap_wav("audio/pcm;rate=24000;channels=1", data)
        assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
        assert len(wav) == 44 + len(data)
        info = AudioMeta.inspect("audio/wav", wav)
        assert info.sample_rate == 24000 and info.pcm
        assert AudioMeta.pcm_bytes("audio/wav", wav) == data

    def test_wrap_wav_passes_through_wav(self):
        wav = AudioMeta.wrap_wav("audio/wav", b"RIFF....WAVE")
        assert wav == b"RIFF....WAVE"

    def test_wrap_wav_passes_through_mp3(self):
        mp3 = b"\xff\xfb\x90\x00" + b"x" * 100
        assert AudioMeta.wrap_wav("audio/mpeg", mp3) == mp3


class TestChunkCache:

    def test_key_stability(self):
        a = BookAudioStore("/tmp/unused")
        k1 = a.chunk_key("http://x/v1", "m", "v", "文本")
        k2 = a.chunk_key("http://x/v1", "m", "v", "文本")
        k3 = a.chunk_key("http://x/v1", "m", "v", "文本2")
        assert k1 == k2 and k1 != k3
        assert len(k1) == 40

    def test_put_get_roundtrip(self, audio):
        data = pcm()
        audio.put("bid", "k" * 40, "audio/pcm;rate=24000;channels=1", data, chunk_meta())
        got = audio.get("bid", "k" * 40)
        assert got is not None
        content_type, stored, info = got
        assert stored == data
        assert info.sample_rate == 24000

    def test_get_missing(self, audio):
        assert audio.get("bid", "f" * 40) is None

    def test_put_empty_skipped(self, audio):
        audio.put("bid", "e" * 40, "audio/pcm", b"", chunk_meta())
        assert audio.get("bid", "e" * 40) is None

    def test_list_cached(self, audio):
        assert audio.list_cached("bid") == {}
        audio.put("bid", "k" * 40, "audio/pcm;rate=24000;channels=1", pcm(),
                  chunk_meta(duration_ms=1234))
        cached = audio.list_cached("bid")
        assert "k" * 40 in cached
        assert cached["k" * 40]["durationMs"] == 1234
        # 不完整缓存（只有 .audio 没有 .json）不算命中
        import os
        d = os.path.join(audio.root, "books", "bid", "chunks")
        with open(os.path.join(d, "j" * 40 + ".audio"), "wb") as f:
            f.write(pcm())
        assert "j" * 40 not in audio.list_cached("bid")


class TestArchive:

    def test_wav_append_rewrites_header(self, audio):
        data = pcm(0.05)
        info = AudioMeta.inspect("audio/pcm;rate=24000;channels=1", data)
        arch = audio.new_archive("bid", "kokoro-tts", "书名", info)
        arch.append("audio/pcm;rate=24000;channels=1", data)
        arch.append("audio/pcm;rate=24000;channels=1", data)
        arch.close()
        blob = open(arch.path, "rb").read()
        assert blob[:4] == b"RIFF"
        riff_size = struct.unpack("<I", blob[4:8])[0]
        data_size = struct.unpack("<I", blob[40:44])[0]
        assert riff_size == 36 + 2 * len(data)
        assert data_size == 2 * len(data)
        assert len(blob) == 44 + 2 * len(data)

    def test_compatible(self, audio):
        info = AudioMeta.inspect("audio/pcm;rate=24000;channels=1", pcm())
        arch = audio.new_archive("bid", "m", "t", info)
        assert arch.compatible(info)
        other = AudioMeta.inspect("audio/pcm;rate=16000;channels=1", pcm())
        assert not arch.compatible(other)

    def test_unique_names(self, audio):
        info = AudioMeta.inspect("audio/pcm;rate=24000;channels=1", pcm())
        a1 = audio.new_archive("bid", "m", "t", info)
        a2 = audio.new_archive("bid", "m", "t", info)
        assert a1.path != a2.path

    def test_list_and_delete_archive(self, audio):
        import os
        info = AudioMeta.inspect("audio/pcm;rate=24000;channels=1", pcm())
        arch = audio.new_archive("bid", "m", "t", info)
        arch.append("audio/pcm;rate=24000;channels=1", pcm(0.05))
        arch.close()
        items = audio.list_archives("bid")
        assert len(items) == 1
        assert items[0]["model"] == "m"
        name = os.path.basename(arch.path)
        assert items[0]["name"] == name
        assert items[0]["size"] > 0
        assert audio.archive_path("bid", name) == arch.path
        assert audio.delete_archive("bid", name) is True
        assert audio.list_archives("bid") == []
        assert not os.path.exists(arch.path)
        assert audio.delete_archive("bid", name) is False

    def test_archive_path_rejects_traversal(self, audio):
        info = AudioMeta.inspect("audio/pcm;rate=24000;channels=1", pcm())
        arch = audio.new_archive("bid", "m", "t", info)
        arch.close()
        # 带目录前缀时只取 basename（不会跳出归档目录）
        assert audio.archive_path("bid", "../../m/" + os.path.basename(arch.path)) == arch.path
        assert audio.archive_path("bid", "../../../../etc/passwd") is None
        assert audio.archive_path("bid", "") is None
        assert audio.archive_path("bid", "..") is None
        assert audio.delete_archive("bid", "../../../../etc/passwd") is False


class TestSafeName:

    def test_replaces_bad_chars(self):
        assert safe_name('a/b:c*?"<>| d') == "a_b_c_d"

    def test_trims_and_truncates(self):
        assert safe_name("__x__") == "x"
        assert len(safe_name("x" * 100)) == 60

    def test_empty(self):
        assert safe_name("") == "unknown"
        assert safe_name("   ") == "unknown"


class TestTotalBytesCache:
    """total_bytes 缓存：state 轮询不能每次都 os.walk（见 plan.md 1.2）。"""

    def test_ttl_cache_avoids_rewalk(self, audio, monkeypatch):
        import app.audio_store as mod
        calls = {"n": 0}
        real_walk = mod.os.walk

        def counting_walk(*a, **k):
            calls["n"] += 1
            return real_walk(*a, **k)

        monkeypatch.setattr(mod.os, "walk", counting_walk)
        audio.total_bytes()          # 第一次：真 walk
        audio.total_bytes()          # TTL(30s) 内：缓存命中
        audio.total_bytes()
        assert calls["n"] == 1

    def test_force_recompute_bypasses_cache(self, audio, monkeypatch):
        import app.audio_store as mod
        calls = {"n": 0}
        real_walk = mod.os.walk

        def counting_walk(*a, **k):
            calls["n"] += 1
            return real_walk(*a, **k)

        monkeypatch.setattr(mod.os, "walk", counting_walk)
        audio.total_bytes()
        audio.total_bytes(max_age=0)  # 强制重算
        assert calls["n"] == 2

    def test_put_invalidates_cache(self, audio):
        assert audio.total_bytes() == 0  # 空目录，缓存 0
        audio.put("bid", "k" * 40, "audio/pcm;rate=24000;channels=1", pcm(), chunk_meta())
        assert audio.total_bytes() > 0   # put 后缓存失效，重算应 > 0

    def test_clear_chunks_invalidates_cache(self, audio):
        audio.put("bid", "k" * 40, "audio/pcm;rate=24000;channels=1", pcm(), chunk_meta())
        before = audio.total_bytes()
        assert before > 0
        audio.clear_chunks("bid")
        assert audio.total_bytes() < before