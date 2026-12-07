import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH
import datetime
import json
import multiprocessing
import os
import pwd
import runpy
import socket
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
M = runpy.run_path(str(ROOT / 'scripts/helio_prod_read_service.py'))
CLIENT = runpy.run_path(str(ROOT / 'scripts/helio_prod_read.py'))
POLICY = runpy.run_path(str(ROOT / 'scripts/helio_owner_policy.py'))
CONFIG = runpy.run_path(str(ROOT / 'scripts/helio_config.py'))
CURRENT_CGROUP = Path('/proc/self/cgroup').read_text().strip().split(':', 2)[2]
OWNER, TRUSTED, STAFF, BOT = '111111111111111111', '222222222222222222', '333333333333333333', '444444444444444444'
CHAT, THREAD, NORMAL, MESSAGE = '500000000000000001', '500000000000000002', '500000000000000003', '600000000000000001'
SETTINGS = {'token': 't', 'owner': OWNER, 'trusted': [TRUSTED], 'channels': [CHAT]}
# MongoDB's built-in read role as Atlas reports it for `read@elo_bot`.
READ = [{'resource': {'db': 'elo_bot', 'collection': ''}, 'actions': ['changeStream', 'collStats', 'dbHash', 'dbStats', 'find',
                                                                       'killCursors', 'listCollections', 'listIndexes', 'listSearchIndexes']},
        {'resource': {'db': 'elo_bot', 'collection': 'system.js'}, 'actions': ['find', 'listIndexes', 'collStats']}]


def auth(privileges):
    return {'authenticatedUsers': [{'user': 'helio-read', 'db': 'admin'}], 'authenticatedUserPrivileges': privileges}


class Collection:
    def __init__(self, documents):
        self.documents, self.calls = documents, []

    def find(self, query, projection=None, **options):
        self.calls.append(('find', query, projection, options))
        return iter(self.documents[:options['limit']])

    def aggregate(self, pipeline, **options):
        self.calls.append(('aggregate', pipeline, options))
        return iter(self.documents[:pipeline[-1]['$limit']])

    def count_documents(self, query, **options):
        self.calls.append(('count', query, options))
        return len(self.documents)

    def estimated_document_count(self):
        return len(self.documents)


class Database:
    def __init__(self, privileges=READ, documents=None):
        self.privileges = privileges
        self.collections = {'matches': Collection(documents or [{'_id': i, 'time': i} for i in range(3)]),
                            'override_codes': Collection([{'code': 'secret'}])}

    def command(self, _):
        return {'authInfo': auth(self.privileges)}

    def list_collection_names(self):
        return [*self.collections, 'system.views']

    def __getitem__(self, name):
        return self.collections.setdefault(name, Collection([]))


def message(author=TRUSTED, channel=CHAT, hours_ago=1, **extra):
    sent = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_ago)
    return {'id': MESSAGE, 'channel_id': channel, 'author': {'id': author}, 'timestamp': sent.isoformat(), **extra}


def discord(found, channels=None):
    channels = channels or {CHAT: {'id': CHAT, 'type': 0}, NORMAL: {'id': NORMAL, 'type': 0},
                            THREAD: {'id': THREAD, 'type': 11, 'parent_id': CHAT}}
    return lambda path, token: found if '/messages/' in path else channels[path.rsplit('/', 1)[1]]


class PrivilegeTests(unittest.TestCase):
    def test_only_a_credential_that_can_merely_read_elo_bot_is_accepted(self):
        self.assertTrue(M['read_only'](auth(READ)))
        refused = {
            'read-write': [{'resource': {'db': 'elo_bot', 'collection': ''}, 'actions': ['find', 'insert', 'update', 'remove']}],
            'another database': [{'resource': {'db': 'elo_beta', 'collection': ''}, 'actions': ['find']}],
            'any resource': [{'resource': {'anyResource': True}, 'actions': ['find']}],
            'cluster grant': [*READ, {'resource': {'cluster': True}, 'actions': ['listDatabases']}],
            'no privileges reported': [],
        }
        for name, privileges in refused.items():
            with self.subTest(name):
                self.assertFalse(M['read_only'](auth(privileges)))
        self.assertFalse(M['read_only']({'authenticatedUserPrivileges': READ}))  # no authenticated identity


class AnchorTests(unittest.TestCase):
    def check(self, found, anchor=None, **kwargs):
        return M['check_anchor'](anchor or {'channel': found.get('channel_id', CHAT), 'message': MESSAGE}, SETTINGS,
                                 discord(found, **kwargs))

    def test_the_owner_or_a_trusted_user_in_the_trusted_chat_or_its_thread_qualifies(self):
        self.assertEqual(self.check(message()), TRUSTED)
        self.assertEqual(self.check(message(author=OWNER)), OWNER)
        self.assertEqual(self.check(message(channel=THREAD)), TRUSTED)

    def test_every_other_conversation_is_refused_with_its_reason(self):
        cases = {
            'staff who is not a trusted user': (message(author=STAFF), 'not from the owner or a trusted user'),
            'a webhook posting as a trusted user': (message(webhook_id='1'), 'not from the owner'),
            'a normal chat': (message(channel=NORMAL), 'not in the trusted chat'),
            'more than a day old': (message(hours_ago=25), 'more than a day old'),
        }
        for name, (found, reason) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(M['Refused'], reason):
                self.check(found)
        # A DM's or another channel's thread does not inherit the trusted chat.
        other_thread = {NORMAL: {'id': NORMAL, 'type': 11, 'parent_id': NORMAL}}
        with self.assertRaisesRegex(M['Refused'], 'not in the trusted chat'):
            self.check(message(channel=NORMAL), channels=other_thread)
        # The message must be the one named, in the channel named.
        with self.assertRaisesRegex(M['Refused'], 'not found'):
            self.check(message(), anchor={'channel': NORMAL, 'message': MESSAGE})


class QueryTests(unittest.TestCase):
    def test_find_count_and_aggregate_return_extended_json_capped_with_a_flag(self):
        database = Database(documents=[{'_id': i} for i in range(250)])
        found = M['run_query'](database, {'action': 'find', 'collection': 'matches', 'filter': {'_id': {'$gte': 0}},
                                          'sort': {'time': -1}, 'limit': 2})
        self.assertEqual(found, {'documents': [{'_id': 0}, {'_id': 1}], 'truncated': True})
        call = database['matches'].calls[-1]
        self.assertEqual((call[3]['sort'], call[3]['max_time_ms']), ([('time', -1)], M['QUERY_MS']))
        aggregated = M['run_query'](database, {'action': 'aggregate', 'collection': 'matches', 'pipeline': [{'$match': {}}]})
        self.assertEqual((len(aggregated['documents']), aggregated['truncated']), (M['MAX_DOCUMENTS'], True))
        self.assertEqual(M['run_query'](database, {'action': 'count', 'collection': 'matches'}), {'count': 250})
        listed = M['run_query'](database, {'action': 'collections'})['collections']
        self.assertEqual(listed, {'matches': 250})

    def test_dates_and_object_ids_round_trip(self):
        from bson import ObjectId
        oid = ObjectId()
        database = Database(documents=[{'_id': oid, 'at': datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)}])
        result = M['run_query'](database, {'action': 'find', 'collection': 'matches', 'filter': {'_id': {'$oid': str(oid)}}})
        self.assertEqual(database['matches'].calls[-1][1], {'_id': oid})
        self.assertEqual(result['documents'][0]['_id'], {'$oid': str(oid)})

    def test_writes_code_and_override_codes_are_refused_before_mongodb_sees_them(self):
        database = Database()
        refused = [
            {'action': 'find', 'collection': 'override_codes'},
            {'action': 'aggregate', 'collection': 'matches', 'pipeline': [{'$lookup': {'from': 'override_codes', 'as': 'x',
                                                                                     'localField': 'a', 'foreignField': 'b'}}]},
            {'action': 'aggregate', 'collection': 'matches', 'pipeline': [{'$unionWith': 'override_codes'}]},
            {'action': 'aggregate', 'collection': 'matches', 'pipeline': [{'$match': {}}, {'$out': 'copy'}]},
            {'action': 'aggregate', 'collection': 'matches', 'pipeline': [{'$merge': {'into': 'matches'}}]},
            {'action': 'find', 'collection': 'matches', 'filter': {'$where': 'this.a == 1'}},
            {'action': 'count', 'collection': 'matches', 'filter': {'$expr': {'$function': {'body': 'x', 'args': [], 'lang': 'js'}}}},
            {'action': 'find', 'collection': 'system.users'},
            {'action': 'find', 'collection': 'matches', 'limit': 201},
            {'action': 'drop', 'collection': 'matches'},
        ]
        for request in refused:
            with self.subTest(request), self.assertRaises(M['Refused']):
                M['run_query'](database, request)
        self.assertEqual(sum(len(c.calls) for c in database.collections.values()), 0)

    def test_a_credential_that_gained_write_access_stops_reads(self):
        writer = Database(privileges=[{'resource': {'db': 'elo_bot', 'collection': ''}, 'actions': ['find', 'insert']}])
        request = {'for': {'channel': CHAT, 'message': MESSAGE}, 'action': 'count', 'collection': 'matches'}
        with self.assertRaisesRegex(M['Refused'], 'not read-only'):
            M['handle'](request, writer, SETTINGS, M['Limiter'](), discord(message()))
        self.assertEqual(writer['matches'].calls, [])

    def test_a_conversation_message_allows_sixty_reads_an_hour(self):
        now = [0.0]
        limiter = M['Limiter'](clock=lambda: now[0])
        for _ in range(M['PER_ANCHOR_HOUR']):
            limiter.take('a')
        limiter.take('b')
        with self.assertRaises(M['Refused']):
            limiter.take('a')
        now[0] = 3601
        limiter.take('a')


def send(path, payload):
    raw = json.dumps(payload).encode()
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        client.connect(str(path))
        client.sendall(struct.pack('!I', len(raw)) + raw)
        size = struct.unpack('!I', client.recv(4))[0]
        data = b''
        while len(data) < size:
            data += client.recv(size - len(data))
        return json.loads(data)


class SocketTests(unittest.TestCase):
    def test_reads_and_refusals_are_answered_and_logged_for_the_owner(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sock, log = root / 'read.sock', root / 'reads.jsonl'
            scope = M['serve'].__globals__
            with patch.dict(scope, {'load_config': lambda path: SETTINGS}):
                process = multiprocessing.get_context('fork').Process(
                    target=M['serve'], args=(sock, os.getuid(), os.getgid(), root / 'auth.json', Database(), log,
                                             CURRENT_CGROUP, discord(message())))
                process.start()
            try:
                for _ in range(200):
                    if sock.exists():
                        break
                    time.sleep(.01)
                self.assertEqual(send(sock, {'action': 'health'}), {'ok': True, 'result': {'status': 'ready', 'database': 'elo_bot'}})
                anchor = {'channel': CHAT, 'message': MESSAGE}
                ok = send(sock, {'for': anchor, 'action': 'count', 'collection': 'matches'})
                self.assertEqual(ok, {'ok': True, 'result': {'count': 3}})
                refused = send(sock, {'for': anchor, 'action': 'find', 'collection': 'override_codes'})
                self.assertFalse(refused['ok'])
                self.assertIn('override codes', refused['error'])
            finally:
                process.terminate()
                process.join(3)
            entries = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual([(e['request']['collection'], e.get('author'), 'refused' in e) for e in entries],
                             [('matches', TRUSTED, False), ('override_codes', None, True)])

    def test_another_account_or_a_process_outside_the_isolated_runtime_is_refused(self):
        self.assertFalse(M['peer_allowed'](os.getpid(), os.getuid(), os.getuid() + 1, CURRENT_CGROUP))
        self.assertFalse(M['peer_allowed'](os.getpid(), os.getuid(), os.getuid(), '/system.slice/other.scope'))
        self.assertTrue(M['peer_allowed'](os.getpid(), os.getuid(), os.getuid(), CURRENT_CGROUP))


class ClientTests(unittest.TestCase):
    def test_for_takes_a_message_link_or_channel_and_message(self):
        expected = {'channel': CHAT, 'message': MESSAGE}
        self.assertEqual(CLIENT['anchor'](f'https://discord.com/channels/1033924790513311756/{CHAT}/{MESSAGE}'), expected)
        self.assertEqual(CLIENT['anchor'](f'{CHAT}/{MESSAGE}'), expected)
        with self.assertRaises(Exception):
            CLIENT['anchor'](MESSAGE)


class InstallTests(unittest.TestCase):
    """The credential reaches only the service's own files, and the service follows it."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base, self.etc = Path(temp.name) / 'owner', Path(temp.name) / 'etc'
        self.base.mkdir()
        self.me = pwd.getpwuid(os.getuid())
        self.calls = []

    def install(self, url):
        source = self.base / 'prod-read.env'
        source.write_text(f'MONGO_DB_URL={url}\n')
        source.chmod(0o600)
        POLICY['install_prod_read'](self.base, os.getuid(), SETTINGS, self.me, self.etc, lambda action: self.calls.append(action))

    def test_a_new_credential_is_installed_privately_and_restarts_the_service(self):
        self.install('mongodb+srv://helio-read:pw@cluster/')
        credential = self.etc / 'credential.env'
        self.assertEqual(credential.read_text(), 'MONGO_DB_URL=mongodb+srv://helio-read:pw@cluster/\n')
        self.assertEqual(credential.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads((self.etc / 'auth.json').read_text()), SETTINGS)
        self.install('mongodb+srv://helio-read:pw@cluster/')
        self.assertEqual(self.calls, ['restart', 'start'])

    def test_an_empty_setting_removes_the_credential_and_stops_the_service(self):
        self.install('mongodb+srv://helio-read:pw@cluster/')
        self.install('')
        self.assertFalse((self.etc / 'credential.env').exists())
        self.assertEqual(self.calls, ['restart', 'stop'])

    def test_a_credential_file_others_can_read_is_refused(self):
        source = self.base / 'prod-read.env'
        source.write_text('MONGO_DB_URL=mongodb://x/\n')
        source.chmod(0o644)
        with self.assertRaises(RuntimeError):
            POLICY['install_prod_read'](self.base, os.getuid(), SETTINGS, self.me, self.etc, lambda action: None)

    def test_the_url_is_rendered_only_into_the_owner_only_file(self):
        values = {**CONFIG['defaults'](), 'HELIO_PROD_READ_MONGO_URL': 'mongodb+srv://helio-read:pw@cluster/'}
        files = CONFIG['generate'](values, Path('/home/someone'))
        holding = [name for name, (data, _) in files.items() if b'helio-read:pw' in data]
        self.assertEqual(holding, ['prod-read.env'])
        self.assertEqual(files['prod-read.env'][1], 0o600)
        self.assertTrue(any('HELIO_PROD_READ_MONGO_URL' in problem
                            for problem in CONFIG['problems']({**values, 'HELIO_PROD_READ_MONGO_URL': 'https://x'}, False)))


if __name__ == '__main__':
    unittest.main()
