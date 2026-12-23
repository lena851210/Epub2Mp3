"""用隔离的临时书籍验证不同点击顺序。使用真实 Tk 控件，不连接语音服务。"""
import sys
import tempfile
import time
import tkinter as tk
import traceback
from itertools import permutations
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audio_processor import prepare_reading_text
from pronunciation_check import literal_findings
from pronunciation_dialog import PronunciationDialog
from pronunciation_keywords import KeywordStore
from pronunciation_store import PronunciationStore, resolve_rules


def main():
    root = tk.Tk()
    root.withdraw()
    errors = []
    root.report_callback_exception = lambda *args: errors.append(''.join(traceback.format_exception(*args)))
    with tempfile.TemporaryDirectory(prefix='pronunciation-order-') as tmp, \
            patch('pronunciation_dialog.ask_unsaved_changes', return_value=None) as prompt, \
            patch('pronunciation_dialog.ask_replace_reading', return_value=True) as conflict:
        book = Path(tmp) / 'book'
        book.mkdir()
        source = '001.txt'
        app = SimpleNamespace(root=root, txt_dir=tk.StringVar(value=str(book)),
                              engine_var=tk.StringVar(value='Edge（需联网）'), voice_var=tk.StringVar(value='晓晓(女)'),
                              speed_var=tk.DoubleVar(value=1), pitch_var=tk.IntVar(value=0),
                              volume_var=tk.IntVar(value=100), edge=Mock(), current_qwen_options=lambda: None,
                              checkbox_checked_image='', checkbox_unchecked_image='')
        store = PronunciationStore(book.parent / 'rules.json')
        store.save([])
        ed = PronunciationDialog(app, store)
        panel = ed.check_panel
        panel.view.set('全部候选')
        root.update()

        def start(raw, term):
            ed.reset_form()
            (book / source).write_text(raw, encoding='utf-8')
            store.save([])
            ed.keywords = KeywordStore(book.parent / f'keys-{start.count}.json', book, store.engine)
            start.count += 1
            ed.refresh(update_readings=False)
            items = literal_findings(raw, term, source)
            panel.set_groups([[dict(it, category='词典参考') for it in items]])
            root.update()
            assert ed.fields['term'].get() == term, errors
            prompt.reset_mock()
            conflict.reset_mock()
            return items[0]['review_id']
        start.count = 0

        def select(text):
            start = ed.fields['sample'].get().index(text)
            ed.sample_text.tag_add('sel', f'1.0+{start}c', f'1.0+{start+len(text)}c')
            ed.sample_text.event_generate('<ButtonRelease-1>', x=12, y=8)

        def spoken():
            return prepare_reading_text((book/source).read_text(), '', True,
                                        resolve_rules(store.load(), '', book), source=source)
        def labels():
            menu = ed.reading_menu
            return [menu.entrycget(i, 'label') for i in range(menu.index('end')+1) if menu.type(i)=='command']

        def choose(label):
            menu = ed.reading_menu
            options = labels()
            assert options.count(label) == 1 and len(set(options)) == len(options), (options, label, errors)
            index = next(i for i in range(menu.index('end')+1)
                         if menu.type(i) == 'command' and menu.entrycget(i, 'label') == label)
            menu.invoke(index)
            assert ed.replacement_entry.get() == label, (ed.replacement_entry.get(), label, errors)

        raw = '她擦着眼泪离开。他擦着眼泪回来。她着眼将来。'
        scopes = (ed.here_label, ed.book_label, '所有书籍')
        for entry in ('空白', '自定义', '快速连点'):
            for scope in range(3):
                for sequence in permutations('原纠选域'):
                    order = ''.join(sequence)
                    row = start(raw, '着眼')
                    before = store.path.read_bytes()
                    for action in sequence:
                        if action == '选':
                            select('擦着眼泪')
                        elif action == '域':
                            ed.scope_radios[scope].invoke()
                        else:
                            ed.activate_version_tab(int(action == '纠'))
                            if entry != '空白' and action == '纠':
                                ed.fields['replacement'].set(ed.fields['term'].get().replace('着', '这'))
                        if entry != '快速连点':
                            root.update()
                        assert store.path.read_bytes() == before and not ed.keywords.path.exists()
                    root.update()
                    case = (entry, order, scope, ed.status.get(), errors)
                    assert panel.listing.set(row, 'term') == ed.fields['term'].get() == '擦着眼泪', case
                    assert ed.target_offset() == 1 and not prompt.called and not conflict.called, case
                    # 重选不同词组后，旧词的替换和范围不应带到新词。
                    corrected = entry != '空白' and order.index('纠') > max(order.index('原'), order.index('选'))
                    shared = scope if order.index('域') > order.index('选') else 0
                    assert ed.scope.get() == scopes[shared], case
                    if corrected:
                        assert ed.compose_sentence()[1] == '她擦这眼泪离开。', case
                    ed.next_btn.invoke()
                    root.update()
                    assert ed.occurrence_position == 1 and not prompt.called and not errors, case
                    expected = raw.replace('擦着眼泪', '擦这眼泪', 2 if shared else 1) if corrected else raw
                    assert spoken() == expected, (case, spoken())
                    assert ed.keywords.path.exists() and len(store.load()) <= 1, case
                    assert all(rule['term'] == '擦着眼泪' for rule in store.load()), case
                    assert panel.listing.set(row, 'reading') == ('纠音' if corrected else '原音'), case
                    after = store.path.read_bytes()
                    ed.previous_btn.invoke()
                    root.update()
                    assert ed.fields['term'].get() == '擦着眼泪' and ed.target_offset() == 1, case
                    assert store.path.read_bytes() == after and not ed.dirty(), case
        print('PASS: 24 种顺序 × 3 种范围 × 空白、自定义和快速连点，离开前无写入，离开后仅保存最终词组')
        start('他重重摔倒。困难重重。', '重重')
        ed.scope_radios[1].invoke()
        select('重重摔倒')
        root.update()
        assert not prompt.called and ed.fields['term'].get() == '重重摔倒', (ed.status.get(), prompt.call_args)
        assert not store.load() and ed.scope.get() == ed.here_label
        print('PASS: 不能全书应用的词可以直接改选')

        # 截图中的「着墨」没有内置推荐，菜单中的两个切分均可直接选用。
        for order in permutations(('自定义', '分词', '范围')):
            start('毛笔蘸着墨。又蘸着墨。', '着墨')
            ed.activate_version_tab(1)
            assert labels() == ['｜着墨', '着｜墨']
            before = store.path.read_bytes()
            for action in order:
                if action == '自定义':
                    ed.replacement_entry.delete(0, 'end')
                    ed.replacement_entry.insert(0, '这墨')
                elif action == '分词':
                    choose('着｜墨')
                    assert not ed.replacement_pinyin.get()
                else:
                    ed.scope_radios[1].invoke()
                assert store.path.read_bytes() == before
            expected = '着\u2060墨' if order.index('分词') > order.index('自定义') else '这墨'
            ed.activate_version_tab(0)
            ed.activate_version_tab(1)
            assert ed.scope.get() == ed.book_label and ed.candidate_btn.cget('text') == '试听纠音'
            assert ed.replacement_entry.get() == expected.replace('\u2060', '｜')
            assert ed.compose_sentence()[1] == '毛笔蘸' + expected + '。'
            ed.next_btn.invoke()
            root.update()
            assert spoken() == f'毛笔蘸{expected}。又蘸{expected}。', (order, errors)
            assert ed.replacement_entry.get() == expected.replace('\u2060', '｜')
            assert bool(store.load()[0].get('edge_split')) == ('\u2060' in expected)
            assert 'alternative' not in store.load()[0]
        print('PASS: 着墨的 6 种顺序，框内切分、试听和正式朗读文字一致，不保存中间输入')

        start('她沉着脸。又沉着脸。', '沉着脸')
        ed.activate_version_tab(1)
        ed.replacement_entry.insert(0, '沉这脸')
        ed.next_btn.invoke()
        ed.previous_btn.invoke()
        original = store.path.read_bytes()
        choose('沉着｜脸')
        ed.replacement_entry.insert('end', '色')
        root.update()
        assert ed.candidate_btn.instate(['disabled']) and not ed.commit_current()
        assert store.path.read_bytes() == original
        choose('沉着｜脸')
        ed.next_btn.invoke()
        ed.previous_btn.invoke()
        root.update()
        assert ed.replacement_entry.get() == '沉着｜脸'
        assert store.load()[0]['alternative'] == '沉这脸'
        choose('沉这脸')
        assert ed.compose_sentence()[1] == '她沉这脸。'
        ed.next_btn.invoke()
        assert spoken() == '她沉这脸。又沉着脸。'
        print('PASS: 已保存自定义改为分词后可找回，切分无效时不覆盖原记录')

        first = start('他握着笔，想了一会儿。她握着笔，写了一行字。', '着笔')
        ed.activate_version_tab(1)
        select('握着笔')
        ed.scope_radios[1].invoke()
        assert ed.guide_text() and not ed.replacement_entry.get() and not store.load()
        ed.fields['term'].set('握着')
        ed.next_btn.invoke()
        root.update()
        assert panel.listing.set(first, 'term') == '握着' and not ed._keyword_input
        assert ed.occurrence_position == 1 and ed.fields['term'].get() == '着笔'
        ed.previous_btn.invoke()
        assert ed.fields['term'].get() == '握着' and not store.load()
        print('PASS: 未采用的推荐不保存，快速翻页不串行')

        # 第一处建立共享纠音，第五处应默认仅修改自己，返回初始状态时保持零写入。
        many = '他揣着手。' * 18
        for broad in (1, 2):
            for keep_first in (True, False):
                first = start(many, '揣着手')
                ed.activate_version_tab(1)
                assert labels()[0] == '揣着｜手' and not ed.dirty()
                ed.fields['replacement'].set('揣这手')
                ed.scope_radios[broad].invoke()
                assert not store.load()
                ed.move_occurrence(4)
                root.update()
                assert ed.scope.get() == ed.here_label and not ed.dirty()
                assert panel.listing.set(panel.locations[4]['review_id'], 'status') == '遵循记录'
                assert spoken() == many.replace('着', '这')
                before = store.path.read_bytes()
                shared_rule, = store.load()
                ed.scope_radios[broad].invoke()
                ed.move_occurrence(1)
                ed.move_occurrence(-1)
                assert store.path.read_bytes() == before and ed.scope.get() == ed.here_label
                ed.activate_version_tab(0)
                ed.scope_radios[broad].invoke()
                ed.activate_version_tab(1)
                ed.scope_radios[0].invoke()
                assert not ed.dirty()
                ed.move_occurrence(1)
                ed.move_occurrence(-1)
                assert store.path.read_bytes() == before
                if keep_first:
                    ed.activate_version_tab(0)
                for index in (1, 2, 0):
                    ed.scope_radios[index].invoke()
                if not keep_first:
                    ed.activate_version_tab(0)
                assert store.path.read_bytes() == before and not conflict.called
                ed.move_occurrence(1)
                root.update()
                assert shared_rule in store.load() and len(store.load()) == 2
                assert spoken() == '他揣这手。'*4 + '他揣着手。' + '他揣这手。'*13
                assert not prompt.called and not conflict.called and not errors, errors
        print('PASS: 18 处同词，本书或跨书共享、默认仅此处、反悔、保留第 5 处原音，另 17 处不变')

        start('他握着笔，等她回来。她握着笔。', '握着笔')
        ed.activate_version_tab(1)
        ed.replacement_entry.insert(0, '握这笔')
        ed.scope_radios[1].invoke()
        choose('握着｜笔')
        choose('握着｜笔')
        assert ed.dirty() and not store.load()
        choose('握这笔')
        assert ed.scope.get() == ed.book_label
        choose('握着｜笔')
        choose('握这笔')
        assert not store.load() and not prompt.called
        ed.next_btn.invoke()
        root.update()
        assert spoken() == '他握这笔，等她回来。她握这笔。'
        saved = store.path.read_bytes()
        assert len(store.load()) == 1 and ed.scope.get() == ed.here_label
        assert ed.replacement_entry.get() == '握这笔'
        choose('握着｜笔')
        assert ed.compose_sentence()[1] == '她握着\u2060笔。'
        choose('握这笔')
        ed.previous_btn.invoke()
        root.update()
        assert store.path.read_bytes() == saved and not ed.dirty()
        assert ed.replacement_entry.get() == '握这笔'
        choose('握着｜笔')
        choose('握这笔')
        ed.next_btn.invoke()
        assert store.path.read_bytes() == saved and not prompt.called
        print('PASS: 菜单可找回本次输入，继承自定义可切回推荐，选回原读法不改共享记录')

        start('他握着笔，等她回来。她握着笔杆。', '握着笔')
        ed.activate_version_tab(1)
        ed.scope_radios[1].invoke()
        choose('握着｜笔')
        assert not store.load()
        ed.next_btn.invoke()
        assert spoken() == '他握着\u2060笔，等她回来。她握着笔杆。'
        ed.previous_btn.invoke()
        before = store.path.read_bytes()
        choose('握｜着笔')
        choose('握着｜笔')
        assert not ed.dirty() and store.path.read_bytes() == before
        ed.activate_version_tab(0)
        ed.scope_radios[2].invoke()
        ed.next_btn.invoke()
        before = store.path.read_bytes()
        ed.activate_version_tab(1)
        root.update()
        assert not ed.guide_text() and not ed.replacement_entry.get() and not ed.dirty()
        ed.previous_btn.invoke()
        ed.activate_version_tab(1)
        assert ed.guide_text() and store.path.read_bytes() == before
        assert spoken() == '他握着笔，等她回来。她握着笔杆。'
        print('PASS: 切回原音后，仅在匹配的语境中提供分词试读，未采用时不生效')
        for term, expected in [('一行人名', '一航人名'), ('干一行爱一行', '干一航爱一航'), ('重重难关', '崇崇难关')]:
            start(term+'。'+term+'。', term)
            ed.activate_version_tab(1)
            choose(expected)
            assert ed.compose_sentence()[1] == expected+'。'
            ed.replacement_entry.delete(0, 'end')
            ed.replacement_entry.insert(0, '另一个输入')
            choose(expected)
            choose('另一个输入')
            choose(expected)
            ed.scope_radios[1].invoke()
            assert ed.dirty() and not store.load()
            ed.next_btn.invoke()
            root.update()
            assert spoken() == (expected+'。')*2
            assert store.load()[0]['edge_guide'] and ed.replacement_entry.get() == expected
            assert ed.scope.get() == ed.here_label and not ed.dirty()
            before = store.path.read_bytes()
            ed.replacement_entry.delete(0, 'end')
            assert not ed.replacement_entry.get()
            ed.previous_btn.invoke()
            assert store.path.read_bytes() == before and ed.replacement_entry.get() == expected
        print('PASS: 三组同音推荐可试听、自定义、采用、共享和重新载入')
        start('把她配给谁？食盐实行定量配给。', '配给')
        ed.activate_version_tab(1)
        ed.scope_radios[2].invoke()
        choose('配｜给')
        ed.next_btn.invoke()
        ed.activate_version_tab(1)
        root.update()
        assert not ed.guide_text() and not ed.dirty()
        assert spoken() == '把她配\u2060给谁？食盐实行定量配给。'
        print('PASS: 即便选择所有书籍，婚配推荐也不套用到物资配给')
        start('她垂着手，低声说。她垂着手臂。他垂着手。', '垂着手')
        ed.activate_version_tab(1)
        ed.replacement_entry.insert(0, '垂这手')
        ed.scope_radios[1].invoke()
        ed.next_btn.invoke()
        root.update()
        saved = store.path.read_bytes()
        shared, = store.load()
        assert not ed.guide_text() and labels()[0] == '垂这手'
        ed.next_btn.invoke()
        root.update()
        assert ed.scope.get() == ed.here_label and ed.replacement_entry.get() == '垂这手'
        assert labels() == ['垂着｜手', '垂这手', '｜垂着手', '垂｜着手']
        assert ed.reading_menu.type(1) == 'separator'
        choose('垂着｜手')
        assert ed.dirty() and ed.compose_sentence()[1] == '他垂着\u2060手。'
        choose('垂这手')
        assert not ed.dirty()
        ed.previous_btn.invoke()
        root.update()
        assert not ed.guide_text() and store.path.read_bytes() == saved
        ed.previous_btn.invoke()
        choose('垂着｜手')
        assert store.path.read_bytes() == saved
        ed.scope_radios[0].invoke()
        ed.next_btn.invoke()
        assert shared in store.load() and spoken() == '她垂着\u2060手，低声说。她垂这手臂。他垂这手。'
        print('PASS: 从已有读法首项切回推荐，保留自定义，跳过手臂，仅此处不改旧共享记录')
        raw = '他用力抹了抹脸。她也抹了抹脸。'
        start(raw, '抹了抹')
        ed.activate_version_tab(0)
        ed.scope_radios[1].invoke()
        ed.next_btn.invoke()
        root.update()
        old, = store.load()
        assert old.get('use_original') and ed.scope.get() == ed.here_label
        ed.activate_version_tab(1)
        root.update()
        assert labels()[0] == '抹了｜抹'
        choose('抹了｜抹')
        assert '抹了\u2060抹脸' in ed.compose_sentence()[1]
        ed.replacement_entry.delete(0, 'end')
        ed.replacement_entry.insert(0, '自定义')
        choose('抹｜了抹')
        assert '抹\u2060了抹' in ed.compose_sentence()[1]
        choose('自定义')
        choose('抹了｜抹')
        assert store.load() == [old]
        ed.previous_btn.invoke()
        root.update()
        assert old in store.load() and spoken() == '他用力抹了抹脸。她也抹了\u2060抹脸。'
        start('他说说看。他说说看。', '说说看')
        ed.activate_version_tab(1)
        choose('说｜说看')
        assert ed.dirty() and not store.load()
        ed.next_btn.invoke()
        ed.previous_btn.invoke()
        root.update()
        assert ed._split_choice == '说\u2060说看' and spoken() == '他说\u2060说看。他说说看。'
        print('PASS: 继承原音时试读抹了抹、切换自定义和手动分词、离开时只改本处')
        start('我还给他买了水。他把水还给她。她还给孩子买了书。', '还给')
        ed.activate_version_tab(1)
        ed.fields['replacement'].set('孩给')
        ed.scope_radios[1].invoke()
        deadline = time.monotonic() + 4
        while '本书可应用 2 处' not in ed.match_text.get() and time.monotonic() < deadline:
            root.update()
            time.sleep(.01)
        assert '本书可应用 2 处' in ed.match_text.get(), ed.match_text.get()
        assert ed.count_link.cget('text') == '（2/3 处）'
        assert '1 处保留现有读法' in ed.match_text.get() and '待确认' not in ed.match_text.get()
        ed.next_btn.invoke()
        root.update()
        assert spoken() == '我孩给他买了水。他把水还给她。她孩给孩子买了书。'
        assert ed.version.get() == 'original' and not ed.current_id
        print('PASS: 新共享读法仅匹配同用法，归还义保持不变')
        shared, = store.load()
        ed.load_rule(shared)
        deadline = time.monotonic() + 4
        while not ed.current_items and time.monotonic() < deadline:
            root.update()
            time.sleep(.01)
        assert len(ed.current_items) == 2
        choose('还｜给')
        assert ed.scope.get() == ed.here_label and ed.dirty()
        assert ed.commit_current() and shared in store.load(), ed.status.get()
        assert spoken() == '我还\u2060给他买了水。他把水还给她。她孩给孩子买了书。'
        print('PASS: 从已有共享记录试用手动分词，保留共享记录和其他位置')
        ed.notebook.select(ed.check_tab)
        ed.tab_changed()
        root.update()
        raw = '她抹了抹脸。他抹了抹汗。又抹了抹药膏。'
        for scope in (1, 2):
            for order in ('先选范围', '先分词', '切换读法'):
                start(raw, '抹了抹')
                before = store.path.read_bytes()
                ed.activate_version_tab(1)
                if order == '先选范围':
                    ed.scope_radios[scope].invoke()
                choose('抹｜了抹')
                if order == '先分词':
                    ed.scope_radios[scope].invoke()
                assert ed.reading_dirty()
                if order == '切换读法':
                    choose('抹了｜抹')
                    ed.scope_radios[scope].invoke()
                    choose('抹｜了抹')
                root.update()
                assert ed.scope.get() == scopes[scope], (order, ed.scope.get())
                assert store.path.read_bytes() == before
                assert ed.compose_sentence()[1] == '她抹\u2060了抹脸。'
                ed.next_btn.invoke()
                root.update()
                saved, = store.load()
                assert saved['edge_split'] and saved['match_usage'] == 'wipe'
                assert bool(saved['book']) == (scope == 1)
                assert spoken() == raw.replace('抹了抹', '抹\u2060了抹', 2)
                assert ed.scope.get() == ed.here_label and ed._split_choice == '抹\u2060了抹'
                assert not ed.dirty()
                ed.next_btn.invoke()
                root.update()
                assert not ed.current_id and ed.version.get() == 'original'
                ed.activate_version_tab(1)
                choose('抹了｜抹')
                ed.scope_radios[1].invoke()
                assert ed.scope.get() == ed.here_label
                ed.replacement_entry.delete(0, 'end')
                ed.previous_btn.invoke()
                assert store.load() == [saved]
        print('PASS: 手动分词按用法共享，3 种操作顺序 × 2 种范围，跳过涂药用法')
        start(raw, '抹了抹')
        store.upsert(dict(id='old', engine='Edge', term='抹了抹', replacement='抹了抹',
                          use_original=True, book=str(book.resolve()), enabled=True, sample=raw,
                          reading='', validation='旧记录', voice='晓晓(女)'))
        old, = store.load()
        ed.refresh(update_readings=False)
        ed.next_btn.invoke()
        root.update()
        assert ed.current_id == 'old' and ed.scope.get() == ed.here_label
        ed.activate_version_tab(1)
        choose('抹｜了抹')
        ed.scope_radios[2].invoke()
        assert '抹\u2060了抹' in ed.compose_sentence()[1]
        ed.next_btn.invoke()
        root.update()
        assert old in store.load() and ed.current_id == 'old'
        assert spoken() == raw.replace('抹了抹', '抹\u2060了抹', 2)
        print('PASS: 从旧本书原音扩大到全部书籍，当前用法生效，其他用法仍使用旧原音')
        start('你说说看。他说说看。她说说看。大家说说看。', '说说看')
        for _ in range(2):
            ed.activate_version_tab(1)
            choose('说｜说看')
            ed.next_btn.invoke()
            root.update()
        independent = store.load()
        assert len(independent) == 2
        ed.activate_version_tab(1)
        assert ed.guide_offer()[1] == 'history_split' and labels()[0] == '说｜说看'
        assert not ed.dirty()
        choose('说｜说看')
        ed.scope_radios[1].invoke()
        deadline = time.monotonic() + 4
        while '本书可应用 2 处' not in ed.match_text.get() and time.monotonic() < deadline:
            root.update()
            time.sleep(.01)
        assert '按相同文字匹配，本书可应用 2 处' in ed.match_text.get(), ed.match_text.get()
        assert ed.dirty() and store.load() == independent
        ed.replacement_entry.delete(0, 'end')
        ed.next_btn.invoke()
        root.update()
        assert store.load() == independent
        ed.activate_version_tab(1)
        choose('说｜说看')
        ed.scope_radios[2].invoke()
        ed.previous_btn.invoke()
        root.update()
        assert all(rule in store.load() for rule in independent)
        assert len(store.load()) == 3 and spoken().count('说\u2060说看') == 4
        print('PASS: 两次单独分词后本书推荐，试读不保存，采用后可跨书，保留两条旧记录')
        assert ed.close()
        app.edge.text_to_speech.assert_not_called()
        assert not errors, errors
    root.destroy()


if __name__ == '__main__':
    main()
