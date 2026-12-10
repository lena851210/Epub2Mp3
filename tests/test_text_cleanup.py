import unittest
from text_cleanup import remove_promotional_content
from models import clean_text_from_html_bytes
from audio_processor import prepare_reading_text


class TextCleanupTests(unittest.TestCase):
    def test_promotion_block_contacts_and_or_are_removed(self):
        source = ('正文开头。\n\n更多书单，请关注微信公众号：某个书单\n\n'
                  '公众号名称：示例书屋\n\n在公众号内回复链接二字，免费得到全网电子书合集\n\n'
                  '加小编QQ一起读书，并免费提供找书服务\n\nQQ号：123456789\n\n或\n\n'
                  'QQ号：987654321\n\n或\n\n微信：sample_reader\n\n正文继续。')
        self.assertEqual(remove_promotional_content(source), '正文开头。\n\n正文继续。')

    def test_contacts_before_offer_and_split_number_are_removed(self):
        source='前文。\n公众号名称：示例\n在公众号内回复链接，免费得到电子书合集\nQQ号：\n123456789\n后文。'
        self.assertEqual(remove_promotional_content(source),'前文。\n\n后文。')

    def test_social_discussion_and_independent_contact_are_preserved(self):
        text='作者研究微信公众号的传播机制。\n他在微信里回复了朋友。\n关注微信公众号是一种获取资讯的方式。\nQQ号：123456789\n或\n微信：reader_name'
        self.assertEqual(remove_promotional_content(text), text)

    def test_quoted_promotion_in_analysis_is_preserved(self):
        text='文章以“更多书单，请关注微信公众号：示例”为例，分析推广话术。'
        self.assertEqual(remove_promotional_content(text),text)

    def test_inline_ad_does_not_delete_surrounding_body(self):
        self.assertEqual(remove_promotional_content('第一句正文。更多内容请搜索QQ频道：示例。第二句正文。'),
                         '第一句正文。第二句正文。')

    def test_epub_export_and_existing_txt_reading_both_cleaned(self):
        html='<html><body><p>正文。</p><p>更多书单，请关注微信公众号：示例</p><p>下一段。</p></body></html>'
        _,text=clean_text_from_html_bytes(html.encode())
        self.assertNotIn('公众号',text)
        source='正文。\n\n更多内容请搜索QQ频道：示例\n\n下一段。'
        self.assertEqual(prepare_reading_text(source,'zh-CN-YunjianNeural'),'正文。\n\n下一段。')
        self.assertIn('QQ频道',source)

    def test_cleanup_is_idempotent_and_handles_empty_text(self):
        text='正文。\n更多书单，请关注微信公众号：示例\n结束。'
        cleaned=remove_promotional_content(text)
        self.assertEqual(remove_promotional_content(cleaned),cleaned)
        self.assertEqual(remove_promotional_content(''),'')
