"""Private, indexed text projection of exports; originals remain the source of truth."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile

from audit.history import HistoryImportError, _hashed, _load, _records, _review_target, _timestamp


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _private_db(folder: Path) -> Path:
    db = _review_target(Path(folder) / 'store.sqlite3', [])
    if not db.is_file():
        raise HistoryImportError('Private compact store does not exist.')
    return db


def _connect(folder: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(_private_db(folder).as_uri() + '?mode=ro', uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def build(paths: list[Path], out: Path) -> dict:
    """Build without rewriting sources or an existing store, preserving active text."""
    paths = [Path(path) for path in paths]
    if not paths or len(paths) > 100:
        raise HistoryImportError('Provide between 1 and 100 source exports.')
    target = _review_target(Path(out) / 'store.sqlite3', paths).parent
    if target.exists():
        raise HistoryImportError('Output directory already exists; choose a new private directory.')
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.compact-', dir=target.parent))
    quality, roles, content_types, source_info = Counter(), Counter(), Counter(), []
    try:
        db = sqlite3.connect(staging / 'store.sqlite3')
        db.executescript('''
            CREATE TABLE conversations(ref TEXT PRIMARY KEY, title TEXT NOT NULL);
            CREATE TABLE messages(ref TEXT PRIMARY KEY, conversation_ref TEXT NOT NULL,
                position INTEGER NOT NULL, role TEXT NOT NULL, channel TEXT, recipient TEXT,
                timestamp TEXT, text TEXT NOT NULL, source_index INTEGER NOT NULL, content_type TEXT);
            CREATE INDEX conversation_order ON messages(conversation_ref, position);
            CREATE INDEX message_role ON messages(role);
        ''')
        positions = Counter()
        for source_index, path in enumerate(paths):
            payload, fmt = _load(path)
            records, count = _records(payload, fmt, quality)
            source_info.append({'source_index': source_index, 'name': path.name,
                                'bytes': path.stat().st_size, 'sha256': _sha(path),
                                'conversations_read': count})
            metadata = {}
            conversations = payload.get('conversations', []) if isinstance(payload, dict) else payload
            if fmt != 'normalized_jsonl':
                for conversation in conversations:
                    cid = conversation.get('id') or conversation.get('conversation_id')
                    title = conversation.get('title')
                    db.execute('INSERT OR IGNORE INTO conversations VALUES(?,?)',
                               (_hashed(cid), title if isinstance(title, str) else ''))
                    for node_id, node in conversation['mapping'].items():
                        message = node.get('message') if isinstance(node, dict) else None
                        if isinstance(message, dict):
                            metadata[(cid, message.get('id') or node_id)] = (
                                message.get('channel'), message.get('recipient'),
                                (message.get('content') or {}).get('content_type') if isinstance(message.get('content'), dict) else None)
            for row in records:
                roles[row['role']] += 1
                if row['role'] not in ('user', 'assistant'):
                    quality['excluded_other_role_messages'] += 1
                    continue
                cid, mid = row['conversation_id'], row['message_id']
                ref, cref = _hashed(cid + '\0' + mid), _hashed(cid)
                channel, recipient, content_type = metadata.get((cid, mid), (None, None, None))
                content_type = content_type if isinstance(content_type, str) else 'unspecified'
                channel = channel if isinstance(channel, str) else None
                recipient = recipient if isinstance(recipient, str) else None
                timestamp = json.dumps(row.get('timestamp'), ensure_ascii=False)
                prior = db.execute('SELECT role,timestamp,text FROM messages WHERE ref=?', (ref,)).fetchone()
                if prior:
                    quality['duplicate_messages_skipped'] += 1
                    if tuple(prior) != (row['role'], timestamp, row['text']):
                        quality['conflicting_duplicates_kept_first'] += 1
                    continue
                content_types[content_type] += 1
                if content_type not in ('text', 'multimodal_text', 'unspecified'):
                    quality['unsupported_content_type_messages'] += 1
                db.execute('INSERT OR IGNORE INTO conversations VALUES(?,?)', (cref, ''))
                db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)',
                           (ref, cref, positions[cref], row['role'], channel, recipient,
                            timestamp, row['text'], source_index, content_type))
                positions[cref] += 1
                if not row['text'].strip():
                    quality['messages_without_text'] += 1
        db.commit()
        counts = dict(db.execute('SELECT role,COUNT(*) FROM messages GROUP BY role'))
        catalog = []
        for cref, title in db.execute('SELECT ref,title FROM conversations ORDER BY ref'):
            rows = db.execute('SELECT role,timestamp,text FROM messages WHERE conversation_ref=? ORDER BY position', (cref,)).fetchall()
            dates = []
            for row in rows:
                try:
                    moment = _timestamp(json.loads(row[1]))
                    if moment:
                        dates.append(moment.isoformat())
                except (ValueError, OverflowError, OSError):
                    pass
            users = [row[2] for row in rows if row[0] == 'user']
            catalog.append([cref, title, min(dates, default=''), max(dates, default=''),
                            len(users), len(rows) - len(users), sum(len(row[2]) for row in rows),
                            next((text[:160] for text in users if text.strip()), '')])
        db.close()
        with (staging / 'catalog.csv').open('w', encoding='utf-8', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['conversation_ref', 'title', 'first_local', 'last_local',
                             'user_messages', 'assistant_messages', 'text_characters', 'first_user_preview'])
            writer.writerows(catalog)
        manifest = {'schema_version': 1, 'status': 'private_text_projection',
                    'counts': {'conversations': len(catalog),
                               'conversations_with_user_messages': sum(row[4] > 0 for row in catalog), **counts},
                    'active_content_type_counts': dict(content_types),
                    'quality': dict(quality), 'source_role_counts': dict(roles), 'sources': source_info,
                    'stored_text_characters': sum(row[6] for row in catalog),
                    'limits': ['Only active branches, using audit.history semantics.',
                               'Text parts are exact; binary/non-string parts are not transcribed.',
                               'Assistant text extraction excludes unsupported thoughts/reasoning_recap content; omissions counted.',
                               'Available channel, recipient and content_type metadata are labelled.',
                               'System/tool messages are excluded; originals are unchanged.',
                               'Search is literal Unicode substring, not semantic task classification.',
                               'Catalog and store contain private text and timestamps; never publish.']}
        (staging / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n')
        (staging / 'README.md').write_text(
            '# 私有聊天阅读入口\n\n先读 manifest.json，按批阅读 catalog.csv，再用 search/read 按需获取原文。\n'
            'store.sqlite3 是用户和助手的活动分支文字投影，原始 ZIP 仍为完整来源。\n'
            'search 支持中文原样子串，read 按字符分页并返回 next_offset；不要一次输出整个数据库。\n'
            'catalog 日期按 Pacific/Auckland；消息 timestamp 保留导出原值。\n'
            '助手 content_type/channel/recipient 供区分内容，不将其当成用户工作量；thoughts/reasoning_recap 未提取。\n'
            '此目录全部含私有信息，不提交公开仓库。\n', encoding='utf-8')
        for entry in staging.iterdir():
            entry.chmod(0o600)
        staging.chmod(0o700)
        staging.rename(target)
        return manifest
    except Exception:
        if 'db' in locals():
            db.close()
        shutil.rmtree(staging)
        raise


def overview(folder: Path) -> dict:
    _private_db(folder)
    manifest = json.loads((Path(folder) / 'manifest.json').read_text())
    sources = manifest.pop('sources', [])
    manifest['source_files'] = len(sources)
    manifest['source_hashes_location'] = 'manifest.json'
    return manifest


def catalog(folder: Path, offset: int = 0, limit: int = 30, preview_chars: int = 80) -> dict:
    """Page the private catalog, bounding text fields and disclosing truncation."""
    if offset < 0 or not 1 <= limit <= 100 or not 0 <= preview_chars <= 160:
        raise ValueError('Use offset >=0, limit 1..100 and preview_chars 0..160.')
    _private_db(folder)
    conversations, total = [], 0
    with (Path(folder) / 'catalog.csv').open(encoding='utf-8', newline='') as stream:
        for index, row in enumerate(csv.DictReader(stream)):
            total += 1
            if offset <= index < offset + limit:
                for key in ('user_messages', 'assistant_messages', 'text_characters'):
                    row[key] = int(row[key])
                row['title_truncated'] = len(row['title']) > 120
                row['title'] = row['title'][:120]
                row['first_user_preview_truncated'] = len(row['first_user_preview']) > preview_chars
                row['first_user_preview'] = row['first_user_preview'][:preview_chars]
                conversations.append(row)
    end = offset + len(conversations)
    return {'total': total, 'offset': offset, 'returned': len(conversations),
            'next_offset': end if end < total else None, 'conversations': conversations}


def search(folder: Path, query: str, limit: int = 10, role: str = 'user') -> dict:
    if not query.strip() or not 1 <= limit <= 50 or role not in ('user', 'assistant', 'all'):
        raise ValueError('Use a nonempty query, limit 1..50 and a valid role.')
    condition, params = 'instr(lower(m.text),lower(?))>0', [query]
    if role != 'all':
        condition += ' AND m.role=?'
        params.append(role)
    with _connect(folder) as db:
        total = db.execute('SELECT COUNT(*) FROM messages m WHERE '+condition, params).fetchone()[0]
        rows = db.execute('SELECT m.*,c.title FROM messages m JOIN conversations c ON c.ref=m.conversation_ref WHERE '+condition+' ORDER BY m.conversation_ref,m.position LIMIT ?', [*params, limit]).fetchall()
    matches = []
    for row in rows:
        position = row['text'].lower().find(query.lower())
        start = max(0, position-80)
        matches.append({key: row[key] for key in ('ref', 'conversation_ref', 'role', 'channel', 'recipient')})
        matches[-1].update({'title': row['title'][:300], 'title_truncated': len(row['title']) > 300, 'excerpt': row['text'][start:start+300], 'excerpt_start': start,
                            'text_characters': len(row['text'])})
    return {'total_matching_messages': total, 'returned': len(matches), 'more_matches': total > len(matches), 'matches': matches}


def read(folder: Path, conversation_ref: str, offset: int = 0, max_chars: int = 12000, role: str = 'all') -> dict:
    if offset < 0 or not 1 <= max_chars <= 100000 or role not in ('user', 'assistant', 'all'):
        raise ValueError('Use offset >=0, max_chars 1..100000 and a valid role.')
    with _connect(folder) as db:
        conversation = db.execute('SELECT title FROM conversations WHERE ref=?', (conversation_ref,)).fetchone()
        if conversation is None:
            raise ValueError('Unknown conversation reference.')
        rows = db.execute('SELECT * FROM messages WHERE conversation_ref=? ORDER BY position', (conversation_ref,)).fetchall()
    rows = [row for row in rows if role == 'all' or row['role'] == role]
    empty_messages = sum(not row['text'] for row in rows)
    visible_rows = [row for row in rows if row['text']]
    transcript = ''.join(f"[{row['role']} | {row['ref']} | channel={row['channel']} | recipient={row['recipient']} | content_type={row['content_type']} | timestamp={row['timestamp']}]\n{row['text']}\n\n" for row in visible_rows)
    end = min(len(transcript), offset+max_chars)
    return {'conversation_ref': conversation_ref, 'title': conversation[0][:300], 'title_truncated': len(conversation[0]) > 300, 'role': role,
            'messages_in_role_view': len(rows), 'empty_text_messages_omitted': empty_messages, 'offset': offset, 'total_characters': len(transcript),
            'returned_characters': len(transcript[offset:end]), 'next_offset': end if end < len(transcript) else None,
            'text': transcript[offset:end]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='command', required=True)
    build_parser = subs.add_parser('build'); build_parser.add_argument('sources', nargs='+', type=Path)
    build_parser.add_argument('--out', type=Path, default=Path('private/compact'))
    for name in ('overview', 'catalog', 'search', 'read'):
        command = subs.add_parser(name); command.add_argument('--store', type=Path, default=Path('private/compact'))
        if name == 'catalog':
            command.add_argument('--offset', type=int, default=0)
            command.add_argument('--limit', type=int, default=30)
            command.add_argument('--preview-chars', type=int, default=80)
        if name == 'search':
            command.add_argument('query'); command.add_argument('--limit', type=int, default=10)
        if name == 'read':
            command.add_argument('conversation_ref'); command.add_argument('--offset', type=int, default=0)
            command.add_argument('--max-chars', type=int, default=12000)
        if name in ('search', 'read'):
            command.add_argument('--role', choices=('user', 'assistant', 'all'), default='user' if name == 'search' else 'all')
    args = parser.parse_args()
    if args.command == 'build': result = build(args.sources, args.out)
    elif args.command == 'overview': result = overview(args.store)
    elif args.command == 'catalog': result = catalog(args.store, args.offset, args.limit, args.preview_chars)
    elif args.command == 'search': result = search(args.store, args.query, args.limit, args.role)
    else: result = read(args.store, args.conversation_ref, args.offset, args.max_chars, args.role)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
