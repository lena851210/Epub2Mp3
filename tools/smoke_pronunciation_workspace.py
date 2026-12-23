"""2.3.2 读音工作台验收。只读写临时书籍，不连接朗读服务。"""
import sys
import tempfile
import time
import tkinter as tk
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pronunciation_dialog import PronunciationDialog
from pronunciation_store import PronunciationStore, resolve_rules
from pronunciation_scan_dialog import scan_book_groups
from audio_processor import prepare_reading_text
from smoke_pronunciation_ui import wait, visible


def main():
    with tempfile.TemporaryDirectory(prefix='reading-workspace-') as tmp:
        base = Path(tmp)
        book = base / 'book'
        book.mkdir()
        texts = {'110.txt': '他穿着很体面。她擦着眼泪离开。她着眼将来。' + '他握着笔，想了想。'*16,
                 '112.txt': '她穿着整齐。他握着笔，停住了。他握着笔杆。她背着手。又站着装死。'}
        for name, text in texts.items():
            (book/name).write_text(text, encoding='utf-8')
        root = tk.Tk()
        root.withdraw()
        errors = []
        root.report_callback_exception = lambda *args: errors.append(''.join(traceback.format_exception(*args)))
        app = SimpleNamespace(root=root, txt_dir=tk.StringVar(value=str(book)),
                              engine_var=tk.StringVar(value='Edge（需联网）'), voice_var=tk.StringVar(value='晓晓(女)'),
                              speed_var=tk.DoubleVar(value=.87), pitch_var=tk.IntVar(value=-15),
                              volume_var=tk.IntVar(value=100), edge=Mock(), current_qwen_options=lambda: None,
                              checkbox_checked_image='', checkbox_unchecked_image='')
        store = PronunciationStore(base/'rules.json')
        store.save([])
        qwen_before = PronunciationStore(store.path, 'Qwen').load()
        def open_editor():
            ed = PronunciationDialog(app, store)
            ed.check_panel.set_groups(scan_book_groups(book))
            root.update()
            return ed

        def search(term):
            manual = ed.manual_panel
            manual.query.set(term)
            manual.search_btn.invoke()
            wait(root, lambda: manual.job is None and bool(ed.current_items), '查找超时 '+str(errors))
            root.update()
            assert not errors, errors
            return manual

        ed = open_editor()
        panel = ed.check_panel
        listing = panel.listing
        rows = listing.get_children()
        chosen = next(r for r in rows if listing.set(r, 'term') == '穿着')
        listing.selection_set(chosen)
        panel.select()
        assert ed.current_items[ed.occurrence_position]['source'] == '110.txt'
        ed.choose_version('corrected')
        ed.fields['replacement'].set('穿浊')
        assert ed.dirty() and not store.load()
        until = time.monotonic() + 1
        wait(root, lambda: time.monotonic() >= until and ed._counted_term == '穿着', '编辑时同词数超时')
        ed.count_link.event_generate('<Button-1>')
        wait(root, lambda: ed.manual_panel.job is None and len(ed.manual_panel.results)==2, '未定位两处')
        ed.manual_panel.approval.set('未审核')
        ed.manual_panel.filter_results()
        root.update()
        assert ed.dirty() and not store.load() and ed.fields['replacement'].get() == '穿浊', errors
        ed.manual_panel.clear_btn.invoke()
        root.update()
        assert ed.dirty() and not store.load() and ed.fields['replacement'].get() == '穿浊', errors
        assert listing.selection()==(chosen,) and len(rows)>1, (rows, listing.selection(),errors)
        direction = 1 if ed.occurrence_position==0 else -1
        ed.move_occurrence(direction)
        root.update()
        assert store.load() and not ed.dirty() and listing.selection()!=(chosen,), (ed.status.get(),errors)
        ed.move_occurrence(-direction)
        root.update()
        assert ed.fields['term'].get() == '穿着', (ed.fields['term'].get(),listing.selection(),errors)
        assert listing.get_children() == rows and listing.set(chosen, 'status') == '已核准'
        assert all('112' not in listing.set(r,'chapter') for r in rows if listing.set(r,'term')=='穿着')
        wait(root, lambda: ed._counted_term == '穿着', '同词数超时')
        assert ed.count_link.cget('text') == '（2 处）'
        before = store.path.read_bytes()
        ed.count_link.event_generate('<Button-1>')
        wait(root, lambda: ed.manual_panel.job is None and len(ed.manual_panel.results)==2, '未定位两处')
        assert ed.scope.get() == ed.here_label
        assert ed.manual_panel.listing.set('1', 'status') == '未审核'
        ed.manual_panel.clear_btn.invoke()
        root.update()
        assert listing.get_children()==rows and listing.selection()==(chosen,)
        guide_row = next(r for r in rows if listing.set(r, 'term') == '握着笔')
        listing.selection_set(guide_row)
        panel.select()
        ed.choose_version('corrected')
        ed.scope_radios[1].invoke()
        wait(root, lambda: ed._counted_term == '握着笔', '建议样句同词数超时')
        ed.show_book_matches()
        wait(root, lambda: ed.manual_panel.job is None and len(ed.manual_panel.results)==18, '全书位置超时')
        ed.manual_panel.clear_btn.invoke()
        root.update()
        assert listing.selection() == (guide_row,) and not ed.dirty() and ed.scope.get() == ed.book_label
        assert store.path.read_bytes()==before and not app.edge.text_to_speech.called
        m = search('着眼')
        assert ed.version.get()=='original'
        ed.sample_text.tag_add('sel','1.1','1.5')
        ed.sample_text.event_generate('<ButtonRelease-1>', x=20, y=10)
        root.update()
        assert ed.fields['term'].get()=='擦着眼泪' and m.listing.set('0','term')=='擦着眼泪', errors
        assert ed.version.get()=='original' and not ed.reading_dirty() and ed.keywords.pending
        assert m.listing.set('0','status')=='未审核' and m.listing.set('1','term')=='着眼'
        ed.move_occurrence(1)
        ed.keyword_entry.delete(0,'end')
        ed.keyword_entry.insert(0,'着眼将来')
        wait(root,lambda:m.listing.set('1','term')=='着眼将来','键入关键词未生效')
        assert store.path.read_bytes()==before
        assert ed.close()
        ed=open_editor()
        assert all(item['term'] != '穿着' for item in ed.check_panel.locations)
        m=search('着眼')
        assert ed.fields['term'].get()=='擦着眼泪'
        ed.move_occurrence(1)
        assert ed.fields['term'].get()=='着眼将来' and ed.target_offset()==texts['110.txt'].index('着眼将来')
        ed.fields['term'].set('原句里没有')
        assert not ed.commit_keyword()
        ed.reset_keyword()
        assert store.path.read_bytes()==before
        m.set_chapters(('112.txt',))
        search('握着笔')
        assert len(m.results)==2
        wait(root,lambda:ed._counted_term=='握着笔','全书数量未更新')
        assert ed.count_link.cget('text')=='（18 处）'
        ed.show_book_matches()
        wait(root,lambda:m.job is None and len(m.results)==18,'全书位置不全')
        assert ed.occurrence_position==16 and m.listing.selection()==('16',)
        assert ed.scope.get()==ed.here_label and store.path.read_bytes()==before
        app.edge.text_to_speech.assert_not_called()
        assert not errors, errors
        print('PASS: 代表句固定、独立选词、跨窗口重开、18 处全书搜索与当前位置')

        def check_layout(*extra):
            root.update()
            page = ed.version_pages[ed.version_tabs.index('current')]
            assert ed.editor_canvas.yview() == (0.0, 1.0), ed.editor_canvas.yview()
            for widget in (*ed.scope_radios, ed.original_btn, *extra):
                visible(ed, widget)
                x = widget.winfo_rootx() - page.winfo_rootx()
                y = widget.winfo_rooty() - page.winfo_rooty()
                assert 0 <= x and x + widget.winfo_width() <= page.winfo_width(), widget
                assert 0 <= y and y + widget.winfo_height() <= page.winfo_height(), widget
            for button in (ed.previous_btn, ed.next_btn):
                visible(ed, button)
                gap = page.winfo_rooty() + page.winfo_height() - button.winfo_rooty() - button.winfo_height()
                assert 0 <= gap <= 2, gap
                assert ed.editor_canvas.winfo_rooty() + ed.editor_canvas.winfo_height() <= button.winfo_rooty()
            return (page.winfo_height(), [(w.winfo_rootx(), w.winfo_rooty()) for w in (ed.previous_btn, ed.next_btn)])

        for size in ('980x620', '1020x650'):
            ed.window.geometry(size)
            nav = check_layout()
            ed.choose_version('corrected')
            assert check_layout(ed.candidate_btn, ed.reading_picker, ed.replacement_entry) == nav
            def positions():
                return [(w.winfo_rootx(), w.winfo_rooty(), w.winfo_width()) for w in
                        (ed.reading_picker, ed.replacement_entry, ed.candidate_btn, ed.scope_radios[0])]
            ed.replacement_entry.insert(0, '握这笔')
            ed.scope_radios[1].invoke()
            wait(root, lambda: ed._counted_term == '握着笔', '未刷新本书范围')
            assert check_layout(ed.replacement_entry, ed.count_link, ed.candidate_btn, ed.save_hint_label) == nav
            switch_position = positions()
            ed.reading_menu.invoke(0)
            root.update()
            assert ed.replacement_entry.get() == '握着｜笔'
            assert positions() == switch_position, (positions(), switch_position)
            ed.choose_version('original')
            assert check_layout(ed.count_link, ed.save_hint_label) == nav
            assert not ed.setup_frame.winfo_ismapped()
            assert store.path.read_bytes() == before and not errors, errors
            ed.restore_saved_choice()
            wait(root, lambda: ed._counted_term == '握着笔', '未恢复同词数量')
        print('PASS: 两种窗口尺寸下，修改范围和试听在选项卡内，切换读法和显示提示时翻页坐标不变')
        ed.choose_version('corrected')
        root.update()
        assert ed.setup_frame.winfo_ismapped() and not ed.replacement_entry.get()
        assert ed.reading_menu.entrycget(0, 'label') == '握着｜笔'
        for widget in (ed.reading_picker, ed.replacement_entry, ed.keyword_entry, ed.count_link):
            visible(ed, widget)
        ed.scope_radios[1].invoke()
        assert not ed.dirty() and not app.edge.text_to_speech.called
        wait(root, lambda: ed._counted_term=='握着笔', '待采用时未显示数量')
        ed.show_book_matches()
        wait(root, lambda: m.job is None, '待采用时未显示位置')
        assert not ed.dirty() and ed.scope.get()==ed.book_label and ed.occurrence_position==16
        ed.reading_menu.invoke(0)
        assert ed.compose_sentence()[1] == '他握着\u2060笔，停住了。'
        with patch('pronunciation_dialog.subprocess.Popen') as player, patch('pronunciation_dialog.platform.system',return_value='Darwin'):
            player.return_value.poll.return_value=0
            player.return_value.returncode=0
            ed.candidate_btn.invoke()
            wait(root,lambda:not ed.busy,'推荐试听未结束')
            assert app.edge.text_to_speech.call_args.args[0]=='他握着\u2060笔，停住了。'
            ed.replacement_entry.delete(0, 'end')
            ed.replacement_entry.insert(0, '握这笔')
            for index, expected in [(None, '握这笔'), (0, '握着\u2060笔'), (2, '握这笔')]:
                if index is not None:
                    ed.reading_menu.invoke(index)
                root.update()
                assert ed.scope.get() == ed.book_label
                assert ed.candidate_btn.cget('text') == '试听纠音'
                assert ed.replacement_entry.get() == expected.replace('\u2060', '｜')
                app.edge.text_to_speech.reset_mock()
                ed.candidate_btn.invoke()
                wait(root, lambda: not ed.busy, '切换方式后试听未结束')
                assert app.edge.text_to_speech.call_args.args[0] == '他' + expected + '，停住了。'
                assert store.path.read_bytes() == before
            ed.replacement_entry.delete(0, 'end')
            assert not ed.dirty()
        assert store.path.read_bytes()==before
        ed.move_occurrence(1)
        ed.choose_version('corrected')
        root.update()
        assert ed.setup_frame.winfo_ismapped() and not ed.guide_text()
        assert not ed.replacement_entry.get()
        ed.move_occurrence(-1)
        assert store.path.read_bytes()==before
        ed.choose_version('corrected')
        root.update()
        assert ed.replacement_entry.winfo_ismapped()
        ed.reading_menu.invoke(0)
        assert ed.dirty() and store.path.read_bytes()==before
        ed.scope_radios[1].invoke()
        assert store.path.read_bytes() == before
        ed.previous_btn.invoke()
        ed.next_btn.invoke()
        root.update()
        assert ed.replacement_entry.get() == '握着｜笔' and not ed.dirty()
        assert m.listing.set('0','status')=='遵循记录'
        assert m.listing.set('16','status')=='已核准'
        assert m.listing.set('17','status')=='未审核'
        rules=resolve_rules(store.load(),'',book)
        spoken=prepare_reading_text(texts['112.txt'],'',True,rules,source='112.txt')
        assert '握着\u2060笔，' in spoken and '握着笔杆' in spoken
        assert not errors,errors
        assert ed.close()
        ed=open_editor()
        search('握着笔')
        assert ed.replacement_entry.get() == '握着｜笔' and not ed.dirty()
        assert ed.scope.get() == ed.here_label
        before = store.load()
        ed.activate_version_tab(0)
        assert ed.dirty() and store.load() == before
        ed.manual_panel.listing.selection_set('1')
        root.update()
        assert ed.occurrence_position == 1 and not ed.dirty() and len(store.load()) == len(before)+1
        assert all(rule in store.load() for rule in before)
        assert ed.scope.get() == ed.here_label
        ed.activate_version_tab(0)
        assert ed.dirty()
        assert ed.close()
        assert len(store.load()) == len(before)+2 and all(rule in store.load() for rule in before)
        raw = '他在城里当差，风雨无阻，天色刚亮，她在前厅当差，忙到日落，才回去。'
        texts['113.txt'] = raw
        (book/'113.txt').write_text(raw, encoding='utf-8')
        before = store.path.read_bytes()
        ed = open_editor()
        ed.check_panel.view.set('全部候选')
        root.update()
        assert ed.check_panel.status.get() == '' and not ed.check_panel.footer.winfo_ismapped()
        search('当差')
        ed.next_btn.invoke()
        root.update()
        assert ed.fields['sample'].get() == '天色刚亮，她在前厅当差，忙到日落，'
        ed.sample_text.delete('1.0', '1.5')
        ed.sample_text.delete('1.6', 'end')
        root.update()
        assert ed.fields['sample'].get() == '她在前厅当差' and not ed.dirty()
        assert ed.preview_finding()['offset'] == raw.rindex('当差')
        with patch('pronunciation_dialog.subprocess.Popen') as player, patch('pronunciation_dialog.platform.system',return_value='Darwin'):
            player.return_value.poll.return_value = player.return_value.returncode = 0
            ed.original_btn.invoke()
            wait(root, lambda: not ed.busy, '删减试听未结束')
            assert app.edge.text_to_speech.call_args.args[0] == '她在前厅当差'
        ed.restore_sample_btn.invoke()
        root.update()
        assert ed.fields['sample'].get() == raw and ed.target_offset() == raw.rindex('当差')
        assert ed.close() and store.path.read_bytes() == before
        print('PASS: 去掉重复总数，自动缩短长句，手动删减、试听、恢复均保持原位置和原记录')
        texts['114.txt'] = '师父常说，干一行爱一行。她眯着眼看报。'
        (book/'114.txt').write_text(texts['114.txt'], encoding='utf-8')
        ed = open_editor()
        panel = ed.check_panel
        for view in ('建议样句', '全部候选'):
            panel.view.set(view)
            root.update()
            ids = [r for r in panel.listing.get_children() if panel.listing.set(r, 'term') == '干一行爱一行']
            assert len(ids) == 1, (view, ids, errors)
            panel.listing.selection_set(ids[0])
            panel.select()
            ed.choose_version('corrected')
            root.update()
            assert ed.fields['term'].get() == '干一行爱一行' and not ed.dirty()
            ed.reading_menu.invoke(0)
            assert ed.compose_sentence()[1] == '师父常说，干一航爱一航。'
            ed.replacement_entry.delete(0, 'end')
        search('眯着眼')
        ed.choose_version('corrected')
        ed.reading_menu.invoke(0)
        assert ed.compose_sentence()[1] == '她眯着\u2060眼看报。'
        ed.replacement_entry.delete(0, 'end')
        assert ed.close() and store.path.read_bytes() == before
        print('PASS: 样句和全部候选展示完整同音词组，主动查找可试读眯着眼')
        store=PronunciationStore(store.path,'Qwen')
        app.engine_var.set('Qwen（本地）')
        app.current_qwen_options=lambda: {}
        ed=open_editor()
        search('握着笔')
        ed.choose_version('corrected')
        root.update()
        assert ed.setup_frame.winfo_ismapped() and not ed.guide_text()
        assert not ed.reading_picker.instate(['!disabled']) and ed.reading_menu.index('end') is None
        assert store.load() == qwen_before
        assert ed.close()
        assert all((book/name).read_text(encoding='utf-8')==value for name,value in texts.items())
        assert not errors,errors
        root.destroy()
        print('PASS: Edge 主动试听、未采用不保存、推荐与自定义、共享例外、Qwen 隔离')


if __name__ == '__main__':
    main()
