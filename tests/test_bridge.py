import json
import sqlite3
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from bridge.server import Bridge, BridgeError


class TelegramFlowTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / 'telegram.json'
        self.bridge = Bridge(self.path)
        self.calls = []
        self.member_status = 'administrator'
        self.actor_status = None
        self.deleted = False
        self.next_message = 41
        self.token = '123456:' + 'x' * 35
        self.mock = patch('bridge.server.telegram', side_effect=self.telegram)
        self.mock.start()
        self.addCleanup(self.mock.stop)
        self.bridge.action('connect', self.token)

    def telegram(self, token, method, params=None):
        self.calls.append((method, params))
        if method == 'getMe':
            return {'id': 123456, 'username': 'TestBot', 'first_name': 'Test'}
        if method == 'getWebhookInfo':
            return {'url': ''}
        if method == 'getChat':
            return {'id': -1001, 'type': 'supergroup', 'title': 'Test',
                    'permissions': {'can_send_messages': True}}
        if method == 'getChatMember':
            if params['user_id'] != 123456 and self.actor_status is not None:
                return {'status': self.actor_status}
            return {'status': self.member_status}
        if method == 'sendMessage' and params.get('reply_markup', {}).get('force_reply'):
            self.next_message += 1
            return {'message_id': self.next_message}
        if method in ('answerCallbackQuery', 'sendMessage'):
            return True
        if method == 'editMessageText' and self.deleted:
            raise BridgeError('Telegram 400: message to edit not found')
        if method in ('sendRichMessage', 'editMessageText'):
            if method == 'sendRichMessage':
                self.next_message += 1
            return {'message_id': params.get('message_id', self.next_message), 'rich_message': {'blocks': []}}
        raise AssertionError(method)

    def register(self, thread=None, code=None):
        if not self.bridge.registration:
            self.bridge.action('register')
        self.bridge.register_message({
            'text': '/zabbix_talk@TestBot ' + (code or self.bridge.registration['code']),
            'from': {'id': 99}, 'chat': {'id': -1001},
            'is_topic_message': thread is not None, 'message_thread_id': thread
        }, self.token)

    def test_topic_send_and_edit_same_message_after_restart(self):
        self.register(17)
        self.bridge.action('send')
        self.bridge = Bridge(self.path)
        self.bridge.action('edit')
        writes = [(method, params) for method, params in self.calls if method in ('sendRichMessage', 'editMessageText')]
        self.assertEqual([method for method, _ in writes], ['sendRichMessage', 'editMessageText'])
        self.assertEqual(writes[0][1]['message_thread_id'], 17)
        self.assertEqual(writes[1][1]['message_id'], 42)
        self.assertIn('TEST TRASPORTO', writes[0][1]['rich_message']['html'])
        self.assertEqual(self.bridge.status()['test']['message_id'], 42)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.token, json.dumps(self.bridge.status()))

    def test_group_without_topic_and_switch_clears_test(self):
        self.register()
        self.bridge.action('send')
        params = next(params for method, params in self.calls if method == 'sendRichMessage')
        self.assertNotIn('message_thread_id', params)
        self.bridge.action('register')
        self.register(17)
        self.assertIsNone(self.bridge.status()['test'])

    def test_invalid_expired_and_non_admin_commands_cannot_link(self):
        self.register(17, code='0' * 32)
        self.assertIsNone(self.bridge.status()['destination'])
        self.bridge.registration['expires'] = 0
        self.register(17)
        self.assertIsNone(self.bridge.status()['destination'])
        self.bridge.action('register')
        self.member_status = 'member'
        self.register(17)
        self.assertIsNone(self.bridge.status()['destination'])
        self.assertIn('amministratore', self.bridge.status()['registration_error'])

    def test_deleted_message_reports_error_without_another_send(self):
        self.register(17)
        self.bridge.action('send')
        self.deleted = True
        with self.assertRaisesRegex(BridgeError, 'message to edit not found'):
            self.bridge.action('edit')
        self.assertEqual(sum(method == 'sendRichMessage' for method, _ in self.calls), 1)
        self.assertEqual(self.bridge.status()['test']['revision'], 0)

    def test_rejected_token_preserves_working_configuration(self):
        self.register(17)
        before = self.path.read_text()
        with patch('bridge.server.telegram', side_effect=BridgeError('Telegram 401: Unauthorized')):
            with self.assertRaises(BridgeError):
                self.bridge.action('connect', '789:' + 'y' * 35)
        self.assertEqual(self.path.read_text(), before)

    def test_rate_limit_preserves_retry_and_blocks_followup(self):
        with patch('bridge.server.telegram', side_effect=BridgeError('Too Many Requests', 30)) as api:
            with self.assertRaises(BridgeError):
                self.bridge.action('verify')
            with self.assertRaisesRegex(BridgeError, 'Limite Telegram'):
                self.bridge.action('verify')
            self.assertEqual(api.call_count, 1)
        self.assertGreater(self.bridge.status()['retry_after'], 0)

    def notification(self, **changes):
        return dict({'kind': 'problem', 'eventid': '99', 'hostid': '17', 'host': '<test & host>',
                     'problem': '<b>literal problem</b>', 'severity': '4',
                     'occurred_at': '2026-10-27 00:00:00', 'event_value': '1',
                     'bot_id': '123456', 'chat_id': '-1001', 'message_thread_id': '17'}, **changes)

    def test_notification_is_escaped_persistent_and_delivered_once(self):
        self.register(17)
        self.bridge.notify(self.notification())
        self.bridge = Bridge(self.path)
        self.assertTrue(self.bridge.notify(self.notification())['duplicate'])
        writes = [params for method, params in self.calls if method == 'sendRichMessage']
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0]['message_thread_id'], 17)
        self.assertIn('&lt;b&gt;literal problem&lt;/b&gt;', writes[0]['rich_message']['html'])
        self.assertTrue(writes[0]['rich_message']['html'].startswith('<h3>🔴 &lt;test &amp; host&gt;</h3>'))
        self.assertIn('<blockquote><p>&lt;b&gt;literal problem&lt;/b&gt;</p></blockquote>', writes[0]['rich_message']['html'])
        self.assertTrue(writes[0]['rich_message']['html'].endswith('<footer>Inizio | 27/10 | 00:00</footer>'))
        self.assertNotIn('Host ID', writes[0]['rich_message']['html'])
        self.assertNotIn('Evento:', writes[0]['rich_message']['html'])
        self.assertEqual(self.bridge.status()['notifications'][0]['message_id'], 42)
        self.assertNotIn(self.token, json.dumps(self.bridge.status()))

    def test_critical_presentation_keeps_original_data_for_recovery(self):
        self.register(17)
        host = 'SW-MILANO-PRODUZIONE-ARMADIO-NORD-ACCESSO-03'
        problem = 'Interfaccia <uplink> & rete: ' + 'descrizione completa ' * 90
        for severity in (4, 5):
            with self.subTest(severity=severity):
                event = self.notification(eventid=str(400 + severity), severity=str(severity),
                                          host=host, problem=problem, occurred_at='2026.10.27 00:57:23')
                original = dict(event)
                self.bridge.notify(event)
                content = self.calls[-1][1]['rich_message']['html']
                self.assertTrue(content.startswith('<h3>🔴 SW-MILANO-…-ACCESSO-03</h3>'))
                self.assertIn('<blockquote><p>Interfaccia &lt;uplink&gt; &amp; rete: ' + 'descrizione completa ' * 90 + '</p></blockquote>', content)
                self.assertTrue(content.endswith('<footer>Inizio | 27/10 | 00:57</footer>'))
                for omitted in ('PROBLEMA', 'High', 'Disaster', 'details', 'button', 'callback', 'Host ID', 'Evento:'):
                    self.assertNotIn(omitted, content)
                self.assertEqual(event, original)
                with self.bridge.receipts() as db:
                    stored = db.execute('SELECT host,payload FROM receipts WHERE eventid=?', (event['eventid'],)).fetchone()
                self.assertEqual(stored[0], host)
                self.assertEqual(json.loads(stored[1])['host'], host)
                self.assertEqual(json.loads(stored[1])['occurred_at'], '2026.10.27 00:57:23')
                self.bridge.notify(self.recovery(eventid=event['eventid']))
                self.assertNotIn('SW-MILANO', self.calls[-1][1]['rich_message']['html'])
                self.assertTrue(self.calls[-1][1]['rich_message']['html'].startswith('<h3>🟢 RISOLTO</h3>'))

    def test_notification_rejects_bad_payload_and_changed_bot(self):
        self.register()
        for changes in [{'severity': '6'}, {'event_value': '0'}, {'eventid': '{EVENT.ID}'},
                        {'host': []}, {'bot_id': '999'}, {'message_thread_id': '-1'}]:
            with self.assertRaises(BridgeError):
                self.bridge.notify(self.notification(**changes))
        self.assertFalse(any(method == 'sendRichMessage' for method, _ in self.calls))

    def test_long_names_and_update_presentation_do_not_change_event_support(self):
        host = 'Sede Milano · ' + 'R' * 241
        problem = 'Spazio disponibile < 10% & volume dati: ' + 'è' * 2000
        data = self.notification(kind='update', host=host, problem=problem, severity='2', severity_name='Attenzione')
        rich = Bridge.event_message(data)
        self.assertTrue(rich['html'].startswith('<h3>🟡 Sede Milan-…-' + 'R' * 10 + '</h3>'))
        self.assertIn('<p><b>AGGIORNAMENTO</b></p><blockquote><p>', rich['html'])
        self.assertIn('Spazio disponibile &lt; 10% &amp; volume dati: ' + 'è' * 2000, rich['html'])
        self.assertTrue(rich['skip_entity_detection'])
        with self.assertRaisesRegex(BridgeError, 'Tipo o valore evento'):
            self.bridge.notify(data)

    def test_recovery_shows_resolved_state_and_uses_native_duration(self):
        self.register(17)
        self.bridge.notify(self.notification(severity_name='Critica <rete>'))
        self.bridge = Bridge(self.path)
        self.bridge.notify(self.recovery(severity='0', severity_name='Non classificato', duration='12m 08s'))
        for method, params in self.calls:
            if method == 'editMessageText' or (method == 'sendRichMessage' and 'RISOLTO' in params['rich_message']['html']):
                content = params['rich_message']['html']
                self.assertTrue(content.startswith('<h3>🟢 RISOLTO</h3><blockquote>'))
                self.assertNotIn('&lt;test &amp; host&gt;', content)
                self.assertNotIn('✓', content)
                self.assertIn('<br>Durata | 12 min 8 s', content)
                self.assertNotIn('99', content)
                self.assertNotIn('100', content)
        for missing in ('', '{EVENT.DURATION}', '*UNKNOWN*'):
            content = Bridge.event_message(self.notification(severity_name='{EVENT.SEVERITY}'),
                                           self.recovery(duration=missing))['html']
            self.assertNotIn('Durata', content)
            self.assertNotIn('{EVENT.', content)
            self.assertIn('<h3>🟢 ', content)
        transport = Bridge.event_message(self.notification(kind='transport'))['html']
        self.assertEqual(transport, '<h3>TEST TRASPORTO</h3><blockquote><p>Verifica Media Type → bridge → Telegram</p></blockquote>')

    def test_temporal_metadata_formats_dates_and_preserves_unknown_formats(self):
        event = self.notification(occurred_at='2026.10.26 23:59:10')
        for recovered_at, expected in [('2026.10.26 23:59:58', '23:59'),
                                       ('2026-10-27 00:01:18', '27/10 | 00:01')]:
            content = Bridge.event_message(event, self.recovery(recovered_at=recovered_at, duration='2m 08s'))['html']
            self.assertNotIn('<details>', content)
            self.assertTrue(content.endswith('</footer>'))
            self.assertIn('<footer>26/10 | 23:59 → ' + expected + '<br>Durata | 2 min 8 s', content)
        content = Bridge.event_message(self.notification(occurred_at='custom <date>'),
                                       self.recovery(recovered_at='custom <recovery>', duration='custom <duration>'))['html']
        self.assertIn('custom &lt;date&gt;', content)
        self.assertIn('custom &lt;recovery&gt;', content)
        self.assertIn('custom &lt;duration&gt;', content)

    def test_uncertain_notification_does_not_retry_and_channel_is_private(self):
        key = self.bridge.channel()['key']
        self.assertFalse(self.bridge.authorized(''))
        self.assertFalse(self.bridge.authorized('Bearer wrong'))
        self.assertTrue(self.bridge.authorized('Bearer ' + key))
        self.assertEqual(self.bridge.channel_path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(key, json.dumps(self.bridge.status()))
        self.bridge.channel_path.write_text('')
        self.assertFalse(self.bridge.authorized('Bearer '))
        with self.assertRaises(BridgeError):
            self.bridge.channel()
        self.bridge.channel_path.write_text(key)
        self.register(17)
        with patch('bridge.server.telegram', side_effect=BridgeError('Network interrupted')) as api:
            with self.assertRaises(BridgeError):
                self.bridge.notify(self.notification())
            self.bridge = Bridge(self.path)
            with self.assertRaisesRegex(BridgeError, 'già tentato'):
                self.bridge.notify(self.notification())
            self.assertEqual(api.call_count, 1)
        self.assertEqual(self.bridge.status()['notifications'][0]['status'], 'unconfirmed')

    def recovery(self, **changes):
        return self.notification(**dict({'kind': 'recovery', 'event_value': '0',
                                         'recovery_eventid': '100', 'recovered_at': '2026-10-27 01:00:00'}, **changes))

    def test_recovery_every_severity_only_edits_original(self):
        self.register(17)
        for severity in range(6):
            with self.subTest(severity=severity):
                eventid = str(200 + severity)
                original = self.bridge.notify(self.notification(eventid=eventid, severity=str(severity)))
                self.assertTrue(self.calls[-1][1]['rich_message']['html'].startswith(
                    '<h3>' + ['⚪', '🔵', '🟡', '🟠', '🔴', '🔴'][severity] + ' '))
                before = len(self.calls)
                result = self.bridge.notify(self.recovery(eventid=eventid, severity=str(severity)))
                writes = [(method, params) for method, params in self.calls[before:]]
                self.assertEqual([method for method, _ in writes], ['editMessageText'])
                self.assertEqual(result['message_id'], original['message_id'])
                self.assertIsNone(result['recovery_message_id'])
                self.assertIn('RISOLTO', writes[0][1]['rich_message']['html'])
                self.assertIn('&lt;b&gt;literal problem&lt;/b&gt;', writes[0][1]['rich_message']['html'])
                self.assertTrue(self.bridge.notify(self.recovery(eventid=eventid, severity=str(severity)))['duplicate'])

    def test_recovery_high_disaster_after_restart_preserves_destination_and_deduplicates(self):
        for severity in (4, 5):
            with self.subTest(severity=severity):
                self.bridge.action('register')
                self.register(17)
                eventid = str(300 + severity)
                original = self.bridge.notify(self.notification(eventid=eventid, severity=str(severity)))
                self.bridge.action('register')
                self.register()
                self.bridge = Bridge(self.path)
                recovery = self.recovery(eventid=eventid, severity='0', chat_id='-9999', message_thread_id='29')
                before = len(self.calls)
                result = self.bridge.notify(recovery)
                self.bridge = Bridge(self.path)
                self.assertTrue(self.bridge.notify(recovery)['duplicate'])
                self.assertTrue(self.bridge.notify(self.notification(eventid=eventid))['duplicate'])
                writes = self.calls[before:]
                self.assertEqual([method for method, _ in writes], ['editMessageText'])
                self.assertEqual(writes[0][1]['message_id'], original['message_id'])
                self.assertEqual(writes[0][1]['chat_id'], -1001)
                self.assertIn('RISOLTO', writes[0][1]['rich_message']['html'])
                self.assertIsNone(result['recovery_message_id'])
                self.assertEqual(self.bridge.status()['notifications'][0]['status'], 'sent')

    def test_recovery_deleted_original_never_claims_success_and_never_sends(self):
        self.register(17)
        self.bridge.notify(self.notification())
        self.deleted = True
        before = len(self.calls)
        with self.assertRaisesRegex(BridgeError, 'message to edit not found'):
            self.bridge.notify(self.recovery())
        self.assertEqual([method for method, _ in self.calls[before:]], ['editMessageText'])
        self.assertEqual(self.bridge.status()['notifications'][0]['status'], 'unconfirmed')
        self.bridge = Bridge(self.path)
        with self.assertRaisesRegex(BridgeError, 'già tentato'):
            self.bridge.notify(self.recovery())
        self.deleted = False
        self.bridge.notify(self.notification(eventid='101'))
        api = self.bridge.api

        def fail_send(token, method, params):
            if method == 'sendRichMessage':
                raise BridgeError('Network interrupted')
            return api(token, method, params)

        with patch.object(self.bridge, 'api', side_effect=fail_send) as mocked:
            self.assertFalse(self.bridge.notify(self.recovery(eventid='101'))['duplicate'])
            self.assertEqual([call.args[1] for call in mocked.call_args_list], ['editMessageText'])
        self.bridge = Bridge(self.path)
        with patch.object(self.bridge, 'api') as mocked:
            self.assertTrue(self.bridge.notify(self.recovery(eventid='101'))['duplicate'])
            mocked.assert_not_called()

    def test_recovery_rejects_missing_or_mismatched_association(self):
        self.register(17)
        with self.assertRaisesRegex(BridgeError, 'originale non confermato'):
            self.bridge.notify(self.recovery())
        self.bridge.notify(self.notification())
        for changes in [{'hostid': '18'}, {'bot_id': '77'}, {'recovery_eventid': '{EVENT.RECOVERY.ID}'},
                        {'recovered_at': ''}, {'event_value': '1'}]:
            with self.assertRaises(BridgeError):
                self.bridge.notify(self.recovery(**changes))
        self.assertFalse(any(method == 'editMessageText' for method, _ in self.calls))

    def test_recovery_reply_option_adds_one_reply_for_high_disaster_only(self):
        self.routing()
        self.bridge.configure_routing(dict(self.bridge.state['routing'], recovery_reply=True))
        one = [{'groupid': '1', 'name': 'Client A'}]
        for severity in (3, 4, 5):
            with self.subTest(severity=severity):
                eventid = str(500 + severity)
                with patch.object(self.bridge, 'host_groups', return_value=one):
                    original = self.bridge.notify(self.notification(eventid=eventid, severity=str(severity), routing_revision='v1'))
                before = len(self.calls)
                result = self.bridge.notify(self.recovery(eventid=eventid))
                writes = [(method, params) for method, params in self.calls[before:] if method in ('sendRichMessage', 'editMessageText')]
                self.assertEqual(writes[0][1]['message_id'], original['message_id'])
                if severity == 3:
                    self.assertEqual([method for method, _ in writes], ['editMessageText'])
                    self.assertIsNone(result['recovery_message_id'])
                else:
                    self.assertEqual([method for method, _ in writes], ['editMessageText', 'sendRichMessage'])
                    self.assertEqual(writes[1][1]['reply_parameters'], {'message_id': original['message_id']})
                    self.assertEqual(writes[1][1]['message_thread_id'], 17)
                    self.assertIn('RISOLTO', writes[1][1]['rich_message']['html'])
                    self.assertIsNotNone(result['recovery_message_id'])
                self.assertTrue(self.bridge.notify(self.recovery(eventid=eventid))['duplicate'])
        with patch.object(self.bridge, 'host_groups', return_value=one):
            self.bridge.notify(self.notification(eventid='601', severity='5', routing_revision='v1'))
        api = self.bridge.api

        def fail_send(token, method, params):
            if method == 'sendRichMessage':
                raise BridgeError('Network interrupted')
            return api(token, method, params)

        with patch.object(self.bridge, 'api', side_effect=fail_send):
            with self.assertRaisesRegex(BridgeError, 'Originale aggiornato; nuovo ripristino non confermato'):
                self.bridge.notify(self.recovery(eventid='601'))
        self.bridge = Bridge(self.path)
        with patch.object(self.bridge, 'api') as mocked:
            with self.assertRaisesRegex(BridgeError, 'già tentato'):
                self.bridge.notify(self.recovery(eventid='601'))
            mocked.assert_not_called()

    def routing(self):
        self.register(17)
        first = self.bridge.state['destination']
        self.bridge.action('register')
        self.register(18)
        second = self.bridge.state['destination']
        second = dict(second, chat_id=-1002)
        self.bridge.state['destinations'][Bridge.destination_key(second)] = second
        routes = [{'groupid': '1', 'group_name': 'Client A', 'destination': first},
                  {'groupid': '2', 'group_name': 'Client B', 'destination': second}]
        self.bridge.configure_routing({'routes': routes, 'choices': {}, 'revision': 'v1',
                                      'api_url': 'http://127.0.0.1/zabbix/api_jsonrpc.php', 'api_token': 'a' * 64})
        return routes

    def test_routing_reads_membership_each_time_and_blocks_conflicts(self):
        routes = self.routing()
        one = [{'groupid': '1', 'name': 'Client A'}]
        two = one + [{'groupid': '2', 'name': 'Client B'}]
        with patch.object(self.bridge, 'host_groups', side_effect=[one, two, [], [two[1]]]) as groups:
            first = self.bridge.notify(self.notification(routing_revision='v1'))
            self.assertEqual(self.calls[-1][1]['chat_id'], -1001)
            before = len(self.calls)
            with self.assertRaisesRegex(BridgeError, 'Conflitto'):
                self.bridge.notify(self.notification(eventid='101', routing_revision='v1'))
            self.assertEqual(len(self.calls), before)
            self.assertTrue(self.bridge.notify(self.notification(eventid='102', routing_revision='v1'))['skipped'])
            self.bridge.notify(self.notification(eventid='103', routing_revision='v1'))
            self.assertEqual(self.calls[-1][1]['chat_id'], -1002)
            self.assertEqual(self.calls[-1][1]['message_thread_id'], 18)
            self.assertEqual(groups.call_count, 4)
        self.bridge.notify(self.recovery())
        self.assertEqual(self.calls[-1][1]['chat_id'], -1001)
        self.assertEqual(self.calls[-1][1]['message_id'], first['message_id'])
        self.assertEqual(len(self.bridge.status()['destinations']), 3)
        self.assertNotIn('api_token', json.dumps(self.bridge.status()))

    def test_routing_same_destination_override_subgroup_and_stale_choice(self):
        routes = self.routing()
        groups = [{'groupid': '11', 'name': 'Client A/Servers'}, {'groupid': '2', 'name': 'Client B'}]
        with self.assertRaisesRegex(BridgeError, 'Conflitto'):
            Bridge.resolve(groups, routes, {'17': '-999:'}, '17')
        selected = Bridge.destination_key(routes[1]['destination'])
        self.assertEqual(Bridge.resolve(groups, routes, {'17': selected}, '17'), routes[1]['destination'])
        routes[1]['destination'] = routes[0]['destination']
        self.assertEqual(Bridge.resolve(groups, routes, {}, '17'), routes[0]['destination'])
        self.assertIsNone(Bridge.resolve([{'groupid': '3', 'name': 'Client AB'}], routes, {}, '17'))
        with self.assertRaisesRegex(BridgeError, 'non sincronizzato'):
            self.bridge.notify(self.notification(routing_revision='old'))
        self.bridge = Bridge(self.path)
        self.assertEqual(self.bridge.state['routing']['revision'], 'v1')

    def test_routing_fails_closed_on_zabbix_error_and_multi_host_event(self):
        self.routing()
        with patch.object(self.bridge, 'zabbix_api', return_value=[{'hosts': [{'hostid': '17'}, {'hostid': '18'}]}]):
            with self.assertRaisesRegex(BridgeError, 'più host'):
                self.bridge.notify(self.notification(routing_revision='v1'))
        with patch.object(self.bridge, 'host_groups', side_effect=BridgeError('API non raggiungibile')):
            with self.assertRaisesRegex(BridgeError, 'API non raggiungibile'):
                self.bridge.notify(self.notification(routing_revision='v1'))
        self.assertFalse(any(method == 'sendRichMessage' for method, _ in self.calls))

    def test_routing_failure_leaves_no_receipt_so_media_type_retry_sends(self):
        self.routing()
        one = [{'groupid': '1', 'name': 'Client A'}]
        with patch.object(self.bridge, 'host_groups', side_effect=[BridgeError('API non raggiungibile'), one]):
            with self.assertRaisesRegex(BridgeError, 'API non raggiungibile'):
                self.bridge.notify(self.notification(routing_revision='v1'))
            self.assertFalse(self.bridge.notify(self.notification(routing_revision='v1'))['duplicate'])
        self.assertEqual(sum(method == 'sendRichMessage' for method, _ in self.calls), 1)

    def test_zabbix_api_tolerates_slow_frontend(self):
        class Slow(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                time.sleep(4)
                body = b'{"jsonrpc":"2.0","result":[],"id":1}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Slow)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        routing = {'api_url': f'http://127.0.0.1:{server.server_port}/api_jsonrpc.php', 'api_token': 'a' * 64}
        self.assertEqual(self.bridge.zabbix_api(routing, 'hostgroup.get', {}), [])

    def test_topic_creation_permission_and_persistence(self):
        self.register()
        original = self.bridge.api
        def api(token, method, params=None):
            if method == 'getChat':
                return {'type': 'supergroup', 'is_forum': True}
            if method == 'getChatMember':
                return {'status': 'administrator', 'can_manage_topics': True}
            if method == 'createForumTopic':
                self.assertEqual(params['name'], 'Client A')
                return {'message_thread_id': 73}
            return original(token, method, params)
        with patch.object(self.bridge, 'api', side_effect=api):
            self.bridge.action('create_topic', topic_name='Client A')
        self.bridge = Bridge(self.path)
        self.assertEqual(self.bridge.state['destination']['message_thread_id'], 73)
        self.assertEqual(len(self.bridge.status()['destinations']), 2)
        with self.assertRaisesRegex(BridgeError, 'can_manage_topics'):
            self.bridge.action('create_topic', topic_name='No permission')

    def test_receipts_schema_upgrade_preserves_legacy_rows(self):
        legacy = Path(self.temporary.name) / 'legacy'
        legacy.mkdir()
        with sqlite3.connect(legacy / 'notifications.sqlite3') as db:
            db.execute('CREATE TABLE receipts (id TEXT PRIMARY KEY, kind TEXT, eventid TEXT, host TEXT, '
                       'chat_id TEXT, thread_id TEXT, message_id INTEGER, status TEXT, detail TEXT, updated_at INTEGER)')
            db.execute("INSERT INTO receipts VALUES ('problem:99','problem','99','legacy','-1001','17',42,'sent','ok',1)")
        old = Bridge(legacy / 'telegram.json')
        old.state = self.bridge.state
        self.assertEqual(old.status()['notifications'][0]['message_id'], 42)
        with self.assertRaisesRegex(BridgeError, 'precedente al supporto RECOVERY'):
            old.notify(self.recovery())

    def ack_fixture(self):
        self.actor_status = None
        self.routing()
        self.bridge.configure_routing(dict(self.bridge.state['routing'], ack_enabled=True))
        self.actor_status = 'member'
        self.zabbix_calls = []
        self.native_event = {'eventid': '99', 'acknowledged': '0', 'r_eventid': '0',
                             'hosts': [{'hostid': '17'}], 'acknowledges': []}

        def zabbix(routing, method, params):
            self.zabbix_calls.append((method, params))
            if method == 'event.get':
                return [json.loads(json.dumps(self.native_event))]
            if method == 'hostgroup.get':
                return [{'groupid': '1', 'name': 'Client A'}, {'groupid': '2', 'name': 'Client B'}]
            if method == 'host.get':
                return [{'hostgroups': [{'groupid': '1', 'name': 'Client A'}]}]
            if method == 'event.acknowledge':
                self.assertEqual(params['action'], 6)
                self.assertEqual(params['eventids'], ['99'])
                self.native_event['acknowledged'] = '1'
                self.native_event['acknowledges'].append({'acknowledgeid': '1', 'action': '6', 'message': params['message']})
                return {'eventids': ['99']}
            raise AssertionError(method)

        mocked = patch.object(Bridge, 'zabbix_api', side_effect=zabbix)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.bridge.notify(self.notification(routing_revision='v1'))
        self.ack_message_id = self.calls[-1][1].get('message_id', self.next_message)
        self.ack_data = self.calls[-1][1]['reply_markup']['inline_keyboard'][0][0]['callback_data']
        self.assertLessEqual(len(self.ack_data.encode()), 64)

    def ack_query(self, **changes):
        query = {'id': 'callback1', 'data': self.ack_data,
                 'from': {'id': 99, 'is_bot': False, 'first_name': 'Mario <&>', 'username': 'mario'},
                 'message': {'message_id': self.ack_message_id, 'date': 1, 'from': {'id': 123456, 'is_bot': True},
                             'chat': {'id': -1001, 'type': 'supergroup'}, 'message_thread_id': 17}}
        return dict(query, **changes)

    def test_member_ack_is_native_audited_and_persistent_without_duplicate_comments(self):
        self.ack_fixture()
        self.bridge = Bridge(self.path)
        self.bridge.callback(self.ack_query(), self.token)
        self.assertEqual(self.native_event['acknowledged'], '1')
        comment = self.native_event['acknowledges'][0]['message']
        self.assertIn('Mario <&>', comment)
        self.assertIn('Telegram ID 99', comment)
        self.assertIn('Chat -1001; topic 17', comment)
        edit = next(params for method, params in self.calls if method == 'editMessageText')
        self.assertEqual(edit['message_id'], 42)
        self.assertTrue(all(button['callback_data'].startswith('snz:')
                            for row in edit['reply_markup']['inline_keyboard'] for button in row))
        self.assertIn('Riconosciuto in Zabbix', edit['rich_message']['html'])
        self.assertIn('Mario &lt;&amp;&gt;', edit['rich_message']['html'])
        self.bridge = Bridge(self.path)
        self.bridge.callback(self.ack_query(), self.token)
        self.bridge.callback(self.ack_query(id='callback2', **{'from': {'id': 100, 'first_name': 'Luca'}}), self.token)
        self.assertEqual(len(self.native_event['acknowledges']), 1)
        self.assertNotIn('Luca', next(params for method, params in reversed(self.calls) if method == 'editMessageText')['rich_message']['html'])
        self.assertEqual(len(self.bridge.status()['audit']), 2)
        self.assertEqual(self.bridge.status()['audit'][0]['status'], 'confirmed')
        self.assertNotIn(self.ack_data, json.dumps(self.bridge.status()))
        self.assertNotIn('api_token', json.dumps(self.bridge.status()))

    def test_ack_rejects_forged_context_and_non_members_without_zabbix_mutation(self):
        self.ack_fixture()
        original = self.ack_query()
        changes = [
            {'data': 'ack:' + '0' * 32}, {'inline_message_id': 'forwarded'},
            {'from': {'id': 99, 'is_bot': True}}, {'from': {}},
            *[{'message': dict(original['message'], **fields)} for fields in [
                {'date': 0}, {'from': {'id': 777}}, {'chat': {'id': -1002, 'type': 'supergroup'}},
                {'message_id': 51}, {'message_thread_id': 18}]]]
        for i, fields in enumerate(changes):
            self.bridge.callback(self.ack_query(**dict(fields, id='invalid' + str(i))), self.token)
        for status in ('left', 'kicked', 'restricted'):
            self.actor_status = status
            self.bridge.callback(self.ack_query(id=status), self.token)
        self.assertFalse(any(method == 'event.acknowledge' for method, _ in self.zabbix_calls))
        self.assertFalse(any(method == 'editMessageText' for method, _ in self.calls))
        self.assertTrue(all(row['status'] == 'denied' for row in self.bridge.status()['audit']))

    def test_ack_rechecks_bot_permissions_and_current_routing(self):
        self.ack_fixture()
        self.member_status = 'member'
        self.bridge.callback(self.ack_query(), self.token)
        self.assertIn('amministratore', self.bridge.status()['audit'][0]['detail'])
        self.member_status = 'administrator'
        self.bridge.state['routing']['routes'] = []
        self.bridge.callback(self.ack_query(id='no-route'), self.token)
        self.assertIn('non più autorizzata', self.bridge.status()['audit'][0]['detail'])
        self.assertFalse(any(method == 'event.acknowledge' for method, _ in self.zabbix_calls))

    def test_external_ack_is_reflected_without_attributing_it_to_the_clicking_member(self):
        self.ack_fixture()
        self.native_event['acknowledged'] = '1'
        self.native_event['acknowledges'] = [{'acknowledgeid': '1', 'action': '2', 'message': ''}]
        self.bridge.callback(self.ack_query(), self.token)
        self.assertFalse(any(method == 'event.acknowledge' for method, _ in self.zabbix_calls))
        edit = next(params for method, params in self.calls if method == 'editMessageText')
        self.assertIn('Riconosciuto in Zabbix', edit['rich_message']['html'])
        self.assertNotIn('Mario', edit['rich_message']['html'])

    def test_resolved_event_never_gets_ack_or_repainted_as_open(self):
        self.ack_fixture()
        self.native_event['r_eventid'] = '100'
        self.bridge.callback(self.ack_query(), self.token)
        self.assertFalse(any(method == 'event.acknowledge' for method, _ in self.zabbix_calls))
        self.assertFalse(any(method == 'editMessageText' for method, _ in self.calls))
        self.assertEqual(self.bridge.status()['audit'][0]['status'], 'resolved')

    def test_ack_denied_by_zabbix_and_failed_telegram_edit_do_not_claim_full_success(self):
        self.ack_fixture()
        api = self.bridge.zabbix_api
        def deny(routing, method, params):
            if method == 'event.acknowledge':
                raise BridgeError('Zabbix ha rifiutato event.acknowledge.')
            return api(routing, method, params)
        with patch.object(self.bridge, 'zabbix_api', side_effect=deny):
            self.bridge.callback(self.ack_query(), self.token)
        self.assertEqual(self.native_event['acknowledged'], '0')
        self.assertEqual(self.bridge.status()['audit'][0]['status'], 'failed')
        self.assertFalse(any(method == 'editMessageText' for method, _ in self.calls))
        self.deleted = True
        self.bridge.callback(self.ack_query(id='retry'), self.token)
        self.assertEqual(self.native_event['acknowledged'], '1')
        self.assertEqual(self.bridge.status()['audit'][0]['status'], 'telegram_failed')
        self.assertIn('non aggiornato', self.calls[-1][1]['text'])

    def test_uncertain_ack_after_restart_reads_native_state_without_repeating_mutation(self):
        for committed in (True, False):
            with self.subTest(committed=committed):
                self.ack_fixture()
                api = self.bridge.zabbix_api
                def uncertain(routing, method, params):
                    if method == 'event.acknowledge':
                        if committed:
                            api(routing, method, params)
                        raise BridgeError('Risposta interrotta', uncertain=True)
                    return api(routing, method, params)
                with patch.object(self.bridge, 'zabbix_api', side_effect=uncertain):
                    self.bridge.callback(self.ack_query(), self.token)
                self.assertEqual(self.bridge.status()['audit'][0]['status'], 'uncertain')
                self.bridge = Bridge(self.path)
                before = len(self.native_event['acknowledges'])
                self.bridge.callback(self.ack_query(id='after-restart'), self.token)
                self.assertEqual(len(self.native_event['acknowledges']), before)
                self.assertEqual(self.bridge.status()['audit'][0]['status'], 'confirmed' if committed else 'denied')
                with self.bridge.receipts() as db:
                    db.execute('DELETE FROM audit')
                    db.execute('DELETE FROM receipts')

    def test_poll_dispatches_callbacks_and_persists_offset(self):
        self.ack_fixture()
        api = self.bridge.api
        def poll(token, method, params=None):
            if method == 'getUpdates':
                self.assertIn('callback_query', params['allowed_updates'])
                self.bridge.stop.set()
                return [{'update_id': 42, 'callback_query': self.ack_query()}]
            return api(token, method, params)
        with patch.object(self.bridge, 'api', side_effect=poll):
            self.bridge.poll()
        self.assertEqual(Bridge(self.path).state['offset'], 43)
        self.assertEqual(self.native_event['acknowledged'], '1')

    def snooze_query(self, duration='30', **changes):
        return self.ack_query(**dict({'data': 'snz:' + self.ack_data[4:] + ':' + duration}, **changes))

    def make_snooze_due(self):
        with self.bridge.receipts() as db:
            db.execute('UPDATE snoozes SET until_at=?,next_check=0', (int(time.time()) - 1,))

    def test_snooze_durations_are_shared_persisted_and_callback_replay_cannot_extend_them(self):
        self.ack_fixture()
        labels = {'30': '30 minuti', '120': '2 ore', '480': '8 ore', '1440': '1 giorno'}
        for duration in ('30', '120', '480', '1440'):
            self.bridge.callback(self.snooze_query(duration, id=duration), self.token)
            self.assertIn('Snooze di ' + labels[duration], self.calls[-1][1]['text'])
            edit = next(params for method, params in reversed(self.calls) if method == 'editMessageText')
            self.assertIn('Snooze di ' + labels[duration], edit['rich_message']['html'])
            row = self.bridge.status()['snoozes'][0]
            self.assertAlmostEqual(row['until_at'], int(time.time()) + int(duration) * 60, delta=2)
            self.assertEqual(row['status'], 'active')
            self.assertIn('Telegram ID 99', row['actor'])
        self.bridge = Bridge(self.path)
        before = self.bridge.status()['snoozes'][0]['until_at']
        with patch('bridge.server.time.time', return_value=time.time() + 100):
            self.bridge.callback(self.snooze_query('1440', id='1440'), self.token)
        self.assertEqual(self.bridge.status()['snoozes'][0]['until_at'], before)
        self.bridge.callback(self.snooze_query('30', id='other-member', **{'from': {'id': 100, 'first_name': 'Luca'}}), self.token)
        self.assertEqual(len(self.bridge.status()['snoozes']), 1)
        self.assertIn('Luca', self.bridge.status()['snoozes'][0]['actor'])
        edit = next(params for method, params in reversed(self.calls) if method == 'editMessageText')
        self.assertIn('Sospeso in questa destinazione', edit['rich_message']['html'])
        self.assertIn('UTC', edit['rich_message']['html'])
        self.assertFalse(any(method == 'event.acknowledge' for method, _ in self.zabbix_calls))
        self.assertNotIn(self.ack_data[4:], json.dumps(self.bridge.status()))

    def test_snooze_expiry_rechecks_zabbix_and_sends_only_one_reminder_after_restart(self):
        self.ack_fixture()
        self.bridge.callback(self.snooze_query(), self.token)
        self.make_snooze_due()
        before = len(self.calls)
        self.bridge = Bridge(self.path)
        self.bridge.expire_snoozes()
        self.bridge = Bridge(self.path)
        self.bridge.expire_snoozes()
        sends = [params for method, params in self.calls[before:] if method == 'sendRichMessage']
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0]['chat_id'], -1001)
        self.assertEqual(sends[0]['message_thread_id'], 17)
        self.assertEqual(sends[0]['reply_parameters'], {'message_id': 42})
        self.assertIn('PROMEMORIA', sends[0]['rich_message']['html'])
        self.assertEqual(self.bridge.status()['snoozes'][0]['status'], 'sent')

    def test_snooze_resolved_at_expiry_or_recovery_while_suspended_sends_no_new_message(self):
        self.ack_fixture()
        self.bridge.callback(self.snooze_query(), self.token)
        before = len(self.calls)
        self.bridge.notify(self.recovery())
        self.assertEqual([method for method, _ in self.calls[before:]], ['editMessageText'])
        self.assertIn('RISOLTO', self.calls[-1][1]['rich_message']['html'])
        self.assertEqual(self.bridge.status()['snoozes'][0]['status'], 'resolved')
        self.bridge.expire_snoozes()
        self.assertTrue(self.bridge.notify(self.recovery())['duplicate'])
        # Zabbix is authoritative even when a RECOVERY webhook was not received.
        with self.bridge.receipts() as db:
            db.execute("UPDATE snoozes SET status='active',until_at=0,next_check=0")
        self.native_event['r_eventid'] = '100'
        before = len(self.calls)
        self.bridge.expire_snoozes()
        self.assertEqual(len(self.calls), before)
        self.assertEqual(self.bridge.status()['snoozes'][0]['status'], 'resolved')

    def test_snooze_api_failure_waits_but_uncertain_send_never_repeats(self):
        self.ack_fixture()
        self.bridge.callback(self.snooze_query(), self.token)
        self.make_snooze_due()
        with patch.object(self.bridge, 'zabbix_api', side_effect=BridgeError('Zabbix non raggiungibile')):
            self.bridge.expire_snoozes()
        self.assertEqual(self.bridge.status()['snoozes'][0]['status'], 'active')
        self.assertIn('rinviata', self.bridge.status()['snoozes'][0]['detail'])
        self.make_snooze_due()
        original = self.bridge.api
        def fail_send(token, method, params=None):
            if method == 'sendRichMessage':
                raise BridgeError('Risposta interrotta')
            return original(token, method, params)
        with patch.object(self.bridge, 'api', side_effect=fail_send):
            self.bridge.expire_snoozes()
        self.bridge = Bridge(self.path)
        with patch.object(self.bridge, 'api') as api:
            self.bridge.expire_snoozes()
            api.assert_not_called()
        self.assertEqual(self.bridge.status()['snoozes'][0]['status'], 'unconfirmed')
        with self.bridge.receipts() as db:
            db.execute("UPDATE snoozes SET status='sending'")
        self.assertEqual(Bridge(self.path).status()['snoozes'][0]['status'], 'unconfirmed')

    def test_snooze_rejects_nonmember_forged_topic_and_removed_route(self):
        self.ack_fixture()
        self.actor_status = 'left'
        self.bridge.callback(self.snooze_query(), self.token)
        self.actor_status = 'member'
        message = dict(self.ack_query()['message'], message_thread_id=18)
        self.bridge.callback(self.snooze_query(id='wrong-topic', message=message), self.token)
        self.assertEqual(self.bridge.status()['snoozes'], [])
        self.bridge.callback(self.snooze_query(id='valid'), self.token)
        self.make_snooze_due()
        self.bridge.state['routing']['routes'] = []
        before = len(self.calls)
        self.bridge.expire_snoozes()
        self.assertFalse(any(method == 'sendRichMessage' for method, _ in self.calls[before:]))
        self.assertEqual(self.bridge.status()['snoozes'][0]['status'], 'cancelled')

    def test_snooze_and_ack_preserve_each_other_and_edit_failure_keeps_deadline(self):
        self.ack_fixture()
        self.deleted = True
        self.bridge.callback(self.snooze_query(), self.token)
        self.assertEqual(self.bridge.status()['snoozes'][0]['status'], 'active')
        self.assertEqual(self.bridge.status()['audit'][0]['status'], 'telegram_failed')
        self.deleted = False
        self.bridge.callback(self.ack_query(id='ack-after-snooze'), self.token)
        edit = next(params for method, params in reversed(self.calls) if method == 'editMessageText')
        self.assertIn('Riconosciuto in Zabbix', edit['rich_message']['html'])
        self.assertIn('Sospeso in questa destinazione', edit['rich_message']['html'])
        self.assertIn('Sospendi 30 min', str(edit['reply_markup']))
        self.bridge.callback(self.snooze_query(id='snooze-after-ack'), self.token)
        edit = next(params for method, params in reversed(self.calls) if method == 'editMessageText')
        self.assertIn('Mario &lt;&amp;&gt;', edit['rich_message']['html'])

    def test_snooze_does_not_suppress_other_incidents_in_the_same_topic(self):
        self.ack_fixture()
        self.bridge.callback(self.snooze_query(), self.token)
        before = len(self.calls)
        self.bridge.notify(self.notification(eventid='101', routing_revision='v1'))
        self.bridge.notify(self.recovery(eventid='101'))
        writes = [method for method, _ in self.calls[before:] if method in ('sendRichMessage', 'editMessageText')]
        self.assertEqual(writes, ['sendRichMessage', 'editMessageText'])
        self.assertEqual(self.bridge.status()['snoozes'][0]['eventid'], '99')
        self.assertEqual(self.bridge.status()['snoozes'][0]['status'], 'active')

    def test_custom_snooze_requires_reply_personal_identity_and_valid_duration(self):
        self.ack_fixture()
        self.bridge.callback(self.snooze_query('custom'), self.token)
        self.assertIn('/snooze@TestBot', self.calls[-1][1]['text'])
        self.assertEqual(self.bridge.status()['snoozes'], [])
        message = {'message_id': 80, 'text': '/snooze@TestBot 1m', 'from': self.ack_query()['from'],
                   'chat': {'id': -1001, 'type': 'supergroup'}, 'message_thread_id': 17, 'is_topic_message': True,
                   'reply_to_message': dict(self.ack_query()['message'], is_topic_message=True)}
        for changes in ({'text': '/snooze@TestBot 0m'}, {'text': '/snooze@TestBot 31d'},
                        {'sender_chat': {'id': -1001}}, {'message_thread_id': 18}, {'reply_to_message': {}}):
            self.bridge.snooze_command(dict(message, **changes), self.token)
            self.assertEqual(self.bridge.status()['snoozes'], [])
        self.bridge.snooze_command(message, self.token)
        self.assertIn('Snooze di 1 minuto', self.calls[-1][1]['text'])
        deadline = self.bridge.status()['snoozes'][0]['until_at']
        self.assertAlmostEqual(deadline, time.time() + 60, delta=2)
        self.bridge = Bridge(self.path)
        self.bridge.snooze_command(message, self.token)
        self.assertEqual(self.bridge.status()['snoozes'][0]['until_at'], deadline)

    def test_custom_snooze_in_ordinary_reply_thread_preserves_destination(self):
        self.ack_fixture()
        self.actor_status = None
        self.register()
        self.actor_status = 'member'
        routing = self.bridge.state['routing']
        routes = [dict(routing['routes'][0], destination=self.bridge.state['destination']), routing['routes'][1]]
        self.bridge.configure_routing(dict(routing, routes=routes))
        self.native_event['eventid'] = '100'
        receipt = self.bridge.notify(self.notification(eventid='100', routing_revision='v1'))
        original = dict(self.ack_query()['message'], message_id=receipt['message_id'],
                        message_thread_id=receipt['message_id'])
        message = {'message_id': 80, 'text': '/snooze@TestBot 1m', 'from': self.ack_query()['from'],
                   'chat': original['chat'], 'message_thread_id': receipt['message_id'], 'reply_to_message': original}
        for forged in [dict(message, is_topic_message=True, message_thread_id=17),
                       dict(message, reply_to_message=dict(original, is_topic_message=True, message_thread_id=17))]:
            self.bridge.snooze_command(forged, self.token)
            self.assertEqual(self.bridge.status()['snoozes'], [])
        self.bridge.snooze_command(message, self.token)
        snooze = self.bridge.status()['snoozes'][0]
        self.assertEqual((snooze['eventid'], snooze['thread_id'], snooze['status']), ('100', '', 'active'))
        self.assertAlmostEqual(snooze['until_at'], time.time() + 60, delta=2)
        self.assertIn('Snooze di 1 minuto', self.calls[-1][1]['text'])
        self.assertNotIn('message_thread_id', self.calls[-1][1])
        self.assertFalse(any(method == 'event.acknowledge' for method, _ in self.zabbix_calls))

    def exclusion_fixture(self, lld=False):
        self.ack_fixture()
        self.native_event['objectid'] = '88'
        self.bridge.configure_routing(dict(self.bridge.state['routing'], exclusions_enabled=True))
        self.native_trigger = {'triggerid': '88', 'description': 'Porta 13 < 1 Gbps',
            'expression': 'last(/host/port[13])<1000', 'recovery_expression': '', 'templateid': '0',
            'flags': '4' if lld else '0', 'status': '0',
            'hosts': [{'hostid': '17', 'name': 'SW-EDGE', 'status': '0'}],
            'items': [{'itemid': '1013', 'hostid': '17', 'flags': '4' if lld else '0'}],
            'discoveryData': {'parent_triggerid': '80', 'status': '0', 'disable_source': '0'} if lld else [],
            'discoveryRule': {'itemid': '1000', 'hostid': '17'} if lld else []}
        api = self.bridge.zabbix_api
        def zabbix(routing, method, params):
            if method == 'trigger.get':
                self.zabbix_calls.append((method, params))
                self.assertTrue(params['editable'])
                self.assertFalse(params['templated'])
                return [json.loads(json.dumps(self.native_trigger))]
            if method == 'trigger.update':
                self.zabbix_calls.append((method, params))
                self.assertEqual(set(params), {'triggerid', 'status'})
                self.assertEqual(params['triggerid'], '88')
                self.native_trigger['status'] = str(params['status'])
                return {'triggerids': ['88']}
            return api(routing, method, params)
        mocked = patch.object(Bridge, 'zabbix_api', side_effect=zabbix)
        mocked.start()
        self.addCleanup(mocked.stop)

    def control_query(self, action='exc', **changes):
        return self.ack_query(**dict({'data': action + ':' + self.ack_data[4:]}, **changes))

    def request_control_confirmation(self, action='exc', **changes):
        self.bridge.callback(self.control_query(action, **changes), self.token)
        edit = next(params for method, params in reversed(self.calls) if method == 'editMessageText')
        self.assertIn('<b>SW-EDGE</b>', edit['rich_message']['html'])
        self.assertIn('Porta 13 &lt; 1 Gbps', edit['rich_message']['html'])
        self.assertNotIn('trigger ID', edit['rich_message']['html'])
        self.assertNotIn('/escludi', edit['rich_message']['html'])
        button = edit['reply_markup']['inline_keyboard'][0][0]
        self.assertLessEqual(len(button['callback_data'].encode()), 64)
        return self.control_query(action, id='confirm-' + changes.get('id', 'callback1'), data=button['callback_data'])

    def test_exclude_requires_confirmation_and_native_single_trigger_state_then_ui_enable(self):
        self.exclusion_fixture(lld=True)
        query = self.request_control_confirmation()
        self.assertEqual(self.native_trigger['status'], '0')
        self.assertFalse(any(method == 'trigger.update' for method, _ in self.zabbix_calls))
        self.bridge = Bridge(self.path)
        self.bridge.callback(query, self.token)
        self.assertEqual(self.native_trigger['status'], '1')
        row = self.bridge.excluded_controls()['exclusions'][0]
        self.assertTrue(row['can_enable'])
        self.assertEqual(row['triggerid'], '88')
        self.assertIn('Telegram ID 99', row['actor'])
        audit = self.bridge.status()['audit'][0]
        self.assertEqual(json.loads(audit['before_state'])['status'], '0')
        self.assertEqual(json.loads(audit['after_state'])['status'], '1')
        self.assertEqual(audit['status'], 'confirmed')
        self.bridge.callback(query, self.token)
        self.assertEqual(sum(method == 'trigger.update' for method, _ in self.zabbix_calls), 1)
        self.bridge.enable_control('88', 'Zabbix: Admin (user ID 1)')
        self.assertEqual(self.native_trigger['status'], '0')
        self.assertEqual(self.bridge.excluded_controls()['exclusions'], [])
        self.assertEqual(self.bridge.status()['audit'][0]['actor'], 'Zabbix: Admin (user ID 1)')
        self.bridge.callback(query, self.token)
        self.assertEqual(self.native_trigger['status'], '0')

    def test_enable_from_telegram_after_recovery_keeps_resolved_presentation(self):
        self.exclusion_fixture()
        self.bridge.callback(self.request_control_confirmation(), self.token)
        self.bridge.notify(self.recovery())
        self.native_event['r_eventid'] = '100'
        query = self.request_control_confirmation('ena', id='enable-request')
        edit = next(params for method, params in reversed(self.calls) if method == 'editMessageText')
        self.assertIn('Riattivare questo controllo?', edit['rich_message']['html'])
        self.bridge.callback(query, self.token)
        self.assertEqual(self.native_trigger['status'], '0')
        edit = next(params for method, params in reversed(self.calls) if method == 'editMessageText')
        self.assertIn('RISOLTO', edit['rich_message']['html'])
        self.assertNotIn('Controllo escluso', edit['rich_message']['html'])
        self.assertEqual(edit['reply_markup']['inline_keyboard'], [])

    def test_exclusion_rechecks_member_scope_confirmation_actor_expiry_and_native_identity(self):
        self.exclusion_fixture()
        query = self.request_control_confirmation()
        for index, changes in enumerate([
                {'from': {'id': 100, 'first_name': 'Altro membro'}},
                {'message': dict(query['message'], message_thread_id=18)}]):
            self.bridge.callback(dict(query, **changes, id='forged-' + str(index)), self.token)
        self.actor_status = 'left'
        self.bridge.callback(dict(query, id='left'), self.token)
        self.actor_status = 'member'
        self.native_trigger['items'][0]['hostid'] = '18'
        self.bridge.callback(dict(query, id='foreign-item'), self.token)
        self.native_trigger['items'][0]['hostid'] = '17'
        self.native_trigger['expression'] = 'last(/host/other)=1'
        self.bridge.callback(dict(query, id='changed-expression'), self.token)
        self.native_trigger['expression'] = 'last(/host/port[13])<1000'
        with self.bridge.receipts() as db:
            db.execute('UPDATE audit SET expires_at=0')
        self.bridge.callback(dict(query, id='expired'), self.token)
        self.assertEqual(self.native_trigger['status'], '0')
        self.assertFalse(any(method == 'trigger.update' for method, _ in self.zabbix_calls))

    def test_exclusion_blocks_templates_prototypes_multi_host_lost_lld_and_pre_disabled_trigger(self):
        self.exclusion_fixture(lld=True)
        variants = [dict(self.native_trigger, flags='2'),
                    dict(self.native_trigger, hosts=[{'hostid': '17', 'name': 'Template', 'status': '3'}]),
                    dict(self.native_trigger, hosts=self.native_trigger['hosts'] * 2),
                    dict(self.native_trigger, discoveryData={}),
                    dict(self.native_trigger, discoveryData={'parent_triggerid': '80', 'status': '1', 'disable_source': '1'}),
                    dict(self.native_trigger, status='1')]
        for index, trigger in enumerate(variants):
            self.native_trigger = trigger
            self.bridge.callback(self.control_query(id='unsafe-' + str(index)), self.token)
        self.assertFalse(any(method == 'trigger.update' for method, _ in self.zabbix_calls))
        self.assertEqual(self.bridge.excluded_controls()['exclusions'], [])

    def test_exclusion_uncertain_write_survives_restart_without_retry_or_false_success(self):
        self.exclusion_fixture()
        query = self.request_control_confirmation()
        api = self.bridge.zabbix_api
        def uncertain(routing, method, params):
            if method == 'trigger.update':
                api(routing, method, params)
                raise BridgeError('Risposta interrotta', uncertain=True)
            return api(routing, method, params)
        with patch.object(self.bridge, 'zabbix_api', side_effect=uncertain):
            self.bridge.callback(query, self.token)
        self.assertEqual(self.bridge.status()['audit'][0]['status'], 'uncertain')
        self.bridge = Bridge(self.path)
        self.bridge.callback(query, self.token)
        self.assertFalse(self.bridge.excluded_controls()['exclusions'][0]['can_enable'])
        self.assertEqual(sum(method == 'trigger.update' for method, _ in self.zabbix_calls), 1)

    def test_exclusion_reason_from_reply_cancel_and_failed_telegram_edit_preserve_truth(self):
        self.exclusion_fixture()
        self.bridge.callback(self.control_query('why', id='reason-help'), self.token)
        prompt = next(params for method, params in self.calls if method == 'sendMessage')
        self.assertTrue(prompt['reply_markup']['force_reply'])
        self.assertTrue(prompt['reply_markup']['selective'])
        self.assertNotIn('/escludi', prompt['text'])
        message = {'message_id': 80, 'text': 'cavo <guasto>', 'from': self.ack_query()['from'],
                   'chat': {'id': -1001, 'type': 'supergroup'}, 'message_thread_id': 17, 'is_topic_message': True,
                   'reply_to_message': {'message_id': self.next_message, 'from': {'id': 123456}}}
        self.bridge.exclusion_reason_reply(dict(message, sender_chat={'id': -1001}), self.token)
        self.bridge.exclusion_reason_reply(dict(message, message_id=81, **{'from': {'id': 100}}), self.token)
        self.bridge.exclusion_reason_reply(dict(message, message_id=83, message_thread_id=18), self.token)
        self.assertFalse(any(method == 'editMessageText' for method, _ in self.calls))
        self.bridge = Bridge(self.path)
        self.bridge.exclusion_reason_reply(dict(message, message_id=82), self.token)
        edit = next(params for method, params in reversed(self.calls) if method == 'editMessageText')
        self.assertIn('cavo &lt;guasto&gt;', edit['rich_message']['html'])
        self.assertEqual(self.native_trigger['status'], '0')
        before = len(self.calls)
        self.bridge.exclusion_reason_reply(dict(message, message_id=82), self.token)
        self.assertEqual(len(self.calls), before)
        query = self.control_query(id='reason-confirm', data=edit['reply_markup']['inline_keyboard'][0][0]['callback_data'])
        self.deleted = True
        self.bridge.callback(query, self.token)
        self.assertEqual(self.native_trigger['status'], '1')
        self.assertEqual(self.bridge.status()['audit'][0]['status'], 'telegram_failed')
        self.assertEqual(self.bridge.excluded_controls()['exclusions'][0]['reason'], 'cavo <guasto>')
        self.deleted = False
        enable = self.request_control_confirmation('ena', id='cancel-enable')
        self.bridge.callback(dict(enable, id='cancelled', data=enable['data'].replace('ena:', 'can:', 1)), self.token)
        self.bridge.callback(enable, self.token)
        self.assertEqual(self.native_trigger['status'], '1')

    def test_exclusion_reason_accepts_ordinary_reply_thread_without_changing_destination(self):
        self.exclusion_fixture()
        with self.bridge.receipts() as db:
            db.execute("UPDATE receipts SET thread_id='' WHERE id='problem:99'")
        self.bridge.state['routing']['routes'][0]['destination']['message_thread_id'] = None
        original = dict(self.ack_query()['message'])
        original.pop('message_thread_id')
        self.bridge.callback(self.control_query('why', id='ordinary-reason', message=original), self.token)
        prompt = next(params for method, params in self.calls if method == 'sendMessage')
        self.assertNotIn('message_thread_id', prompt)
        reply = {'message_id': 80, 'text': 'Cavo guasto', 'from': self.ack_query()['from'],
                 'chat': original['chat'], 'message_thread_id': original['message_id'],
                 'reply_to_message': {'message_id': self.next_message, 'from': {'id': 123456}}}
        self.bridge.exclusion_reason_reply(reply, self.token)
        edit = next(params for method, params in reversed(self.calls) if method == 'editMessageText')
        self.assertIn('<b>Motivo:</b> Cavo guasto', edit['rich_message']['html'])
        self.assertEqual(self.bridge.status()['audit'][0]['status'], 'awaiting_confirmation')
        self.assertEqual(self.bridge.status()['audit'][0]['thread_id'], '')
        self.assertEqual(self.native_trigger['status'], '0')
        self.bridge.callback(self.control_query(id='ordinary-confirm', message=original,
            data=edit['reply_markup']['inline_keyboard'][0][0]['callback_data']), self.token)
        self.assertEqual(self.native_trigger['status'], '1')
        self.assertEqual(self.bridge.excluded_controls()['exclusions'][0]['reason'], 'Cavo guasto')


if __name__ == '__main__':
    unittest.main()
