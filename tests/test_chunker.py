"""移植自 Android SpeechChunkerTest.kt。"""

from app.models import Book, Chapter, Sentence, SpeechChunker


def make_book(*chapter_texts) -> Book:
    chs = []
    for text in chapter_texts:
        sentences = []
        start = 0
        for part in _split(text):
            s = text.index(part, start)
            sentences.append(Sentence(part, s, s + len(part)))
            start = s + len(part)
        chs.append(Chapter("章", text, sentences))
    return Book("id", "书名", "", "txt", "test.txt", None, 0, chs)


def _split(text):
    import re

    return [p for p in re.split(r"(?<=[。！？])", text) if p]


class TestSpeechChunker:

    def test_first_chunk_is_small_and_later_use_limit(self):
        text = "第一句。" * 200
        b = make_book(text)
        chunks = SpeechChunker.build(b, 300)
        assert len(chunks) > 2
        assert chunks[0].start_char == 0
        assert chunks[0].end_char - chunks[0].start_char <= 80
        for i in range(1, len(chunks)):
            assert chunks[i].end_char - chunks[i].start_char <= 300 + 100
        # 覆盖且不重叠
        for i in range(1, len(chunks)):
            assert chunks[i - 1].end_char == chunks[i].start_char
        assert chunks[-1].end_char == len(text)

    def test_chunks_do_not_cross_chapters(self):
        b = make_book("甲。" * 30, "乙。" * 30)
        chunks = SpeechChunker.build(b, 80)
        assert all(c.chapter_index in (0, 1) for c in chunks)
        assert any(c.chapter_index == 0 for c in chunks)
        assert any(c.chapter_index == 1 for c in chunks)

    def test_limit_coerced(self):
        b = make_book("甲。" * 30)
        chunks = SpeechChunker.build(b, 10)  # 低于下限 40
        assert all(c.end_char - c.start_char <= 40 + 20 for c in chunks)
        chunks = SpeechChunker.build(b, 99999)  # 高于上限 5000
        assert chunks  # 不崩即可

    def test_sentence_ranges_within_chunks(self):
        b = make_book("甲。" * 30, "乙。" * 30)
        chunks = SpeechChunker.build(b, 80)
        for c in chunks:
            assert 0 <= c.start_sentence <= c.end_sentence < len(b.chapters[c.chapter_index].sentences)

    def test_chunk_text_matches_source(self):
        b = make_book("甲。" * 30, "乙。" * 30)
        chunks = SpeechChunker.build(b, 80)
        for c in chunks:
            assert c.text(b) == b.chapters[c.chapter_index].text[c.start_char:c.end_char]