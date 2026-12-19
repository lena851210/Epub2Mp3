import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from file_manager import (
    CHAPTER_STATUS_FILTERS,
    FileManagerMixin,
    chapter_number_value,
    chapter_sort_key,
    chapter_status_group,
    display_task_progress,
    display_task_status,
    display_txt_name,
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

    def test_background_scan_does_not_override_manual_selection(self):
        self.assertFalse(resolve_scanned_selection(False, True, user_overridden=True))
        self.assertTrue(resolve_scanned_selection(True, False, user_overridden=True))
        self.assertTrue(resolve_scanned_selection(False, True, user_overridden=False))

    def test_shift_click_checks_only_the_range_in_visible_order(self):
        app = FileManagerMixin()
        app.selection_states = dict.fromkeys(('001.txt', '002.txt', '003.txt', '004.txt', '005.txt'), False)
        app.selection_states['002.txt'] = True
        app.files_tree = Mock()
        app.files_tree.identify_region.return_value = 'cell'
        app.files_tree.identify_row.return_value = '001.txt'
        app.files_tree.get_children.return_value = ('005.txt', '003.txt', '001.txt', '004.txt')
        app._chapter_selection_anchor = '005.txt'
        app._manual_selection_overrides = set()
        app.checkbox_checked_image = 'checked'
        app.update_selection_info = Mock()

        self.assertEqual(app._on_tree_shift_click(SimpleNamespace(x=100, y=50)), 'break')
        self.assertEqual([name for name, checked in app.selection_states.items() if checked],
                         ['001.txt', '002.txt', '003.txt', '005.txt'])
        self.assertEqual(app._manual_selection_overrides, {'001.txt', '003.txt', '005.txt'})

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
        app.files_info_var = Mock()
        app.show_chapter_task([second, third], focus=True)
        self.assertEqual(app.files_tree.get_children(), (second, third))
        self.assertEqual(values[second]["status"], "本轮排队")

        tree_set(third, "status", "正在生成语音 ⠋")
        app.refresh_chapter_view()
        self.assertEqual(app.files_tree.get_children(), (third, second))
        app.set_chapter_filter("正在处理")
        self.assertEqual(app.files_tree.get_children(), (third,))
        for removed_status in ("本轮排队", "正在检查"):
            self.assertNotIn(removed_status, CHAPTER_STATUS_FILTERS)
            self.assertEqual(chapter_status_group(removed_status), removed_status)
            app.set_chapter_filter(removed_status)
            self.assertEqual(app._chapter_filter, "全部状态")
            self.assertEqual(set(app.files_tree.get_children()), {first, second, third})
        with tempfile.TemporaryDirectory() as directory:
            app.txt_dir = Mock()
            app.txt_dir.get.return_value = directory
            self.assertEqual(app.get_selected_files(), [first, third])

    def test_bulk_selection_uses_filtered_rows_and_counts_hidden_selection(self):
        app = FileManagerMixin()
        app._chapter_filter = '未生成'
        app.selection_states = {'001.txt': True, '002.txt': False, '003.txt': True}
        app.files_tree = Mock()
        app.files_tree.get_children.return_value = ('002.txt', '003.txt')
        app.files_info_var = Mock()
        app._manual_selection_overrides = set()
        app.checkbox_checked_image, app.checkbox_unchecked_image = 'checked', 'unchecked'

        app.invert_selection()
        self.assertEqual(app.selection_states, {'001.txt': True, '002.txt': True, '003.txt': False})
        app.files_info_var.set.assert_called_with('显示 2 章 · 已选 2 章（含隐藏 1 章）')
        app.select_all_files()
        self.assertTrue(all(app.selection_states.values()))
        app.unselect_all_files()
        self.assertEqual(app.selection_states, {'001.txt': True, '002.txt': False, '003.txt': False})
        self.assertEqual(app._manual_selection_overrides, {'002.txt', '003.txt'})

        app.files_tree.get_children.return_value = ()
        app.select_all_files()
        app.files_info_var.set.assert_called_with('显示 0 章 · 已选 1 章（含隐藏 1 章）')
        app._chapter_filter = '全部状态'
        app.files_tree.get_children.return_value = tuple(app.selection_states)
        app.unselect_all_files()
        app.files_info_var.set.assert_called_with('已选 0/3 章')

    def test_dragging_separator_preserves_combined_width_and_both_minimums(self):
        app = FileManagerMixin()
        app.files_tree = MagicMock()
        app.files_tree.__getitem__.return_value = ('name', 'est', 'size', 'chars')
        app._chapter_column_drag = None
        widths = {'#3': dict(width=80, minwidth=55, stretch=False),
                  '#4': dict(width=80, minwidth=48, stretch=False),
                  'name': dict(width=330, minwidth=120, stretch=True)}

        def column(column_id, option=None, **settings):
            widths[column_id].update(settings)
            return widths[column_id].get(option)

        app.files_tree.identify_region.return_value = 'separator'
        app.files_tree.identify_column.return_value = '#3'
        app.files_tree.column.side_effect = column
        press = SimpleNamespace(x=400, y=8)
        self.assertEqual(app._on_tree_click(press), 'break')
        app.finish_chapter_column_drag(press)
        self.assertTrue(widths['name']['stretch'])

        self.assertEqual(app._on_tree_click(press), 'break')
        self.assertEqual(app.drag_chapter_column(SimpleNamespace(x=428)), 'break')
        self.assertEqual(widths['#3']['width'], 108)
        self.assertEqual(widths['#4']['width'], 52)
        self.assertEqual(widths['name']['width'], 330)
        self.assertEqual(app.drag_chapter_column(SimpleNamespace(x=490)), 'break')
        self.assertEqual((widths['#3']['width'], widths['#4']['width']), (112, 48))
        self.assertEqual(app.finish_chapter_column_drag(SimpleNamespace(x=340)), 'break')
        self.assertEqual((widths['#3']['width'], widths['#4']['width']), (55, 105))
        self.assertIsNone(app.drag_chapter_column(SimpleNamespace(x=428)))
        app.files_tree.identify_column.return_value = '#4'
        self.assertEqual(app._on_tree_click(press), 'break')
        self.assertIsNone(app._chapter_column_drag)


if __name__ == "__main__":
    unittest.main()
