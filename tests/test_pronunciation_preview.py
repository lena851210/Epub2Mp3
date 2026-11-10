import unittest
from pronunciation_dialog import preview_input_error


class PronunciationPreviewTests(unittest.TestCase):
    def test_original_requires_only_valid_sentence(self):
        self.assertEqual(preview_input_error('强留','','不许强留。',False),'')
        self.assertEqual(preview_input_error('','','任意一句原文。',False),'')
        self.assertEqual(preview_input_error('强留','强留','另一句原文。',False),'')

    def test_both_variants_require_nonempty_bounded_sentence(self):
        for candidate in (False, True):
            self.assertTrue(preview_input_error('强留','抢留','   ',candidate))
            self.assertTrue(preview_input_error('强留','抢留','字'*501,candidate))

    def test_candidate_still_requires_valid_correction(self):
        self.assertTrue(preview_input_error('强留','','不许强留。',True))
        self.assertTrue(preview_input_error('强留','抢留','另一句原文。',True))
        self.assertTrue(preview_input_error('强留','强留','不许强留。',True))
        self.assertEqual(preview_input_error('强留','抢留','不许强留。',True),'')
