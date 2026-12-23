"""原生界面回归：临时书籍和词库，模拟 TTS，不触碰用户音频。"""
import json
import shutil
import sys
import tempfile
import tkinter as tk
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from main import AudiobookGenerator
from audio_processor import prepare_reading_text
from pronunciation_store import resolve_rules
from chapter_rebuild import RebuildChaptersDialog, build_rebuild_plan
from correction_updates import CorrectionUpdateStore
from models import TTSResult, VOICE_MAPPING
from ui_dialogs import ExistingAudioDialog
from pydub.generators import Sine
from smoke_pronunciation_ui import wait, visible


def main():
    with tempfile.TemporaryDirectory(prefix='autosave-ui-') as folder:
        base = Path(folder); book = base/'demo_txt'; book.mkdir()
        texts = {'001 第一章.txt': '很久以前，他重重地摔倒了。\n她重重地推开门。\n后来他重重地摔倒。\n孩子重重地摔倒。',
                 '002 第二章.txt': '她屏住呼吸。他屏住呼吸。', '003 第三章.txt': '天气晴朗。'}
        for name, text in texts.items(): (book/name).write_text(text)
        config=base/'config.json'; config.write_text(json.dumps(dict(last_txt_dir=str(book), merge_audio=False)))
        fixture = base/'generated.mp3'
        Sine(500).to_audio_segment(duration=300).export(fixture, format='mp3', bitrate='32k')
        errors, spoken = [], []
        root = tk.Tk()
        root.report_callback_exception = lambda kind, value, trace: errors.append(''.join(traceback.format_exception(kind, value, trace)))
        def tts(text, voice, speed, pitch, volume, output_file, **kwargs):
            spoken.append((text, (voice,speed,pitch,volume)))
            shutil.copyfile(fixture, output_file)
        edge=SimpleNamespace(voices=['云健(男)'], text_to_speech=tts)
        with patch.object(AudiobookGenerator, '_get_config_path', return_value=str(config)), \
             patch.object(AudiobookGenerator, '_create_root_window', return_value=(root, False)), \
             patch('main.EdgeTTSWrapper', return_value=edge), \
             patch('generation_manager.messagebox.showinfo'), \
             patch('generation_manager.messagebox.showerror'), \
             patch('generation_manager.messagebox.askyesno', return_value=False), \
             patch('pronunciation_dialog.ask_unsaved_changes', side_effect=AssertionError('有效修改不该询问保存')):
            app = AudiobookGenerator(); app.pronunciation_store.save([])
            wait(root, lambda: not app.pronunciation_preflight.running and not app._audio_check_running, '预检未完成')
            assert app.files_tree.set('001 第一章.txt', 'status') == '未生成'
            app.open_pronunciation_manager(); ed=app.pronunciation_dialog
            root.update()
            def search(term):
                ed.notebook.select(ed.manual_tab); root.update()
                ed.manual_panel.chapter.set('全部章节')
                ed.manual_panel.query.set(term); ed.manual_panel.search()
                wait(root, lambda: ed.manual_panel.job is None and bool(ed.current_items)
                     and ed.fields['term'].get()==term, '查找未完成 '+term)
                root.update()
            def saved():
                # 模拟离开当前词条的提交边界。真实上下行切换另由顺序测试覆盖。
                ed.discard_or_save()
                root.update()
                assert not ed.dirty(), ed.status.get()
                assert not errors, errors

            def click_version_tab(index):
                root.update_idletasks()
                tabs = ed.version_tabs
                for y in range(4, tabs.winfo_height(), 5):
                    for x in range(6, tabs.winfo_width(), 10):
                        try:
                            hit = tabs.index(f'@{x},{y}')
                        except tk.TclError:
                            continue
                        if hit == index:
                            tabs.event_generate('<Button-1>', x=x, y=y)
                            root.update()
                            return
                raise AssertionError(f'找不到读法标签 {index}')

            search('重重')
            assert len(ed.manual_panel.results)==4
            assert ed.version.get()=='original' and not ed.store.load()
            assert ed.version_tabs.index('current') == 0
            assert str(ed.audio_update_btn.cget('default'))=='normal'
            # Nonblue generation is still enabled, no implicit network/audio work.
            plans=[]
            with patch('chapter_rebuild.RebuildChaptersDialog', side_effect=lambda parent,plan,app: (plans.append(plan) or SimpleNamespace(result=None))):
                ed.audio_update_btn.invoke()
            assert [entry.filename for entry in plans[0].entries]==['001 第一章.txt']
            assert plans[0].entries[0].old_fingerprint is None
            click_version_tab(0); saved()
            assert len(ed.store.load())==1
            assert ed.tree.item(ed.current_id, 'values')[1] == '原音'
            assert ed.manual_panel.listing.set('0','status')=='已核准'
            ed.notebook.select(ed.check_tab); root.update()
            ed.check_panel.view.set('未审核'); root.update()
            rows = ed.check_panel.listing.get_children()
            assert rows and all(ed.check_panel.listing.set(row, 'status') == '未审核' for row in rows)
            ed.check_panel.view.set('已处理'); root.update()
            assert any(ed.check_panel.listing.set(row, 'status') == '已核准' for row in ed.check_panel.listing.get_children())
            ed.notebook.select(ed.manual_tab); root.update()
            ed.move_occurrence(1); click_version_tab(1)
            assert ed.version_tabs.index('current') == 1 and ed.version.get() == 'corrected'
            assert ed.keyword_entry.winfo_ismapped() and ed.listen_frame.winfo_rooty() < ed.version_tabs.winfo_rooty()
            assert ed.reading_picker.winfo_ismapped() and ed.reading_menu.entrycget(0,'label') == '｜重重' and len(ed.store.load()) == 1
            ed.fields['replacement'].set('众众'); saved()
            assert len(ed.store.load())==2
            ed.move_occurrence(1); ed.activate_version_tab(0); saved()
            assert str(ed.audio_update_btn.cget('default'))=='normal', '三处完成不能算整章完成'
            ed.move_occurrence(1); click_version_tab(1)
            assert ed.reading_picker.winfo_ismapped() and ed.reading_menu.index('end') == 3
            visible(ed, ed.version_tabs)
            visible(ed, ed.reading_picker)
            # 默认和最小窗口都应完整显示常用纠音控件。
            for size in ('1020x650', '980x620'):
                ed.window.geometry(size)
                root.update()
                assert ed.editor_canvas.yview() == (0.0, 1.0), size
                assert not ed.editor_scrollbar.winfo_ismapped(), size
                for widget in (*ed.scope_radios, ed.original_btn, ed.candidate_btn, ed.previous_btn, ed.next_btn):
                    visible(ed, widget)
            ed.window.geometry('1020x650'); root.update()
            assert ed.reading_menu.entrycget(0, 'label') == '众众'
            assert ed.fields['replacement'].get() == '' and ed.scope.get() == ed.here_label
            ed.reading_menu.invoke(0); saved()
            assert ed.fields['replacement'].get() == '众众' and ed.scope.get() == ed.here_label
            assert str(ed.audio_update_btn.cget('default'))=='active', ed.chapter_review_text.get()
            assert len(ed.store.load())==4
            assert not ed.save_btn.winfo_ismapped() and not ed.select_phrase_btn.winfo_ismapped()
            # Same preview excerpt/settings for original and correction; no actual cloud/playback.
            sample=ed.fields['sample'].get(); ed.fields['sample'].set(sample[sample.index('重重'):])
            assert not hasattr(ed, 'preview_voice') and not hasattr(app, 'extraction_summary_bar')
            controls = (app.voice_var, app.speed_var, app.pitch_var, app.volume_var)
            previous_settings = tuple(control.get() for control in controls)
            for control, value in zip(controls, ('晓晓(女)', .9, 6, 70)):
                control.set(value)
            with patch('pronunciation_dialog.subprocess.Popen', return_value=SimpleNamespace(poll=lambda:0, returncode=0)):
                ed.original_btn.invoke(); wait(root,lambda:not ed.busy,'原音试听未完成')
                ed.candidate_btn.invoke(); wait(root,lambda:not ed.busy,'纠音试听未完成')
            assert spoken[-2][0].startswith('重重') and spoken[-1][0].startswith('众众'), spoken
            assert spoken[-2][1] == spoken[-1][1] == (VOICE_MAPPING['晓晓(女)'], .9, 6, 70)
            for control, value in zip(controls, previous_settings):
                control.set(value)
            assert len(ed.store.load())==4
            # Shared original choice, provenance, and inherited locations.
            search('屏住'); ed.activate_version_tab(0); saved()
            ed.scope.set('所有书籍'); ed.scope_selected(); saved()
            assert ed.manual_panel.listing.set('0','status')=='已核准'
            wait(root, lambda: ed.count_link.cget('text') == '（2 处）', '未显示本书匹配数量')
            assert ed.manual_panel.listing.set('1','status')=='遵循记录'
            assert ed.applied_scope_label.cget('text') == '当前沿用：所有书籍'
            assert '原音' in ed.tree.item(ed.current_id,'values')[1]
            assert '第二章' in ed.tree.item(ed.current_id,'values')[3]
            # Show the shared source, but editing an inherited position defaults to a local exception.
            ed.move_occurrence(1); root.update()
            visible(ed, ed.applied_scope_label)
            assert ed.applied_scope_label.cget('text') == '当前沿用：所有书籍'
            assert ed.scope.get() == ed.here_label and ed.scope_title.cget('text') == '本次修改'
            before = ed.store.path.read_bytes()
            ed.activate_version_tab(1); ed.fields['replacement'].set('秉住')
            ed.activate_version_tab(0); saved()
            assert ed.store.path.read_bytes() == before
            ed.activate_version_tab(1); ed.fields['replacement'].set('丙住'); saved()
            assert not ed.applied_scope_label.winfo_ismapped()
            assert len(ed.store.load())==6
            # Record editing has the same matching sentence on both sides; disabling persists.
            local_rule = next(rule for rule in ed.store.load() if rule['term']=='屏住' and rule.get('occurrence'))
            ed.load_rule(local_rule)
            wait(root, lambda: bool(ed.current_items) and bool(ed.manual_panel.results), '记录定位未完成')
            assert ed.notebook.select()==str(ed.manual_tab)
            assert ed.manual_panel.has_location(ed.current_items[ed.occurrence_position])
            ed.toggle_rule(local_rule['id'])
            ed.fields['replacement'].set('秉住')
            # 刻意让刷新前的选中事件迟到，不能把停用词条切回原音并提前保存。
            ed.manual_panel.listing.selection_set('0')
            ed.manual_panel.select()
            assert ed._library_rule_id == local_rule['id'] and ed.dirty() and ed.version.get() == 'corrected'
            saved()
            stored = next(rule for rule in ed.store.load() if rule['id']==local_rule['id'])
            assert stored['replacement']=='秉住' and not stored['enabled']
            ed.fields['replacement'].set('丙住'); saved(); ed.toggle_rule(local_rule['id'])
            def check_local_reading():
                current = resolve_rules(ed.store.load(), '', book)
                assert prepare_reading_text(texts['002 第二章.txt'], '', True, current,
                                            source='002 第二章.txt') == '她屏住呼吸。他丙住呼吸。', [
                    (r['term'], r['replacement'], r['enabled'], r.get('occurrence', {}).get('raw_offset'))
                    for r in ed.store.load()]
            check_local_reading()
            # Empty left pane must not leave stale editable sentence at right.
            ed.manual_panel.query.set('不存在的短语'); ed.manual_panel.search()
            wait(root,lambda:ed.manual_panel.job is None,'空查找未结束')
            check_local_reading()
            root.update(); assert not ed.current_items and not ed.listen_frame.winfo_ismapped()
            # Selecting suggestions must only display a row from that list.
            ed.notebook.select(ed.check_tab); root.update()
            if ed.current_items:
                assert ed.check_panel.has_location(ed.current_items[ed.occurrence_position])
            assert ed.close()
            app.open_pronunciation_manager(); ed=app.pronunciation_dialog; root.update()
            search('重重'); ed.move_occurrence(0)
            assert ed.version.get()=='original'
            ed.move_occurrence(1); assert ed.version.get()=='corrected' and ed.fields['replacement'].get()=='众众'
            raw=texts['001 第一章.txt']; read=prepare_reading_text(raw,'',True,resolve_rules(ed.store.load(),'',book),source='001 第一章.txt')
            assert read.count('众众')==2 and read.count('重重')==2
            # Seventh edit after restart must preserve edits 1–6.
            ed.move_occurrence(1); ed.activate_version_tab(1)
            assert ed.guide_text() == '众众' and not ed.dirty()
            ed.reading_menu.invoke(0)
            assert ed.dirty()
            # 主界面开始转换时，读取朗读规则之前应先完成提交。
            with patch.object(app, 'get_selected_files', return_value=list(texts)), \
                 patch.object(app.pronunciation_preflight, 'before_generation', return_value=False) as preflight:
                assert app.start_generation() is False
                preflight.assert_called_once()
                assert not ed.dirty()
            read=prepare_reading_text(raw,'',True,resolve_rules(ed.store.load(),'',book),source='001 第一章.txt')
            assert read.count('众众')==3 and read.count('重重')==1
            # No hidden confirmation or fixed MP3 text in main audio action.
            assert 'MP3' not in ed.audio_update_btn.cget('text')
            ed.window.geometry('1020x650'); root.update()
            visible(ed, ed.audio_update_btn)
            for name,text in texts.items(): assert (book/name).read_text()==text
            assert not errors, errors
            # First generation offers all saved missing chapters together, excluding untouched ones.
            plans=[]
            with patch('chapter_rebuild.RebuildChaptersDialog', side_effect=lambda parent,plan,app: (plans.append(plan) or SimpleNamespace(result=None))):
                ed.finish_audio()
                wait(root, lambda: bool(plans), '首次生成未自动接续')
            assert {entry.filename for entry in plans[0].entries}=={'001 第一章.txt','002 第二章.txt'}
            ed.notebook.select(ed.check_tab); root.update()

            class InspectAndLocate(RebuildChaptersDialog):
                def body(self, master):
                    table = super().body(master)
                    self.after(80, self.inspect)
                    return table

                def inspect(self):
                    try:
                        assert self.selected == {'001 第一章.txt', '002 第二章.txt'}
                        assert self.table.set('002 第二章.txt', 'action') == '首次生成'
                        self.clear_selection_btn.invoke()
                        assert not self.selected and str(self.generate_btn.cget('state')) == 'disabled'
                        self.select_all_btn.invoke()
                        assert self.selected == {'001 第一章.txt', '002 第二章.txt'}
                        self.table.selection_set('002 第二章.txt')
                        self.show_details()
                        assert self.details_table.heading('change', 'text') == '当前生效的纠音'
                        assert self.details_table.get_children(), [(r['term'], r['replacement'],r['enabled'],r.get('occurrence',{}).get('raw_offset')) for r in self.plan.rules]
                        assert str(self.locate_btn.cget('state')) == 'normal'
                        self.locate_btn.invoke()
                    finally:
                        if self.winfo_exists():
                            self.cancel()

            with patch('chapter_rebuild.RebuildChaptersDialog', InspectAndLocate):
                ed.finish_audio()
            root.update()
            assert not errors, errors
            assert ed.notebook.select() == str(ed.manual_tab)
            assert ed.manual_panel.chapter.get() == '002 第二章.txt'
            assert ed.current_items[ed.occurrence_position]['source'] == '002 第二章.txt'
            assert ed.fields['replacement'].get() == '丙住'
            # Real chapter generation/publishing pipeline, local tone fixture instead of cloud TTS.
            audio=Path(app.get_audio_output_dir()); audio.mkdir(parents=True,exist_ok=True)
            for name in texts:
                Sine(200).to_audio_segment(duration=200).export(audio/Path(name).with_suffix('.mp3'),format='mp3',bitrate='32k')
            old={path.name:path.read_bytes() for path in audio.glob('*.mp3')}
            assert ed.close(); app.open_pronunciation_manager(); ed=app.pronunciation_dialog; root.update()
            search('重重')
            # A mixed update dialog defaults to changed audio only, and keeps blocked rows visible.
            new_chapter = book/'004 首次生成.txt'
            new_chapter.write_text('天气晴朗。', encoding='utf-8')
            try:
                plan = build_rebuild_plan(book, audio, [
                    dict(source='001 第一章.txt', pending_update=True), dict(source='002 第二章.txt'),
                    dict(source=new_chapter.name), dict(source='005 缺失.txt', pending_update=True),
                ], [], ('云健(男)', .8, 0, 100), from_changes=True)

                class InspectMixed(RebuildChaptersDialog):
                    def buttonbox(self):
                        super().buttonbox()
                        self.after(80, self.inspect)

                    def inspect(self):
                        try:
                            assert self.selected == {'001 第一章.txt'}
                            assert self.table.set('001 第一章.txt', 'action') == '待更新'
                            assert self.table.set('002 第二章.txt', 'action') == '手动重录'
                            assert self.table.set(new_chapter.name, 'action') == '首次生成'
                            assert self.table.set('005 缺失.txt', 'action') == '原文 TXT 缺失'
                            self.select_all_btn.invoke()
                            assert self.selected == {'001 第一章.txt', '002 第二章.txt', new_chapter.name}
                        finally:
                            self.cancel()

                InspectMixed(ed.window, plan, app)
            finally:
                new_chapter.unlink()

            class ApproveAll(RebuildChaptersDialog):
                def body(self, master):
                    value=super().body(master); self.after(80,self.ok); return value

            class ApproveManual(RebuildChaptersDialog):
                def buttonbox(self):
                    super().buttonbox()
                    assert not self.selected and str(self.generate_btn.cget('state')) == 'disabled'
                    assert self.table.set('001 第一章.txt', 'action') == '手动重录'
                    self.flip('001 第一章.txt')
                    self.after(80, self.ok)

            before=len(spoken)
            with patch('chapter_rebuild.RebuildChaptersDialog', ApproveManual), \
                 patch('chapter_rebuild.ask_existing_audio', return_value='overwrite'):
                ed.finish_audio()
            wait(root,lambda:not app.is_generating,'整章生成未完成',seconds=25)
            assert app.task_rebuild_plan and len(app.task_rebuild_plan.entries)==1
            generated=''.join(text for text,_ in spoken[before:])
            assert generated.count('众众')==3 and generated.count('重重')==1, generated
            assert (audio/'001 第一章.mp3').read_bytes() != old['001 第一章.mp3']
            report = app.task_rebuild_plan.backup_dir/'001 第一章_纠音记录.txt'
            assert report.read_text().count('重重 → 众众') == 3
            assert not (report.parent/'001 第一章.mp3').exists()
            previous_report = report.read_bytes()
            assert (audio/'002 第二章.mp3').read_bytes()==old['002 第二章.mp3']
            assert (audio/'003 第三章.mp3').read_bytes()==old['003 第三章.mp3']
            # Failed replacement retains previous audio and its pending update.
            app.open_pronunciation_manager(); ed=app.pronunciation_dialog; root.update(); search('重重')
            ed.activate_version_tab(1)
            assert ed.guide_text() == '众众' and not ed.dirty()
            ed.fields['replacement'].set('众众')
            assert ed.dirty()
            previous=(audio/'001 第一章.mp3').read_bytes()
            with patch('chapter_rebuild.RebuildChaptersDialog', ApproveAll), \
                 patch('chapter_rebuild.ask_existing_audio', return_value='overwrite'), \
                 patch('generation_manager._process_audio_chunk', return_value=TTSResult.FAILED):
                ed.audio_update_btn.invoke()
                wait(root, lambda: not ed.window.winfo_exists(), '更新音频未自动接续')
                wait(root,lambda:not app.is_generating,'失败任务未结束',seconds=25)
            assert (audio/'001 第一章.mp3').read_bytes()==previous
            assert report.read_bytes() == previous_report
            updates=CorrectionUpdateStore(base/'pronunciation_audio_updates.json')
            chapter = '001 第一章.txt'
            assert chapter in updates.pending(book,audio)
            assert app.files_tree.set(chapter, 'status') == '更新失败 · 待更新'
            selection = dict(app.selection_states)
            class ApproveFromHome(RebuildChaptersDialog):
                def body(self, master):
                    value = super().body(master)
                    assert self.parent is root
                    assert self.table.selection() == (chapter,)
                    assert self.selected == {chapter}
                    self.after(80, self.ok)
                    return value
            prompts = []
            class SaveSeparate(ExistingAudioDialog):
                def buttonbox(self):
                    super().buttonbox()
                    buttons = {button.cget('text'): button for frame in self.winfo_children()
                               for button in frame.winfo_children() if button.winfo_class() == 'TButton'}
                    prompts.append((self.existing, self.missing, set(buttons)))
                    self.after(80, buttons['另存为纠音版'].invoke)

            saved_rules = app.pronunciation_store.path.read_bytes()
            with patch('chapter_rebuild.RebuildChaptersDialog', ApproveFromHome), \
                 patch('ui_dialogs.ExistingAudioDialog', SaveSeparate):
                app.review_pending_audio(source=chapter)
                assert app.is_generating, errors
                wait(root, lambda: not app.is_generating, '从首页重试更新未完成', seconds=25)
            assert prompts == [(1, 0, {'另存为纠音版', '覆盖原音频', '取消'})], prompts
            assert app.pronunciation_store.path.read_bytes() == saved_rules
            assert (audio/'001 第一章.mp3').read_bytes() == previous
            assert updates.latest_correction_audio(book, audio, chapter) == audio/'纠音备份'/'001 第一章.mp3'
            assert (audio/'纠音备份'/'001 第一章_纠音记录.txt').is_file()
            assert app.correction_folder_btn.winfo_manager()
            assert chapter not in updates.pending(book, audio)
            assert app.files_tree.set(chapter, 'status') == '已生成'
            assert app.selection_states == selection
            # 首页混选时只问一次。旧章另存时更新已有纠音版，新章留在主目录。
            first_archive = audio/'纠音备份'/'001 第一章.mp3'
            archived = first_archive.stat().st_ino
            new_chapter.write_text('天气晴朗。', encoding='utf-8')
            app._poll_dir_changes()
            wait(root, lambda: new_chapter.name in app.selection_states and not app.pronunciation_preflight.running
                 and not app._audio_check_running,
                 '首页未加载新章节')
            app.set_chapter_filter('全部状态')
            app.unselect_all_files()
            for name in (chapter, '002 第二章.txt', new_chapter.name):
                app._toggle_selection(name)
            assert app.get_selected_files() == [chapter, '002 第二章.txt', new_chapter.name]
            prompts.clear()
            with patch('ui_dialogs.ExistingAudioDialog', SaveSeparate), \
                 patch.object(app.pronunciation_preflight, 'before_generation', return_value=True):
                assert app.start_generation()
                wait(root, lambda: not app.is_generating, '首页混合生成未完成', seconds=25)
            assert prompts == [(2, 1, {'另存为纠音版', '覆盖原音频', '跳过已有音频', '取消'})], prompts
            assert (audio/'001 第一章.mp3').read_bytes() == previous
            assert (audio/'002 第二章.mp3').read_bytes() == old['002 第二章.mp3']
            assert first_archive.stat().st_ino != archived
            assert updates.latest_correction_audio(book, audio, chapter) == first_archive
            assert not list((audio/'纠音备份').glob('001 第一章（*'))
            assert (audio/'纠音备份'/'002 第二章.mp3').is_file()
            assert (audio/'004 首次生成.mp3').is_file() and not (audio/'纠音备份'/'004 首次生成.mp3').exists()
            assert app.pronunciation_store.path.read_bytes() == saved_rules
            assert not errors, errors
            app.open_pronunciation_manager(); ed=app.pronunciation_dialog; root.update(); search('重重')
            # A shorter existing original record must not shrink a longer search target.
            ed.activate_version_tab(0); saved()
            search('重重地摔倒')
            assert ed.fields['term'].get()=='重重地摔倒'
            assert ed.sample_text.get(*ed.sample_text.tag_ranges('term')[:2])=='重重地摔倒'
            ed.scope.set(ed.book_label); ed.scope_selected(); saved()
            assert any(rule['term']=='重重地摔倒' and rule.get('use_original') and not rule.get('occurrence') for rule in ed.store.load())
            search('重重')
            # A longer effective record appears as the row label, matching the editor.
            assert ed.manual_panel.listing.set('0','term')==ed.fields['term'].get()
            ed.manual_panel.approval.set('遵循记录'); ed.manual_panel.filter_results(); root.update()
            assert all(ed.manual_panel.listing.set(row,'status')=='遵循记录' for row in ed.manual_panel.listing.get_children())
            ed.manual_panel.approval.set('未审核'); ed.manual_panel.filter_results(); root.update()
            assert not ed.current_items and not ed.listen_frame.winfo_ismapped()
            ed.manual_panel.approval.set('核准：全部'); ed.manual_panel.filter_results(); root.update()
            assert ed.current_items and ed.manual_panel.has_location(ed.current_items[ed.occurrence_position])
            assert not errors, errors
            # 单字已保留原音、局部替换已拼出相同读法，两者都能改为完整词组。
            chapter = '006 测试.txt'
            raw = '行了行了。行了行了。行了行了。行了行了。'
            (book/chapter).write_text(raw, encoding='utf-8')
            search('行')
            click_version_tab(0)
            ed.move_occurrence(3)
            click_version_tab(1)
            ed.fields['replacement'].set('型')
            saved()
            search('行了行了')
            ed.move_occurrence(2)
            click_version_tab(1)
            ed.fields['replacement'].set('行了型了')
            ed.scope_radios[1].invoke()
            saved()
            ed.move_occurrence(-2)
            click_version_tab(1)
            assert ed.reading_menu.entrycget(0, 'label') == '行了｜行了'
            assert ed.reading_menu.entrycget(2, 'label') == '行了型了'
            ed.reading_menu.invoke(2)
            ed.next_btn.invoke()
            root.update()
            assert ed.occurrence_position == 1
            assert ed.fields['replacement'].get() == '行了型了', (ed.status.get(), ed.fields['term'].get(),
                ed.fields['replacement'].get(), ed.scope.get(), errors,
                [(r['term'], r['replacement'], r['enabled'], r.get('occurrence', {}).get('raw_offset'))
                 for r in ed.store.load() if '行' in r['term']])
            ed.reading_menu.invoke(2)
            saved()
            assert ed.close()
            app.open_pronunciation_manager()
            ed = app.pronunciation_dialog
            root.update()
            search('行了行了')
            listing = ed.manual_panel.listing
            assert [listing.set(str(i), 'status') for i in range(4)] == ['已核准'] * 3 + ['遵循记录']
            rules = resolve_rules(ed.store.load(), '', book)
            assert prepare_reading_text(raw, '', True, rules, source=chapter) == '行了型了。' * 4
            assert not errors, errors
            # 第一次选择短词保留原音，随后纠正整词并扩大范围。
            chapter = '007 测试.txt'
            raw = '他揣着手。她揣着手。他也揣着手。'
            (book/chapter).write_text(raw, encoding='utf-8')
            search('着手')
            click_version_tab(0); saved()
            ed.move_occurrence(2)
            click_version_tab(0); saved()
            search('揣着手')
            click_version_tab(1)
            ed.fields['replacement'].set('揣这手'); saved()
            before = ed.store.load()
            with patch('pronunciation_dialog.ask_replace_reading', return_value=False) as ask:
                ed.scope_radios[1].invoke(); saved()
                ask.assert_called_once()
                assert ed.store.load() == before and ed.scope.get() == ed.here_label
            from ui_dialogs import ReplaceReadingDialog
            class ConfirmReading(ReplaceReadingDialog):
                def buttonbox(self):
                    super().buttonbox()
                    self.after(80, self.ok)
            with patch('ui_dialogs.ReplaceReadingDialog', ConfirmReading):
                ed.scope_radios[1].invoke(); saved()
            assert ed.manual_panel.listing.set('0', 'status') == '已核准'
            assert ed.manual_panel.listing.set('1', 'status') == '遵循记录'
            ed.move_occurrence(1)
            assert ed.scope.get() == ed.here_label and ed.fields['replacement'].get() == '揣这手'
            ed.fields['replacement'].set('揣折手')
            ed.scope_radios[1].invoke()
            with patch('pronunciation_dialog.ask_replace_reading', return_value=True) as ask:
                saved()
                ask.assert_called_once()
            ed.move_occurrence(-1)
            wait(root, lambda: ed.count_link.cget('text') == '（2/3 处）', '未排除单独保留原音的位置')
            assert '1 处保留现有读法' in ed.match_text.get()
            with patch('pronunciation_dialog.subprocess.Popen', return_value=SimpleNamespace(poll=lambda:0, returncode=0)):
                ed.candidate_btn.invoke()
                wait(root, lambda: not ed.busy, '第一处无法试听')
            assert spoken[-1][0] == '他揣折手。', (spoken[-1], ed.status.get())
            rules = resolve_rules(ed.store.load(), '', book)
            assert prepare_reading_text(raw, '', True, rules, source=chapter) == '他揣折手。她揣折手。他也揣着手。'
            assert (book/chapter).read_text() == raw
            # 用尚未修正词界的旧扫描结果验证框选后立即刷新，不依赖重新扫描。
            from pronunciation_check import literal_findings
            chapter = '008 测试.txt'
            raw = '他站着装死。她着装整齐。又站着装死。'
            (book/chapter).write_text(raw, encoding='utf-8')
            # 等新章的自动预检结束，再注入旧版候选，避免两组数据互相覆盖。
            app._poll_dir_changes()
            wait(root, lambda: not app.pronunciation_preflight.running and not app._audio_check_running,
                 '新章检查未完成')
            panel = ed.check_panel
            ed.notebook.select(ed.check_tab); root.update()
            panel.view.set('全部候选')
            panel.groups = [[dict(item, category='词典参考') for item in literal_findings(raw, '着装', chapter)]]
            panel.refresh_review(); root.update()
            first, second, third = panel.listing.get_children()
            panel.listing.selection_set(first); root.update()
            click_version_tab(0); saved()
            before = ed.store.path.read_bytes()
            ed.sample_text.tag_add('sel', '1.1', '1.3')
            click_version_tab(1)
            with patch('pronunciation_dialog.ask_replace_reading', return_value=False) as ask:
                ed.fields['replacement'].set('站这')
                ed.next_btn.invoke()
                root.update()
                ask.assert_called_once()
            assert ed.store.path.read_bytes() == before and not ed.dirty()
            assert ed.fields['term'].get() == '着装' and ed.target_offset() == 2
            assert ed.version.get() == 'original' and panel.listing.selection() == (first,)
            ed.sample_text.tag_add('sel', '1.1', '1.3')
            click_version_tab(1)
            with patch('ui_dialogs.ReplaceReadingDialog', ConfirmReading):
                ed.fields['replacement'].set('站这'); saved()
            assert panel.listing.set(first, 'term') == '站着' and panel.listing.set(first, 'status') == '已核准'
            assert panel.listing.set(second, 'term') == '着装' and panel.listing.set(second, 'status') == '未审核'
            panel.listing.selection_set(third); root.update()
            ed.sample_text.tag_add('sel', '1.1', '1.3')
            click_version_tab(0); saved()
            assert panel.listing.set(third, 'term') == '站着' and panel.listing.set(third, 'reading') == '原音'
            assert panel.listing.set(third, 'status') == '已核准'
            panel.listing.selection_set(second); root.update()
            panel.listing.selection_set(first); root.update()
            assert ed.fields['term'].get() == '站着' and ed.target_offset() == 1
            assert ed.fields['replacement'].get() == '站这' and not errors, errors
            ed.scope_radios[1].invoke(); saved()
            ed.scope_radios[2].invoke(); saved()
            assert ed.close()
            app.open_pronunciation_manager()
            ed = app.pronunciation_dialog
            root.update()
            search('站着')
            assert ed.scope.get() == '所有书籍' and ed.compose_sentence()[1] == '他站这装死。'
            ed.move_occurrence(1)
            assert ed.scope.get() == ed.here_label and ed.version.get() == 'original'
            rules = resolve_rules(ed.store.load(), '', book)
            assert prepare_reading_text(raw, '', True, rules, source=chapter) == '他站这装死。她着装整齐。又站着装死。'
            assert (book/chapter).read_text() == raw and not errors, errors
            # 自动候选里已有短词原音。重新框选后改变范围、来回切换和后台刷新都应保留长词。
            from pronunciation_scan_dialog import scan_book_groups
            samples = [('009 测试.txt', '她擦着眼泪走了。她揉着眼睛走了。'),
                       ('010 测试.txt', '她擦着眼泪走了。' + '着眼长远。' * 597)]
            for name, text in samples:
                (book/name).write_text(text, encoding='utf-8')
            app._poll_dir_changes()
            wait(root, lambda: not app.pronunciation_preflight.running and not app._audio_check_running,
                 '新增章节检查未完成')

            def reviewed():
                saved()
                wait(root, lambda: ed._review_future is None, '等待后台核准列表刷新')
                root.update()
                assert not errors, errors

            def open_candidates(legacy=False):
                ed.notebook.select(ed.check_tab); root.update()
                panel = ed.check_panel
                panel.set_chapter_filter(tuple(name for name, _ in samples))
                panel.view.set('全部候选')
                panel.search.set('着')
                panel.set_groups(app.pronunciation_preflight.groups)
                reviewed()
                if legacy:
                    # 新扫描不再把这三处助词推荐为“着眼”。重建旧候选，继续验证旧版记录的改选流程。
                    assert len(panel.listing.get_children()) == 597
                    assert all(i['source'] == samples[1][0] and i['offset'] >= len('她擦着眼泪走了。')
                               for i in panel.locations)
                    panel.set_groups([[dict(i, category='词典参考') for name, raw in samples
                                       for i in literal_findings(raw, '着眼', name)]])
                    reviewed()
                assert len(panel.listing.get_children()) == 600, (
                    len(panel.listing.get_children()), panel.chapter_filter, panel.view.get(), panel.search.get(),
                    len(panel.review_items), [(i['term'], i['source']) for i in panel.locations[:5]],
                    panel.status.get(), ed.status.get())
                return panel.listing

            listing = open_candidates(legacy=True)
            first, second, inherited, unrelated = listing.get_children()[:4]
            listing.selection_set(first); root.update()
            assert ed.fields['term'].get() == '着眼'
            click_version_tab(0); reviewed()
            with patch('pronunciation_dialog.subprocess.Popen', return_value=SimpleNamespace(poll=lambda:0, returncode=0)):
                ed.original_btn.invoke()
                wait(root, lambda: not ed.busy, '原音试听失败')
            assert spoken[-1][0] == '她擦着眼泪走了。', (spoken[-1][0], ed.fields['sample'].get(),
                                                        ed.status.get(), ed.occurrence_position, listing.item(first))
            ed.sample_text.tag_add('sel', '1.1', '1.5')
            click_version_tab(0); reviewed()
            for scope in (0, 1, 2, 0, 1):
                ed.scope_radios[scope].invoke()
                reviewed()
                assert listing.set(first, 'term') == ed.target_caption.get() == '擦着眼泪'
                assert ed.sample_text.get(*ed.sample_text.tag_ranges('term')[:2]) == '擦着眼泪'
                assert listing.set(first, 'status') == '已核准' and ed.target_offset() == 1
                assert ed.scope.get() == (ed.here_label, ed.book_label, '所有书籍')[scope]
                assert ed.scope_radios[scope].instate(['selected'])
                assert listing.set(unrelated, 'term') == '着眼'
                if scope:
                    assert listing.set(inherited, 'term') == '擦着眼泪'
                    assert listing.set(inherited, 'status') == '遵循记录'
            # 另一种顺序，先框选再直接选范围。切换两版后，未输入替换文字不应产生纠音。
            listing.selection_set(second); root.update()
            click_version_tab(0); reviewed()
            ed.sample_text.tag_add('sel', '1.1', '1.5')
            ed.scope_radios[1].invoke(); reviewed()
            assert listing.set(second, 'term') == ed.fields['term'].get() == '揉着眼睛'
            assert ed.version.get() == 'original' and ed.scope.get() == ed.book_label
            click_version_tab(1)
            ed.scope_radios[2].invoke()
            click_version_tab(0); reviewed()
            assert listing.set(second, 'term') == '揉着眼睛' and ed.scope.get() == '所有书籍'
            assert not any(r['term'] == '着眼' and not r.get('occurrence') for r in ed.store.load())
            ed.check_panel.set_groups(scan_book_groups(book, texts=samples))
            reviewed()
            assert listing.selection() == (second,) and ed.fields['sample'].get() == '她揉着眼睛走了。'
            listing.selection_set(first); root.update()
            for scope in (0, 1, 2, 1):
                ed.scope_radios[scope].invoke()
            reviewed()
            assert listing.set(first, 'term') == ed.target_caption.get() == '擦着眼泪'
            assert ed.scope_radios[1].instate(['selected'])
            assert ed.close()
            app.open_pronunciation_manager()
            ed = app.pronunciation_dialog
            root.update()
            listing = open_candidates()
            for row, term, scope in ((second, '揉着眼睛', '所有书籍'), (first, '擦着眼泪', ed.book_label)):
                listing.selection_set(row); root.update()
                assert listing.set(row, 'term') == ed.fields['term'].get() == term
                assert ed.scope.get() == scope and ed.version.get() == 'original'
            rules = resolve_rules(ed.store.load(), '', book)
            for name, text in samples:
                assert prepare_reading_text(text, '', True, rules, source=name) == text == (book/name).read_text()
            if '--show' in sys.argv:
                print('READY: isolated demo window; close to finish', flush=True)
                until=time.monotonic()+55
                while ed.window.winfo_exists() and time.monotonic()<until: root.update(); time.sleep(.05)
                if ed.window.winfo_exists(): ed.close()
            else: assert ed.close()
            app.pronunciation_preflight.clear()
            if hasattr(app,'correction_update_executor'):app.correction_update_executor.shutdown(wait=True)
            root.destroy()
        print('PASS: 自动保存、整章覆盖、失败重试、另存纠音版与首页混合生成。')


if __name__=='__main__': main()
