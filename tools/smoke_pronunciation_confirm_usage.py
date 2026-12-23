"""隔离测试主动确认、保存和回到原句，不调用语音服务。"""
import sys
import tempfile
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audio_processor import prepare_reading_text
from pronunciation_check import literal_findings
from pronunciation_context import make_occurrence
from pronunciation_dialog import PronunciationDialog
from pronunciation_store import PronunciationStore, book_key, resolve_rules
from ui_dialogs import ConfirmUsageDialog
from smoke_pronunciation_ui import wait


def main():
    root = tk.Tk()
    root.withdraw()
    errors = []
    root.report_callback_exception = lambda *args: errors.append(''.join(traceback.format_exception(*args)))
    with tempfile.TemporaryDirectory() as tmp, patch('pronunciation_dialog.ask_replace_reading', return_value=True) as replace:
        book = Path(tmp)/'book'
        book.mkdir()
        source = '001.txt'
        store = PronunciationStore(book.parent/'rules.json')
        app = SimpleNamespace(root=root, txt_dir=tk.StringVar(value=str(book)),
                              engine_var=tk.StringVar(value='Edge（需联网）'), voice_var=tk.StringVar(value='晓晓(女)'),
                              speed_var=tk.DoubleVar(value=1), pitch_var=tk.IntVar(value=0),
                              volume_var=tk.IntVar(value=100), edge=Mock(), current_qwen_options=lambda: None,
                              checkbox_checked_image='', checkbox_unchecked_image='')
        def start(raw, term, rules=None):
            (book/source).write_text(raw)
            if rules is not None:
                store.save(rules)
            ed = PronunciationDialog(app, store)
            ed.check_panel.view.set('全部候选')
            ed.check_panel.set_groups([[dict(i, category='词典参考') for i in literal_findings(raw, term, source)]])
            root.update()
            return ed

        def spoken():
            return prepare_reading_text((book/source).read_text(), '', True, resolve_rules(store.load(), '', book), source)

        def respond(choice):
            # 操作真正的确认窗口；不能在多种用法中擅自选第一项。
            dialog = next(w for w in ed.window.winfo_children() if isinstance(w, ConfirmUsageDialog))
            try:
                if choice is None:
                    return
                if len(dialog.options) > 1:
                    assert dialog.join_button.instate(['disabled']) and not dialog.choice.get()
                    def widgets(parent):
                        for w in parent.winfo_children():
                            yield w
                            yield from widgets(w)
                    next(w for w in widgets(dialog) if isinstance(w, ttk.Radiobutton)
                         and str(w.cget('value')) == choice).invoke()
                assert dialog.choice.get() == choice
                dialog.join_button.invoke()
            finally:
                if dialog.winfo_exists():
                    dialog.cancel()

        raw = '此人好色胆。他风流好色。除了好色无情。已经选好色号。'
        term = '好色'
        shared = dict(id='group', term=term, replacement='号色', book=book_key(book), enabled=True,
                      engine='Edge', reading='', voice='晓晓(女)', match_usage='lust', sample=raw, validation='测试')
        old = dict(shared, id='old', replacement=term, use_original=True)
        del old['match_usage']
        (book/source).write_text(raw)
        local = dict(old, id='local', replacement='号色', use_original=False,
                     occurrence=make_occurrence(book, source, raw.index(term), term))
        ed = start('他风流好色。已经选好色号。他好色胆。除了好色无情。', term, [old])
        ed.activate_version_tab(1)
        ed.replacement_display.set('号色')
        ed.scope_radios[1].invoke()
        wait(root, lambda: ed.count_link.cget('text') == '（1/4 处）', '范围明细未显示')
        assert '2 处用法待确认' in ed.match_text.get() and '1 处保留现有读法' in ed.match_text.get()
        ed.show_book_matches()
        wait(root, lambda: ed.manual_panel.job is None, '未展开匹配列表')
        assert ed.occurrence_position == 2 and ed.dirty() and store.load() == [old], errors
        assert '好色胆' in ed.current_items[0]['context'] and '无情' in ed.current_items[1]['context']
        assert '2 处用法待确认' in ed.manual_panel.status.get()
        assert ed.scope.get() == ed.book_label and ed.compose_sentence()[1] == '他风流号色。'
        ed.restore_saved_choice()
        assert ed.close() and store.load() == [old]
        print('PASS: 共享分数、区分跨词与未知位置、待确认排前、查看数字不写入草稿')
        ed = start(raw, term, [shared, old, local])
        before = store.path.read_bytes()
        root.after(60, respond, None)
        ed.scope_radios[1].invoke()
        assert ed.scope.get() == ed.here_label and not ed.dirty() and not errors, errors
        root.after(60, respond, 'lust')
        ed.scope_radios[1].invoke()
        assert ed.scope.get() == ed.book_label and ed.dirty(), (ed.status.get(), errors)
        assert store.path.read_bytes() == before and '号色胆' in ed.compose_sentence()[1]
        ed.next_btn.invoke()
        root.update()
        assert old in store.load() and not replace.called, (ed.status.get(), replace.call_args, errors)
        assert len(store.load()) == 2 and spoken() == '此人号色胆。他风流号色。除了好色无情。已经选好色号。'
        assert ed.close()
        ed = start(raw, term)
        assert ed.current_id == 'group' and ed.scope.get() == ed.book_label, (ed.current_id, ed.scope.get(), errors)
        with patch('pronunciation_dialog.ConfirmUsageDialog') as modal:
            ed.scope_radios[1].invoke()
            ed.next_btn.invoke()
            ed.next_btn.invoke()
            root.update()
            assert not modal.called and ed.occurrence_position == 2 and ed.current_id == 'old'
            modal.return_value.result = 'lust'
            ed.scope_radios[1].invoke()
            ed.activate_version_tab(1)
            ed.replacement_display.set('号色')
            assert '号色无情' in ed.compose_sentence()[1]
            assert modal.call_count == 1 and ed.dirty()
            ed.next_btn.invoke()
            root.update()
            assert ed.occurrence_position == 3 and not replace.called, (ed.status.get(), errors)
            ed.scope_radios[1].invoke()
            assert modal.call_count == 1 and ed.scope.get() == ed.here_label
            assert old in store.load() and spoken() == '此人号色胆。他风流号色。除了号色无情。已经选好色号。'
            assert len(next(r for r in store.load() if r['id']=='group')['confirmed_positions']) == 2
            ed.previous_btn.invoke()
            ed.previous_btn.invoke()
            ed.scope_radios[1].invoke()
            ed.replacement_display.set('浩色')
            assert ed.commit_current(), ed.status.get()
            assert replace.called and spoken() == '此人浩色胆。他风流浩色。除了浩色无情。已经选好色号。'
        assert ed.close()
        print('PASS: 取消、局部加入、重开、先范围后编辑、重复加入、改共享读法、保护色号和通用旧记录')

        raw = '他还给我。她把书还给我。她还给孩子买了书。'
        ed = start(raw, '还给', [])
        ed.activate_version_tab(1)
        ed.replacement_display.set('环给')
        root.after(60, respond, 'return')
        ed.scope_radios[2].invoke()
        assert not errors and ed.scope.get() == '所有书籍', (errors, ed.status.get())
        assert ed.commit_current(), ed.status.get()
        assert spoken() == '他环给我。她把书环给我。她还给孩子买了书。'
        assert ed.close()
        print('PASS: 多用法不默认选择，明确选择归还后只共享对应含义')

        raw = '他好色无情。他风流好色。'
        (book/source).write_text(raw)
        origin = dict(make_occurrence(book, source, 1, term), book=book_key(book))
        legacy = dict(old, origin=origin)
        ed = start(raw, term, [legacy])
        assert ed.scope.get() == ed.book_label and not ed.dirty()
        with patch('pronunciation_dialog.ConfirmUsageDialog') as modal:
            modal.return_value.result = 'lust'
            ed.scope_radios[1].invoke()
            assert ed.dirty() and ed.commit_current() and not ed.dirty(), ed.status.get()
            assert len(store.load()) == 2 and legacy in store.load() and spoken() == raw
        assert ed.close()

        for order in ('先分词', '先范围', '退回本处', '保留原音', '重新选词'):
            ed = start('此人好色胆。他风流好色。', term, [])
            with patch('pronunciation_dialog.ConfirmUsageDialog') as modal:
                modal.return_value.result = 'lust'
                if order == '先分词':
                    ed.activate_version_tab(1)
                    ed.choose_reading('好\u2060色', 'manual')
                ed.scope_radios[1].invoke()
                if order == '重新选词':
                    ed.select_keyword('好色胆', 2)
                    assert ed.scope.get() == ed.here_label and not ed._pending_usage
                elif order != '保留原音':
                    ed.activate_version_tab(1)
                    ed.choose_reading('好\u2060色', 'manual')
                    if order == '退回本处':
                        ed.scope_radios[0].invoke()
                assert not store.load() and modal.call_count == 1, (order, ed.fields['term'].get(), errors)
                assert ed.commit_current(), (order, ed.status.get(), errors)
                if order == '重新选词':
                    assert not store.load()
                elif order == '退回本处':
                    assert spoken() == '此人好\u2060色胆。他风流好色。' and 'confirmed_positions' not in store.load()[0]
                elif order == '保留原音':
                    assert store.load()[0]['use_original'] and store.load()[0]['confirmed_positions']
                else:
                    assert spoken() == '此人好\u2060色胆。他风流好\u2060色。'
            assert ed.close()
        ed = start('此人好色胆。他风流好色。', term)
        assert ed.fields['term'].get() == '好色胆' and not ed._pending_usage and not store.load()
        assert ed.close()
        # 曾为绕开限制建立的长词例外，必须先确认才允许短词接管这一处。
        raw = '他好色胆。他风流好色。'
        (book/source).write_text(raw)
        wide = dict(local, term='好色胆', replacement='号色胆',
                    occurrence=make_occurrence(book, source, 1, '好色胆'))
        long_shared = dict(wide, id='wide')
        del long_shared['occurrence']
        ed = start(raw, term, [shared, old, wide, long_shared])
        before = store.path.read_bytes()
        with patch('pronunciation_dialog.ConfirmUsageDialog') as modal:
            modal.return_value.result = 'lust'
            for agree in (False, True):
                replace.reset_mock()
                replace.return_value = agree
                ed.select_keyword(term, 1)
                ed.activate_version_tab(1)
                ed.replacement_display.set('号色')
                ed.scope_radios[1].invoke()
                assert ed.commit_current() == agree, (ed.status.get(), errors)
                assert replace.called and '好色胆' in replace.call_args.args[1]
                if not agree:
                    assert store.path.read_bytes() == before
            assert long_shared in store.load() and old in store.load() and wide not in store.load()
            assert spoken() == '他号色胆。他风流号色。'
        assert ed.close()
        assert not errors, errors
        app.edge.text_to_speech.assert_not_called()
        print('PASS: 分词与范围互换、退回仅此处、重新选词、保留原音')
    root.destroy()


if __name__ == '__main__':
    main()
