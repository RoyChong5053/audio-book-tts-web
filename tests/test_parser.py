"""移植自 Android BookParserTest.kt + 额外格式覆盖。"""

import pytest

from app.parser import ParseError, decode_bytes, parse_bytes, parse_file, split_sentence_ranges


class TestSentenceSplit:

    def test_splits_chinese_sentences(self):
        text = "你好。世界！再见"
        ranges = split_sentence_ranges(text)
        assert len(ranges) == 3
        assert text[ranges[0][0]:ranges[0][1]] == "你好。"
        assert text[ranges[1][0]:ranges[1][1]] == "世界！"
        assert text[ranges[2][0]:ranges[2][1]] == "再见"


class TestDecode:

    def test_utf8_bom(self):
        assert decode_bytes(b"\xef\xbb\xbf" + "你好".encode("utf-8")) == "你好"

    def test_gb18030(self):
        assert decode_bytes("你好，世界。".encode("gb18030")) == "你好，世界。"

    def test_utf16_le(self):
        assert decode_bytes("﻿你好".encode("utf-16-le")) == "你好"


class TestTxt:

    def test_parses_chapters_and_offsets(self, tmp_path):
        f = tmp_path / "测试.txt"
        f.write_text("第一章 开始\n\n第一段。第二句。\n\n第二章 结束\n\n最后一段。", encoding="utf-8")
        parsed = parse_file(str(f), "测试.txt", "text/plain")
        book = parsed.to_book("id", "测试.txt", None, 0)
        assert len(book.chapters) == 2
        assert book.chapters[0].title == "第一章 开始"
        assert len(book.chapters[0].sentences) == 2
        for ch in book.chapters:
            for s in ch.sentences:
                assert s.start >= 0
                assert s.end <= len(ch.text)
                assert s.text == ch.text[s.start:s.end]

    def test_decodes_gbk(self, tmp_path):
        f = tmp_path / "gbk.txt"
        f.write_bytes("第一章\n\n你好，世界。".encode("gb18030"))
        parsed = parse_file(str(f), "gbk.txt", "text/plain")
        assert len(parsed.chapters) == 1
        assert "你好，世界。" in "".join(parsed.chapters[0].paragraphs)


class TestHtml:

    def test_parses_headings_and_title(self, tmp_path):
        f = tmp_path / "测试.html"
        f.write_text(
            "<html><head><title>测试网页</title></head><body>"
            "<h1>第一章 开始</h1><p>第一段。</p><p>第二段。</p>"
            "<h2>第二章 结束</h2><p>最后一段。</p>"
            "</body></html>", encoding="utf-8")
        parsed = parse_file(str(f), "测试.html", "text/html")
        assert len(parsed.chapters) == 2
        assert parsed.title == "测试网页"
        assert "第一段" in "".join(parsed.chapters[0].paragraphs)


class TestMarkdown:

    def test_parses_headings(self, tmp_path):
        f = tmp_path / "测试.md"
        f.write_text(
            "# 第一章 起点\n\n这是**正文**。\n\n## 第二章 终点\n\n[链接](https://example.com) 结束。",
            encoding="utf-8")
        parsed = parse_file(str(f), "测试.md", "text/markdown")
        titles = [c.title for c in parsed.chapters]
        assert len(parsed.chapters) == 2
        assert any("第一章" in t for t in titles)
        assert "正文" in "".join(parsed.chapters[0].paragraphs)


class TestEpub:

    @staticmethod
    def _make_epub(path, title="EPUB测试", author="作者甲"):
        import zipfile

        with zipfile.ZipFile(path, "w") as z:
            z.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
            z.writestr("META-INF/container.xml",
                       '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                       '<rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
            z.writestr("OEBPS/content.opf",
                       '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opz" '
                       'xmlns:dc="http://purl.org/dc/elements/1.1/" unique-identifier="id">'
                       f'<metadata><dc:title>{title}</dc:title><dc:creator>{author}</dc:creator></metadata>'
                       '<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
                       '<spine><itemref idref="c1"/></spine></package>')
            z.writestr("OEBPS/c1.xhtml",
                       '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><body>'
                       '<h1>序章</h1><p>这是 epub 的第一段文字。</p><p>第二段。</p></body></html>')

    def test_parses_epub(self, tmp_path):
        f = tmp_path / "test.epub"
        self._make_epub(f)
        parsed = parse_file(str(f), "test.epub", "application/epub+zip")
        assert parsed.title == "EPUB测试"
        assert parsed.author == "作者甲"
        assert len(parsed.chapters) == 1
        assert parsed.chapters[0].title == "序章"
        assert len(parsed.chapters[0].paragraphs) == 2

    def test_bad_zip_raises(self):
        with pytest.raises(ParseError):
            parse_bytes(b"not a zip at all", "x.epub", "x", "epub")


class TestPdf:

    @staticmethod
    def _make_pdf(path, text="Hello PDF world"):
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        w = PdfWriter()
        page = w.add_blank_page(width=400, height=400)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        res = DictionaryObject({NameObject("/Font"): DictionaryObject(
            {NameObject("/F1"): w._add_object(font)})})
        page[NameObject("/Resources")] = w._add_object(res)
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 40 350 Td ({text}) Tj ET".encode("latin-1"))
        page[NameObject("/Contents")] = w._add_object(stream)
        with open(path, "wb") as f:
            w.write(f)

    def test_parses_pdf(self, tmp_path):
        f = tmp_path / "test.pdf"
        self._make_pdf(f)
        parsed = parse_file(str(f), "test.pdf", "application/pdf")
        assert len(parsed.chapters) >= 1
        assert "Hello PDF world" in "".join(parsed.chapters[0].paragraphs)

    def test_empty_pdf_raises(self, tmp_path):
        f = tmp_path / "blank.pdf"
        from pypdf import PdfWriter

        w = PdfWriter()
        w.add_blank_page(width=100, height=100)
        with open(f, "wb") as out:
            w.write(out)
        with pytest.raises(ParseError):
            parse_file(str(f), "blank.pdf", "application/pdf")