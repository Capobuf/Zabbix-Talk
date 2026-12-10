"""Local Telegram bridge; authenticated notifications and health over loopback TCP."""

import copy
import fcntl
import grp
import html
import json
import logging
import os
import re
import secrets
import socketserver
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATE = Path('/var/lib/zabbix-talk/telegram.json')
SOCKET = '/run/zabbix-talk/control.sock'


class BridgeError(Exception):
    def __init__(self, message, retry_after=0, uncertain=False):
        super().__init__(message)
        self.retry_after = retry_after
        self.uncertain = uncertain


def telegram(token, method, params=None):
    request = urllib.request.Request(
        f'https://api.telegram.org/bot{token}/{method}',
        data=json.dumps(params or {}).encode(),
        headers={'Content-Type': 'application/json'}, method='POST')
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            response = opener.open(request, timeout=35 if method == 'getUpdates' else 10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            result = json.loads(response.read(2_000_000))
    except (OSError, ValueError, urllib.error.URLError):
        raise BridgeError('Telegram non raggiungibile o risposta non valida. Verifica rete e DNS.') from None
    if not isinstance(result, dict) or not isinstance(result.get('ok'), bool):
        raise BridgeError('Risposta Telegram non valida. Controlla la chat prima di ripetere un test.')
    if not result.get('ok'):
        code = result.get('error_code', 0)
        description = str(result.get('description', 'Errore API Telegram')).replace(token, '[omesso]')
        description = re.sub(r'\d+:[A-Za-z0-9_-]+', '[omesso]', description)[:300]
        retry = int(result.get('parameters', {}).get('retry_after', 0))
        hint = {401: 'Verifica o sostituisci il token.',
                403: 'Verifica che il bot sia nel gruppo e possa inviare messaggi.',
                409: 'Ferma altri poller o rimuovi il webhook del bot dedicato.'}.get(code, '')
        raise BridgeError(f'Telegram {code}: {description}. {hint}'.strip()
                          + (f' Riprova tra {retry} secondi.' if retry else ''), retry)
    if 'result' not in result:
        raise BridgeError('Telegram non ha restituito il risultato. Controlla la chat prima di ripetere un test.')
    return result['result']


class Bridge:
    def __init__(self, path=STATE):
        self.path = path
        self.lock = threading.RLock()
        self.operations = threading.Lock()
        self.stop = threading.Event()
        self.state = json.loads(path.read_text()) if path.exists() else {}
        self.poll_error = ''
        self.registration_error = ''
        self.last_poll = 0
        self.registration = None
        self.cooldown = 0
        self.channel_path = path.with_name('channel.key')
        self.receipts_path = path.with_name('notifications.sqlite3')
        with self.receipts() as db:
            db.execute('CREATE TABLE IF NOT EXISTS receipts ('
                       'id TEXT PRIMARY KEY, kind TEXT, eventid TEXT, host TEXT, '
                       'chat_id TEXT, thread_id TEXT, message_id INTEGER, '
                       'status TEXT, detail TEXT, updated_at INTEGER)')
            columns = {row[1] for row in db.execute('PRAGMA table_info(receipts)')}
            for name, definition in [('hostid', 'TEXT'), ('bot_id', 'TEXT'), ('payload', 'TEXT'),
                                     ('recovery_eventid', 'TEXT'), ('recovery_message_id', 'INTEGER'), ('ack_key', 'TEXT')]:
                if name not in columns:
                    db.execute(f'ALTER TABLE receipts ADD COLUMN {name} {definition}')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS receipt_ack_key ON receipts(ack_key)')
            db.execute('CREATE TABLE IF NOT EXISTS audit ('
                       'callback_id TEXT PRIMARY KEY, operation TEXT, eventid TEXT, telegram_userid TEXT, actor TEXT, '
                       'chat_id TEXT, thread_id TEXT, message_id INTEGER, created_at INTEGER, updated_at INTEGER, '
                       'status TEXT, detail TEXT, comment TEXT)')
            audit_columns = {row[1] for row in db.execute('PRAGMA table_info(audit)')}
            for name, definition in [('triggerid', 'TEXT'), ('hostid', 'TEXT'), ('before_state', 'TEXT'),
                                     ('after_state', 'TEXT'), ('reason', 'TEXT'), ('confirmation_key', 'TEXT'),
                                     ('expires_at', 'INTEGER'), ('prompt_message_id', 'INTEGER')]:
                if name not in audit_columns:
                    db.execute(f'ALTER TABLE audit ADD COLUMN {name} {definition}')
            db.execute('CREATE TABLE IF NOT EXISTS exclusions ('
                       'triggerid TEXT PRIMARY KEY, hostid TEXT, eventid TEXT, host TEXT, description TEXT, '
                       'actor TEXT, telegram_userid TEXT, chat_id TEXT, thread_id TEXT, message_id INTEGER, '
                       'created_at INTEGER, updated_at INTEGER, status TEXT, snapshot TEXT, reason TEXT, detail TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS snoozes ('
                       'eventid TEXT, chat_id TEXT, thread_id TEXT, telegram_userid TEXT, actor TEXT, '
                       'until_at INTEGER, status TEXT, callback_id TEXT, reminder_id INTEGER, '
                       'next_check INTEGER, detail TEXT, PRIMARY KEY(eventid,chat_id,thread_id))')
            if 'duration_minutes' not in {row[1] for row in db.execute('PRAGMA table_info(snoozes)')}:
                db.execute('ALTER TABLE snoozes ADD COLUMN duration_minutes INTEGER')
            db.execute("UPDATE snoozes SET status='unconfirmed', detail=? WHERE status='sending'",
                       ('Invio promemoria interrotto: controlla Telegram; nessun reinvio automatico.',))

    def receipts(self):
        return sqlite3.connect(self.receipts_path)

    def channel(self):
        with self.operations:
            if not self.channel_path.exists():
                fd = os.open(self.channel_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'w') as stream:
                    stream.write(secrets.token_hex(32))
                    stream.flush()
                    os.fsync(stream.fileno())
            key = self.channel_path.read_text()
            if not re.fullmatch(r'[a-f0-9]{64}', key):
                raise BridgeError('Chiave locale non valida. Ripristina channel.key prima di salvare il setup.')
            return {'key': key}

    def authorized(self, header):
        if not self.channel_path.exists():
            return False
        key = self.channel_path.read_text()
        return bool(re.fullmatch(r'[a-f0-9]{64}', key)) and secrets.compare_digest(
            header.encode(), ('Bearer ' + key).encode())

    @staticmethod
    def destination_key(destination):
        return str(destination['chat_id']) + ':' + str(destination.get('message_thread_id') or '')

    def destinations(self):
        result = dict(self.state.get('destinations', {}))
        if self.state.get('destination'):
            destination = self.state['destination']
            result[self.destination_key(destination)] = destination
        return result

    @staticmethod
    def resolve(groups, routes, choices, hostid):
        candidates = {}
        for route in routes:
            if any(str(group['groupid']) == str(route['groupid']) or
                   group['name'].startswith(route['group_name'] + '/') for group in groups):
                destination = route['destination']
                candidates[Bridge.destination_key(destination)] = destination
        if len(candidates) > 1:
            selected = choices.get(str(hostid))
            if selected not in candidates:
                raise BridgeError('Conflitto di routing per host ' + str(hostid) + ': scegli una destinazione nella pagina Destinazioni.')
            return candidates[selected]
        return next(iter(candidates.values()), None)

    def zabbix_api(self, routing, method, params):
        request = urllib.request.Request(routing['api_url'],
            data=json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}).encode(),
            headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + routing['api_token']})
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            # Tolerates short database stalls; three routing reads plus Telegram stay within the 60 s Webhook timeout.
            with opener.open(request, timeout=10) as response:
                result = json.load(response)
            if not isinstance(result, dict):
                raise ValueError
            if 'error' in result:
                raise BridgeError('Zabbix ha rifiutato ' + method + '. Verifica i permessi del ruolo e l’accesso all’evento.')
            expected = dict if method in ('event.acknowledge', 'trigger.update') else list
            if not isinstance(result.get('result'), expected):
                raise ValueError
            return result['result']
        except (OSError, ValueError, KeyError, TypeError):
            raise BridgeError('API Zabbix non raggiungibile o risposta non valida: operazione non confermata.',
                              uncertain=method in ('event.acknowledge', 'trigger.update')) from None

    def check_ack_permissions(self, destinations):
        with self.operations:
            with self.lock:
                current = copy.deepcopy(self.state)
                known = self.destinations()
            if not isinstance(destinations, list) or any(not isinstance(key, str) or key not in known for key in destinations):
                raise BridgeError('Destinazioni ACK non valide.')
            for chat_id in {known[key]['chat_id'] for key in destinations}:
                self.permissions(current['token'], chat_id, current['bot']['id'], require_admin=True)
        return {'message': 'Permessi del bot per gli ACK verificati.'}

    def host_groups(self, routing, hostid, eventid):
        events = self.zabbix_api(routing, 'event.get', {'eventids': [eventid], 'output': ['eventid'],
                                                     'selectHosts': ['hostid']})
        if len(events) != 1 or [str(host['hostid']) for host in events[0].get('hosts', [])] != [hostid]:
            raise BridgeError('Evento non accessibile o con più host: routing non rappresentabile, nessun invio.')
        parents = self.zabbix_api(routing, 'hostgroup.get', {'groupids': [r['groupid'] for r in routing['routes']],
                                                           'output': ['groupid', 'name']})
        names = {str(group['groupid']): group['name'] for group in parents}
        for route in routing['routes']:
            if str(route['groupid']) not in names:
                raise BridgeError('Gruppo associato non più accessibile: salva nuovamente il routing.')
            route['group_name'] = names[str(route['groupid'])]
        hosts = self.zabbix_api(routing, 'host.get', {'hostids': [hostid], 'output': ['hostid'],
                                                     'selectHostGroups': ['groupid', 'name']})
        if len(hosts) != 1:
            raise BridgeError('Host non accessibile: nessun invio.')
        return hosts[0]['hostgroups']

    def configure_routing(self, data):
        if (not isinstance(data.get('routes'), list) or not isinstance(data.get('choices'), dict)
                or not re.fullmatch(r'[a-f0-9]{64}', data.get('api_token', ''))
                or not re.fullmatch(r'http://127\.0\.0\.1(?::[0-9]+)?/[A-Za-z0-9/_-]*api_jsonrpc\.php', data.get('api_url', ''))):
            raise BridgeError('Configurazione routing non valida.')
        with self.operations, self.lock:
            known = self.destinations()
            for route in data['routes']:
                if self.destination_key(route['destination']) not in known:
                    raise BridgeError('Destinazione non registrata.')
            self.state['routing'] = {key: data[key] for key in ('routes', 'choices', 'api_token', 'api_url', 'revision')}
            self.state['routing']['ack_enabled'] = data.get('ack_enabled') is True
            self.state['routing']['exclusions_enabled'] = data.get('exclusions_enabled') is True
            self.state['routing']['recovery_reply'] = data.get('recovery_reply') is True
            self.save()
        return {'message': 'Routing sincronizzato.'}

    def notify(self, data):
        kind = data.get('kind')
        if kind not in ('problem', 'recovery', 'transport') or str(data.get('event_value')) != ('0' if kind == 'recovery' else '1'):
            raise BridgeError('Tipo o valore evento PROBLEM/RECOVERY non valido.')
        for field in ('eventid', 'hostid', 'bot_id'):
            if not re.fullmatch(r'[1-9][0-9]{0,19}', str(data.get(field, ''))):
                raise BridgeError('Identificativi evento, host o bot non validi.')
        if not re.fullmatch(r'-[1-9][0-9]{0,19}', str(data.get('chat_id', ''))):
            raise BridgeError('Destinazione del Webhook non valida.')
        thread = str(data.get('message_thread_id', ''))
        if thread and not re.fullmatch(r'[1-9][0-9]{0,19}', thread):
            raise BridgeError('Topic del Webhook non valido.')
        severity = str(data.get('severity', ''))
        if severity not in ('0', '1', '2', '3', '4', '5'):
            raise BridgeError('Severità numerica non valida.')
        for field, limit in [('host', 255), ('problem', 2048), ('occurred_at', 80)]:
            if not isinstance(data.get(field), str) or not 0 < len(data[field]) <= limit:
                raise BridgeError('Contenuto evento incompleto o troppo lungo.')
        for field, limit in [('severity_name', 255), ('duration', 80)]:
            if field in data and (not isinstance(data[field], str) or len(data[field]) > limit):
                raise BridgeError('Nome della severità o durata non validi.')
        if kind == 'recovery':
            if not re.fullmatch(r'[1-9][0-9]{0,19}', str(data.get('recovery_eventid', ''))):
                raise BridgeError('Identificativo RECOVERY non valido.')
            if not isinstance(data.get('recovered_at'), str) or not 0 < len(data['recovered_at']) <= 80:
                raise BridgeError('Data/ora RECOVERY non valida.')
        receipt_id = kind + ':' + str(data['eventid'])
        with self.operations:
            with self.lock:
                current = copy.deepcopy(self.state)
            if kind == 'recovery':
                return self.recover(data, current)
            with self.receipts() as db:
                previous = db.execute('SELECT message_id,status FROM receipts WHERE id=?', (receipt_id,)).fetchone()
                if previous:
                    if previous[1] == 'sent':
                        return {'message_id': previous[0], 'duplicate': True}
                    raise BridgeError('Evento già tentato senza conferma: controlla Telegram e la diagnostica; nessun reinvio automatico.')
            if str(current.get('bot', {}).get('id')) != str(data['bot_id']):
                raise BridgeError('Il bot è cambiato: salva nuovamente la configurazione notifiche.')
            if kind == 'problem' and data.get('routing_revision') and not current.get('routing'):
                raise BridgeError('Routing non configurato: nessun invio.')
            if kind == 'problem' and current.get('routing'):
                routing = current['routing']
                if data.get('routing_revision') != routing['revision']:
                    raise BridgeError('Routing non sincronizzato: salva nuovamente le destinazioni.')
                destination = self.resolve(self.host_groups(routing, str(data['hostid']), str(data['eventid'])),
                                           routing['routes'], routing['choices'], str(data['hostid']))
                if destination is None:
                    return {'skipped': True, 'reason': 'Host senza associazioni.'}
                data = dict(data, chat_id=str(destination['chat_id']),
                            message_thread_id=str(destination.get('message_thread_id') or ''))
                thread = data['message_thread_id']
            else:
                destination = current.get('destination', {})
            if (str(destination.get('chat_id', '')) != str(data['chat_id'])
                    or str(destination.get('message_thread_id') or '') != thread):
                raise BridgeError('La destinazione è cambiata: salva nuovamente la configurazione notifiche.')
            ack_key = secrets.token_hex(16) if kind == 'problem' and current.get('routing', {}).get('ack_enabled') else None
            with self.receipts() as db:
                db.execute('INSERT INTO receipts '
                           '(id,kind,eventid,host,chat_id,thread_id,status,detail,updated_at,hostid,bot_id,payload,ack_key) '
                           'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           (receipt_id, kind, str(data['eventid']), data['host'], str(data['chat_id']),
                            thread, 'sending', 'Invio in corso; in caso di interruzione verificare Telegram.', int(time.time()),
                            str(data['hostid']), str(data['bot_id']), json.dumps({
                                key: data[key] for key in ('kind', 'eventid', 'hostid', 'host', 'problem', 'severity',
                                                         'severity_name', 'occurred_at') if key in data}), ack_key))
            rich = self.event_message(data)
            params = {'chat_id': int(data['chat_id']), 'rich_message': rich}
            if ack_key:
                params['reply_markup'] = self.incident_keyboard(ack_key)
                if current.get('routing', {}).get('exclusions_enabled'):
                    params['reply_markup']['inline_keyboard'].append([
                        {'text': 'Escludi questo problema', 'callback_data': 'exc:' + ack_key}])
            if thread:
                params['message_thread_id'] = int(thread)
            try:
                message = self.api(current['token'], 'sendRichMessage', params)
                if not isinstance(message, dict) or not message.get('message_id') or not message.get('rich_message'):
                    raise BridgeError('Telegram non ha confermato il Rich Message. Controlla la chat.')
            except BridgeError as error:
                with self.receipts() as db:
                    db.execute('UPDATE receipts SET status=?, detail=?, updated_at=? WHERE id=?',
                               ('unconfirmed', str(error), int(time.time()), receipt_id))
                raise
            with self.receipts() as db:
                db.execute('UPDATE receipts SET status=?, message_id=?, detail=?, updated_at=? WHERE id=?',
                           ('sent', message['message_id'], 'Rich Message confermato da Telegram.', int(time.time()), receipt_id))
            return {'message_id': message['message_id'], 'duplicate': False}

    @staticmethod
    def message_time(value, same_day_as=''):
        for date_format in ('%Y.%m.%d %H:%M:%S', '%Y-%m-%d %H:%M:%S'):
            try:
                date = datetime.strptime(value, date_format)
                if same_day_as[:10].replace('.', '-') == date.strftime('%Y-%m-%d'):
                    return date.strftime('%H:%M')
                return date.strftime('%d/%m | %H:%M')
            except ValueError:
                continue
        return value

    @staticmethod
    def event_message(data, recovery=None, ack_label='', snooze_label='', reminder=False, control_label=''):
        if data['kind'] == 'transport':
            return Bridge.test_message(transport=True)
        leds = ['⚪', '🔵', '🟡', '🟠', '🔴', '🔴']
        severity = int(data['severity'])
        host = data['host']
        if len(host) > 32:
            host = host[:10].rstrip('- ') + '-…-' + host[-10:].lstrip('- ')
        led = '🟢' if recovery else leds[severity]
        content = '<h3>' + led + ' ' + ('RISOLTO' if recovery else html.escape(host)) + '</h3>'
        if not recovery and data['kind'] == 'update':
            content += '<p><b>AGGIORNAMENTO</b></p>'
        if reminder and not recovery:
            content += '<p><b>PROMEMORIA</b> · Problema ancora aperto in Zabbix</p>'
        content += '<blockquote><p>' + html.escape(data['problem']) + '</p></blockquote>'
        if ack_label:
            content += '<p><b>Riconosciuto in Zabbix</b>' + (' · ' + html.escape(ack_label) if ack_label != 'Zabbix' else '') + '</p>'
        if snooze_label and not recovery:
            content += '<p>' + html.escape(snooze_label) + '</p>'
        if control_label:
            content += '<p>' + html.escape(control_label) + '</p>'
        started = Bridge.message_time(data['occurred_at'])
        if recovery:
            content += '<footer>' + html.escape(started) + ' → ' + html.escape(
                Bridge.message_time(recovery['recovered_at'], data['occurred_at']))
            duration = recovery.get('duration', '')
            if duration and duration not in ('{EVENT.DURATION}', '*UNKNOWN*'):
                if re.fullmatch(r'(?:[0-9]+[wdhms]\s*)+', duration):
                    units = {'w': 'sett', 'd': 'g', 'h': 'h', 'm': 'min', 's': 's'}
                    duration = ' '.join(str(int(value)) + ' ' + units[unit]
                                        for value, unit in re.findall(r'([0-9]+)([wdhms])', duration))
                content += '<br>Durata | ' + html.escape(duration)
        else:
            content += '<footer>Inizio | ' + html.escape(started)
        return {'html': content + '</footer>', 'skip_entity_detection': True}

    @staticmethod
    def test_message(revision=0, transport=False):
        purpose = 'Verifica Media Type → bridge → Telegram' if transport else 'Verifica del collegamento Telegram'
        content = '<h3>TEST TRASPORTO</h3><blockquote><p>' + purpose + '</p></blockquote>'
        if revision:
            content += f'<footer>Revisione | {revision}</footer>'
        return {'html': content, 'skip_entity_detection': True}

    @staticmethod
    def ack_keyboard(key=''):
        return {'inline_keyboard': [[{'text': 'Riconosci', 'callback_data': 'ack:' + key}]] if key else []}

    @staticmethod
    def incident_keyboard(key, acknowledged=False):
        rows = [] if acknowledged else Bridge.ack_keyboard(key)['inline_keyboard']
        for options in [[('30 min', '30'), ('2 ore', '120')], [('8 ore', '480'), ('24 ore', '1440')],
                        [('Durata personalizzata', 'custom')]]:
            rows.append([{'text': 'Sospendi ' + label if value != 'custom' else label,
                          'callback_data': 'snz:' + key + ':' + value} for label, value in options])
        return {'inline_keyboard': rows}

    def audit_result(self, callback_id, status, detail):
        with self.receipts() as db:
            db.execute('UPDATE audit SET status=?,detail=?,updated_at=? WHERE callback_id=?',
                       (status, detail, int(time.time()), callback_id))

    def ack_event(self, routing, original):
        events = self.zabbix_api(routing, 'event.get', {
            'eventids': [original['eventid']], 'source': 0, 'object': 0, 'value': 1,
            'output': ['eventid', 'objectid', 'acknowledged', 'r_eventid'], 'selectHosts': ['hostid'],
            'selectAcknowledges': ['acknowledgeid', 'action', 'message']})
        if (len(events) != 1 or str(events[0].get('eventid')) != original['eventid']
                or [str(host['hostid']) for host in events[0].get('hosts', [])] != [original['hostid']]):
            raise BridgeError('Evento non accessibile o non corrispondente al messaggio. Nessun ACK.')
        event = events[0]
        if str(event.get('acknowledged')) not in ('0', '1') or 'r_eventid' not in event:
            raise BridgeError('Stato ACK Zabbix non verificabile.')
        return event

    def authorize_incident(self, query, token, current, original):
        message = query.get('message', {})
        sender = query.get('from', {})
        routing = current.get('routing', {})
        if (token != current.get('token') or not routing.get('ack_enabled') or not original
                or original['kind'] != 'problem' or original['status'] != 'sent' or not original['payload']
                or original['bot_id'] != str(current.get('bot', {}).get('id'))
                or message.get('date', 0) == 0 or message.get('from', {}).get('id') != current['bot']['id']
                or message.get('chat', {}).get('type') not in ('group', 'supergroup')
                or str(message.get('chat', {}).get('id')) != original['chat_id']
                or str(message.get('message_thread_id') or '') != original['thread_id']
                or message.get('message_id') != original['message_id']
                or query.get('inline_message_id') or sender.get('is_bot')
                or not re.fullmatch(r'[1-9][0-9]{0,19}', str(sender.get('id', '')))):
            raise BridgeError('Callback non autorizzata: usa il messaggio originale nel gruppo/topic associato.')
        self.permissions(token, int(original['chat_id']), current['bot']['id'], require_admin=True)
        member = self.api(token, 'getChatMember', {'chat_id': int(original['chat_id']), 'user_id': sender['id']})
        if (member.get('status') not in ('creator', 'administrator', 'member')
                and not (member.get('status') == 'restricted' and member.get('is_member') is True)):
            raise BridgeError('Non sei un membro attuale del gruppo. Operazione rifiutata.')
        groups = self.host_groups(routing, original['hostid'], original['eventid'])
        destination = self.resolve(groups, routing['routes'], routing['choices'], original['hostid'])
        if not destination or self.destination_key(destination) != original['chat_id'] + ':' + original['thread_id']:
            raise BridgeError('Destinazione non più autorizzata per questo host. Operazione rifiutata.')
        return self.ack_event(routing, original)

    def acknowledge(self, query, token, current, original, previous):
        routing = current.get('routing', {})
        sender = query.get('from', {})
        event = self.authorize_incident(query, token, current, original)
        if str(event['r_eventid']) != '0':
            self.audit_result(query['id'], 'resolved', 'Problema già risolto in Zabbix; nessun ACK eseguito.')
            return 'Problema già risolto in Zabbix. Nessun ACK eseguito.'
        if str(event['acknowledged']) == '0':
            with self.receipts() as db:
                pending = db.execute("SELECT comment FROM audit WHERE eventid=? AND status IN ('submitting','uncertain')",
                                     (original['eventid'],)).fetchall()
            known_comments = {ack['message'] for ack in event.get('acknowledges', [])}
            if previous or any(row[0] not in known_comments for row in pending):
                raise BridgeError('ACK già tentato: esito non confermato o stato successivamente modificato. Verifica evento e audit; nessun reinvio automatico.')
            actor = self.actor_name(sender)
            comment = ('Zabbix Talk — ACK da Telegram: ' + actor + '. Chat ' + original['chat_id']
                       + '; topic ' + (original['thread_id'] or 'Generale') + '. Operazione ' + query['id'] + '.')
            with self.receipts() as db:
                db.execute('UPDATE audit SET comment=? WHERE callback_id=?', (comment, query['id']))
            self.audit_result(query['id'], 'submitting', 'Richiesta ACK nativa in corso; verificare Zabbix in caso di interruzione.')
            try:
                result = self.zabbix_api(routing, 'event.acknowledge', {
                    'eventids': [original['eventid']], 'action': 6, 'message': comment})
                if [str(eventid) for eventid in result.get('eventids', [])] != [original['eventid']]:
                    raise BridgeError('Risultato ACK inatteso: verifica Zabbix prima di riprovare.', uncertain=True)
            except BridgeError as error:
                self.audit_result(query['id'], 'uncertain' if error.uncertain else 'failed', str(error))
                raise
            self.audit_result(query['id'], 'confirmed', 'Richiesta ACK confermata dall’API Zabbix; lettura dello stato corrente in corso.')
            event = self.ack_event(routing, original)
        acknowledged = str(event['acknowledged']) == '1'
        if not acknowledged:
            raise BridgeError('Zabbix non conferma lo stato riconosciuto. Verifica l’evento; nessun successo dichiarato.')
        self.audit_result(query['id'], 'confirmed', 'ACK nativo verificato in Zabbix; aggiornamento Telegram in corso.')
        if str(event['r_eventid']) != '0':
            return 'ACK verificato in Zabbix. Il problema risulta ora risolto.'
        try:
            self.edit_incident(token, original, event)
        except BridgeError as error:
            if 'message is not modified' not in str(error):
                self.audit_result(query['id'], 'telegram_failed', 'ACK verificato in Zabbix; messaggio non aggiornato. ' + str(error))
                return 'ACK verificato in Zabbix; messaggio Telegram non aggiornato. Consulta l’audit.'
        self.audit_result(query['id'], 'confirmed', 'ACK verificato in Zabbix e messaggio Telegram aggiornato.')
        return 'Evento riconosciuto in Zabbix. Messaggio aggiornato.'

    def read_trigger(self, routing, triggerid, hostid):
        if not routing.get('api_url') or not routing.get('api_token'):
            raise BridgeError('Routing non disponibile: salva nuovamente le destinazioni.')
        if not re.fullmatch(r'[1-9][0-9]{0,19}', str(triggerid)):
            raise BridgeError('Identità del trigger non verificabile.')
        triggers = self.zabbix_api(routing, 'trigger.get', {
            'triggerids': [triggerid], 'editable': True, 'templated': False,
            'output': ['triggerid', 'description', 'expression', 'recovery_expression', 'templateid', 'flags', 'status'],
            'selectHosts': ['hostid', 'name', 'status'], 'selectItems': ['itemid', 'hostid', 'flags'],
            'selectDiscoveryData': ['parent_triggerid', 'status', 'disable_source'],
            'selectDiscoveryRule': ['itemid', 'hostid']})
        if len(triggers) != 1:
            raise BridgeError('Trigger non modificabile o non accessibile. Verifica i permessi e salva le destinazioni.')
        trigger = triggers[0]
        hosts, items = trigger.get('hosts', []), trigger.get('items', [])
        if (str(trigger.get('triggerid')) != str(triggerid) or len(hosts) != 1
                or str(hosts[0]['hostid']) != hostid or str(hosts[0]['status']) not in ('0', '1')
                or str(trigger.get('flags')) not in ('0', '4') or str(trigger.get('status')) not in ('0', '1')
                or not items or any(str(item['hostid']) != hostid or str(item['flags']) not in ('0', '4') for item in items)):
            raise BridgeError('Scope non sicuro: serve un singolo trigger concreto su un solo host, senza template o prototipi.')
        discovery, rule = trigger.get('discoveryData') or {}, trigger.get('discoveryRule') or {}
        if str(trigger['flags']) == '4' and (
                not re.fullmatch(r'[1-9][0-9]*', str(discovery.get('parent_triggerid', '')))
                or str(discovery.get('status')) != '0' or str(discovery.get('disable_source')) not in ('0', '1')
                or not rule.get('itemid') or str(rule.get('hostid')) != hostid):
            raise BridgeError('Trigger LLD non più scoperto o identità della discovery non verificabile. Nessuna modifica.')
        return {**{key: str(trigger[key]) for key in
                   ('triggerid', 'description', 'expression', 'recovery_expression', 'templateid', 'flags', 'status')},
                'hostid': hostid, 'host': hosts[0]['name'],
                'itemids': sorted(str(item['itemid']) for item in items),
                'parent_triggerid': str(discovery.get('parent_triggerid', '')),
                'discovery_ruleid': str(rule.get('itemid', '')),
                'disable_source': str(discovery.get('disable_source', ''))}

    @staticmethod
    def trigger_identity(snapshot):
        return {key: value for key, value in snapshot.items() if key not in ('status', 'disable_source')}

    def exclusion_row(self, triggerid):
        with self.receipts() as db:
            db.row_factory = sqlite3.Row
            return db.execute('SELECT * FROM exclusions WHERE triggerid=?', (triggerid,)).fetchone()

    def control_for_incident(self, current, original, event):
        if not current.get('routing', {}).get('exclusions_enabled'):
            raise BridgeError('Salva nuovamente le destinazioni per abilitare esclusione e riattivazione.')
        return self.read_trigger(current['routing'], str(event.get('objectid', '')), original['hostid'])

    def recovery_payload(self, original, event):
        if str(event['r_eventid']) == '0':
            return None
        with self.receipts() as db:
            row = db.execute("SELECT payload FROM receipts WHERE id=? AND status='sent' AND recovery_eventid=?",
                             ('recovery:' + original['eventid'], str(event['r_eventid']))).fetchone()
        if not row or not row[0]:
            raise BridgeError('RECOVERY non ancora disponibile nel messaggio. Riattiva da Controlli esclusi nella UI Zabbix Talk.')
        return json.loads(row[0])

    def check_control_change(self, snapshot, enabling):
        if snapshot['status'] != ('1' if enabling else '0'):
            raise BridgeError('Il trigger è già attivo.' if enabling else 'Il trigger è già disabilitato: non viene adottato come esclusione Zabbix Talk.')
        row = self.exclusion_row(snapshot['triggerid'])
        if enabling and (not row or row['status'] not in ('disabled', 'submitting', 'uncertain')
                or self.trigger_identity(json.loads(row['snapshot'])) != self.trigger_identity(snapshot)):
            raise BridgeError('Esclusione gestita assente o trigger modificato esternamente. Verifica la configurazione Zabbix.')
        if enabling and snapshot['flags'] == '4' and snapshot['disable_source'] != '0':
            raise BridgeError('Trigger disabilitato dalla discovery LLD: riattivazione automatica non consentita.')
        with self.receipts() as db:
            pending = db.execute("SELECT 1 FROM audit WHERE triggerid=? AND operation IN ('EXCLUDE','ENABLE') "
                                 "AND status IN ('submitting','uncertain')", (snapshot['triggerid'],)).fetchone()
        if pending:
            raise BridgeError('Operazione precedente non confermata. Verifica trigger e audit in Zabbix prima di intervenire; nessun reinvio automatico.')

    def change_control(self, current, original, snapshot, enabling, operation_id, actor, telegram_userid='', reason=''):
        self.check_control_change(snapshot, enabling)
        now = int(time.time())
        target = '0' if enabling else '1'
        with self.receipts() as db:
            db.execute('UPDATE audit SET triggerid=?,hostid=?,before_state=?,reason=? WHERE callback_id=?',
                       (snapshot['triggerid'], snapshot['hostid'], json.dumps(snapshot), reason, operation_id))
            if not enabling:
                db.execute('INSERT INTO exclusions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) '
                           'ON CONFLICT(triggerid) DO UPDATE SET eventid=excluded.eventid,host=excluded.host,'
                           'description=excluded.description,actor=excluded.actor,telegram_userid=excluded.telegram_userid,'
                           'chat_id=excluded.chat_id,thread_id=excluded.thread_id,message_id=excluded.message_id,'
                           'created_at=excluded.created_at,updated_at=excluded.updated_at,status=excluded.status,'
                           'snapshot=excluded.snapshot,reason=excluded.reason,detail=excluded.detail',
                           (snapshot['triggerid'], snapshot['hostid'], original['eventid'], snapshot['host'], snapshot['description'],
                            actor, telegram_userid, original['chat_id'], original['thread_id'], original['message_id'],
                            now, now, 'submitting', json.dumps(snapshot), reason, 'Esclusione in corso: verificare Zabbix.'))
        self.audit_result(operation_id, 'submitting', 'Cambio di stato del singolo trigger in corso.')
        try:
            result = self.zabbix_api(current['routing'], 'trigger.update', {'triggerid': snapshot['triggerid'], 'status': int(target)})
            if [str(value) for value in result.get('triggerids', [])] != [snapshot['triggerid']]:
                raise BridgeError('Risultato trigger.update inatteso. Verifica Zabbix.', uncertain=True)
            after = self.read_trigger(current['routing'], snapshot['triggerid'], snapshot['hostid'])
            with self.receipts() as db:
                db.execute('UPDATE audit SET after_state=? WHERE callback_id=?', (json.dumps(after), operation_id))
            if (after['status'] != target or self.trigger_identity(after) != self.trigger_identity(snapshot)
                    or (not enabling and after['flags'] == '4' and after['disable_source'] != '0')):
                raise BridgeError('Stato o identità del trigger non confermati dopo la modifica. Verifica Zabbix.', uncertain=True)
        except BridgeError as error:
            # A read failure after an accepted write is uncertain, even if the read itself is harmless.
            uncertain = error.uncertain or 'result' in locals()
            self.audit_result(operation_id, 'uncertain' if uncertain else 'failed', str(error))
            with self.receipts() as db:
                db.execute('UPDATE exclusions SET status=?,detail=?,updated_at=? WHERE triggerid=?',
                           ('uncertain' if uncertain else ('disabled' if enabling else 'failed'), str(error), now, snapshot['triggerid']))
            raise
        message = 'Controllo riattivato in Zabbix.' if enabling else 'Controllo escluso in Zabbix. Gli altri controlli restano attivi.'
        with self.receipts() as db:
            db.execute('UPDATE exclusions SET status=?,detail=?,updated_at=? WHERE triggerid=?',
                       ('enabled' if enabling else 'disabled', message, now, snapshot['triggerid']))
        self.audit_result(operation_id, 'confirmed', message)
        return message

    @staticmethod
    def control_confirmation(snapshot, enabling, key, nonce, reason=''):
        title = 'Riattivare questo controllo?' if enabling else 'Escludere questo controllo?'
        effect = ('Zabbix tornerà a valutare il controllo.' if enabling else
                  'Il controllo sarà disattivato in Zabbix, per tutti i canali. Gli altri controlli restano attivi.')
        content = ('<h3>' + title + '</h3><p><b>' + html.escape(snapshot['host'])
                   + '</b></p><blockquote><p>' + html.escape(snapshot['description']) + '</p></blockquote><p>' + effect + '</p>')
        if reason:
            content += '<p><b>Motivo:</b> ' + html.escape(reason) + '</p>'
        rows = [[{'text': 'Riattiva controllo' if enabling else 'Escludi controllo',
                  'callback_data': ('ena:' if enabling else 'exc:') + key + ':' + nonce},
                 {'text': 'Annulla', 'callback_data': 'can:' + key + ':' + nonce}]]
        if not enabling:
            rows.append([{'text': 'Aggiungi un motivo (facoltativo)', 'callback_data': 'why:' + key}])
        return {'rich_message': {'html': content, 'skip_entity_detection': True},
                'reply_markup': {'inline_keyboard': rows}}

    def trigger_callback(self, query, token):
        with self.operations:
            with self.lock:
                current = copy.deepcopy(self.state)
            if token != current.get('token') or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', str(query.get('id', ''))):
                return
            match = re.fullmatch(r'(exc|ena|can|why):([a-f0-9]{32})(?::([a-f0-9]{16}))?', query.get('data', ''))
            if not match:
                return
            action, key, confirmation = match.groups()
            sender, message = query.get('from', {}), query.get('message', {})
            operation = 'ENABLE' if action == 'ena' else 'EXCLUDE'
            if not confirmation:
                operation += '_REQUEST'
            if action == 'can':
                operation = 'CANCEL'
            elif action == 'why':
                operation = 'EXCLUDE_REASON'
            show_alert = True
            with self.receipts() as db:
                db.row_factory = sqlite3.Row
                original = db.execute('SELECT * FROM receipts WHERE ack_key=?', (key,)).fetchone()
                previous = db.execute('SELECT status FROM audit WHERE callback_id=?', (query['id'],)).fetchone()
                db.execute('INSERT OR IGNORE INTO audit '
                           '(callback_id,operation,eventid,telegram_userid,actor,chat_id,thread_id,message_id,created_at,updated_at,status,detail,reason) '
                           'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           (query['id'], operation, original['eventid'] if original else '', str(sender.get('id', ''))[:20],
                            self.actor_name(sender), str(message.get('chat', {}).get('id', ''))[:24],
                            str(message.get('message_thread_id') or '')[:20], message.get('message_id'),
                            int(time.time()), int(time.time()), 'checking', 'Verifica autorizzazione in corso.', query.get('_reason', '')))
            try:
                event = self.authorize_incident(query, token, current, original)
                if not previous:
                    with self.receipts() as db:
                        db.execute('UPDATE audit SET triggerid=?,hostid=? WHERE callback_id=?',
                                   (str(event.get('objectid', '')), original['hostid'], query['id']))
                if previous:
                    result = 'Richiesta già elaborata. Controlla lo stato in Zabbix Talk; nessuna modifica ripetuta.'
                elif action == 'why':
                    snapshot = self.control_for_incident(current, original, event)
                    self.check_control_change(snapshot, False)
                    if str(event['r_eventid']) != '0':
                        raise BridgeError('Problema già risolto: nessun controllo escluso.')
                    params = {'chat_id': int(original['chat_id']), 'parse_mode': 'HTML',
                              'text': '<a href="tg://user?id=' + str(sender['id']) + '">' + html.escape(sender.get('first_name') or 'Operatore')
                                      + '</a>, perché vuoi escludere questo controllo?\n'
                                      + html.escape(snapshot['host']) + ' · ' + html.escape(snapshot['description'])
                                      + '\nScrivi il motivo qui sotto (massimo 500 caratteri).',
                              'reply_parameters': {'message_id': original['message_id']},
                              'reply_markup': {'force_reply': True, 'selective': True, 'input_field_placeholder': 'Motivo dell’esclusione'}}
                    if original['thread_id']:
                        params['message_thread_id'] = int(original['thread_id'])
                    prompt = self.api(token, 'sendMessage', params)
                    if not isinstance(prompt, dict) or not prompt.get('message_id'):
                        raise BridgeError('Campo del motivo non aperto: riprova. Nessun controllo modificato.')
                    with self.receipts() as db:
                        db.execute("UPDATE audit SET prompt_message_id=?,expires_at=?,triggerid=?,hostid=?,before_state=? WHERE callback_id=?",
                                   (prompt['message_id'], int(time.time()) + 300, snapshot['triggerid'], snapshot['hostid'], json.dumps(snapshot), query['id']))
                        db.execute("UPDATE audit SET status='cancelled' WHERE eventid=? AND telegram_userid=? AND status IN ('awaiting_confirmation','awaiting_reason')",
                                   (original['eventid'], str(sender['id'])))
                    self.audit_result(query['id'], 'awaiting_reason', 'Campo del motivo aperto per l’operatore; nessuna modifica Zabbix.')
                    result = 'Scrivi il motivo nel campo di risposta aperto da Telegram.'
                    show_alert = False
                elif action == 'can':
                    with self.receipts() as db:
                        db.execute("UPDATE audit SET status='cancelled' WHERE confirmation_key=? AND telegram_userid=? AND status='awaiting_confirmation'",
                                   (confirmation, str(sender['id'])))
                    self.edit_incident(token, original, event)
                    self.audit_result(query['id'], 'cancelled', 'Conferma annullata; nessuna modifica Zabbix.')
                    result = 'Operazione annullata.'
                else:
                    snapshot = self.control_for_incident(current, original, event)
                    if action == 'exc' and str(event['r_eventid']) != '0':
                        raise BridgeError('Problema già risolto: nessun trigger escluso.')
                    self.check_control_change(snapshot, action == 'ena')
                    if not confirmation:
                        nonce = secrets.token_hex(8)
                        with self.receipts() as db:
                            db.execute('UPDATE audit SET triggerid=?,hostid=?,before_state=?,confirmation_key=?,expires_at=?,status=? WHERE callback_id=?',
                                       (snapshot['triggerid'], snapshot['hostid'], json.dumps(snapshot), nonce,
                                        int(time.time()) + 300, 'awaiting_confirmation', query['id']))
                        message = self.api(token, 'editMessageText', {'chat_id': int(original['chat_id']), 'message_id': original['message_id'],
                            **self.control_confirmation(snapshot, action == 'ena', key, nonce, query.get('_reason', ''))})
                        if not isinstance(message, dict) or message.get('message_id') != original['message_id'] or not message.get('rich_message'):
                            raise BridgeError('Conferma non visualizzata: nessun controllo modificato. Riprova dal messaggio originale.')
                        self.audit_result(query['id'], 'awaiting_confirmation', 'Conferma richiesta; nessuna modifica Zabbix ancora eseguita.')
                        result = 'Controlla host e controllo nel messaggio, poi conferma.'
                        show_alert = False
                    else:
                        with self.receipts() as db:
                            db.row_factory = sqlite3.Row
                            pending = db.execute('SELECT * FROM audit WHERE confirmation_key=?', (confirmation,)).fetchone()
                            if (not pending or pending['status'] != 'awaiting_confirmation' or pending['expires_at'] < time.time()
                                    or pending['telegram_userid'] != str(sender['id']) or pending['eventid'] != original['eventid']
                                    or pending['operation'] != operation + '_REQUEST' or json.loads(pending['before_state']) != snapshot):
                                raise BridgeError('Conferma scaduta, di un altro membro o stato modificato. Richiedi una nuova conferma.')
                            db.execute("UPDATE audit SET status='consumed' WHERE callback_id=?", (pending['callback_id'],))
                        result = self.change_control(current, original, snapshot, action == 'ena', query['id'],
                                                     self.actor_name(sender), str(sender['id']), pending['reason'] or '')
                        try:
                            self.edit_incident(token, original, event)
                        except BridgeError as error:
                            self.audit_result(query['id'], 'telegram_failed', result + ' Messaggio non aggiornato. ' + str(error))
                            result += ' Messaggio non aggiornato: consulta Controlli esclusi.'
            except BridgeError as error:
                with self.receipts() as db:
                    status = db.execute('SELECT status FROM audit WHERE callback_id=?', (query['id'],)).fetchone()[0]
                if status in ('checking', 'awaiting_confirmation') and not previous:
                    self.audit_result(query['id'], 'denied', str(error))
                result = str(error)
            if not query.get('_command'):
                try:
                    self.api(token, 'answerCallbackQuery', {'callback_query_id': query['id'], 'text': result[:200], 'show_alert': show_alert})
                except BridgeError:
                    pass
            return result

    def excluded_controls(self):
        with self.lock:
            routing = copy.deepcopy(self.state.get('routing', {}))
        with self.receipts() as db:
            db.row_factory = sqlite3.Row
            rows = [dict(row) for row in db.execute("SELECT * FROM exclusions WHERE status NOT IN ('enabled','failed') ORDER BY created_at DESC")]
        for row in rows:
            row['can_enable'] = False
            try:
                snapshot = self.read_trigger(routing, row['triggerid'], row['hostid'])
                row['current_status'] = snapshot['status']
                self.check_control_change(snapshot, True)
                row['can_enable'] = True
            except BridgeError as error:
                row['detail'] = str(error)
            row.pop('snapshot')
        return {'exclusions': rows, 'enabled': routing.get('exclusions_enabled', False)}

    def enable_control(self, triggerid, actor):
        with self.operations:
            with self.lock:
                current = copy.deepcopy(self.state)
            row = self.exclusion_row(triggerid)
            if not row or not current.get('routing', {}).get('exclusions_enabled') or not isinstance(actor, str) or not actor.startswith('Zabbix: '):
                raise BridgeError('Riattivazione non autorizzata o esclusione assente.')
            operation_id = 'ui-' + secrets.token_hex(16)
            with self.receipts() as db:
                db.execute('INSERT INTO audit '
                           '(callback_id,operation,eventid,actor,chat_id,thread_id,message_id,created_at,updated_at,status,detail,triggerid,hostid) '
                           'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           (operation_id, 'ENABLE', row['eventid'], actor[:220], row['chat_id'], row['thread_id'], row['message_id'],
                            int(time.time()), int(time.time()), 'checking', 'Riattivazione richiesta dal frontend.', triggerid, row['hostid']))
            try:
                snapshot = self.read_trigger(current['routing'], triggerid, row['hostid'])
                result = self.change_control(current, row, snapshot, True, operation_id, actor)
            except BridgeError as error:
                with self.receipts() as db:
                    status = db.execute('SELECT status FROM audit WHERE callback_id=?', (operation_id,)).fetchone()[0]
                if status == 'checking':
                    self.audit_result(operation_id, 'denied', str(error))
                raise
            with self.receipts() as db:
                db.row_factory = sqlite3.Row
                original = db.execute('SELECT * FROM receipts WHERE id=?', ('problem:' + row['eventid'],)).fetchone()
            if original and original['bot_id'] == str(current.get('bot', {}).get('id')):
                try:
                    self.edit_incident(current['token'], original, self.ack_event(current['routing'], original))
                except BridgeError as error:
                    self.audit_result(operation_id, 'telegram_failed', result + ' Messaggio non aggiornato. ' + str(error))
                    result += ' Messaggio Telegram non aggiornato; consulta l’audit.'
            return {'message': result}

    def snooze_row(self, original):
        with self.receipts() as db:
            db.row_factory = sqlite3.Row
            return db.execute('SELECT * FROM snoozes WHERE eventid=? AND chat_id=? AND thread_id=?',
                              (original['eventid'], original['chat_id'], original['thread_id'])).fetchone()

    @staticmethod
    def snooze_description(snooze):
        minutes = snooze['duration_minutes']
        duration = []
        if minutes:
            for unit, singular, plural in [(1440, 'giorno', 'giorni'), (60, 'ora', 'ore'), (1, 'minuto', 'minuti')]:
                count, minutes = divmod(minutes, unit)
                if count:
                    duration.append(str(count) + ' ' + (singular if count == 1 else plural))
        deadline = datetime.fromtimestamp(snooze['until_at'], timezone.utc).strftime('%d/%m/%Y %H:%M UTC')
        return 'Snooze' + (' di ' + ' e '.join(duration) if duration else ' attivo') + ' · fino al ' + deadline

    def edit_incident(self, token, original, event):
        with self.lock:
            current = copy.deepcopy(self.state)
        control_label = ''
        control_button = None
        if current.get('routing', {}).get('exclusions_enabled'):
            try:
                snapshot = self.control_for_incident(current, original, event)
                row = self.exclusion_row(snapshot['triggerid'])
                if row and row['status'] == 'disabled' and snapshot['status'] == '1':
                    control_label = 'Controllo escluso in Zabbix · ' + re.sub(r' \(Telegram ID [0-9]+\)$', '', row['actor']) + (' · Motivo: ' + row['reason'] if row['reason'] else '')
                    control_button = {'text': 'Riattiva questo controllo', 'callback_data': 'ena:' + original['ack_key']}
                elif snapshot['status'] == '0' and str(event['r_eventid']) == '0':
                    control_button = {'text': 'Escludi questo problema', 'callback_data': 'exc:' + original['ack_key']}
            except BridgeError:
                control_label = 'Stato del controllo non verificabile: consulta Controlli esclusi in Zabbix Talk.'
        keyboard = self.incident_keyboard(original['ack_key'], str(event['acknowledged']) == '1') if str(event['r_eventid']) == '0' else self.ack_keyboard()
        if control_button:
            keyboard['inline_keyboard'].append([control_button])
        if str(event['r_eventid']) != '0':
            try:
                recovery = self.recovery_payload(original, event)
            except BridgeError:
                self.api(token, 'editMessageReplyMarkup', {'chat_id': int(original['chat_id']),
                    'message_id': original['message_id'], 'reply_markup': keyboard})
                return
            self.api(token, 'editMessageText', {'chat_id': int(original['chat_id']), 'message_id': original['message_id'],
                'rich_message': self.event_message(json.loads(original['payload']), recovery, control_label=control_label),
                'reply_markup': keyboard})
            return
        ack_label = ''
        if str(event['acknowledged']) == '1':
            ack_label = 'Zabbix'
            acknowledgements = sorted(event.get('acknowledges', []), key=lambda ack: int(ack['acknowledgeid']), reverse=True)
            latest = next((ack for ack in acknowledgements if int(ack['action']) & 2), None)
            if latest and latest['message']:
                with self.receipts() as db:
                    actor = db.execute("SELECT actor FROM audit WHERE operation='ACK' AND eventid=? AND comment=?",
                                       (original['eventid'], latest['message'])).fetchone()
                if actor:
                    ack_label = actor[0]
        snooze = self.snooze_row(original)
        label = ''
        if snooze:
            if snooze['status'] == 'active':
                label = self.snooze_description(snooze) + ' · Sospeso in questa destinazione · ' + snooze['actor']
            else:
                label = snooze['detail']
        params = {'chat_id': int(original['chat_id']), 'message_id': original['message_id'],
                  'rich_message': self.event_message(json.loads(original['payload']),
                      ack_label=ack_label, snooze_label=label, control_label=control_label),
                  'reply_markup': keyboard}
        try:
            message = self.api(token, 'editMessageText', params)
            if not isinstance(message, dict) or message.get('message_id') != original['message_id'] or not message.get('rich_message'):
                raise BridgeError('Telegram non ha confermato la modifica.')
        except BridgeError as error:
            if 'message is not modified' not in str(error):
                raise

    def snooze(self, query, token, current, original, previous):
        event = self.authorize_incident(query, token, current, original)
        if str(event['r_eventid']) != '0':
            self.audit_result(query['id'], 'resolved', 'Problema già risolto in Zabbix; nessuno snooze attivato.')
            return 'Problema già risolto in Zabbix.'
        duration = query['data'].split(':')[2]
        if duration == 'custom':
            result = ('Rispondi al messaggio originale con /snooze@' + current['bot']['username']
                      + ' 45m (oppure 3h, 2d). Da 1 minuto a 30 giorni. Solo questo incidente in questa destinazione.')
            self.audit_result(query['id'], 'instructions', 'Mostrate istruzioni per la durata personalizzata.')
            return result
        minutes = int(duration)
        if not 1 <= minutes <= 43200:
            raise BridgeError('Durata non valida: scegli da 1 minuto a 30 giorni.')
        if previous and not self.snooze_row(original):
            raise BridgeError('Richiesta precedente interrotta prima del salvataggio. Premi nuovamente la durata scelta.')
        if not previous:
            until = int(time.time()) + minutes * 60
            sender = query['from']
            with self.receipts() as db:
                db.execute('INSERT INTO snoozes '
                           '(eventid,chat_id,thread_id,telegram_userid,actor,until_at,status,callback_id,reminder_id,next_check,detail,duration_minutes) '
                           'VALUES (?,?,?,?,?,?,?,?,?,?,?,?) '
                           'ON CONFLICT(eventid,chat_id,thread_id) DO UPDATE SET '
                           'telegram_userid=excluded.telegram_userid,actor=excluded.actor,until_at=excluded.until_at,'
                           'status=excluded.status,callback_id=excluded.callback_id,reminder_id=NULL,'
                           'next_check=excluded.next_check,detail=excluded.detail,duration_minutes=excluded.duration_minutes',
                           (original['eventid'], original['chat_id'], original['thread_id'], str(sender['id']),
                            self.actor_name(sender), until, 'active', query['id'], None, until,
                            'Snooze attivo per tutti i membri in questa destinazione.', minutes))
                db.execute('UPDATE audit SET status=?,detail=?,updated_at=? WHERE callback_id=?',
                           ('confirmed', 'Snooze salvato fino al ' + datetime.fromtimestamp(until, timezone.utc).isoformat(),
                            int(time.time()), query['id']))
        try:
            self.edit_incident(token, original, event)
        except BridgeError as error:
            self.audit_result(query['id'], 'telegram_failed', 'Snooze salvato; messaggio non aggiornato. ' + str(error))
            return 'Snooze salvato; messaggio Telegram non aggiornato. Consulta l’audit.'
        return self.snooze_description(self.snooze_row(original)) + '. Condiviso in questa destinazione.'

    @staticmethod
    def actor_name(sender):
        name = ' '.join(str(sender.get(key, '')) for key in ('first_name', 'last_name')).strip()
        if sender.get('username'):
            name += ' (@' + str(sender['username']) + ')'
        name = re.sub(r'[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]', '', name)[:180].strip()
        return (name + ' ' if name else '') + '(Telegram ID ' + str(sender.get('id', 'sconosciuto'))[:20] + ')'

    def callback(self, query, token):
        if isinstance(query.get('data'), str) and query['data'].startswith(('exc:', 'ena:', 'can:', 'why:')):
            return self.trigger_callback(query, token)
        with self.operations:
            with self.lock:
                current = copy.deepcopy(self.state)
            if token != current.get('token'):
                return
            callback_id = query.get('id', '')
            if not isinstance(callback_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', callback_id):
                return
            sender = query.get('from', {})
            message = query.get('message', {})
            key = query.get('data', '')
            match = re.fullmatch(r'(ack|snz):([a-f0-9]{32})(?::(custom|[1-9][0-9]{0,4}))?', key) if isinstance(key, str) else None
            is_snooze = bool(match and match[1] == 'snz' and match[3])
            valid = match and ((match[1] == 'ack' and match[3] is None) or is_snooze)
            with self.receipts() as db:
                db.row_factory = sqlite3.Row
                original = db.execute('SELECT * FROM receipts WHERE ack_key=?',
                                      (match[2] if valid else '',)).fetchone()
                previous = db.execute('SELECT status FROM audit WHERE callback_id=?', (callback_id,)).fetchone()
                db.execute('INSERT OR IGNORE INTO audit '
                           '(callback_id,operation,eventid,telegram_userid,actor,chat_id,thread_id,message_id,created_at,updated_at,status,detail,comment) '
                           'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           (callback_id, 'SNOOZE' if is_snooze else 'ACK', original['eventid'] if original else '', str(sender.get('id', ''))[:20],
                            self.actor_name(sender), str(message.get('chat', {}).get('id', ''))[:24],
                            str(message.get('message_thread_id') or '')[:20], message.get('message_id'),
                            int(time.time()), int(time.time()), 'checking', 'Verifica autorizzazione in corso.', ''))
            try:
                result = (self.snooze if is_snooze else self.acknowledge)(query, token, current, original, previous)
            except BridgeError as error:
                with self.receipts() as db:
                    status = db.execute('SELECT status FROM audit WHERE callback_id=?', (callback_id,)).fetchone()[0]
                if status == 'checking' and not previous:
                    self.audit_result(callback_id, 'denied', str(error))
                elif status == 'confirmed' and not previous:
                    self.audit_result(callback_id, 'uncertain', 'Richiesta ACK confermata; stato corrente non verificato. ' + str(error))
                result = str(error)
            if not query.get('_command'):
                try:
                    self.api(token, 'answerCallbackQuery', {'callback_query_id': callback_id, 'text': result[:200], 'show_alert': True})
                except BridgeError:
                    # Callback answers expire; the persisted audit remains available in the frontend.
                    pass
            return result

    def snooze_command(self, message, token):
        text = message.get('text', '')
        match = re.fullmatch(r'/snooze(?:@([A-Za-z0-9_]+))?\s+([1-9][0-9]{0,4})([mhd])', text.strip())
        with self.lock:
            current = copy.deepcopy(self.state)
        if not text.startswith('/snooze') or token != current.get('token'):
            return
        if match and match[1] and match[1].lower() != current['bot']['username'].lower():
            return
        original = message.get('reply_to_message', {})
        # Ordinary supergroup replies can carry a thread ID without belonging to a forum topic.
        thread = str(message.get('message_thread_id') or '') if message.get('is_topic_message') else ''
        original_thread = str(original.get('message_thread_id') or '') if original.get('is_topic_message') else ''
        minutes = int(match[2]) * {'m': 1, 'h': 60, 'd': 1440}[match[3]] if match else 0
        with self.receipts() as db:
            row = db.execute('SELECT ack_key FROM receipts WHERE kind=? AND chat_id=? AND thread_id=? AND message_id=?',
                             ('problem', str(message.get('chat', {}).get('id')), thread,
                              original.get('message_id'))).fetchone()
        if (not row or not row[0] or not 1 <= minutes <= 43200 or message.get('sender_chat')
                or message.get('external_reply') or message.get('chat', {}).get('id') != original.get('chat', {}).get('id')
                or thread != original_thread):
            result = ('Rispondi al PROBLEM originale dal tuo account con /snooze@' + current['bot']['username']
                      + ' 45m (oppure 3h, 2d). Durata: da 1 minuto a 30 giorni.')
        else:
            result = self.callback({'id': 'msg-' + str(message['chat']['id']) + '-' + str(message['message_id']),
                                    'data': 'snz:' + row[0] + ':' + str(minutes), 'from': message.get('from', {}),
                                    'message': dict(original, message_thread_id=original_thread), '_command': True}, token)
        # Command feedback is explicit user interaction, never an incident reminder.
        params = {'chat_id': message['chat']['id'], 'text': result,
                  'reply_parameters': {'message_id': message['message_id']}}
        if thread:
            params['message_thread_id'] = int(thread)
        self.api(token, 'sendMessage', params)

    def exclusion_reason_reply(self, message, token):
        reply = message.get('reply_to_message', {})
        with self.lock:
            current = copy.deepcopy(self.state)
        if not reply or token != current.get('token'):
            return
        with self.receipts() as db:
            db.row_factory = sqlite3.Row
            pending = db.execute("SELECT * FROM audit WHERE operation='EXCLUDE_REASON' AND prompt_message_id=? AND chat_id=?",
                                 (reply.get('message_id'), str(message.get('chat', {}).get('id')))).fetchone()
            if not pending:
                return
            original = db.execute('SELECT * FROM receipts WHERE id=?', ('problem:' + pending['eventid'],)).fetchone()
        sender = message.get('from', {})
        reason = message.get('text', '').strip()
        # Ordinary reply threads are not forum destinations, even when Telegram supplies a thread ID.
        topic = str(message.get('message_thread_id') or '') if message.get('is_topic_message') else ''
        operation_id = 'msg-' + str(message['chat']['id']) + '-' + str(message['message_id'])
        if (message.get('sender_chat') or message.get('external_reply') or sender.get('is_bot')
                or str(sender.get('id')) != pending['telegram_userid']
                or topic != pending['thread_id']
                or reply.get('from', {}).get('id') != current.get('bot', {}).get('id')
                or not original or original['bot_id'] != str(current.get('bot', {}).get('id'))):
            result = 'Il motivo deve essere scritto da chi ha aperto la richiesta, nel gruppo e topic originali.'
        elif pending['status'] != 'awaiting_reason':
            return
        elif pending['expires_at'] < time.time():
            result = 'Richiesta scaduta. Premi di nuovo Aggiungi un motivo.'
        elif not 1 <= len(reason) <= 500:
            result = 'Scrivi un motivo da 1 a 500 caratteri, poi invialo.'
        else:
            with self.receipts() as db:
                db.execute("UPDATE audit SET status='consumed' WHERE callback_id=?", (pending['callback_id'],))
            # The personal reply is bound to our persisted prompt and its original incident.
            context = {'message_id': original['message_id'], 'date': original['updated_at'],
                       'chat': message['chat'], 'message_thread_id': original['thread_id'] or None,
                       'from': {'id': current['bot']['id'], 'is_bot': True}}
            result = self.callback({'id': operation_id, 'data': 'exc:' + original['ack_key'], 'from': sender,
                           'message': context, '_command': True,
                           '_reason': re.sub(r'[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]', ' ', reason)}, token)
            with self.receipts() as db:
                status = db.execute('SELECT status FROM audit WHERE callback_id=?', (operation_id,)).fetchone()
            if status and status[0] == 'awaiting_confirmation':
                return
            params = {'chat_id': message['chat']['id'], 'text': result, 'reply_parameters': {'message_id': message['message_id']}}
            if topic:
                params['message_thread_id'] = int(topic)
            self.api(token, 'sendMessage', params)
            return
        with self.receipts() as db:
            db.execute('INSERT OR IGNORE INTO audit '
                       '(callback_id,operation,eventid,telegram_userid,actor,chat_id,thread_id,message_id,created_at,updated_at,status,detail) '
                       'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                       (operation_id, 'EXCLUDE_REASON_REPLY', pending['eventid'], str(sender.get('id', ''))[:20],
                        self.actor_name(sender), pending['chat_id'], topic,
                        message['message_id'], int(time.time()), int(time.time()), 'denied', result))
        params = {'chat_id': message['chat']['id'], 'text': result, 'reply_parameters': {'message_id': message['message_id']}}
        if topic:
            params['message_thread_id'] = int(topic)
        self.api(token, 'sendMessage', params)

    def expire_snoozes(self):
        with self.operations:
            with self.lock:
                current = copy.deepcopy(self.state)
            now = int(time.time())
            with self.receipts() as db:
                db.row_factory = sqlite3.Row
                due = db.execute("SELECT * FROM snoozes WHERE status='active' AND until_at<=? AND next_check<=? LIMIT 8",
                                 (now, now)).fetchall()
            for snooze in due:
                identity = (snooze['eventid'], snooze['chat_id'], snooze['thread_id'])
                with self.receipts() as db:
                    db.row_factory = sqlite3.Row
                    original = db.execute('SELECT * FROM receipts WHERE id=?', ('problem:' + snooze['eventid'],)).fetchone()
                status, detail, reminder_id = 'active', '', None
                try:
                    if (not original or original['bot_id'] != str(current.get('bot', {}).get('id'))
                            or not current.get('routing', {}).get('ack_enabled')):
                        status, detail = 'cancelled', 'Snooze terminato: bot, routing o messaggio originale non più disponibili.'
                    else:
                        event = self.ack_event(current.get('routing', {}), original)
                        if str(event['r_eventid']) != '0':
                            status, detail = 'resolved', 'Problema risolto in Zabbix: nessun promemoria inviato.'
                        else:
                            routing = current.get('routing', {})
                            destination = self.resolve(self.host_groups(routing, original['hostid'], original['eventid']),
                                                       routing['routes'], routing['choices'], original['hostid'])
                            if not destination or self.destination_key(destination) != snooze['chat_id'] + ':' + snooze['thread_id']:
                                status, detail = 'cancelled', 'Snooze terminato: destinazione non più autorizzata, nessun promemoria.'
                            else:
                                self.permissions(current['token'], int(snooze['chat_id']), current['bot']['id'], require_admin=True)
                                if self.cooldown > time.time():
                                    raise BridgeError('Limite Telegram: verifica del promemoria rinviata.')
                                # Persist before sending: an interrupted response must never cause a second reminder.
                                with self.receipts() as db:
                                    db.execute("UPDATE snoozes SET status='sending',detail=? WHERE eventid=? AND chat_id=? AND thread_id=?",
                                               ('Invio promemoria in corso; verificare Telegram in caso di interruzione.', *identity))
                                params = {'chat_id': int(snooze['chat_id']),
                                          'rich_message': self.event_message(json.loads(original['payload']), reminder=True,
                                              ack_label='Zabbix' if str(event['acknowledged']) == '1' else ''),
                                          'reply_parameters': {'message_id': original['message_id']}}
                                if snooze['thread_id']:
                                    params['message_thread_id'] = int(snooze['thread_id'])
                                status = 'unconfirmed'
                                message = self.api(current['token'], 'sendRichMessage', params)
                                if not isinstance(message, dict) or not message.get('message_id') or not message.get('rich_message'):
                                    raise BridgeError('Telegram non ha confermato il promemoria.')
                                status, reminder_id = 'sent', message['message_id']
                                detail = 'Snooze terminato: un promemoria confermato. Usa il messaggio originale per le operazioni.'
                except BridgeError as error:
                    detail = ('Invio promemoria non confermato; nessun reinvio automatico. ' if status == 'unconfirmed'
                              else 'Verifica scadenza rinviata; nessun promemoria inviato. ') + str(error)
                with self.receipts() as db:
                    db.execute('UPDATE snoozes SET status=?,detail=?,reminder_id=?,next_check=? '
                               'WHERE eventid=? AND chat_id=? AND thread_id=?',
                               (status, detail, reminder_id, now + 60, *identity))
                    db.execute('UPDATE audit SET status=?,detail=?,updated_at=? WHERE callback_id=?',
                               (status, detail, now, snooze['callback_id']))
                if status == 'sent':
                    try:
                        self.edit_incident(current['token'], original, event)
                    except BridgeError as error:
                        self.audit_result(snooze['callback_id'], 'telegram_failed', detail + ' Originale non aggiornato. ' + str(error))

    def recover(self, data, current):
        receipt_id = 'recovery:' + str(data['eventid'])
        with self.receipts() as db:
            db.row_factory = sqlite3.Row
            original = db.execute('SELECT * FROM receipts WHERE id=?', ('problem:' + str(data['eventid']),)).fetchone()
            if not original or original['status'] != 'sent' or not original['payload']:
                raise BridgeError('PROBLEM originale non confermato o precedente al supporto RECOVERY: nessun nuovo messaggio inviato.')
            if (original['hostid'] != str(data['hostid']) or original['bot_id'] != str(data['bot_id'])
                    or original['bot_id'] != str(current.get('bot', {}).get('id'))):
                raise BridgeError('Host o bot diversi dal PROBLEM originale: impossibile aggiornare il messaggio.')
            previous = db.execute('SELECT * FROM receipts WHERE id=?', (receipt_id,)).fetchone()
            if previous:
                if previous['recovery_eventid'] != str(data['recovery_eventid']):
                    raise BridgeError('RECOVERY diverso da quello già associato al PROBLEM.')
                if previous['status'] == 'sent':
                    return {'message_id': original['message_id'], 'recovery_message_id': previous['recovery_message_id'], 'duplicate': True}
                raise BridgeError('RECOVERY già tentato senza conferma completa: controlla Telegram e la diagnostica; nessun reinvio automatico.')
            db.execute('INSERT INTO receipts '
                       '(id,kind,eventid,host,chat_id,thread_id,message_id,status,detail,updated_at,hostid,bot_id,recovery_eventid) '
                       'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (receipt_id, 'recovery', original['eventid'], original['host'], original['chat_id'],
                        original['thread_id'], original['message_id'], 'editing', 'Aggiornamento del PROBLEM in corso.',
                        int(time.time()), original['hostid'], original['bot_id'], str(data['recovery_eventid'])))
        event = json.loads(original['payload'])
        snooze = self.snooze_row(original)
        silenced = bool(snooze and snooze['status'] == 'active' and snooze['until_at'] > time.time())
        with self.receipts() as db:
            db.execute("UPDATE snoozes SET status='resolved',detail=? WHERE eventid=? AND chat_id=? AND thread_id=? AND status='active'",
                       ('Problema risolto: nessun promemoria previsto.', original['eventid'], original['chat_id'], original['thread_id']))
        params = {'chat_id': int(original['chat_id']), 'message_id': original['message_id'],
                  'rich_message': self.event_message(event, data)}
        if original['ack_key']:
            params['reply_markup'] = self.ack_keyboard()
            with self.receipts() as db:
                row = db.execute("SELECT triggerid,actor FROM exclusions WHERE eventid=? AND status='disabled'", (original['eventid'],)).fetchone()
            if row:
                params['rich_message'] = self.event_message(event, data,
                    control_label='Controllo escluso in Zabbix · ' + re.sub(r' \(Telegram ID [0-9]+\)$', '', row[1]))
                params['reply_markup']['inline_keyboard'].append([
                    {'text': 'Riattiva questo controllo', 'callback_data': 'ena:' + original['ack_key']}])
        edited = False
        recovery_message_id = None
        try:
            message = self.api(current['token'], 'editMessageText', params)
            if not isinstance(message, dict) or message.get('message_id') != original['message_id'] or not message.get('rich_message'):
                raise BridgeError('Telegram non ha confermato la modifica del messaggio originale.')
            edited = True
            # Optional (Destinations > Ripristino): editing alone usually raises no Telegram notification.
            if current.get('routing', {}).get('recovery_reply') and int(event['severity']) in (4, 5) and not silenced:
                with self.receipts() as db:
                    db.execute('UPDATE receipts SET status=?,detail=?,updated_at=? WHERE id=?',
                               ('sending', 'Originale aggiornato; invio del messaggio di ripristino in corso.', int(time.time()), receipt_id))
                params = {'chat_id': int(original['chat_id']), 'rich_message': self.event_message(event, data),
                          'reply_parameters': {'message_id': original['message_id']}}
                if original['thread_id']:
                    params['message_thread_id'] = int(original['thread_id'])
                message = self.api(current['token'], 'sendRichMessage', params)
                if not isinstance(message, dict) or not message.get('message_id') or not message.get('rich_message'):
                    raise BridgeError('Telegram non ha confermato il messaggio di ripristino.')
                recovery_message_id = message['message_id']
        except BridgeError as error:
            detail = ('Originale aggiornato; nuovo ripristino non confermato. ' if edited else 'Modifica originale non confermata. ') + str(error)
            with self.receipts() as db:
                db.execute('UPDATE receipts SET status=?,detail=?,updated_at=? WHERE id=?',
                           ('unconfirmed', detail, int(time.time()), receipt_id))
            raise BridgeError(detail, error.retry_after) from None
        with self.receipts() as db:
            db.execute('UPDATE receipts SET status=?,detail=?,updated_at=?,recovery_message_id=?,payload=? WHERE id=?',
                       ('sent', 'Originale risolto; ' + ('nuovo ripristino confermato.' if recovery_message_id else 'nessun nuovo messaggio previsto.'),
                        int(time.time()), recovery_message_id, json.dumps(data), receipt_id))
        return {'message_id': original['message_id'], 'recovery_message_id': recovery_message_id, 'duplicate': False}

    def save(self):
        temporary = self.path.with_suffix('.tmp')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(self.state, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.path)

    def api(self, token, method, params=None):
        remaining = int(self.cooldown - time.time()) + 1
        if remaining > 0:
            raise BridgeError(f'Limite Telegram: riprova tra {remaining} secondi.', remaining)
        try:
            return telegram(token, method, params)
        except BridgeError as error:
            if error.retry_after:
                self.cooldown = time.time() + error.retry_after
            raise

    def status(self):
        with self.lock:
            registration = self.registration
            if registration and registration['expires'] <= time.time():
                self.registration = registration = None
            with self.receipts() as db:
                db.row_factory = sqlite3.Row
                receipts = [dict(row) for row in db.execute(
                    'SELECT kind,eventid,host,chat_id,thread_id,message_id,status,detail,updated_at,recovery_eventid,recovery_message_id '
                    'FROM receipts ORDER BY updated_at DESC, rowid DESC LIMIT 8')]
                audit = [dict(row) for row in db.execute(
                    'SELECT operation,eventid,telegram_userid,actor,chat_id,thread_id,message_id,created_at,updated_at,status,detail,triggerid,hostid,before_state,after_state,reason '
                    'FROM audit ORDER BY updated_at DESC,rowid DESC LIMIT 8')]
                snoozes = [dict(row) for row in db.execute(
                    'SELECT eventid,chat_id,thread_id,actor,until_at,status,reminder_id,detail '
                    "FROM snoozes ORDER BY (status='active') DESC,until_at DESC LIMIT 8")]
            return copy.deepcopy({
                'notifications': receipts,
                'audit': audit,
                'snoozes': snoozes,
                'ack_enabled': self.state.get('routing', {}).get('ack_enabled', False),
                'exclusions_enabled': self.state.get('routing', {}).get('exclusions_enabled', False),
                'bot': self.state.get('bot'),
                'verified_at': self.state.get('verified_at'),
                'polling': self.last_poll > time.time() - 80 and not self.poll_error,
                'poll_error': self.poll_error,
                'registration_error': self.registration_error,
                'registration': registration,
                'destination': self.state.get('destination'),
                'destinations': self.destinations(),
                'routing_revision': self.state.get('routing', {}).get('revision'),
                'test': self.state.get('test'),
                'retry_after': max(0, int(self.cooldown - time.time()) + 1)
            })

    def permissions(self, token, chat_id, bot_id, require_admin=False):
        chat = self.api(token, 'getChat', {'chat_id': chat_id})
        if chat.get('type') not in ('group', 'supergroup'):
            raise BridgeError('Scegli un gruppo o supergruppo Telegram, non una chat privata o un canale.')
        member = self.api(token, 'getChatMember', {'chat_id': chat_id, 'user_id': bot_id})
        status = member.get('status')
        if status in ('creator', 'administrator'):
            return chat
        if require_admin:
            raise BridgeError('Per gli ACK il bot deve essere amministratore del gruppo: serve a verificare tutti i membri con getChatMember.')
        if status == 'restricted':
            allowed = member.get('is_member') and member.get('can_send_messages')
        else:
            allowed = status == 'member' and chat.get('permissions', {}).get('can_send_messages', False)
        if not allowed:
            raise BridgeError('Permesso mancante: il bot deve essere membro del gruppo e poter inviare messaggi (can_send_messages).')
        return chat

    def action(self, operation, token='', destination_key='', topic_name=''):
        with self.operations:
            with self.lock:
                current = copy.deepcopy(self.state)
            if operation == 'connect':
                token = token.strip()
                if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]{20,200}', token):
                    raise BridgeError('Inserisci un token bot Telegram valido.')
                bot = self.api(token, 'getMe')
                webhook = self.api(token, 'getWebhookInfo')
                if webhook.get('url'):
                    raise BridgeError('Il bot usa già un webhook. Rimuovilo prima di collegare il bot dedicato al long polling.')
                with self.lock:
                    if token != self.state.get('token'):
                        self.state = {'token': token, 'offset': 0}
                        self.registration = None
                        self.registration_error = ''
                        self.last_poll = 0
                    self.state['bot'] = {key: bot[key] for key in ('id', 'username', 'first_name') if key in bot}
                    self.state['verified_at'] = int(time.time())
                    self.poll_error = ''
                    self.save()
                return 'Bot verificato con getMe. Long polling avviato.'
            token = current.get('token')
            if not token:
                raise BridgeError('Collega prima il bot Telegram.')
            if operation == 'verify':
                self.api(token, 'getMe')
                if self.api(token, 'getWebhookInfo').get('url'):
                    raise BridgeError('Webhook attivo: il long polling non può ricevere i comandi.')
                destination = current.get('destination')
                if destination:
                    self.permissions(token, destination['chat_id'], current['bot']['id'])
                with self.lock:
                    self.state['verified_at'] = int(time.time())
                    self.save()
                return 'Identità del bot e permessi della destinazione verificati. Invio e modifica si provano con i pulsanti di test.'
            if operation == 'register':
                with self.lock:
                    self.registration = {'code': secrets.token_hex(16), 'expires': int(time.time()) + 600}
                    self.registration_error = ''
                return 'Comando generato: invialo nel gruppo o topic da collegare entro 10 minuti, poi aggiorna lo stato.'
            if operation == 'select':
                with self.lock:
                    destination = self.destinations().get(destination_key)
                    if not destination:
                        raise BridgeError('Scegli una destinazione registrata.')
                    self.state['destination'] = destination
                    self.state.pop('test', None)
                    self.save()
                return 'Destinazione selezionata per le prove.'
            if operation == 'create_topic':
                destination = current.get('destination')
                if not destination or not isinstance(topic_name, str) or not 1 <= len(topic_name.strip()) <= 128:
                    raise BridgeError('Seleziona un gruppo forum e indica un nome topic da 1 a 128 caratteri.')
                chat = self.permissions(token, destination['chat_id'], current['bot']['id'])
                member = self.api(token, 'getChatMember', {'chat_id': destination['chat_id'], 'user_id': current['bot']['id']})
                if not chat.get('is_forum') or member.get('status') not in ('administrator', 'creator') or not member.get('can_manage_topics'):
                    raise BridgeError('Il bot deve essere amministratore di un forum con permesso can_manage_topics.')
                topic = self.api(token, 'createForumTopic', {'chat_id': destination['chat_id'], 'name': topic_name.strip()})
                if not isinstance(topic, dict) or not topic.get('message_thread_id'):
                    raise BridgeError('Creazione topic non confermata. Controlla Telegram prima di riprovare.')
                destination = dict(destination, message_thread_id=topic['message_thread_id'])
                with self.lock:
                    self.state['destinations'] = self.destinations()
                    self.state['destinations'][self.destination_key(destination)] = destination
                    self.state['destination'] = destination
                    self.state.pop('test', None)
                    self.save()
                return 'Topic creato e registrato. Associalo ai gruppi host nella pagina Destinazioni.'
            if operation not in ('send', 'edit'):
                raise BridgeError('Operazione non valida.')
            destination = current.get('destination')
            if not destination:
                raise BridgeError('Collega prima una destinazione Telegram.')
            self.permissions(token, destination['chat_id'], current['bot']['id'])
            test = current.get('test')
            if operation == 'edit' and not test:
                raise BridgeError('Invia prima una notifica di prova.')
            revision = test.get('revision', 0) + 1 if operation == 'edit' else 0
            rich = self.test_message(revision)
            params = {'chat_id': destination['chat_id'], 'rich_message': rich}
            if operation == 'send':
                if destination.get('message_thread_id'):
                    params['message_thread_id'] = destination['message_thread_id']
                message = self.api(token, 'sendRichMessage', params)
            else:
                params['message_id'] = test['message_id']
                message = self.api(token, 'editMessageText', params)
            if not isinstance(message, dict) or not message.get('message_id') or not message.get('rich_message'):
                raise BridgeError('Telegram non ha confermato un Rich Message. Controlla la chat prima di ripetere il test.')
            if operation == 'edit' and message['message_id'] != test['message_id']:
                raise BridgeError('Telegram ha restituito un message_id diverso: modifica non confermata.')
            with self.lock:
                self.state['test'] = {'message_id': message['message_id'], 'revision': revision,
                                      'updated_at': int(time.time())}
                self.save()
            return (f'Rich Message inviato: message_id {message["message_id"]}.' if operation == 'send'
                    else f'Rich Message aggiornato: message_id {message["message_id"]} invariato, revisione {revision}.')

    def register_message(self, message, token):
        with self.operations:
            with self.lock:
                registration = copy.deepcopy(self.registration)
                current = copy.deepcopy(self.state)
            if token != current.get('token') or not registration or registration['expires'] < time.time():
                return
            text = message.get('text', '')
            bot_name = current['bot'].get('username', '')
            match = re.fullmatch(r'/zabbix_talk(?:@([A-Za-z0-9_]+))?\s+([a-f0-9]{32})', text.strip())
            if not match or (match[1] and match[1].lower() != bot_name.lower()):
                return
            if not secrets.compare_digest(match[2], registration['code']):
                return
            try:
                chat_id = message['chat']['id']
                chat = self.permissions(token, chat_id, current['bot']['id'])
                sender = message.get('from', {})
                if sender.get('is_bot') or message.get('sender_chat') or not sender.get('id'):
                    raise BridgeError('Invia il comando dal tuo account personale, senza modalità amministratore anonimo.')
                actor = self.api(token, 'getChatMember', {'chat_id': chat_id, 'user_id': sender['id']})
                if actor.get('status') not in ('creator', 'administrator'):
                    raise BridgeError('Il comando di collegamento deve essere inviato da un amministratore del gruppo Telegram.')
                thread = message.get('message_thread_id') if message.get('is_topic_message') else None
                destination = {'chat_id': chat_id, 'title': chat.get('title', str(chat_id)),
                               'message_thread_id': thread}
                with self.lock:
                    if (current.get('destination', {}).get('chat_id'), current.get('destination', {}).get('message_thread_id')) != (chat_id, thread):
                        self.state.pop('test', None)
                    self.state['destinations'] = self.destinations()
                    self.state['destinations'][self.destination_key(destination)] = destination
                    self.state['destination'] = destination
                    self.save()
                    self.registration = None
                    self.registration_error = ''
            except BridgeError as error:
                with self.lock:
                    self.registration_error = str(error)

    def poll(self):
        while not self.stop.is_set():
            with self.lock:
                token = self.state.get('token')
                offset = self.state.get('offset', 0)
            if not token:
                self.stop.wait(1)
                continue
            try:
                self.expire_snoozes()
                updates = self.api(token, 'getUpdates', {'offset': offset, 'timeout': 25,
                                                        'allowed_updates': ['message', 'callback_query']})
                for update in updates:
                    if 'message' in update:
                        self.register_message(update['message'], token)
                        self.snooze_command(update['message'], token)
                        self.exclusion_reason_reply(update['message'], token)
                    if 'callback_query' in update:
                        self.callback(update['callback_query'], token)
                    with self.lock:
                        if token != self.state.get('token'):
                            break
                        self.state['offset'] = update['update_id'] + 1
                        self.save()
                with self.lock:
                    if token == self.state.get('token'):
                        self.poll_error = ''
                        self.last_poll = time.time()
            except BridgeError as error:
                with self.lock:
                    if token == self.state.get('token'):
                        self.poll_error = str(error)
                self.stop.wait(max(5, error.retry_after))
            except (OSError, ValueError, KeyError, TypeError):
                with self.lock:
                    self.poll_error = 'Ricezione interrotta: controlla il servizio e i permessi dello stato locale.'
                self.stop.wait(5)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(45)

    def reply(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == '/health':
            self.reply(200, {'service': 'zabbix-talk', 'status': 'ok'})
        elif self.path == '/status' and isinstance(self.server, ControlServer):
            self.reply(200, self.server.bridge.status())
        else:
            self.reply(404, {'error': 'Percorso non disponibile.'})

    def do_POST(self):
        control = isinstance(self.server, ControlServer)
        if not control and self.path == '/notify':
            if not self.server.bridge.authorized(self.headers.get('Authorization', '')):
                self.reply(401, {'error': 'Autenticazione locale non valida.'})
                return
        elif not control or self.path not in ('/action', '/channel', '/routing', '/ack-permissions', '/exclusions', '/enable-control'):
            self.reply(404, {'error': 'Percorso non disponibile.'})
            return
        try:
            length = int(self.headers.get('Content-Length', 0))
            if not 0 < length <= 16384:
                raise ValueError
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict) or not isinstance(data.get('token', ''), str):
                raise ValueError
            if self.path == '/notify':
                result = self.server.bridge.notify(data)
            elif self.path == '/routing':
                result = self.server.bridge.configure_routing(data)
            elif self.path == '/ack-permissions':
                result = self.server.bridge.check_ack_permissions(data.get('destinations'))
            elif self.path == '/channel':
                result = self.server.bridge.channel()
            elif self.path == '/exclusions':
                result = self.server.bridge.excluded_controls()
            elif self.path == '/enable-control':
                result = self.server.bridge.enable_control(str(data.get('triggerid', '')), data.get('actor', ''))
            else:
                result = {'message': self.server.bridge.action(data.get('operation'), data.get('token', ''), data.get('destination_key', ''), data.get('topic_name', ''))}
            self.reply(200, result)
        except (ValueError, TypeError):
            self.reply(400, {'error': 'Richiesta non valida.'})
        except BridgeError as error:
            self.reply(400, {'error': str(error)})
        except (OSError, sqlite3.Error):
            self.reply(500, {'error': 'Impossibile salvare lo stato locale. Controlla il servizio prima di ripetere il test.'})

    def log_message(self, format, *args):
        # Request URLs, bodies and exception traces may contain credentials.
        pass


class ControlServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        logging.error('Control request failed; no request data logged')


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    try:
        process_lock = open('/run/zabbix-talk/poller.lock', 'w')
        fcntl.flock(process_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        bridge = Bridge()
        if os.path.exists(SOCKET):
            os.unlink(SOCKET)
        with ControlServer(SOCKET, Handler) as control, ThreadingHTTPServer(('127.0.0.1', 8765), Handler) as health:
            control.bridge = health.bridge = bridge
            os.chown(SOCKET, -1, grp.getgrnam('www-data').gr_gid)
            os.chmod(SOCKET, 0o660)
            threading.Thread(target=bridge.poll, daemon=True).start()
            threading.Thread(target=control.serve_forever, daemon=True).start()
            logging.info('Zabbix Talk ready: local health and protected control socket')
            health.serve_forever()
    except (OSError, ValueError):
        logging.error('Bridge startup failed; check runtime/state permissions and single service instance')
        raise SystemExit(1) from None
