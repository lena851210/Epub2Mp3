import re
import tempfile
import unittest
from pathlib import Path

from ebooklib import epub

from epub_processor import (
    convert_epub_to_txt,
    find_saved_epub_cover,
    find_saved_epub_metadata,
    is_volume_only_title,
    remove_leading_title_from_text,
    remove_redundant_heading_lines,
)
from models import clean_text_from_html_bytes


class EpubProcessorTests(unittest.TestCase):
    def test_short_toc_chapters_stay_separate(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            epub_path = temp_root / "短章节测试.epub"
            self._build_sample_epub(epub_path)

            out_dir, converted_count, total_files = convert_epub_to_txt(
                str(epub_path),
                max_chars_per_file=200000,
            )

            txt_files = sorted(Path(out_dir).glob("*.txt"))
            self.assertEqual(converted_count, 2)
            self.assertEqual(total_files, 2)
            self.assertEqual(len(txt_files), 2)
            self.assertIn("第一章 出发", txt_files[0].name)
            self.assertIn("第二章 抵达", txt_files[1].name)

            cover_path = find_saved_epub_cover(out_dir)
            self.assertIsNotNone(cover_path)
            self.assertEqual(Path(cover_path).read_bytes(), self._sample_cover_bytes())
            saved_metadata = find_saved_epub_metadata(out_dir)
            self.assertEqual(saved_metadata["album"], "短章节测试")
            self.assertEqual(saved_metadata["artist"], "测试作者")
            self.assertEqual(saved_metadata["tracks"][txt_files[0].name], "第一章 出发")

            first_text = txt_files[0].read_text(encoding="utf-8")
            second_text = txt_files[1].read_text(encoding="utf-8")
            self.assertIn("这是第一章的第一段", first_text)
            self.assertNotIn("这是第二章的正文", first_text)
            self.assertIn("这是第二章的正文", second_text)
            compact_first_text = re.sub(r"\s+", "", first_text)
            self.assertEqual(compact_first_text.count("第一章出发"), 1)

    def test_leading_title_ignores_full_width_spacing(self):
        title = "第一部 不过是另一种大型哺乳类罢了"
        text = (
            "第一部　不过是另一种大型哺乳类罢了\n\n"
            "我们什么时候不再只是另一种大型哺乳类罢了？"
        )

        cleaned = remove_leading_title_from_text(title, text)

        self.assertEqual(cleaned, "我们什么时候不再只是另一种大型哺乳类罢了？")

    def test_matching_sentence_later_in_body_is_preserved(self):
        title = "第一部 不过是另一种大型哺乳类罢了"
        text = (
            "这是正文第一段。\n\n"
            "第一部　不过是另一种大型哺乳类罢了"
        )

        cleaned = remove_leading_title_from_text(title, text)

        self.assertEqual(cleaned, text)

    def test_chapter_title_without_number_is_removed_only_at_start(self):
        title = "第一章 中国为什么叫中国"
        text = (
            "中国为什么叫中国\n\n"
            "中国文明的起点\n\n"
            "这是正文第一段。\n\n"
            "后文再次问：中国为什么叫中国。"
        )

        cleaned = remove_redundant_heading_lines(text, title)

        self.assertTrue(cleaned.startswith("中国文明的起点"))
        self.assertIn("后文再次问：中国为什么叫中国。", cleaned)

    def test_toc_anchors_in_one_html_become_separate_chapters(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            epub_path = temp_root / "锚点目录测试.epub"
            self._build_anchor_toc_epub(epub_path)

            out_dir, converted_count, total_files = convert_epub_to_txt(
                str(epub_path),
                max_chars_per_file=200000,
            )

            txt_files = sorted(Path(out_dir).glob("*.txt"))
            self.assertEqual(converted_count, 2)
            self.assertEqual(total_files, 2)
            self.assertEqual(len(txt_files), 2)
            self.assertIn("做一个勇敢的法律人", txt_files[0].name)
            self.assertIn("在自恋中攀登仇恨的高峰", txt_files[1].name)

            first_text = txt_files[0].read_text(encoding="utf-8")
            second_text = txt_files[1].read_text(encoding="utf-8")
            self.assertIn("第一篇的正文", first_text)
            self.assertNotIn("第二篇的正文", first_text)
            self.assertIn("第二篇的正文", second_text)
            self.assertNotIn("版权信息", "\n".join(path.name for path in txt_files))

    def test_part_divider_is_read_before_next_real_chapter(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            epub_path = temp_root / "结构分隔页测试.epub"
            self._build_part_divider_epub(epub_path)

            out_dir, converted_count, total_files = convert_epub_to_txt(
                str(epub_path),
                max_chars_per_file=200000,
            )

            txt_files = sorted(Path(out_dir).glob("*.txt"))
            self.assertEqual(converted_count, 1)
            self.assertEqual(total_files, 1)
            self.assertEqual(len(txt_files), 1)
            self.assertIn("理解科技革命的本质", txt_files[0].name)
            self.assertNotIn("第一部分", txt_files[0].name)

            text = txt_files[0].read_text(encoding="utf-8")
            self.assertTrue(
                text.startswith(
                    "第一部分 科技创新的体系\n\n"
                    "理解科技革命的本质\n\n"
                )
            )
            self.assertIn("这是真实章节的正文", text)

    def test_short_real_chapter_is_not_mistaken_for_part_divider(self):
        self.assertTrue(is_volume_only_title("第一部分 科技创新的体系"))
        self.assertTrue(is_volume_only_title("第二卷：新世界"))
        self.assertFalse(is_volume_only_title("第一章 出发"))
        self.assertFalse(is_volume_only_title("一个很短但完整的故事"))

    def test_structural_page_subtitle_is_kept_before_real_chapter(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            epub_path = temp_root / "结构页副标题测试.epub"
            self._build_part_divider_epub(epub_path, include_subtitle=True)

            out_dir, _, _ = convert_epub_to_txt(str(epub_path), max_chars_per_file=200000)
            text = next(Path(out_dir).glob("*.txt")).read_text(encoding="utf-8")

            self.assertTrue(
                text.startswith(
                    "第一部分 科技创新的体系\n\n"
                    "——时势造英雄还是英雄造时势\n\n"
                    "理解科技革命的本质\n\n"
                )
            )

    def test_html_subheadings_are_preserved_and_image_captions_are_removed(self):
        html = """
        <html><head><title>理解科技革命的本质</title></head><body>
          <h2><span id="sigil_toc_id_3">理解科技革命的本质</span></h2>
          <h3><span id="sigil_toc_id_4">天时、地利、人和：马斯克成功的终极奥义</span></h3>
          <p>第一段正文。</p>
          <h3><span id="sigil_toc_id_5">公众对工业革命的两大误读</span></h3>
          <p>第二段正文。</p>
          <div><img src="photo.jpg" /></div>
          <p><span>▲考察低空飞行器</span></p>
        </body></html>
        """

        _, text = clean_text_from_html_bytes(html.encode("utf-8"))

        self.assertIn("天时、地利、人和：马斯克成功的终极奥义", text)
        self.assertIn("公众对工业革命的两大误读", text)
        self.assertNotIn("考察低空飞行器", text)

    def test_numbered_caption_and_simple_references_are_removed(self):
        html = """<html><body><h1>解释</h1>
        <p>这称为经验主义，见图1-1。</p>
        <div><img src="a.jpg"/><p class="picture-txt">图1-1　经验主义</p></div>
        <p>地轴是倾斜的，如图1-2所示。每年都有季节变化。</p>
        <div><img src="b.jpg"/><p>图1-2　对季节的解释</p></div>
        <p>图1-1中的曲线值得研究。见图1-10。未知指引见图9-1。</p>
        </body></html>"""
        _, text = clean_text_from_html_bytes(html.encode())
        self.assertIn('这称为经验主义。', text)
        self.assertIn('地轴是倾斜的。每年都有季节变化。', text)
        self.assertNotIn('图1-1　经验主义', text)
        self.assertIn('图1-1中的曲线值得研究', text)
        self.assertIn('见图1-10', text)
        self.assertIn('见图9-1', text)

    def test_body_and_substantive_caption_are_preserved(self):
        html = """<body><p>见图2-1。</p><img src="a.jpg"/>
        <p>图2-1说明了能量如何变化，这个解释属于正文。</p>
        <p>图书市场发生了变化。</p>
        <div><img src="b.jpg"/><p>图2-2　曲线解释。它包含必要的独立论证。</p></div>
        </body>"""
        _, text = clean_text_from_html_bytes(html.encode())
        self.assertIn('图2-1说明了能量如何变化', text)
        self.assertIn('它包含必要的独立论证', text)
        self.assertIn('图书市场发生了变化', text)
        self.assertIn('见图2-1', text)

    @staticmethod
    def _build_sample_epub(target: Path):
        book = epub.EpubBook()
        book.set_identifier("short-toc-chapters-test")
        book.set_title("短章节测试")
        book.add_author("测试作者")
        book.set_language("zh-CN")
        book.set_cover("cover.jpg", EpubProcessorTests._sample_cover_bytes())

        chapter_one = epub.EpubHtml(
            title="第一章 出发",
            file_name="chapter_1.xhtml",
            lang="zh-CN",
        )
        chapter_one.content = """
        <html><body>
          <h1>第一章　出发</h1>
          <p>这是第一章的第一段。</p>
          <p>这是第一章的第二段。</p>
        </body></html>
        """

        chapter_two = epub.EpubHtml(
            title="第二章 抵达",
            file_name="chapter_2.xhtml",
            lang="zh-CN",
        )
        chapter_two.content = """
        <html><body>
          <h1>第二章 抵达</h1>
          <p>这是第二章的正文。</p>
        </body></html>
        """

        book.add_item(chapter_one)
        book.add_item(chapter_two)
        book.toc = (chapter_one, chapter_two)
        book.spine = ["nav", chapter_one, chapter_two]
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        epub.write_epub(str(target), book)

    @staticmethod
    def _sample_cover_bytes() -> bytes:
        # EPUB 写入和封面提取只需要保留原始图片字节；无需在单元测试中解码图片。
        return b"\xff\xd8\xff\xe0epub-to-mp3-test-cover\xff\xd9"

    @staticmethod
    def _build_anchor_toc_epub(target: Path):
        book = epub.EpubBook()
        book.set_identifier("anchor-toc-test")
        book.set_title("锚点目录测试")
        book.set_language("zh-CN")

        copyright_page = epub.EpubHtml(
            title="版权信息",
            file_name="copyright.xhtml",
            lang="zh-CN",
        )
        copyright_page.content = "<html><body><h1>版权信息</h1><p>不适合朗读。</p></body></html>"

        articles = epub.EpubHtml(
            title="文章合集",
            file_name="articles.xhtml",
            lang="zh-CN",
        )
        articles.content = """
        <html><body>
          <h1>文章合集</h1>
          <h2 id="article-1">做一个勇敢的法律人</h2>
          <p>这是第一篇的正文。</p>
          <h2 id="article-2">在自恋中攀登仇恨的高峰</h2>
          <p>这是第二篇的正文。</p>
        </body></html>
        """

        book.add_item(copyright_page)
        book.add_item(articles)
        section = epub.Section("文章合集", href="articles.xhtml#article-1")
        book.toc = (
            epub.Link("copyright.xhtml", "版权信息", "copyright"),
            (
                section,
                [
                    epub.Link("articles.xhtml#article-1", "做一个勇敢的法律人", "article-1"),
                    epub.Link("articles.xhtml#article-2", "在自恋中攀登仇恨的高峰", "article-2"),
                ],
            ),
        )
        book.spine = ["nav", copyright_page, articles]
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        epub.write_epub(str(target), book)

    @staticmethod
    def _build_part_divider_epub(target: Path, include_subtitle: bool = False):
        book = epub.EpubBook()
        book.set_identifier("part-divider-test")
        book.set_title("结构分隔页测试")
        book.set_language("zh-CN")

        part_page = epub.EpubHtml(
            title="第一部分 科技创新的体系",
            file_name="part_1.xhtml",
            lang="zh-CN",
        )
        subtitle = "<p>——时势造英雄还是英雄造时势</p>" if include_subtitle else ""
        part_page.content = f"""
        <html><body>
          <h1>第一部分 科技创新的体系</h1>
          {subtitle}
        </body></html>
        """

        real_chapter = epub.EpubHtml(
            title="理解科技革命的本质",
            file_name="chapter_1.xhtml",
            lang="zh-CN",
        )
        real_chapter.content = """
        <html><body>
          <h1>理解科技革命的本质</h1>
          <p>这是真实章节的正文。</p>
        </body></html>
        """

        book.add_item(part_page)
        book.add_item(real_chapter)
        book.toc = (part_page, real_chapter)
        book.spine = ["nav", part_page, real_chapter]
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        epub.write_epub(str(target), book)


if __name__ == "__main__":
    unittest.main()
