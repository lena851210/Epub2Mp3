import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from ebooklib import epub
from epub_processor import (convert_epub_to_txt, find_saved_epub_metadata,
                            dedupe_adjacent_paragraphs, internal_heading, remove_duplicate_opening_previews,
                            postprocess_chapters, remove_leading_title_from_text,
                            remove_redundant_heading_lines, split_chapter_by_internal_headings)
from models import clean_text_from_html_bytes
from text_cleanup import clean_epub_reading_text, is_production_metadata_page


class AudiobookStructureTests(unittest.TestCase):
    @staticmethod
    def body(index):
        return f'第{index}段的主人公在清晨打开窗户，认真听着窗外的声音。' + '故事中的人走过河岸，谈起昨日的经历。' * 7

    def test_single_toc_file_recovers_numbered_chapters_and_sequential_afterpieces(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root/'structure.epub'
            opening = [self.body(index) for index in range(6)]
            book = epub.EpubBook()
            book.set_identifier('audiobook-structure-fixture')
            book.set_title('结构验证用书')
            book.set_language('zh-CN')
            preview = epub.EpubHtml(title='内容简介', file_name='preview.xhtml')
            preview.content = '<h1>1.內容簡介</h1>' + ''.join(f'<p>{p}</p>' for p in opening) + '<p>2.第一章</p>'
            story = epub.EpubHtml(title='正文', file_name='story.xhtml')
            story.content = '<h1>第一章</h1>' + ''.join(f'<p>{p}</p>' for p in opening) + (
                f'<p>3.第二章 春雨</p><p>{self.body(7)}</p>'
                f'<p>42.︵一︶朋友來訪</p><p>{self.body(8)}</p>'
                f'<p>43.︵二︶河畔散步</p><p>{self.body(9)}</p>'
                '<p>《结构验证用书》來源：</p><p>某作者提示您：看後求收藏︵︶，接著再看更方便。</p>')
            production = epub.EpubHtml(title='软件落款', file_name='end.xhtml')
            production.content = '<p>製作軟體：示例排版器</p><p>字型資訊：黑體</p><p>製作日期：2026/01/01</p>'
            for item in (preview, story, production):
                book.add_item(item)
            book.toc = [epub.Link('story.xhtml', '第一章', 'start'), epub.Link('end.xhtml', '软件落款', 'end')]
            book.spine = [preview, story, production]
            book.add_item(epub.EpubNcx())
            book.add_item(epub.EpubNav())
            epub.write_epub(str(source), book)
            before = source.read_bytes()
            with contextlib.redirect_stdout(io.StringIO()):
                output, count, _ = convert_epub_to_txt(str(source), max_chars_per_file=200000)
            files = sorted(Path(output).glob('*.txt'))
            self.assertEqual(count, 4)
            self.assertEqual([path.read_text().split('\n')[0] for path in files],
                             ['第一章', '第二章 春雨', '（一）朋友來訪', '（二）河畔散步'])
            combined = '\n'.join(path.read_text() for path in files)
            self.assertEqual(combined.count(opening[0]), 1)
            self.assertNotIn('製作軟體', combined)
            self.assertNotIn('來源：', combined)
            self.assertNotIn('提示您', combined)
            self.assertIn('（二）河畔散步', find_saved_epub_metadata(output)['tracks'].values())
            self.assertEqual(source.read_bytes(), before)

    def test_toc_title_page_keeps_unlisted_biography_and_body_under_its_title(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'interview.epub'
            book = epub.EpubBook()
            book.set_identifier('interview-fixture')
            book.set_title('访谈合集')
            book.set_language('zh-CN')
            documents = [
                ('cover.xhtml', '<img src="cover.jpg"/>'),
                ('title.xhtml', '<h1>林老师<br/>／<br/>如何理解生活</h1><h5>采访<br/>小陈</h5>'),
                ('intro.xhtml', '<p class="ref">林老师是一名研究者。</p><p class="ref1">小陈是采访者。</p>'),
                ('body.xhtml', '<p>正文从这里开始<a href="#fn-1">[1]</a>。</p>'
                 '<p class="kindle-cn-ref">这是正文引用的诗。</p>'
                 '<aside epub:type="footnote" id="fn-1">脚注正文。</aside>'),
                ('next.xhtml', '<h1>后记</h1><p>这是一篇独立的后记。</p>'),
            ]
            items = []
            for name, html in documents:
                item = epub.EpubHtml(file_name=name)
                item.content = html
                book.add_item(item)
                items.append(item)
            book.toc = [epub.Link('title.xhtml', '林老师／如何理解生活', 'interview'),
                        epub.Link('next.xhtml', '后记', 'afterword')]
            book.spine = items
            book.add_item(epub.EpubNcx())
            book.add_item(epub.EpubNav())
            epub.write_epub(str(source), book)
            with contextlib.redirect_stdout(io.StringIO()):
                output, count, _ = convert_epub_to_txt(str(source))
            tracks = [path.read_text() for path in sorted(Path(output).glob('*.txt'))]
            self.assertEqual(count, 2)
            self.assertEqual(tracks[0].split('\n\n'), [
                '林老师／如何理解生活', '采访 小陈', '林老师是一名研究者。', '小陈是采访者。',
                '正文从这里开始。', '这是正文引用的诗。',
            ])
            self.assertEqual(tracks[1], '后记\n\n这是一篇独立的后记。')

    def test_standalone_numbered_titles_are_distinguished_from_body_and_lists(self):
        self.assertEqual(internal_heading('23.第二十二章'), ('第二十二章', 'numbered_chapter', 23))
        self.assertIsNone(internal_heading('他翻到第二章，继续读了下去。'))
        self.assertIsNone(internal_heading('第二章讲的是什么？'))
        self.assertIsNone(internal_heading('1. 买菜，然后回家。'))
        chapter = dict(title='第一章', content=self.body(1) + '\n\n42.（一）读书\n\n' + self.body(2))
        self.assertEqual(split_chapter_by_internal_headings(chapter), [chapter])

    def test_real_intro_and_unmarked_repeated_body_are_not_deleted(self):
        opening = '\n\n'.join(self.body(i) for i in range(6))
        actual = dict(title='第一章', content=opening)
        distinct_intro = dict(title='内容简介', content='这里是一段独立的书籍介绍。' * 60)
        self.assertEqual(remove_duplicate_opening_previews([distinct_intro, actual]), [distinct_intro, actual])
        repeated_story = dict(title='序章', content=opening)
        self.assertEqual(remove_duplicate_opening_previews([repeated_story, actual]), [repeated_story, actual])

    def test_vertical_punctuation_is_normalized_without_dropping_dialogue_or_missing_text(self):
        source = '﹁真的嗎︖﹂他說︱︱︱︵她沉默︙︙︶。\n\n***　***　***\n\n：\n\n缺字□□。\n\n？？？'
        cleaned = clean_epub_reading_text(source)
        self.assertIn('“真的嗎？”他說——（她沉默……）。', cleaned)
        self.assertIn('缺字□□。', cleaned)
        self.assertIn('？？？', cleaned)
        self.assertNotIn('*', cleaned)
        self.assertNotIn('\n：\n', cleaned)
        self.assertEqual(clean_epub_reading_text(cleaned), cleaned)

    def test_site_boilerplate_is_removed_but_story_comments_and_source_explanations_stay(self):
        source = ('《示例小说》來源：\n\n某作者提示您：看後求收藏︵︶，接著再看更方便。\n\n'
                  '他收藏了许多书，接着又读了一本。\n\n《古代故事》来源：民间传说。\n\n她提到网站上的收藏提示。')
        cleaned = clean_epub_reading_text(source)
        self.assertNotIn('《示例小说》', cleaned)
        self.assertNotIn('某作者提示您', cleaned)
        self.assertIn('他收藏了许多书', cleaned)
        self.assertIn('来源：民间传说', cleaned)
        self.assertIn('她提到网站上的收藏提示', cleaned)

    def test_only_structural_footnotes_are_removed_and_numeric_body_stays(self):
        html = ('<body><div class="notebook"><p>在(2024)年，样本【123】与[45]均有记录，E=mc<sup>2</sup>。</p>'
                '<p>保留正文<a href="#fn-1"><sup>[1]</sup></a>和下一句。</p>'
                '<p>再一处<a role="doc-noteref" href="#n2">[2]</a>注释标记。</p>'
                '<div class="footnotes"><p>应该移除的脚注正文。</p></div>'
                '<p class="preference">正常内容继续。</p></div></body>')
        _, text = clean_text_from_html_bytes(html.encode())
        for value in ('(2024)', '【123】', '[45]', 'E=mc', '2', '正常内容继续'):
            self.assertIn(value, text)
        self.assertNotIn('[1]', text)
        self.assertNotIn('[2]', text)
        self.assertNotIn('应该移除的脚注正文', text)

    def test_production_page_requires_a_short_structured_metadata_header(self):
        self.assertTrue(is_production_metadata_page('製作軟體：排版器', '字型資訊：字体\n\n製作日期：今天'))
        self.assertFalse(is_production_metadata_page('软件史', '我们研究制作软件：旧式系统。制作日期：今天，字体信息：宋体。'))
        self.assertFalse(is_production_metadata_page('尾页', '制作软件：排版器'))

    def test_numeric_book_title_is_not_removed_as_a_web_index(self):
        self.assertEqual(clean_text_from_html_bytes(b'<h1>1984</h1><p>Story.</p>')[0], '1984')
        self.assertEqual(clean_text_from_html_bytes('<h1>3.14的奥秘</h1><p>正文。</p>'.encode())[0], '3.14的奥秘')
        self.assertEqual(clean_text_from_html_bytes('<h1>3.第二章</h1><p>正文。</p>'.encode())[0], '第二章')

    def test_short_dialogue_and_pause_repetition_are_preserved(self):
        text = '“等等。”\n\n“等等。”\n\n……\n\n……'
        self.assertEqual(dedupe_adjacent_paragraphs(text, '第一章'), text)

    def test_short_prefaces_and_story_titles_containing_noise_words_stay(self):
        titles = ['前言', '序', '推荐序', '引言', '后记', '致谢', '第一章 新的秩序', '第二章 封面上的人']
        chapters = [dict(title=title, content='这是有收听价值的真实内容。', toc_confirmed=True) for title in titles]
        self.assertEqual([chapter['title'] for chapter in postprocess_chapters(chapters)], titles)

    def test_only_exact_short_metadata_page_titles_are_filtered(self):
        chapters = [dict(title=title, content='页面文字。', toc_confirmed=True)
                    for title in ['版權宣告', '目錄', '扉页', '第一章 为什么需要版权']]
        self.assertEqual([chapter['title'] for chapter in postprocess_chapters(chapters)], ['第一章 为什么需要版权'])

    def test_repeated_long_body_is_not_silently_deleted(self):
        paragraph = '他又把那封信从头到尾读了一遍，信中的每个字都记得清楚。' * 6
        text = paragraph + '\n\n' + paragraph
        self.assertEqual(dedupe_adjacent_paragraphs(text, '第一章'), text)

    def test_title_cleanup_stops_when_the_body_has_started(self):
        text = '回家\n\n这是正文。\n\n回家\n\n后来他再次说出这两个字。'
        expected = '这是正文。\n\n回家\n\n后来他再次说出这两个字。'
        self.assertEqual(dedupe_adjacent_paragraphs(text, '回家'), expected)
        self.assertEqual(remove_redundant_heading_lines(text, '回家'), expected)
        self.assertEqual(remove_leading_title_from_text('春', '春天来了。\n\n正文。'), '春天来了。\n\n正文。')

    def test_mixed_html_preserves_text_before_between_and_after_blocks(self):
        html = '<body><div>导语。<p>第一段。</p>中间说明。<p>第二段。</p>结尾。</div></body>'
        self.assertEqual(clean_text_from_html_bytes(html.encode())[1], '导语。\n\n第一段。\n\n中间说明。\n\n第二段。\n\n结尾。')

    def test_inline_markup_does_not_inject_spaces_into_chinese_words(self):
        html = '<body><p>他<span>屏住</span>呼吸。</p><p>Hello <em>world</em>!</p></body>'
        self.assertEqual(clean_text_from_html_bytes(html.encode())[1], '他屏住呼吸。\n\nHello world!')

    def test_br_separates_paragraphs_but_source_indentation_does_not(self):
        html = '<body>第一章<br/>正文。<br/>第二章<br/>新正文。<!--不要读出注释--><div>第三段。</div></body>'
        self.assertEqual(clean_text_from_html_bytes(html.encode())[1], '第一章\n\n正文。\n\n第二章\n\n新正文。\n\n第三段。')
        wrapped = '<body><p>First\n    sentence.</p>\n  <p>Second sentence.</p></body>'
        self.assertEqual(clean_text_from_html_bytes(wrapped.encode())[1], 'First sentence.\n\nSecond sentence.')


if __name__ == '__main__':
    unittest.main()
