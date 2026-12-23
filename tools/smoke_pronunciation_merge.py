"""临时书稿与独立词库，验证原生关键词编辑、取消合并、确认与恢复。"""
import sys
import tempfile
import tkinter as tk
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pronunciation_dialog import PronunciationDialog
from pronunciation_store import PronunciationStore
from pronunciation_choices import original_choice_rule
from pronunciation_check import literal_findings
from pronunciation_workflow import origin_for
from ui_dialogs import MergeReadingDialog
from smoke_pronunciation_ui import wait


def main():
    root = tk.Tk()
    root.withdraw()
    errors = []
    root.report_callback_exception = lambda *args: errors.append(''.join(traceback.format_exception(*args)))
    with tempfile.TemporaryDirectory(prefix='keyword-merge-') as tmp:
        book = Path(tmp) / 'book'
        book.mkdir()
        store = PronunciationStore(Path(tmp) / 'rules.json')
        rules = []
        for i, term in enumerate(['擦着眼泪', '擦着眼', '擦着眼泪', '擦着眼']):
            raw = '她' + term + '说。'
            source = f'{i+1:03}.txt'
            (book / source).write_text(raw, encoding='utf-8')
            if i < 2:
                finding = literal_findings(raw, term, source)[0]
                rule = dict(original_choice_rule(book, finding, []), id=str(i),
                            origin=origin_for(finding, book))
                rule.pop('occurrence')
                rules.append(rule)
        rules.append(dict(rules[0], id='global', book=''))
        store.save(rules)
        before = store.path.read_bytes()
        app = SimpleNamespace(root=root, txt_dir=tk.StringVar(value=str(book)),
                              engine_var=tk.StringVar(value='Edge（需联网）'), voice_var=tk.StringVar(value='晓晓(女)'),
                              speed_var=tk.DoubleVar(value=1), pitch_var=tk.IntVar(value=0),
                              volume_var=tk.IntVar(value=100), edge=Mock(), current_qwen_options=lambda: None,
                              checkbox_checked_image='', checkbox_unchecked_image='')

        def search():
            m = ed.manual_panel
            m.query.set('擦着眼')
            m.search_btn.invoke()
            wait(root, lambda: m.job is None and len(m.results) == 4, '搜索未完成')
            m.listing.selection_set('2')
            wait(root, lambda: ed.occurrence_position == 2 and m.listing.selection() == ('2',),
                 '列表选中第 3 处后编辑区未同步', seconds=3)
            return m.listing

        def check(term):
            root.update()
            assert ed.keyword_entry.get() == listing.set('2', 'term') == term, (ed.keyword_entry.get(), errors)
            assert ed.sample_text.get('term.first', 'term.last') == term
            assert ed.target_offset() == 1
            assert not errors, errors

        ed = PronunciationDialog(app, store)
        root.update()
        listing = search()
        check('擦着眼泪')
        ed.keyword_entry.delete(3, tk.END)
        wait(root, lambda: not ed._keyword_input, '输入未完成')
        check('擦着眼')
        assert ed.merge_btn.winfo_ismapped()
        ed.keyword_entry.insert(tk.END, '泪')
        ed.commit_keyword()
        check('擦着眼泪')
        assert not ed.merge_btn.winfo_ismapped()
        ed.sample_text.tag_add('sel', '1.1', '1.4')
        ed.sample_text.event_generate('<ButtonRelease-1>', x=15, y=9)
        check('擦着眼')
        ed.next_btn.invoke()
        ed.previous_btn.invoke()
        check('擦着眼')
        assert ed.close()
        assert store.path.read_bytes() == before
        ed = PronunciationDialog(app, store)
        root.update()
        listing = search()
        check('擦着眼')
        ed.scope_radios[1].invoke()
        root.update()
        assert not ed.reading_dirty() and ed.merge_btn.winfo_ismapped()

        class InspectMerge(MergeReadingDialog):
            def check_preview(self):
                super().check_preview()
                if self.future.done() and self.poll_job is None:
                    self.update_idletasks()
                    previews.append(self.summary.cget('text'))
                    if confirm and self.preview:
                        self.confirm.invoke()
                    else:
                        self.cancel()

        previews = []
        with patch('pronunciation_dialog.MergeReadingDialog', InspectMerge):
            for confirm in (False, True):
                assert ed.merge_btn.winfo_ismapped(), errors
                ed.merge_btn.invoke()
                check('擦着眼')
                assert '2 章共 2 处' in previews[-1] and '共 4 处' in previews[-1], previews
                if not confirm:
                    assert store.path.read_bytes() == before
        assert not ed.merge_btn.winfo_ismapped()
        assert [listing.set(str(i), 'term') for i in range(4)] == ['擦着眼'] * 4
        assert [listing.set(str(i), 'status') for i in range(4)] == ['已核准']*2 + ['遵循记录']*2
        assert ed.close()
        ed = PronunciationDialog(app, store)
        root.update()
        listing = search()
        check('擦着眼')
        assert '已并入' in ed.tree.set('0', 'scope')
        ed.toggle_rule('0')
        root.update()
        assert sorted(store.load(), key=lambda r: r['id']) == [dict(r, engine='Edge') for r in rules]
        assert listing.set('0', 'term') == '擦着眼泪'
        # 在原核准位置删字后立刻合并，不依赖先翻页、关闭或改范围。
        listing.selection_set('0')
        root.update()
        assert ed.keyword_entry.get() == '擦着眼泪'
        ed.keyword_entry.delete(3, tk.END)
        wait(root, lambda: not ed._keyword_input, '原核准处删字未完成')
        assert ed.keywords.pending and ed.merge_btn.winfo_ismapped()
        with patch('pronunciation_dialog.MergeReadingDialog', InspectMerge):
            ed.merge_btn.invoke()
        root.update()
        assert '已并入' in ed.tree.set('0', 'scope'), (ed.status.get(), errors)
        assert listing.set('0', 'term') == '擦着眼'
        assert listing.set('0', 'status') == '已核准'
        merged = store.path.read_bytes()
        ed.next_btn.invoke()
        ed.previous_btn.invoke()
        root.update()
        assert ed.keyword_entry.get() == '擦着眼'
        assert ed.close()
        assert store.path.read_bytes() == merged
        assert not errors, errors
        root.destroy()
        print('PASS: 输入和拖选缩短、跨重启保存、取消与确认合并、两处核准和两处沿用、重开恢复。')


if __name__ == '__main__':
    main()
