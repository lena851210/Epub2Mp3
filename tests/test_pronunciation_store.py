import json
import tempfile
import unittest
from pathlib import Path

from pronunciation_store import PronunciationStore, resolve_rules, apply_rules, book_key
from audio_processor import prepare_reading_text


def rule(term='好恶', replacement='耗务', **kwargs):
    result=dict(id='',term=term,replacement=replacement,reading='hào wù',voice='zh-CN-YunjianNeural',
                book='',enabled=True,sample='他的好恶分明。',validation='用户确认试听')
    result.update(kwargs)
    return result


class PronunciationStoreTests(unittest.TestCase):
    def test_engine_edits_preserve_legacy_rule_in_other_engine(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'rules.json'
            old = rule(id='old')
            path.write_text(json.dumps(dict(version=5, rules=[old])))
            edge, qwen = PronunciationStore(path), PronunciationStore(path, 'Qwen')
            self.assertEqual(edge.load(), qwen.load())
            edge.upsert(dict(old, replacement='耗物'))
            self.assertEqual(qwen.load()[0]['replacement'], old['replacement'])
            self.assertEqual(edge.load()[0]['replacement'], '耗物')
            qwen.delete(qwen.load()[0]['id'])
            self.assertEqual(qwen.load(), [])
            self.assertEqual(edge.load()[0]['replacement'], '耗物')
            qwen.upsert(rule(replacement='耗悟'))
            self.assertEqual(qwen.load()[0]['replacement'], '耗悟')
            self.assertEqual(edge.load()[0]['replacement'], '耗物')

    def test_roundtrip_and_builtin_disable(self):
        with tempfile.TemporaryDirectory() as directory:
            store=PronunciationStore(Path(directory)/'rules.json')
            rules=store.load()
            self.assertEqual(rules[0]['term'],'屏住')
            rules[0]['enabled']=False
            store.save(rules)
            store.upsert(rule())
            reloaded=PronunciationStore(store.path).load()
            self.assertEqual(apply_rules('屏住呼吸，好恶分明。',resolve_rules(reloaded,'zh-CN-YunjianNeural')),
                             '屏住呼吸，耗务分明。')

    def test_book_scope_voice_and_local_disable(self):
        generic=rule(id='global')
        local=rule(id='local',book=book_key('/tmp/book-a'),enabled=False)
        entries=[generic,local]
        self.assertEqual(apply_rules('好恶',resolve_rules(entries,generic['voice'],'/tmp/book-a')),'好恶')
        self.assertEqual(apply_rules('好恶',resolve_rules(entries,generic['voice'],'/tmp/book-b')),'耗务')
        self.assertEqual(apply_rules('好恶', resolve_rules(entries,'zh-CN-XiaoxiaoNeural','/tmp/book-b')), '耗务')

    def test_longest_literal_match_without_cascading(self):
        entries=[rule(term='重重',replacement='众众'),rule(term='重重难关',replacement='崇崇难关'),
                 rule(term='众众',replacement='错误'),rule(term='a.b',replacement='甲')]
        self.assertEqual(apply_rules('重重难关，重重，a.b和axb',entries),'崇崇难关，众众，甲和axb')

    def test_corrupt_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'rules.json';path.write_text('{broken')
            store=PronunciationStore(path)
            with self.assertRaises(ValueError):store.upsert(rule())
            self.assertEqual(path.read_text(),'{broken')

    def test_invalid_and_duplicate_rules_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store=PronunciationStore(Path(directory)/'rules.json')
            with self.assertRaises(ValueError):store.upsert(rule(term=''))
            store.upsert(rule())
            with self.assertRaises(ValueError):store.upsert(rule())

    def test_prepared_text_uses_personal_rules_and_switch(self):
        source='他20岁，好恶分明。'
        entries=[rule()]
        self.assertEqual(prepare_reading_text(source,'zh-CN-YunjianNeural',True,entries),'他二十岁，耗务分明。')
        self.assertEqual(prepare_reading_text(source,'zh-CN-YunjianNeural',False,entries),'他二十岁，好恶分明。')
        self.assertEqual(source,'他20岁，好恶分明。')

    def test_old_dictionary_migrates_with_backup_and_voice_becomes_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'rules.json'
            entries=[rule(id='old')]
            original=json.dumps({'version':1,'rules':entries},ensure_ascii=False)
            path.write_text(original)
            store=PronunciationStore(path)
            loaded=store.load()
            self.assertEqual(apply_rules('好恶',resolve_rules(loaded,'another-voice')),'耗务')
            store.save(loaded)
            self.assertEqual(json.loads(path.read_text())['version'],3)
            self.assertEqual(path.with_name(path.name+'.v1.bak').read_text(),original)

    def test_conflicting_legacy_voice_rules_are_not_silently_merged(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'rules.json'
            entries=[rule(id='one'),rule(id='two',voice='another',replacement='另一读法')]
            original=json.dumps({'version':1,'rules':entries},ensure_ascii=False)
            path.write_text(original)
            with self.assertRaises(ValueError):PronunciationStore(path).load()
            self.assertEqual(path.read_text(),original)

    def test_book_match_count_is_literal(self):
        from pronunciation_store import count_rule_matches
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory)/'one.txt').write_text('屏住呼吸，屏住气息。')
            (Path(directory)/'two.txt').write_text('屏风。')
            self.assertEqual(count_rule_matches(directory,'屏住'),(1,2))
