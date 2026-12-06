"""Banco e indicadores da pesquisa; não infere bots a partir das métricas."""
import csv
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from datetime import datetime


def normalize_content(text):
    text = text.strip()
    if text.startswith('\x01ACTION ') and text.endswith('\x01'):
        text = text[8:-1]
    return ' '.join(text.split())


def rankings(streams):
    counts, lives, texts, names = Counter(), defaultdict(set), defaultdict(Counter), {}
    for stream in streams:
        live = (stream['platform'], stream['channel'].casefold(), stream['stream_id'])
        for message in stream.get('chat', []):
            key = (stream['platform'], message['username'].casefold())
            names.setdefault(key, message['username'])
            counts[key] += 1
            lives[key].add(live)
            texts[key][normalize_content(message['content']).casefold()] += 1
    return [{'platform': key[0], 'username': names[key], 'messages': counts[key], 'lives': len(lives[key]),
             'repeated_messages': sum(max(0, n - 1) for n in texts[key].values()),
             'repeat_ratio': sum(max(0, n - 1) for n in texts[key].values()) / counts[key]}
            for key in sorted(counts, key=lambda key: (-counts[key], key))]


def indicators(record):
    chat = record.get('chat', [])
    duration = record.get('duration_seconds')
    viewers = record.get('avg_viewers')
    users = {m['username'].casefold() for m in chat}
    source_total = record.get('reported_messages')
    source_exact = record.get('reported_messages_exact', False)
    return {'collected_messages': len(chat), 'collected_chatters': len(users),
            'messages_per_minute': len(chat) / (duration / 60) if duration and duration > 0 else None,
            'messages_per_viewer_hour': len(chat) / (viewers * duration / 3600)
            if viewers and duration and viewers > 0 and duration > 0 else None,
            'coverage_ratio': len(chat) / source_total if source_exact and source_total else None,
            'top_chatter_share': max(Counter(m['username'].casefold() for m in chat).values(), default=0) / len(chat)
            if chat else None}


def csv_write(path, rows):
    if not rows:
        return
    columns = list(dict.fromkeys(key for row in rows for key in row))
    temporary = path.with_suffix('.csv.tmp')
    with temporary.open('w', encoding='utf-8-sig', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=columns, delimiter=';')
        writer.writeheader()
        for row in rows:
            cleaned = {}
            for key, value in row.items():
                if isinstance(value, (list, dict)):
                    value = json.dumps(value, ensure_ascii=False)
                # CSV aberto em planilhas: texto do chat nunca vira fórmula.
                if isinstance(value, str) and value.startswith(('=', '+', '-', '@')):
                    value = "'" + value
                cleaned[key] = value
            writer.writerow(cleaned)
    try:
        temporary.replace(path)
    except PermissionError:
        temporary.replace(path.with_name(f'{path.stem}_{datetime.now():%Y%m%d_%H%M%S_%f}.csv'))


class ResearchStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.directory / 'pesquisa.sqlite3')
        self.db.execute('CREATE TABLE IF NOT EXISTS streams (platform TEXT, channel TEXT, id TEXT, data TEXT, PRIMARY KEY(platform,channel,id))')
        self.db.execute('CREATE TABLE IF NOT EXISTS snapshots (observed_at TEXT, platform TEXT, channel TEXT, id TEXT, data TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS periods (platform TEXT, channel TEXT, days INTEGER, observed_at TEXT, data TEXT)')
        self.db.commit()

    def save_period(self, platform, channel, days, observed_at, data):
        self.db.execute('INSERT INTO periods VALUES (?,?,?,?,?)',
                        (platform, channel, days, observed_at, json.dumps(data, ensure_ascii=False)))
        self.db.commit()

    def save_stream(self, record):
        record = dict(record)
        record.update(indicators(record))
        keys = (record['platform'], record['channel'].casefold(), record['stream_id'])
        existing = self.db.execute('SELECT data FROM streams WHERE platform=? AND channel=? AND id=?', keys).fetchone()
        # Uma falha posterior não destrói um histórico de chat mais completo já salvo.
        if existing:
            old = json.loads(existing[0])
            if len(old.get('chat', [])) > len(record.get('chat', [])):
                record['latest_attempt_status'] = record.get('chat_status')
                record['chat'] = old['chat']
                record['chat_status'] = old.get('chat_status')
                record['chat_collected_at_utc'] = old.get('chat_collected_at_utc', old['collected_at_utc'])
                record.update(indicators(record))
        data = json.dumps(record, ensure_ascii=False)
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO streams VALUES (?,?,?,?)', (*keys, data))
            self.db.execute('INSERT INTO snapshots VALUES (?,?,?,?,?)', (record['collected_at_utc'], *keys, data))
        from analise_pesquisa import export_live
        export_live(record, self.directory)
        return record

    def records(self):
        return [json.loads(row[0]) for row in self.db.execute('SELECT data FROM streams')]

    def export(self):
        records = self.records()
        csv_write(self.directory / 'lives.csv', [{k: v for k, v in record.items() if k != 'chat'} for record in records])
        messages = []
        for record in records:
            for message in record.get('chat', []):
                messages.append({'platform': record['platform'], 'channel': record['channel'],
                                 'stream_id': record['stream_id'], **message})
        csv_write(self.directory / 'mensagens.csv', messages)
        rank = rankings(records)
        csv_write(self.directory / 'ranking_usuarios.csv', rank)
        csv_write(self.directory / 'resumos_periodos.csv',
                  [{'platform': row[0], 'channel': row[1], 'days': row[2],
                    'observed_at_utc': row[3], 'metrics': json.loads(row[4])}
                   for row in self.db.execute('SELECT * FROM periods')])
        temporary = self.directory / 'pesquisa.json.tmp'
        temporary.write_text(json.dumps({'lives': records, 'ranking': rank}, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(self.directory / 'pesquisa.json')
        from analise_pesquisa import export_all
        filters = {}
        for days in (7, 30, 90):
            path = self.directory / f'filtro_{days}d.json'
            if path.exists():
                filters[days] = set(json.loads(path.read_text(encoding='utf-8')).get('stream_ids', []))
        export_all(records, self.directory, filters)
        return records, rank

    def close(self):
        self.db.close()
