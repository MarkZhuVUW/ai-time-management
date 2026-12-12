"""Synthetic text-store checks, never personal evidence."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from audit.compact import build, catalog, overview, read, search
from audit.history import HistoryImportError, _hashed


def conversation():
    def node(parent, role, parts, content_type='text', channel=None):
        return {'parent': parent, 'message': {'author': {'role': role}, 'create_time': 1000000000,
                'content': {'content_type': content_type, 'parts': parts},
                'channel': channel, 'recipient': 'all'}}
    return {'id': 'c1', 'title': '合成测试', 'current_node': 'a1', 'mapping': {
        'root': {'parent': None, 'message': None},
        's1': node('root', 'system', ['excluded-system']),
        'u1': node('s1', 'user', ['查询电费\n exact  spacing ', {'image': 'not transcribed'}], 'multimodal_text'),
        't1': node('u1', 'tool', ['excluded-tool']),
        'a0': node('t1', 'assistant', [], 'thoughts', 'analysis'),
        'a1': node('a0', 'assistant', ['助手答复\n保留格式'], channel='final'),
        'discarded': node('s1', 'user', ['discarded-branch'])}}


class CompactTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cwd = patch('pathlib.Path.cwd', return_value=self.root)
        self.cwd.start(); self.addCleanup(self.cwd.stop)
        self.source = self.root / 'source.json'
        self.source.write_text(json.dumps([conversation()]), encoding='utf-8')
        self.out = self.root / 'private/compact'

    def test_exact_active_text_metadata_and_exclusions(self):
        original = self.source.read_bytes()
        manifest = build([self.source], self.out)
        self.assertEqual(manifest['counts']['user'], 1)
        self.assertEqual(manifest['counts']['assistant'], 2)
        self.assertEqual(manifest['quality']['branch_nodes_excluded'], 1)
        self.assertEqual(manifest['quality']['excluded_other_role_messages'], 2)
        self.assertEqual(manifest['quality']['unsupported_content_type_messages'], 1)
        self.assertEqual(self.source.read_bytes(), original)
        with sqlite3.connect(self.out / 'store.sqlite3') as db:
            row = db.execute('SELECT ref,text FROM messages WHERE role="user"').fetchone()
            self.assertEqual(row, (_hashed('c1\0u1'), '查询电费\n exact  spacing '))
            self.assertEqual(db.execute('SELECT channel,content_type FROM messages WHERE ref=?', (_hashed('c1\0a0'),)).fetchone(), ('analysis', 'thoughts'))
        transcript = read(self.out, _hashed('c1'))
        self.assertEqual(transcript['empty_text_messages_omitted'], 1)
        self.assertIn('channel=final', transcript['text'])
        self.assertNotIn('discarded-branch', transcript['text'])
        self.assertNotIn('excluded-tool', transcript['text'])

    def test_cjk_literal_search_and_roles(self):
        build([self.source], self.out)
        result = search(self.out, '电费')
        self.assertEqual(result['total_matching_messages'], 1)
        self.assertEqual(result['matches'][0]['conversation_ref'], _hashed('c1'))
        self.assertEqual(search(self.out, '助手')['total_matching_messages'], 0)
        self.assertEqual(search(self.out, '助手', role='assistant')['total_matching_messages'], 1)
        self.assertEqual(search(self.out, '%')['total_matching_messages'], 0)

    def test_paging_reassembles_entire_text_without_silent_truncation(self):
        build([self.source], self.out)
        expected = read(self.out, _hashed('c1'))['text']
        pages, offset = [], 0
        while True:
            page = read(self.out, _hashed('c1'), offset, 17)
            self.assertLessEqual(page['returned_characters'], 17)
            pages.append(page['text'])
            if page['next_offset'] is None:
                break
            offset = page['next_offset']
        self.assertEqual(''.join(pages), expected)
        self.assertNotIn('助手答复', read(self.out, _hashed('c1'), role='user')['text'])

    def test_duplicate_conflict_is_disclosed_and_first_preserved(self):
        other = self.root / 'other.json'
        changed = conversation(); changed['mapping']['u1']['message']['content']['parts'] = ['changed']
        other.write_text(json.dumps([changed]))
        manifest = build([self.source, other], self.out)
        self.assertEqual(manifest['counts']['user'], 1)
        self.assertEqual(manifest['quality']['duplicate_messages_skipped'], 3)
        self.assertEqual(manifest['quality']['conflicting_duplicates_kept_first'], 1)
        self.assertEqual(len(manifest['sources']), 2)
        self.assertNotIn('changed', read(self.out, _hashed('c1'))['text'])

    def test_output_privacy_and_existing_store_protection(self):
        with self.assertRaises(HistoryImportError):
            build([self.source], self.root / 'public')
        build([self.source], self.out)
        with self.assertRaises(HistoryImportError):
            build([self.source], self.out)
        link = self.root / 'private/escape'
        link.symlink_to(self.root)
        with self.assertRaises(HistoryImportError):
            build([self.source], link / 'outside')
        self.assertEqual(overview(self.out)['counts']['user'], 1)

    def test_invalid_source_does_not_leave_partial_store(self):
        self.source.write_text('{}')
        with self.assertRaises(HistoryImportError):
            build([self.source], self.out)
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.out.parent.glob('.compact-*')))

    def test_invalid_read_search_are_rejected(self):
        build([self.source], self.out)
        for query, limit in [('', 1), ('x', 0), ('x', 51)]:
            with self.assertRaises(ValueError): search(self.out, query, limit)
        with self.assertRaises(ValueError): read(self.out, 'unknown')
        with self.assertRaises(ValueError): read(self.out, _hashed('c1'), max_chars=100001)

    def test_catalog_pages_cover_every_conversation_and_bounds(self):
        conversations = [conversation() for _ in range(3)]
        for index, item in enumerate(conversations):
            item['id'] = f'conversation-{index}'
        self.source.write_text(json.dumps(conversations))
        build([self.source], self.out)
        first, second = catalog(self.out, limit=2), catalog(self.out, offset=2, limit=2)
        self.assertEqual(first['total'], 3)
        self.assertEqual(first['next_offset'], 2)
        self.assertEqual(second['returned'], 1)
        self.assertIsNone(second['next_offset'])
        refs = [row['conversation_ref'] for page in (first, second) for row in page['conversations']]
        self.assertEqual(set(refs), {_hashed(f'conversation-{index}') for index in range(3)})
        self.assertEqual(len(refs), len(set(refs)))
        self.assertEqual(catalog(self.out, offset=10)['conversations'], [])
        for kwargs in ({'offset': -1}, {'limit': 0}, {'limit': 101}, {'preview_chars': -1}, {'preview_chars': 161}):
            with self.assertRaises(ValueError): catalog(self.out, **kwargs)

    def test_catalog_text_limits_and_empty_catalog(self):
        item = conversation(); item['title'] = '长' * 150
        item['mapping']['u1']['message']['content']['parts'] = ['预览文字' * 50]
        self.source.write_text(json.dumps([item]))
        build([self.source], self.out)
        row = catalog(self.out, preview_chars=20)['conversations'][0]
        self.assertEqual(len(row['title']), 120)
        self.assertTrue(row['title_truncated'])
        self.assertEqual(len(row['first_user_preview']), 20)
        self.assertTrue(row['first_user_preview_truncated'])
        self.assertEqual(row['user_messages'], 1)
        self.assertEqual(catalog(self.out, preview_chars=0)['conversations'][0]['first_user_preview'], '')
        empty_source = self.root / 'empty.json'; empty_source.write_text('[]')
        empty_store = self.root / 'private/empty'
        build([empty_source], empty_store)
        result = catalog(empty_store)
        self.assertEqual(result['total'], 0)
        self.assertEqual(result['conversations'], [])
        self.assertIsNone(result['next_offset'])


if __name__ == '__main__':
    unittest.main()
