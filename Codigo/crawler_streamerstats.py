#!/usr/bin/env python3
"""Coleta pública do StreamerStats, sem dependências externas (Python 3.11+)."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

BASE = 'https://streamerstats.com'
log = logging.getLogger(__name__)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def parse_date(value):
    if not value:
        return None
    date = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if date.tzinfo is None:
        raise ValueError('Data da fonte sem fuso horário')
    return date.astimezone(timezone.utc)


class Node:
    def __init__(self, tag='', attrs=(), parent=None):
        self.tag, self.attrs, self.parent = tag, dict(attrs), parent
        self.children = []

    def text(self):
        if self.tag in ('script', 'style'):
            return ''
        return ' '.join(' '.join(c.text() if isinstance(c, Node) else c
                                for c in self.children).split())


class Document(HTMLParser):
    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link',
            'meta', 'param', 'source', 'track', 'wbr'}

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root = Node()
        self.current = self.root
        self.nodes = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.current)
        self.current.children.append(node)
        self.nodes.append(node)
        if tag not in self.VOID:
            self.current = node

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        node = self.current
        while node.parent is not None:
            if node.tag == tag:
                self.current = node.parent
                return
            node = node.parent

    def handle_data(self, data):
        self.current.children.append(data)


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def extract_seed(html):
    """Decodifica JSON embutido do Next.js; nunca executa scripts da página."""
    decoder = json.JSONDecoder()
    chunks = []
    for match in re.finditer(r'self\.__next_f\.push\(', html):
        try:
            value, _ = decoder.raw_decode(html[match.end():])
        except ValueError:
            continue
        if isinstance(value, list) and len(value) > 1 and isinstance(value[1], str):
            chunks.append(value[1])
    flight = ''.join(chunks)
    for match in re.finditer(r'(?:^|\n)[0-9a-f]+:', flight):
        try:
            value, _ = decoder.raw_decode(flight[match.end():])
        except ValueError:
            continue
        for obj in walk(value):
            seed = obj.get('seed')
            if isinstance(seed, dict) and ('row' in seed or 'stats' in seed):
                return seed
    raise ValueError('Dados estruturados não encontrados; layout pode ter mudado ou acesso limitado')


def stream_links(doc, channel):
    result = []
    pattern = re.compile(r'/kick/channels/' + re.escape(channel) + r'/streams/([0-9]+)/?$', re.I)
    for node in doc.nodes:
        if node.tag != 'a':
            continue
        url = urljoin(BASE, node.attrs.get('href') or '')
        parsed = urlparse(url)
        match = pattern.fullmatch(parsed.path)
        if parsed.netloc == 'streamerstats.com' and match:
            result.append((match[1], BASE + parsed.path, node.text()))
    return list(dict.fromkeys(result))


def metric(doc, label):
    """Retorna apenas valor explícito do cartão; esqueleto vazio vira None."""
    for node in doc.nodes:
        if node.tag != 'div' or node.text() != label:
            continue
        siblings = [c for c in node.parent.children if isinstance(c, Node)]
        if node in siblings and siblings.index(node) > 0:
            raw = siblings[siblings.index(node) - 1].text()
            if re.fullmatch(r'\d+(?:[.,]\d+)?', raw):
                return float(raw.replace(',', '.')) if '.' in raw or ',' in raw else int(raw)
    return None


def parse_stream(html, channel, stream_id, source_url):
    seed, doc = extract_seed(html), Document(html)
    row = seed.get('row')
    if not isinstance(row, dict) or not row.get('startedAt'):
        raise ValueError('Página não contém uma transmissão válida')
    profile_slug = seed.get('profile', {}).get('canonicalSlug')
    if profile_slug and profile_slug.lower() != channel.lower():
        raise ValueError('Canal retornado não corresponde ao solicitado')
    data = {
        'channel': channel, 'stream_id': stream_id, 'source_url': source_url,
        'collected_at_utc': utc_now(),
        'started_at_utc': parse_date(row['startedAt']).isoformat(),
        'ended_at_utc': parse_date(row.get('endedAt')).isoformat() if row.get('endedAt') else None,
        'duration_seconds': row.get('durationSeconds'), 'category': row.get('category'),
        'title': row.get('title'), 'avg_viewers': row.get('avgViewers'),
        'peak_viewers': row.get('peakViewers'), 'live': seed.get('live'),
        'messages': metric(doc, 'Messages'), 'chatters': metric(doc, 'Chatters'),
        'peak_messages_per_minute': metric(doc, 'Peak Msgs/Min'),
        'followers_gained': metric(doc, 'Followers'),
        'chat_data_status': 'not_available' if metric(doc, 'Messages') is None else 'reported_by_source',
        'timeline_status': 'not_collected',
    }
    data['collection_status'] = 'partial' if data['messages'] is None else 'ok'
    return data, stream_links(doc, channel)


def write_json(path, data):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


class Fetcher:
    def __init__(self, delay=2.0, timeout=30):
        self.delay, self.timeout, self.last = delay, timeout, 0.0

    def get(self, url):
        for attempt in range(3):
            time.sleep(max(0, self.delay - (time.monotonic() - self.last)))
            self.last = time.monotonic()
            try:
                request = Request(url, headers={'User-Agent': 'KickResearchCollector/1.0',
                                                'Accept': 'text/html'})
                with urlopen(request, timeout=self.timeout) as response:
                    if urlparse(response.url).netloc != 'streamerstats.com':
                        raise ValueError('Redirecionamento inesperado')
                    return response.read().decode('utf-8')
            except HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                    raise
                retry = exc.headers.get('Retry-After', '')
                wait = max(10 * (attempt + 1), min(float(retry), 300)) if retry.isdigit() else 10 * (attempt + 1)
                log.warning('HTTP %s; aguardando %ss', exc.code, wait)
                time.sleep(wait)
            except (URLError, TimeoutError):
                if attempt == 2:
                    raise
                time.sleep(5 * (attempt + 1))
        raise RuntimeError('Falha ao acessar a página')


def crawl(channel, *, days=90, output=Path('dados_streamerstats'), max_streams=500,
          delay=2.0, fetcher=None):
    output = Path(output) / channel / f'{days}d'
    output.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    raw_dir = output / 'raw' / run_id
    raw_dir.mkdir(parents=True, exist_ok=True)
    fetcher = fetcher or Fetcher(delay)
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    channel_url = f'{BASE}/kick/channels/{channel}?period={days}d'
    html = fetcher.get(channel_url)
    (raw_dir / 'channel.html').write_text(html, encoding='utf-8')
    seed = extract_seed(html)
    if 'stats' not in seed:
        raise ValueError('Resumo do canal não encontrado')
    sentence = seed.get('sentence', '')
    match = re.search(r'last (\d+) days', sentence, re.I)
    reported_days = int(match[1]) if match else None
    summary = {'source_url': channel_url, 'collected_at_utc': utc_now(),
               'requested_days': days, 'reported_days': reported_days,
               'period_verified': reported_days == days, 'stats': seed['stats'],
               'profile': seed.get('profile'), 'source_description': sentence}
    write_json(raw_dir / 'channel.json', summary)
    write_json(output / 'channel_latest.json', summary)
    if reported_days != days:
        log.warning('Resumo informa %s dias; solicitado %s. Histórico será filtrado pelas datas das lives.', reported_days, days)
    queue = [(sid, url) for sid, url, _ in stream_links(Document(html), channel)]
    seen, records, errors, boundary = set(), [], [], False
    while queue and len(seen) < max_streams:
        sid, url = queue.pop(0)
        if sid in seen:
            continue
        seen.add(sid)
        try:
            html = fetcher.get(url)
            path = raw_dir / f'{sid}.html'
            path.write_text(html, encoding='utf-8')
            record, links = parse_stream(html, channel, sid, url)
            start = parse_date(record['started_at_utc'])
            end = parse_date(record['ended_at_utc']) or start
            if end < cutoff:
                boundary = True
                continue
            record['raw_html'] = path.relative_to(output).as_posix()
            record['raw_sha256'] = hashlib.sha256(html.encode('utf-8')).hexdigest()
            record['run_id'] = run_id
            records.append(record)
            # Todas as lives descobertas são deduplicadas; links Older ampliam o histórico.
            for next_id, next_url, label in links:
                if next_id not in seen and not any(item[0] == next_id for item in queue):
                    queue.append((next_id, next_url))
            log.info('Live %s: %s, audiência média %s', sid, record['started_at_utc'], record['avg_viewers'])
        except (ValueError, OSError) as exc:
            log.warning('Live %s não coletada: %s', sid, exc)
            errors.append({'stream_id': sid, 'url': url, 'error': str(exc)})
    latest_path = output / 'streams_latest.json'
    previous = json.loads(latest_path.read_text(encoding='utf-8')) if latest_path.exists() else []
    latest = {item['stream_id']: item for item in previous}
    for record in records:
        latest[record['stream_id']] = record
    rows = sorted(latest.values(), key=lambda item: item['started_at_utc'], reverse=True)
    write_json(latest_path, rows)
    if rows:
        fields = list(rows[0])
        temporary = output / 'streams.csv.tmp'
        with temporary.open('w', encoding='utf-8-sig', newline='') as file:
            writer = csv.DictWriter(file, fieldnames=fields, delimiter=';')
            writer.writeheader()
            writer.writerows(rows)
        temporary.replace(output / 'streams.csv')
    with (output / 'snapshots.jsonl').open('a', encoding='utf-8') as file:
        for record in records:
            file.write(json.dumps(record, ensure_ascii=False) + '\n')
    manifest = {'run_id': run_id, 'channel': channel, 'collected_at_utc': utc_now(),
                'cutoff_utc': cutoff.isoformat(), 'requested_days': days,
                'streams_collected': len(records), 'pages_attempted': len(seen),
                'errors': errors, 'limit_reached': bool(queue),
                'history_boundary_reached': boundary,
                'history_completeness': 'not_guaranteed_public_links_only',
                'status': 'partial' if errors or queue or not records else 'ok'}
    write_json(raw_dir / 'manifest.json', manifest)
    write_json(output / 'last_run.json', manifest)
    log.info('%d lives salvas em %s', len(records), output.resolve())
    return manifest


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError('Informe um inteiro maior que zero')
    return number


def crawl_all_periods(channel, *, output=Path('dados_streamerstats'), max_streams=500):
    results = []
    fetcher = Fetcher()
    for days in (7, 30, 90):
        log.info('Iniciando filtro de %d dias', days)
        try:
            result = crawl(channel, days=days, output=output,
                           max_streams=max_streams, fetcher=fetcher)
        except (ValueError, OSError) as exc:
            log.error('Filtro de %d dias falhou: %s', days, exc)
            result = {'requested_days': days, 'status': 'failed', 'error': str(exc)}
        results.append(result)
    directory = Path(output) / channel
    directory.mkdir(parents=True, exist_ok=True)
    write_json(directory / 'filters_last_run.json',
               {'collected_at_utc': utc_now(), 'filters': results})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('channel', help='Nome do canal na Kick (ex.: kolerowz)')
    parser.add_argument('--output', type=Path, default=Path('dados_streamerstats'))
    parser.add_argument('--max-streams', type=positive_int, default=500)
    parser.add_argument('--interval-minutes', type=positive_int, help='Repete a coleta neste intervalo após cada execução')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]+', args.channel):
        parser.error('Informe apenas o nome do canal, sem URL')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s | %(message)s')
    try:
        while True:
            results = crawl_all_periods(args.channel.lower(), output=args.output,
                                       max_streams=args.max_streams)
            code = 1 if any(r['status'] == 'failed' for r in results) else (
                0 if all(r['status'] == 'ok' for r in results) else 2)
            if not args.interval_minutes:
                return code
            time.sleep(args.interval_minutes * 60)
    except KeyboardInterrupt:
        log.info('Crawler encerrado')
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
