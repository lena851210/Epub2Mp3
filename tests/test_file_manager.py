import tempfile
import unittest
from unittest.mock import Mock

from file_manager import (
    FileManagerMixin,
    chapter_number_value,
    chapter_sort_key,
    display_task_progress,
    display_task_status,
    display_txt_name,
    is_selection_column_hit,
    resolve_scanned_selection,
)
from generation_manager import GenerationMixin


class FileManagerDisplayTests(unittest.TestCase):
    def test_txt_suffix_is_hidden_only_in_display_name(self):
        filename = "001 前言.txt"
        self.assertEqual(display_txt_name(filename), "001 前言")
        self.assertEqual(filename, "001 前言.txt")

    def test_internal_status_is_simplified_for_users(self):
        raw = "合成中 __tmp_40723_1786521548183_5.mp3 (2/2)"
        self.assertEqual(display_task_status(raw), "正在生成语音")
        self.assertNotIn("tmp", display_task_status(raw))
        self.assertEqual(display_task_progress(raw), "2 / 2")

    def test_terminal_statuses_are_consistent(self):
        self.assertEqual(display_task_status("已完成（时长3:44，含书籍信息）"), "✅ 已完成")
        self.assertEqual(display_task_status("已存在(2段)"), "↪ 已跳过")
        self.assertEqual(display_task_status("失败：无法读取文件"), "❌ 生成失败")
        self.assertEqual(display_task_status("已中断"), "■ 已停止")
        self.assertEqual(display_task_status("等待合并（25 段）"), "等待处理")

    def test_treeview_selection_column_accepts_tree_region_clicks(self):
        self.assertTrue(is_selection_column_hit("tree", "#0"))
        self.assertTrue(is_selection_column_hit("cell", "#0"))
        self.assertFalse(is_selection_column_hit("cell", "#1"))
        self.assertFalse(is_selection_column_hit("heading", "#0"))

    def test_background_scan_does_not_override_manual_selection(self):
        self.assertFalse(resolve_scanned_selection(False, True, user_overridden=True))
        self.assertTrue(resolve_scanned_selection(True, False, user_overridden=True))
        self.assertTrue(resolve_scanned_selection(False, True, user_overridden=False))


    def test_numeric_sort_keys_use_duration_and_progress_values(self):
        self.assertLess(chapter_sort_key("2-2 章节.txt"), chapter_sort_key("2-10 章节.txt"))
        self.assertLess(chapter_sort_key("2 章节.txt"), chapter_sort_key("10 章节.txt"))
        self.assertLess(chapter_number_value("est", "9:35"), chapter_number_value("est", "14:04"))
        self.assertLess(chapter_number_value("size", "8.9"), chapter_number_value("size", "10.0"))
        self.assertLess(chapter_number_value("progress", "2 / 9"), chapter_number_value("progress", "4 / 10"))
        self.assertEqual(chapter_number_value("progress", "100%"), 1)
        self.assertIsNone(chapter_number_value("progress", "—"))

    def test_rebuild_view_filters_and_sorts_without_reordering_selected_files(self):
        class App(FileManagerMixin, GenerationMixin):
            pass

        app = App()
        first, second, third = "001.txt", "002.txt", "003.txt"
        app.selection_states = {first: True, second: False, third: True}
        app.files_tree = Mock()
        app.files_tree.get_children.return_value = (first, second, third)
        values = {name: {"status": "已生成", "progress": "—"} for name in app.selection_states}

        def tree_set(name, column, value=None):
            if value is not None:
                values[name][column] = value
            return values[name][column]

        def set_children(_parent, *rows):
            app.files_tree.get_children.return_value = rows

        app.files_tree.set.side_effect = tree_set
        app.files_tree.set_children.side_effect = set_children
        app._chapter_view_job = None
        app.chapter_filter_choice = Mock()
        app.chapter_selection_buttons = []
        app.files_info_var = Mock()
        app.show_chapter_task([second, third], focus=True)
        self.assertEqual(app.files_tree.get_children(), (second, third))
        self.assertEqual(values[second]["status"], "本轮排队")

        tree_set(third, "status", "正在生成语音 ⠋")
        app.refresh_chapter_view()
        self.assertEqual(app.files_tree.get_children(), (third, second))
        app.set_chapter_filter("正在处理")
        self.assertEqual(app.files_tree.get_children(), (third,))
        with tempfile.TemporaryDirectory() as directory:
            app.txt_dir = Mock()
            app.txt_dir.get.return_value = directory
            self.assertEqual(app.get_selected_files(), [first, third])


if __name__ == "__main__":
    unittest.main()
