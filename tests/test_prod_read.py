import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH
import datetime
import io
import json
import multiprocessing
import os
import pwd
import runpy
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
M = runpy.run_path(str(ROOT / 'scripts/helio_prod_read_service.py'))
CLIENT = runpy.run_path(str(ROOT / 'scripts/helio_prod_read.py'))
POLICY = runpy.run_path(str(ROOT / 'scripts/helio_owner_policy.py'))
CONFIG = runpy.run_path(str(ROOT / 'scripts/helio_config.py'))
CURRENT_CGROUP = Path('/proc/self/cgroup').read_text().strip().split(':', 2)[2]
OWNER, TRUSTED, STAFF = '111111111111111111', '222222222222222222', '333333333333333333'
CHAT, THREAD, NORMAL, MESSAGE = '500000000000000001', '500000000000000002', '500000000000000003', '600000000000000001'
OWNER_DM, OTHER_DM = '500000000000000004', '500000000000000005'
SETTINGS = {'token': 't', 'owner': OWNER, 'channels': [CHAT]}
ANCHOR = {'channel': CHAT, 'message': MESSAGE}
# MongoDB's built-in read role exactly as Atlas reported it for `read@elo_bot` on 2026-12-07.
ACTIONS = ['changeStream', 'collStats', 'dbHash', 'dbStats', 'find', 'killCursors', 'listCollections', 'listIndexes',
           'listSearchIndexes', 'planCacheRead']
READ = [{'resource': {'db': 'elo_bot', 'collection': ''}, 'actions': ACTIONS},
        {'resource': {'db': 'elo_bot', 'collection': 'system.js'}, 'actions': ACTIONS}]


def auth(privileges):
    return {'authenticatedUsers': [{'user': 'helio-read', 'db': 'admin'}], 'authenticatedUserPrivileges': privileges}


class Collection:
    def __init__(self, documents, delay=0.0):
        self.documents, self.delay, self.calls = documents, delay, []

    def find(self, query, projection=None, **options):
        self.calls.append(('find', query, projection, options))
        return iter(self.documents[:options['limit']])

    def aggregate(self, pipeline, **options):
        self.calls.append(('aggregate', pipeline, options))
        time.sleep(self.delay)
        if '$sample' in pipeline[0]:
            return iter(self.documents[:pipeline[0]['$sample']['size']])
        return iter(self.documents[:pipeline[-1]['$limit']])

    def count_documents(self, query, **options):
        self.calls.append(('count', query, options))
        return len(self.documents)

    def estimated_document_count(self):
        return len(self.documents)

    def list_indexes(self):
        return iter([{'key': {'_id': 1}}, {'key': {'time': -1}}])


class Database:
    def __init__(self, privileges=READ, documents=None, delay=0.0, views=None):
        self.privileges, self.commands, self.views = privileges, 0, views or {}
        self.collections = {'matches': Collection(documents or [{'_id': i, 'time': i} for i in range(3)], delay),
                            'override_codes': Collection([{'code': 'secret'}])}

    def command(self, _):
        self.commands += 1
        return {'authInfo': auth(self.privileges)}

    def list_collection_names(self):
        return [*self.collections, *self.views, 'system.views']

    def list_collections(self, filter):
        return iter([{'name': name, 'type': 'view', 'options': options} for name, options in self.views.items()])

    def __getitem__(self, name):
        return self.collections.setdefault(name, Collection([]))


def message(author=TRUSTED, channel=CHAT, hours_ago=1, **extra):
    sent = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_ago)
    return {'id': MESSAGE, 'channel_id': channel, 'author': {'id': author}, 'timestamp': sent.isoformat(), **extra}


class Discord:
    """Discord's message and channel endpoints, counting message reads."""

    def __init__(self, found, channels=None):
        self.found, self.reads = found, 0
        self.channels = channels or {CHAT: {'id': CHAT, 'type': 0}, NORMAL: {'id': NORMAL, 'type': 0},
                                     THREAD: {'id': THREAD, 'type': 11, 'parent_id': CHAT},
                                     OWNER_DM: {'id': OWNER_DM, 'type': 1, 'recipients': [{'id': OWNER}]},
                                     OTHER_DM: {'id': OTHER_DM, 'type': 1, 'recipients': [{'id': STAFF}]}}

    def __call__(self, path, token):
        if '/messages/' in path:
            self.reads += 1
            return self.found
        return self.channels[path.rsplit('/', 1)[1]]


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

    def test_a_credential_that_gained_write_access_stops_reads_within_the_recheck_window(self):
        now = [0.0]
        database = Database()
        reader = M['Reader'](database, Discord(message()), clock=lambda: now[0])
        request = {'for': ANCHOR, 'action': 'count', 'collection': 'matches'}
        reader.handle(request, SETTINGS)
        reader.handle(request, SETTINGS)
        self.assertEqual(database.commands, 1)  # checked once, not on every read
        database.privileges = [{'resource': {'db': 'elo_bot', 'collection': ''}, 'actions': ['find', 'insert']}]
        now[0] = M['PRIVILEGE_RECHECK_S'] + 1
        with self.assertRaisesRegex(M['Refused'], 'not read-only'):
            reader.handle(request, SETTINGS)
        self.assertEqual(len(database['matches'].calls), 2)


class AnchorTests(unittest.TestCase):
    def verify(self, found, anchor=None, **kwargs):
        reader = M['Reader'](Database(), Discord(found, **kwargs))
        return reader.verify(anchor or {'channel': found['channel_id'], 'message': MESSAGE}, SETTINGS)

    def test_anyone_in_the_trusted_chat_or_its_thread_or_the_owner_in_their_dm_qualifies(self):
        self.assertEqual(self.verify(message()), TRUSTED)
        self.assertEqual(self.verify(message(author=STAFF)), STAFF)
        self.assertEqual(self.verify(message(author=STAFF, channel=THREAD)), STAFF)
        self.assertEqual(self.verify(message(author=OWNER, channel=OWNER_DM)), OWNER)

    def test_every_other_conversation_is_refused_with_its_reason(self):
        cases = {
            "Helio's own or another bot's message": ({**message(), 'author': {'id': STAFF, 'bot': True}}, 'bot or webhook'),
            'a webhook posting as a person': (message(webhook_id='1'), 'bot or webhook'),
            'a normal chat': (message(channel=NORMAL), 'not in the trusted chat'),
            "someone else's DM with Helio": (message(author=STAFF, channel=OTHER_DM), 'not in the trusted chat'),
            'more than a day old': (message(hours_ago=25), 'more than a day old'),
        }
        for name, (found, reason) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(M['Refused'], reason):
                self.verify(found)
        other_thread = {NORMAL: {'id': NORMAL, 'type': 11, 'parent_id': NORMAL}}
        # A channel's parent is its category: only a thread's parent is the trusted chat itself.
        channel_in_category = {NORMAL: {'id': NORMAL, 'type': 0, 'parent_id': CHAT}}
        group_dm = {NORMAL: {'id': NORMAL, 'type': 3, 'recipients': [{'id': OWNER}, {'id': STAFF}]},
                    OWNER_DM: {'id': OWNER_DM, 'type': 1, 'recipients': [{'id': OWNER}, {'id': STAFF}]}}
        for channels in (other_thread, channel_in_category, group_dm):
            with self.subTest(channels), self.assertRaisesRegex(M['Refused'], 'not in the trusted chat'):
                self.verify(message(author=OWNER, channel=NORMAL), channels=channels)
        with self.assertRaisesRegex(M['Refused'], 'not in the trusted chat'):
            self.verify(message(author=OWNER, channel=OWNER_DM), channels=group_dm)
        with self.assertRaisesRegex(M['Refused'], 'not found'):
            self.verify(message(), anchor={'channel': NORMAL, 'message': MESSAGE})

    def test_a_verified_message_is_not_refetched_for_every_read_but_channel_changes_apply_at_once(self):
        now = [0.0]
        discord = Discord(message())
        reader = M['Reader'](Database(), discord, clock=lambda: now[0])
        for _ in range(50):
            reader.verify(ANCHOR, SETTINGS)
        self.assertEqual(discord.reads, 1)
        now[0] = M['ANCHOR_RECHECK_S'] + 1
        reader.verify(ANCHOR, SETTINGS)
        self.assertEqual(discord.reads, 2)
        with self.assertRaisesRegex(M['Refused'], 'not in the trusted chat'):
            reader.verify(ANCHOR, {**SETTINGS, 'channels': []})

    def test_a_message_allows_six_hundred_reads_an_hour(self):
        now = [0.0]
        reader = M['Reader'](Database(), Discord(message()), clock=lambda: now[0])
        for _ in range(M['PER_ANCHOR_HOUR']):
            reader.take('a')
        reader.take('b')
        with self.assertRaises(M['Refused']):
            reader.take('a')
        now[0] = 3601
        reader.take('a')


class QueryTests(unittest.TestCase):
    def test_find_count_and_aggregate_return_extended_json_capped_with_a_flag(self):
        database = Database(documents=[{'_id': i} for i in range(250)])
        found = M['run_query'](database, {'action': 'find', 'collection': 'matches', 'filter': {'_id': {'$gte': 0}},
                                          'sort': {'time': -1}, 'limit': 2})
        self.assertEqual(found, {'documents': [{'_id': 0}, {'_id': 1}], 'truncated': True})
        call = database['matches'].calls[-1]
        self.assertEqual((call[3]['sort'], call[3]['max_time_ms']), ([('time', -1)], 30000))
        aggregated = M['run_query'](database, {'action': 'aggregate', 'collection': 'matches',
                                               'pipeline': [{'$match': {}}], 'timeout': 120})
        self.assertEqual((len(aggregated['documents']), aggregated['truncated']), (M['MAX_DOCUMENTS'], True))
        self.assertEqual(database['matches'].calls[-1][2]['maxTimeMS'], 120000)
        self.assertEqual(M['run_query'](database, {'action': 'count', 'collection': 'matches'}), {'count': 250})
        self.assertEqual(M['run_query'](database, {'action': 'collections'})['collections'], {'matches': 250})

    def test_describe_shows_indexes_and_the_stored_field_shapes(self):
        documents = [{'_id': 1, 'time': 1796000000, 'players': {'a': {'stars': 3}}, 'tags': ['x']},
                     {'_id': 2, 'time': 1796000001.5, 'players': {}, 'note': None}]
        described = M['run_query'](Database(documents=documents), {'action': 'describe', 'collection': 'matches'})
        self.assertEqual((described['count'], described['sampled']), (2, 2))
        self.assertEqual(described['indexes'], [{'_id': 1}, {'time': -1}])
        fields = described['fields']
        self.assertEqual(fields['time'], {'types': {'int': 1, 'double': 1}, 'present': 1.0})
        self.assertEqual(fields['players.a.stars'], {'types': {'int': 1}, 'present': 0.5})
        self.assertEqual((fields['tags']['types'], fields['tags[]']['types']), ({'array': 1}, {'string': 1}))
        self.assertEqual(fields['note']['types'], {'null': 1})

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
            {'action': 'describe', 'collection': 'override_codes'},
            {'action': 'export', 'collection': 'override_codes'},
            {'action': 'aggregate', 'collection': 'matches', 'pipeline': [{'$lookup': {'from': 'override_codes', 'as': 'x',
                                                                                     'localField': 'a', 'foreignField': 'b'}}]},
            {'action': 'aggregate', 'collection': 'matches', 'pipeline': [{'$unionWith': 'override_codes'}]},
            {'action': 'aggregate', 'collection': 'matches', 'pipeline': [{'$match': {}}, {'$out': 'copy'}]},
            {'action': 'export', 'collection': 'matches', 'pipeline': [{'$merge': {'into': 'matches'}}]},
            {'action': 'find', 'collection': 'matches', 'filter': {'$where': 'this.a == 1'}},
            {'action': 'count', 'collection': 'matches', 'filter': {'$expr': {'$function': {'body': 'x', 'args': [], 'lang': 'js'}}}},
            {'action': 'find', 'collection': 'system.users'},
            {'action': 'find', 'collection': 'matches', 'limit': 201},
            {'action': 'find', 'collection': 'matches', 'timeout': 121},
            {'action': 'export', 'collection': 'matches', 'limit': 100_001},
            {'action': 'drop', 'collection': 'matches'},
        ]
        for request in refused:
            with self.subTest(request), self.assertRaises(M['Refused']):
                result = M['run_query'](database, request)
                next(result, None)  # an export only touches MongoDB once consumed
        self.assertEqual(sum(len(c.calls) for c in database.collections.values()), 0)


    def test_views_that_read_override_codes_are_hidden_like_the_collection(self):
        views = {'codes_view': {'viewOn': 'override_codes', 'pipeline': []},
                 'codes_summary': {'viewOn': 'codes_view', 'pipeline': [{'$project': {'code': 1}}]},
                 'joined': {'viewOn': 'matches', 'pipeline': [{'$lookup': {'from': 'codes_summary', 'as': 'c'}}]},
                 'recent': {'viewOn': 'matches', 'pipeline': [{'$sort': {'time': -1}}]}}
        database = Database(views=views)
        self.assertEqual(sorted(M['run_query'](database, {'action': 'collections'})['collections']), ['matches', 'recent'])
        for request in ({'action': 'find', 'collection': 'joined'},
                        {'action': 'aggregate', 'collection': 'matches', 'pipeline': [{'$unionWith': 'codes_summary'}]}):
            with self.subTest(request), self.assertRaisesRegex(M['Refused'], 'override codes'):
                M['run_query'](database, request)

    def test_export_batches_stay_small_whatever_the_document_size(self):
        documents = ({'_id': i, 'blob': 'z' * 100_000} for i in range(120))
        with patch.dict(M['stream'].__globals__, {'EXPORT_BATCH_BYTES': 1_000_000}):
            batches = list(M['stream'](documents, 1000))
        self.assertEqual(sum(map(len, batches)), 120)
        self.assertLessEqual(max(len(json.dumps(batch)) for batch in batches), 1_200_000)

    def test_an_audit_line_stays_valid_json_however_long_the_request(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / 'reads.jsonl'
            request = {'action': 'aggregate', 'pipeline': [{'$match': {'note': 'n' * 10_000}}]}
            M['audit'](log, threading.Lock(), {'request': request, 'refused': 'x'})
            entry = json.loads(log.read_text())
        self.assertTrue(entry['request'].startswith('{"action":"aggregate"'))
        self.assertEqual(entry['refused'], 'x')


def serve(test, database, discord):
    temp = tempfile.TemporaryDirectory()
    test.addCleanup(temp.cleanup)
    root = Path(temp.name)
    sock, log = root / 'read.sock', root / 'reads.jsonl'
    with patch.dict(M['serve'].__globals__, {'load_config': lambda path: SETTINGS}):
        process = multiprocessing.get_context('fork').Process(
            target=M['serve'], args=(sock, os.getuid(), os.getgid(), root / 'auth.json', database, log, CURRENT_CGROUP, discord))
        process.start()

    def stop():
        process.terminate()
        process.join(3)
    test.addCleanup(stop)
    for _ in range(300):
        if sock.exists():
            break
        time.sleep(.01)
    return root, sock, log


def ask(sock, request):
    return list(CLIENT['frames'](request, str(sock)))


class SocketTests(unittest.TestCase):
    def test_reads_and_refusals_are_answered_and_logged_for_the_owner(self):
        _, sock, log = serve(self, Database(), Discord(message()))
        self.assertEqual(ask(sock, {'action': 'health'}), [{'ok': True, 'result': {'status': 'ready', 'database': 'elo_bot'}}])
        self.assertEqual(ask(sock, {'for': ANCHOR, 'action': 'count', 'collection': 'matches'}),
                         [{'ok': True, 'result': {'count': 3}}])
        refused = ask(sock, {'for': ANCHOR, 'action': 'find', 'collection': 'override_codes'})[-1]
        self.assertIn('override codes', refused['error'])
        time.sleep(.1)
        entries = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual([(json.loads(e['request'])['collection'], e.get('author'), 'refused' in e) for e in entries],
                         [('matches', TRUSTED, False), ('override_codes', None, True)])

    def test_a_long_analysis_does_not_hold_up_a_quick_lookup(self):
        _, sock, _ = serve(self, Database(delay=1.5), Discord(message()))
        slow = threading.Thread(target=ask, args=(sock, {'for': ANCHOR, 'action': 'aggregate', 'collection': 'matches',
                                                         'pipeline': [{'$match': {}}]}))
        slow.start()
        time.sleep(.2)
        started = time.monotonic()
        self.assertEqual(ask(sock, {'for': ANCHOR, 'action': 'count', 'collection': 'matches'})[-1]['result'], {'count': 3})
        self.assertLess(time.monotonic() - started, 1.0)
        slow.join(5)

    def test_running_exports_leave_room_for_quick_lookups(self):
        _, sock, _ = serve(self, Database(delay=1.5), Discord(message()))
        exports = [threading.Thread(target=ask, args=(sock, {'for': ANCHOR, 'action': 'export', 'collection': 'matches',
                                                              'pipeline': [{'$match': {}}]})) for _ in range(4)]
        for thread in exports:
            thread.start()
        time.sleep(.3)
        started = time.monotonic()
        self.assertEqual(ask(sock, {'for': ANCHOR, 'action': 'count', 'collection': 'matches'})[-1]['result'], {'count': 3})
        self.assertLess(time.monotonic() - started, 1.0)
        for thread in exports:
            thread.join(10)

    def test_an_export_streams_to_a_private_file_and_says_when_it_stopped_at_the_limit(self):
        root, sock, log = serve(self, Database(documents=[{'_id': i, 'v': 'x' * 20} for i in range(1200)]), Discord(message()))
        scope = CLIENT['export'].__globals__
        with patch.dict(scope, {'SOCKET': str(sock), 'DATA': root / 'data'}), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(CLIENT['main'](['export', '--for', f'{CHAT}/{MESSAGE}', '--collection', 'matches', '--limit', '1100']), 0)
        path = Path(out.getvalue().split(' to ', 1)[1].split(' (')[0].strip())
        lines = path.read_text().splitlines()
        self.assertEqual((len(lines), json.loads(lines[-1])), (1100, {'_id': 1099, 'v': 'x' * 20}))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertIn('stopped at the limit', out.getvalue())

    def test_an_export_that_fails_midway_leaves_no_file_that_looks_complete(self):
        from pymongo.errors import OperationFailure

        def failing(*args, **kwargs):
            yield from ({'_id': i} for i in range(600))
            raise OperationFailure('operation exceeded time limit', 50, {'errmsg': 'operation exceeded time limit'})
        database = Database()
        database['matches'].find = failing
        root, sock, _ = serve(self, database, Discord(message()))
        earlier = root / 'earlier.jsonl'
        earlier.write_text('{"_id":"kept"}\n')
        for out in ([], ['--out', str(earlier)]):
            with self.subTest(out), patch.dict(CLIENT['export'].__globals__, {'SOCKET': str(sock), 'DATA': root / 'data'}), \
                    redirect_stdout(io.StringIO()), patch('sys.stderr', new_callable=io.StringIO) as error:
                self.assertEqual(CLIENT['main'](['export', '--for', f'{CHAT}/{MESSAGE}', '--collection', 'matches', *out]), 1)
            self.assertIn('exceeded time limit', error.getvalue())
        self.assertEqual(list((root / 'data').iterdir()), [])
        self.assertEqual(sorted(path.name for path in root.iterdir() if path.suffix != '.sock'),
                         ['data', 'earlier.jsonl', 'reads.jsonl'])
        self.assertEqual(earlier.read_text(), '{"_id":"kept"}\n')

    def test_another_account_or_a_process_outside_the_isolated_runtime_is_refused(self):
        self.assertFalse(M['peer_allowed'](os.getpid(), os.getuid(), os.getuid() + 1, CURRENT_CGROUP))
        self.assertFalse(M['peer_allowed'](os.getpid(), os.getuid(), os.getuid(), '/system.slice/other.scope'))
        self.assertTrue(M['peer_allowed'](os.getpid(), os.getuid(), os.getuid(), CURRENT_CGROUP))


class ClientTests(unittest.TestCase):
    def test_a_broken_or_oversized_reply_is_an_error_not_a_crash_or_a_huge_read(self):
        for reply in (struct.pack('!I', 5) + b'{"ok"', struct.pack('!I', 4) + b'[1] ', struct.pack('!I', 2**31)):
            with self.subTest(reply), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / 'read.sock'
                with socket.socket(socket.AF_UNIX) as server:
                    server.bind(str(path))
                    server.listen()

                    def answer():
                        conn, _ = server.accept()
                        with conn:
                            conn.recv(4096)
                            conn.sendall(reply)
                    threading.Thread(target=answer, daemon=True).start()
                    with self.assertRaisesRegex(CLIENT['ReadError'], 'broken reply'):
                        ask(path, {'action': 'health'})

    def test_for_takes_a_message_link_or_channel_and_message(self):
        self.assertEqual(CLIENT['anchor'](f'https://discord.com/channels/1033924790513311756/{CHAT}/{MESSAGE}'), ANCHOR)
        self.assertEqual(CLIENT['anchor'](f'{CHAT}/{MESSAGE}'), ANCHOR)
        self.assertEqual(CLIENT['anchor'](f'https://discord.com/channels/@me/{CHAT}/{MESSAGE}'), ANCHOR)
        with self.assertRaises(Exception):
            CLIENT['anchor'](MESSAGE)

    def test_a_long_result_is_saved_to_a_file_and_only_its_start_printed(self):
        documents = [{'_id': i, 'note': 'y' * 300} for i in range(200)]
        with tempfile.TemporaryDirectory() as temp, patch.dict(CLIENT['show'].__globals__, {'DATA': Path(temp)}):
            with redirect_stdout(io.StringIO()) as out:
                CLIENT['show']({'documents': documents, 'truncated': True}, 'matches')
            printed = out.getvalue().splitlines()
            saved = next(Path(temp).iterdir())
            self.assertEqual(len(saved.read_text().splitlines()), 200)
        self.assertEqual(len(printed), CLIENT['PREVIEW'] + 2)
        self.assertTrue(printed[-2].startswith('PROD_READ_SAVED 200 documents'))
        self.assertTrue(printed[-1].startswith('PROD_READ_TRUNCATED'))


class InstallTests(unittest.TestCase):
    """The credential reaches only the service's own files, and the service follows it."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base, self.etc = Path(temp.name) / 'owner', Path(temp.name) / 'etc'
        self.base.mkdir()
        self.me = pwd.getpwuid(os.getuid())
        self.calls, self.failing = [], set()

    def systemctl(self, action):
        self.calls.append(action)
        return subprocess.CompletedProcess([], 1 if action in self.failing else 0, b'', b'unit failed')

    def install(self, url):
        source = self.base / 'prod-read.env'
        source.write_text(f'MONGO_DB_URL={url}\n')
        source.chmod(0o600)
        POLICY['install_prod_read'](self.base, os.getuid(), SETTINGS, self.me, self.etc, self.systemctl)

    def test_a_new_credential_is_installed_privately_and_restarts_the_service(self):
        self.install('mongodb+srv://helio-read:pw@cluster/')
        credential = self.etc / 'credential.env'
        self.assertEqual(credential.read_text(), 'MONGO_DB_URL=mongodb+srv://helio-read:pw@cluster/\n')
        self.assertEqual(credential.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads((self.etc / 'auth.json').read_text()), SETTINGS)
        self.install('mongodb+srv://helio-read:pw@cluster/')
        self.assertEqual(self.calls, ['restart', 'start'])

    def test_unchanged_reader_settings_can_be_published_with_read_only_service_files(self):
        self.install('mongodb://local/')
        with patch('os.chown', side_effect=OSError("read-only")), patch('os.replace', side_effect=OSError("read-only")):
            self.install('mongodb://local/')
        self.assertEqual(self.calls, ['restart', 'start'])

    def test_an_empty_setting_removes_the_credential_and_stops_the_service(self):
        self.install('mongodb+srv://helio-read:pw@cluster/')
        self.install('')
        self.assertEqual(list(self.etc.iterdir()), [])
        self.install('')  # a service left running by an earlier failed stop is still stopped
        self.assertEqual(self.calls, ['restart', 'stop', 'stop'])

    def test_a_failed_stop_keeps_the_credential_and_fails_loudly(self):
        self.install('mongodb+srv://helio-read:pw@cluster/')
        self.failing.add('stop')
        with self.assertRaisesRegex(RuntimeError, 'Could not stop'):
            self.install('')
        self.assertTrue((self.etc / 'credential.env').exists())

    def test_a_service_that_will_not_start_is_reported_without_blocking_helio(self):
        self.failing.add('restart')
        with patch('sys.stderr', new_callable=io.StringIO) as error:
            self.install('mongodb+srv://helio-read:pw@cluster/')
        self.assertIn('did not start: unit failed', error.getvalue())

    def test_a_credential_file_others_can_read_is_refused(self):
        source = self.base / 'prod-read.env'
        source.write_text('MONGO_DB_URL=mongodb://x/\n')
        source.chmod(0o644)
        with self.assertRaises(RuntimeError):
            POLICY['install_prod_read'](self.base, os.getuid(), SETTINGS, self.me, self.etc, self.systemctl)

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
