"""Crawler autenticado: mesma navegação e rolagem da interface do site."""
from __future__ import annotations

import json
import re
import sys
from time import monotonic
from email.utils import parsedate_to_datetime
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from crawler_streamerstats import extract_seed, parse_date
from pesquisa_store import ResearchStore, normalize_content

BASE = 'https://streamerstats.com'
HISTORY_SIGNATURE_JS = """() => JSON.stringify(Array.from(document.querySelectorAll('table tr')).filter(r=>{const c=r.querySelectorAll('td');return c.length>=9 && c[1].innerText.trim() && c[3].innerText.trim();})
    .map(r=>{const c=r.querySelectorAll('td');return [c[1]?.innerText,c[3]?.innerText];}))"""


class Cancelled(Exception):
    pass


class LoginRequired(Exception):
    pass


def number(value):
    text = str(value or '').strip()
    if text in ('', '—', '-', 'Live'):
        return None, False
    match = re.fullmatch(r'([+\-]?\d[\d,.]*)([KMB])?', text, re.I)
    if not match:
        return None, False
    raw, suffix = match.groups()
    if ',' in raw and '.' in raw:
        raw = raw.replace(',', '') if raw.rfind('.') > raw.rfind(',') else raw.replace('.', '').replace(',', '.')
    elif ',' in raw:
        raw = raw.replace(',', '') if re.fullmatch(r'[+\-]?\d{1,3}(,\d{3})+', raw) else raw.replace(',', '.')
    value = float(raw) * {'K': 1000, 'M': 1000000, 'B': 1000000000}.get((suffix or '').upper(), 1)
    return (int(value) if value.is_integer() else value), not bool(suffix)


CHAT_ROWS_JS = """el => {
 const container=el.parentElement.parentElement.parentElement.querySelector('div.overflow-y-auto');
 if(!container) return {rows:[],found:false};
 return {found:true,rows:Array.from(container.children).filter(r=>r.querySelector('span.font-bold')).map((r,i)=>{
 const body=r.querySelector('span.min-w-0'), content=body.querySelector('span.break-words');
 function text(n){return Array.from(n.childNodes).map(c=>c.nodeType===3?c.textContent:
 c.nodeType===1?(c.tagName==='IMG'?'[emote:'+c.getAttribute('alt')+']':text(c)):'').join('');}
 return {source_order:i,display_time:r.firstElementChild.textContent.trim(),
 username:body.querySelector('span.font-bold').textContent.trim(),
 content:text(content),emotes:Array.from(content.querySelectorAll('img')).map(x=>x.alt),
 badges:Array.from(body.querySelectorAll(':scope > img')).map(x=>x.alt),
 timestamp_status:'display_only',created_at_utc:null};})};} """


class AuthCrawler:
    def __init__(self, emit, stop):
        self.emit, self.stop = emit, stop
        self.browser = self.context = self.page = self.playwright = None

    def check(self):
        if self.stop.is_set():
            raise Cancelled()

    def retry_navigation(self, action, label):
        """Falhas transitórias aguardam nova tentativa; Parar continua disponível."""
        attempt = 0
        while True:
            self.check()
            try:
                return action()
            except (Cancelled, LoginRequired):
                raise
            except Exception as exc:
                # Um navegador fechado precisa ser reaberto pelo usuário.
                if self.page.is_closed() or not self.browser.is_connected():
                    raise RuntimeError('O navegador da coleta foi fechado. Abra-o novamente pelo botão Entrar; as lives salvas foram preservadas.') from None
                attempt += 1
                delay = min(30, attempt * 2)
                self.emit('log', f'{label}: falha temporária ({type(exc).__name__}). '
                          f'Nova tentativa {attempt} em {delay}s; o ciclo continua ativo.')
                if self.stop.wait(delay):
                    raise Cancelled()

    def open(self, session_file=None, headless=False):
        from playwright.sync_api import sync_playwright
        self.playwright = sync_playwright().start()
        candidates = ['msedge', 'chrome', None] if sys.platform == 'win32' else ['chrome', None]
        for channel in candidates:
            try:
                options = {'headless': headless}
                if channel:
                    options['channel'] = channel
                self.browser = self.playwright.chromium.launch(**options)
                break
            except Exception:
                continue
        if not self.browser:
            raise RuntimeError('Nenhum navegador disponível. Instale Edge/Chrome ou execute python -m playwright install chromium.')
        options = {'viewport': {'width': 1360, 'height': 950}, 'locale': 'en-US', 'timezone_id': 'UTC'}
        if session_file:
            options['storage_state'] = str(session_file)
        self.context = self.browser.new_context(**options)
        self.page = self.context.new_page()
        self.page.set_default_timeout(25000)

    def login(self, email, password):
        self.page.goto(BASE + '/login', wait_until='domcontentloaded')
        self.emit('log', 'Navegador aberto. Se aparecer uma verificação, conclua-a no navegador.')
        if not email or not password:
            self.emit('log', 'Faça o login no navegador e clique em “Verificar entrada”.')
            return
        try:
            self.page.locator('input[type="password"]').wait_for(timeout=12000)
            email_field = self.page.locator('input[type="email"]')
            if email_field.count() == 0:
                email_field = self.page.get_by_role('textbox').first
            email_field.fill(email)
            self.page.locator('input[type="password"]').fill(password)
            button = self.page.locator('button[type="submit"]')
            if button.count():
                button.first.click()
            else:
                self.page.get_by_role('button', name=re.compile(r'^(Sign in|Log in|Entrar)$', re.I)).click()
            self.page.wait_for_url(lambda url: urlparse(url).path.rstrip('/') != '/login', timeout=45000)
        except Exception:
            self.emit('log', 'Conclua a entrada no navegador e clique em “Verificar entrada”.')
        finally:
            password = None

    def verify(self, platform, channel):
        self.goto_history(platform, channel, 7)
        self.emit('authenticated', True)

    def goto_history(self, platform, channel, days):
        self.check()
        self.page.goto(f'{BASE}/{platform}/channels/{channel}?period={days}d&tab=streams', wait_until='domcontentloaded')
        self.page.get_by_role('heading', name='Stream History', exact=True).wait_for()
        self.wait_history_ready()
        self.require_login()

    def wait_history_ready(self, timeout=45000):
        # Uma linha com colspan=10 é um aviso/carregamento, não uma live.
        self.page.wait_for_function("""() => {
            const rows=Array.from(document.querySelectorAll('table tr'));
            const text=document.body.innerText;
            const dataRows=rows.filter(r=>r.querySelectorAll('td').length>=9);
            return (dataRows.length>0 && dataRows.every(r=>{const c=r.querySelectorAll('td');return c[1].innerText.trim() && c[3].innerText.trim();})) ||
                text.includes('Sign in to access') ||
                /No streams (?:found|recorded|available)|(?:^|\\n)\\s*0\\s+streams?\\s+recorded\\b/i.test(text);
        }""", timeout=timeout)
        self.require_login()

    def history_rows(self):
        return self.page.locator('table tbody tr').filter(
            has=self.page.locator('td:nth-child(9)')).filter(
            has=self.page.locator('td:nth-child(2)').filter(has_text=re.compile(r'\S'))).filter(
            has=self.page.locator('td:nth-child(4)').filter(has_text=re.compile(r'\S')))

    def require_login(self):
        text = self.page.locator('body').inner_text()
        if '/login' in urlparse(self.page.url).path or re.search(r'Sign in to access|Create a free account to unlock', text, re.I):
            raise LoginRequired('A sessão não libera estes dados. Entre na conta pelo navegador e verifique novamente.')

    def signature(self):
        return self.page.evaluate(HISTORY_SIGNATURE_JS)

    def next_history_page(self):
        button = self.page.get_by_role('button', name='Next', exact=True).first
        if not button.count() or not button.is_enabled():
            return False
        old = self.signature()
        button.click()
        self.page.wait_for_function("""old => {const rows=Array.from(document.querySelectorAll('table tr')).filter(r=>{const c=r.querySelectorAll('td');return c.length>=9 && c[1].innerText.trim() && c[3].innerText.trim();});
            const signature=JSON.stringify(rows.map(r=>{const c=r.querySelectorAll('td');return [c[1]?.innerText,c[3]?.innerText];}));
            return rows.length && signature!==old;}""", arg=old, timeout=45000)
        self.require_login()
        return True

    def restore_history(self, platform, channel, days, page_index, expected):
        self.check()
        # Um clique sem navegação não adiciona entrada ao histórico do navegador.
        # Nunca usar go_back: ele pode levar à home ou a uma live anterior.
        path = urlparse(self.page.url).path.rstrip('/')
        if path == f'/{platform}/channels/{channel}' and self.signature() == expected:
            self.require_login()
            return True
        self.goto_history(platform, channel, days)
        for _ in range(page_index):
            self.check()
            if not self.next_history_page():
                raise RuntimeError('Histórico mudou durante a coleta; página anterior não pôde ser recuperada.')
        if self.signature() != expected:
            self.emit('log', 'O site atualizou os títulos do histórico. Continuando para a próxima linha; cada live é identificada pelo ID da página individual.')
        return True

    def advance_history(self, platform, channel, days, page_index):
        # A ação inteira pode ser repetida sem pular uma página após timeout.
        def advance():
            self.goto_history(platform, channel, days)
            for _ in range(page_index):
                self.check()
                if not self.next_history_page():
                    return False
            return self.next_history_page()
        return self.retry_navigation(advance, f'Avançando o histórico de {days} dias')

    def period_summary(self, days):
        # A tab selecionada e o texto “Last N days” confirmam o período renderizado.
        self.page.get_by_role('tab', name=f'{days} days', exact=True).wait_for()
        self.page.get_by_text(f'Last {days} days', exact=True).wait_for(timeout=45000)
        text = self.page.locator('body').inner_text()
        stop = text.find('Stream History')
        return {'requested_days': days, 'rendered_period_label': f'Last {days} days',
                'source_url': self.page.url, 'visible_summary': text[:stop] if stop >= 0 else text[:6000]}

    def get_chat(self, reported, exact, max_duration=None):
        self._chat_retry_until = 0
        def on_response(response):
            host = urlparse(response.url).hostname or ''
            if response.status != 429 or not (host == 'streamerstats.com' or host.endswith('.streamerstats.com')):
                return
            retry_after = response.headers.get('retry-after', '')
            try:
                delay = float(retry_after)
            except (ValueError, TypeError):
                try:
                    delay = (parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)).total_seconds()
                except (ValueError, TypeError, OverflowError):
                    delay = 60
            self._chat_retry_until = max(self._chat_retry_until, monotonic() + max(60, delay))
        self.page.on('response', on_response)
        try:
            return self._get_chat(reported, exact, max_duration)
        finally:
            self.page.remove_listener('response', on_response)

    def _get_chat(self, reported, exact, max_duration):
        from playwright.sync_api import TimeoutError as BrowserTimeout
        tab = self.page.get_by_role('tab', name='Chat & Community', exact=True)
        if not tab.count():
            return [], 'not_available', [], reported, exact
        tab.click()
        field = self.page.get_by_placeholder('Search messages...', exact=True)
        try:
            field.wait_for(timeout=20000)
        except BrowserTimeout:
            self.require_login()
            return [], 'not_available', [], reported, exact
        self.require_login()
        field.fill('')
        chat_region = field.locator('xpath=../../..')
        chat_label = field.evaluate("el => el.parentElement.parentElement.parentElement.previousElementSibling?.innerText || ''")
        match = re.search(r'Chat Log\s+([\d.,]+[KMB]?)\s*messages', chat_label, re.I)
        if match:
            reported, exact = number(match[1])
        self.page.wait_for_function("""() => {const e=document.querySelector('input[placeholder="Search messages..."]');
            return e && !e.parentElement.parentElement.parentElement.querySelector('.animate-spin');}""", timeout=45000)
        no_progress = 0
        started = monotonic()
        last_log = started - 10
        rate_attempts = 0
        previous_count = -1
        self.emit('log', 'Carregando chat; o progresso será informado a cada 10 segundos…')
        while True:
            if self.stop.is_set():
                self.emit('log', 'Parada solicitada; preservando as mensagens carregadas desta live…')
                break
            # Durante a rolagem, transferir somente a contagem. O conteúdo completo
            # é extraído uma única vez, ao terminar, preservando mensagens iguais.
            count = field.evaluate("""el => {
                const box=el.parentElement.parentElement.parentElement.querySelector('div.overflow-y-auto');
                return box ? box.querySelectorAll('span.font-bold').length : null;
            }""")
            if count is None:
                return [], 'layout_changed', [], reported, exact
            now = monotonic()
            if now - last_log >= 10:
                self.emit('log', f'Chat: {count} mensagens carregadas em {int(now - started)}s'
                          + (f' (total informado: {reported}).' if reported is not None else '.'))
                last_log = now
            if exact and reported is not None and count >= reported:
                break
            remaining = None if max_duration is None else max_duration - (now - started)
            if remaining is not None and remaining <= 0:
                self.emit('log', f'Limite de {max_duration:g}s de carregamento do chat atingido; '
                          'salvando as mensagens disponíveis com cobertura parcial e seguindo para a próxima live.')
                break
            if count > previous_count:
                rate_attempts = 0
            previous_count = count
            load_more = chat_region.get_by_role('button', name=re.compile(r'^\s*Load more\s*$', re.I)).first
            has_more = load_more.count() > 0 and load_more.is_visible()
            banner = chat_region.get_by_text(re.compile(r'^Too many requests\s*[—–-]\s*paused for now$', re.I))
            rate_limited = (banner.count() > 0 and banner.first.is_visible()) or self._chat_retry_until > now
            if rate_limited or (has_more and no_progress >= 3):
                delay = max(min(600, 60 * (2 ** min(rate_attempts, 4))), self._chat_retry_until - now)
                self.emit('log', f'O site pausou o carregamento ou não liberou o próximo lote. '
                          f'Aguardando {delay:.0f}s antes de tentar Load more novamente; '
                          f'{count} mensagens permanecem carregadas nesta live.')
                if self.stop.wait(delay):
                    break
                rate_attempts += 1
                self._chat_retry_until = 0
                no_progress = 0
                self.require_login()
            elif no_progress >= 3:
                break
            old_count = count
            # Ritmo conservador: nunca clicar repetidamente sem intervalo.
            if self.stop.wait(2):
                break
            try:
                if has_more and load_more.is_enabled():
                    self.emit('log', f'Carregando próximo lote pelo botão Load more ({count} mensagens até agora)…')
                    load_more.click(timeout=10000)
                else:
                    field.evaluate("""el => {const box=el.parentElement.parentElement.parentElement.querySelector('div.overflow-y-auto');
                        box.scrollTop=box.scrollHeight; box.dispatchEvent(new Event('scroll',{bubbles:true}));}""")
            except BrowserTimeout:
                no_progress += 1
                continue
            try:
                self.page.wait_for_function("""old => {const e=document.querySelector('input[placeholder="Search messages..."]');
                    if(!e) return false; const b=e.parentElement.parentElement.parentElement;
                    return b.querySelectorAll('div.overflow-y-auto span.font-bold').length>old && !b.querySelector('.animate-spin');}""", arg=old_count, timeout=10000 if remaining is None else max(1, min(10000, int(remaining * 1000))))
                no_progress = 0
            except BrowserTimeout:
                no_progress += 1
        data = field.evaluate(CHAT_ROWS_JS)
        rows = data['rows']
        self.emit('log', f'Chat carregado: {len(rows)} mensagens. Preparando os dados para salvar…')
        for message in rows:
            message['normalized_content'] = normalize_content(message['content'])
        rank = []
        heading = self.page.get_by_role('heading', name='Top Chatters', exact=True)
        if heading.count():
            rank = heading.evaluate("""el => Array.from(el.parentElement.querySelector('.space-y-2')?.children || []).map(row=>({
                rank:row.firstElementChild.textContent.trim(),
                username:row.querySelector('span.font-medium')?.textContent.trim(),
                messages:row.querySelector('div.ml-2 span')?.textContent.trim()}))""")
        status = 'complete_reported_total' if exact and reported is not None and len(rows) == reported else 'partial_or_unverified'
        return rows, status, rank, reported, exact

    def scrape_stream(self, platform, channel, table_cells, cutoff):
        self.page.get_by_role('heading', level=1).wait_for()
        path = urlparse(self.page.url).path
        match = re.fullmatch(r'/' + re.escape(platform) + r'/channels/' + re.escape(channel) + r'/streams/(\d+)/?', path, re.I)
        if not match:
            raise RuntimeError('A linha não abriu a transmissão esperada.')
        # Mesmo um bootstrap com "row" pode pertencer à live visitada antes.
        # Sempre recarregar garante que o HTML corresponde ao ID atual.
        self.emit('log', 'Atualizando os dados da página individual da live…')
        self.page.reload(wait_until='domcontentloaded')
        self.page.get_by_role('heading', level=1).wait_for()
        seed = extract_seed(self.page.content())
        row = seed.get('row', {})
        start, end = parse_date(row.get('startedAt')), parse_date(row.get('endedAt'))
        if not start:
            raise RuntimeError('Data completa de início indisponível.')
        if end and end < cutoff:
            return None
        if not end and not seed.get('live') and start < cutoff:
            return None
        reported, exact = number(table_cells[-2]) if len(table_cells) >= 10 else (None, False)
        chat, status, source_rank, reported, exact = self.get_chat(reported, exact)
        return {'platform': platform, 'channel': channel, 'stream_id': match[1],
                'source_url': self.page.url, 'collected_at_utc': datetime.now(timezone.utc).isoformat(),
                'started_at_utc': start.isoformat(), 'ended_at_utc': end.isoformat() if end else None,
                'duration_seconds': row.get('durationSeconds'), 'category': row.get('category'),
                'title': row.get('title') or self.page.get_by_role('heading', level=1).first.inner_text(),
                'avg_viewers': row.get('avgViewers'), 'peak_viewers': row.get('peakViewers'),
                'hours_watched_display': table_cells[-3] if len(table_cells) >= 10 else None,
                'reported_messages': reported, 'reported_messages_exact': exact,
                'reported_chatters': number(table_cells[-1])[0] if len(table_cells) >= 10 else None,
                'live': seed.get('live'), 'chat': chat, 'chat_status': status,
                'source_top_chatters': source_rank, 'browser_timezone': 'UTC',
                'timeline_status': 'not_collected', 'timestamp_status': 'display_only',
                'metadata_status': 'verified_individual_page'}

    def crawl(self, platform, channel, directory, max_pages=100, periods=(7, 30, 90)):
        periods = tuple(periods)
        if not periods or any(d not in (7, 30, 90) for d in periods):
            raise ValueError('Períodos válidos: 7, 30 e 90 dias.')
        channel = channel.casefold().strip()
        if platform not in ('kick', 'twitch') or not re.fullmatch(r'[a-z0-9_-]+', channel):
            raise ValueError('Informe plataforma e nome de canal válidos.')
        store = ResearchStore(directory)
        cached = {record['stream_id']: record for record in store.records()
                  if record.get('platform') == platform and record.get('channel', '').casefold() == channel
                  and record.get('chat_status') == 'complete_reported_total'
                  and record.get('ended_at_utc') and not record.get('live')}
        results = []
        export_dirty = True
        try:
            for days in periods:
                self.check()
                self.emit('log', f'Coletando filtro de {days} dias…')
                cutoff = datetime.now(timezone.utc) - timedelta(days=days)
                self.retry_navigation(lambda: self.goto_history(platform, channel, days), f'Abrindo histórico de {days} dias')
                store.save_period(platform, channel, days, datetime.now(timezone.utc).isoformat(), self.period_summary(days))
                export_dirty = True
                errors, ids, pages = [], set(), 0
                while pages < max_pages:
                    self.check()
                    self.wait_history_ready()
                    signature = self.signature()
                    rows = self.history_rows()
                    count = rows.count()
                    if count == 0:
                        text = self.page.locator('body').inner_text()
                        recorded = re.search(r'([\d,\.]+)\s+streams?\s+recorded', text, re.I)
                        if recorded and number(recorded[1])[0] != 0:
                            raise RuntimeError(
                                f'O site informa {recorded[1]} transmissões, mas nenhuma linha do histórico '
                                'ficou disponível. O histórico pode não ter carregado ou o formato da página '
                                'mudou. A coleta não foi concluída; os dados anteriores foram preservados.')
                        self.emit('log', f'Filtro {days}d: nenhuma transmissão disponível no histórico exibido pelo site.')
                        break
                    older_count = 0
                    for index in range(count):
                        self.check()
                        stage = 'abrir_transmissao'
                        try:
                            rows = self.history_rows()
                            if index >= rows.count():
                                errors.append({'row': index, 'stage': stage, 'error_type': 'HistoryRowRemoved'})
                                self.emit('log', f'Linha {index + 1} removida pelo site; seguindo com as demais lives.')
                                continue
                            cells = rows.nth(index).locator('td').all_inner_texts()
                            self.emit('log', f'Filtro {days}d, página {pages + 1}, live {index + 1}/{count}: abrindo transmissão…')
                            rows.nth(index).click()
                            self.page.wait_for_url(re.compile(r'/streams/\d+'), wait_until='domcontentloaded', timeout=30000)
                            sid = urlparse(self.page.url).path.split('/')[-1]
                            stage = 'extrair_dados_e_chat'
                            if sid in cached:
                                record = cached[sid]
                                end = parse_date(record.get('ended_at_utc'))
                                if end and end < cutoff:
                                    older_count += 1
                                else:
                                    ids.add(sid)
                            else:
                                record = self.scrape_stream(platform, channel, cells, cutoff)
                                if record is None:
                                    older_count += 1
                                else:
                                    record = store.save_stream(record)
                                    export_dirty = True
                                    cached[sid] = record
                                    ids.add(sid)
                                    self.emit('stream', record)
                                    self.emit('log', f'Live {sid}: {len(record["chat"])} mensagens, {record["collected_chatters"]} participantes ({record["chat_status"]}).')
                        except (Cancelled, LoginRequired):
                            raise
                        except Exception as exc:
                            detail = str(exc).split('Call log:')[0][:700]
                            errors.append({'row': index, 'stage': stage, 'error_type': type(exc).__name__, 'detail': detail,
                                           'source_url': self.page.url})
                            self.emit('log', f'Live da linha {index + 1} incompleta na etapa {stage}: {detail}')
                        finally:
                            if not self.stop.is_set():
                                self.retry_navigation(
                                    lambda: self.restore_history(platform, channel, days, pages, signature),
                                    f'Retomando histórico após a linha {index + 1}')
                    pages += 1
                    if older_count == count or not self.advance_history(platform, channel, days, pages - 1):
                        break
                results.append({'days': days, 'stream_ids': sorted(ids), 'pages': pages,
                                'errors': errors, 'page_limit_reached': pages >= max_pages})
                (Path(directory) / f'filtro_{days}d.json').write_text(json.dumps(results[-1], ensure_ascii=False, indent=2), encoding='utf-8')
                self.emit('log', f'Organizando os relatórios e o Excel do filtro {days}d…')
                records, rank = store.export()
                export_dirty = False
                self.emit('results', {'records': records, 'rank': rank})
            return results
        finally:
            if export_dirty:
                self.emit('log', 'Preservando os dados e atualizando os relatórios…')
                records, rank = store.export()
                self.emit('results', {'records': records, 'rank': rank})
            store.close()

    def save_session(self, path):
        self.context.storage_state(path=str(path))
        Path(path).chmod(0o600)

    def close(self):
        if self.context:
            self.context.close()
        if self.browser:
            self.browser.close()
        if self.playwright:
            self.playwright.stop()


def cli():
    import argparse
    import threading
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('channel')
    parser.add_argument('--platform', choices=('kick', 'twitch'), default='kick')
    parser.add_argument('--session', type=Path, required=True, help='Sessão salva pelo aplicativo')
    parser.add_argument('--output', type=Path, default=Path('dados_pesquisa'))
    args = parser.parse_args()
    crawler = AuthCrawler(lambda kind, data: print(data) if kind == 'log' else None, threading.Event())
    try:
        crawler.open(args.session, headless=True)
        crawler.verify(args.platform, args.channel)
        crawler.crawl(args.platform, args.channel, args.output / args.platform / args.channel)
    except KeyboardInterrupt:
        pass
    finally:
        crawler.close()


if __name__ == '__main__':
    cli()
