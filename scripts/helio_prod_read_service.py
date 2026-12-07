#!/usr/bin/env python3
"""Read-only production Elo Bot data for conversations the owner or a trusted user holds in the trusted chat.

Runs as its own account with a credential the agent never sees. Every query names the Discord message it serves;
the service checks that message on Discord and refuses unless the owner or a trusted user sent it within the last
day in a trusted channel or one of its threads. MongoDB must report that the credential can only read elo_bot, and
only find, count, aggregate, describe and export run, without stages that write or execute code. Reads go to a
secondary when the cluster has one and run side by side, so a long analysis never stalls a quick lookup.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import os
import re
import socket
import stat
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

SCOPE = '/system.slice/helio-isolated.scope'
DATABASE = 'elo_bot'
ID = re.compile(r'[0-9]{5,30}')
COLLECTION = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,119}')
# The actions of MongoDB's built-in read role; anything else means the credential could change data.
# MongoDB's built-in read role; Atlas 8 adds planCacheRead.
READ_ACTIONS = {'changeStream', 'collStats', 'dbHash', 'dbStats', 'find', 'killCursors', 'listCollections',
                'listIndexes', 'listSearchIndexes', 'planCacheRead'}
# Live admin override codes: holding one is holding the override.
HIDDEN = {'override_codes'}
# Stages and operators that write or run code. The credential already cannot write; this keeps the request honest.
FORBIDDEN = {'$out', '$merge', '$where', '$function', '$accumulator'}
ANCHOR_AGE = datetime.timedelta(hours=24)
# A verified message is re-checked on Discord after this long, so an analysis does not hit Discord's rate limits.
ANCHOR_RECHECK_S = 600
# Privileges are re-read from MongoDB at least this often; a widened Atlas user stops reads within five minutes.
PRIVILEGE_RECHECK_S = 300
PER_ANCHOR_HOUR = 600  # a runaway-loop guard, not a budget for real analysis
CONCURRENT = 4
MAX_DOCUMENTS = 200
MAX_BYTES = 1024 * 1024
EXPORT_DOCUMENTS = 100_000
EXPORT_BYTES = 200 * 1024 * 1024
EXPORT_BATCH = 500
EXPORT_BATCH_BYTES = 4 * 1024 * 1024
EXPORT_SLOTS = 2  # of CONCURRENT: two reads always stay free for quick lookups
MAX_CONNECTIONS = 16
TIMEOUT_S = {'default': 30, 'max': 120, 'export_default': 300, 'export_max': 600}
SAMPLE = 300
MAX_FIELDS = 200
MAX_REQUEST = 256 * 1024


class Refused(Exception):
    pass


def read_only(auth: object) -> bool:
    """True only when MongoDB reports an authenticated identity whose every privilege is a read action on elo_bot."""
    if not isinstance(auth, dict) or not auth.get('authenticatedUsers'):
        return False
    privileges = auth.get('authenticatedUserPrivileges')
    if not isinstance(privileges, list) or not privileges:
        return False
    for privilege in privileges:
        resource = privilege.get('resource') if isinstance(privilege, dict) else None
        actions = privilege.get('actions') if isinstance(privilege, dict) else None
        if not isinstance(resource, dict) or set(resource) != {'db', 'collection'} or resource['db'] != DATABASE:
            return False
        if not isinstance(actions, list) or not set(actions) <= READ_ACTIONS:
            return False
    return True


def check_database(database) -> None:
    auth = database.command({'connectionStatus': 1, 'showPrivileges': True}).get('authInfo', {})
    if not read_only(auth):
        raise Refused('the production credential is not read-only on elo_bot; fix the Atlas user')


def get_json(path: str, token: str) -> dict:
    request = urllib.request.Request('https://discord.com/api/v10' + path, headers={
        'Authorization': 'Bot ' + token, 'User-Agent': 'DiscordBot (https://discord.com, 1.0)'})
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            return json.load(response)
    except (OSError, ValueError, urllib.error.URLError):
        raise Refused('Discord could not confirm the conversation message') from None


def check_anchor(anchor: dict, config: dict, fetch=get_json) -> tuple[str, datetime.datetime]:
    """The author and send time of a qualifying conversation message, or Refused saying why it does not qualify."""
    token = config['token']
    message = fetch(f"/channels/{anchor['channel']}/messages/{anchor['message']}", token)
    author = message.get('author') or {}
    if message.get('id') != anchor['message'] or message.get('channel_id') != anchor['channel']:
        raise Refused('the conversation message was not found')
    if author.get('bot') or message.get('webhook_id') or str(author.get('id')) not in {config['owner'], *config['trusted']}:
        raise Refused('the conversation message is not from the owner or a trusted user')
    channel = fetch(f"/channels/{anchor['channel']}", token)
    # A listed text, announcement or thread channel, or a thread whose parent is listed; never a category.
    listed = anchor['channel'] in config['channels'] and channel.get('type') in (0, 5, 10, 11, 12)
    threaded = channel.get('type') in (10, 11, 12) and str(channel.get('parent_id')) in config['channels']
    # The owner's own DM with Helio, for the owner's messages only: a trusted user's DM does not qualify.
    owner_dm = (channel.get('type') == 1 and str(author.get('id')) == config['owner']
                and [str(user.get('id')) for user in channel.get('recipients') or []] == [config['owner']])
    if not (listed or threaded or owner_dm):
        raise Refused('the conversation is not in the trusted chat or the owner\'s DM')
    return str(author['id']), datetime.datetime.fromisoformat(str(message.get('timestamp')))


def mentions(value: object, names: set[str], hidden: set[str] = HIDDEN) -> bool:
    """Whether a query uses one of these operator names as a key or names a hidden collection anywhere."""
    if isinstance(value, dict):
        return any(key in names or mentions(item, names, hidden) for key, item in value.items())
    if isinstance(value, list):
        return any(mentions(item, names, hidden) for item in value)
    return isinstance(value, str) and value in hidden


def hidden_names(database) -> set[str]:
    """The hidden collections plus every view that reads one of them, directly or through other views."""
    views = {info['name']: info.get('options', {}) for info in database.list_collections(filter={'type': 'view'})}
    hidden = set(HIDDEN)
    while True:
        more = {name for name, options in views.items() if name not in hidden and mentions(options, set(), hidden)}
        if not more:
            return hidden
        hidden |= more


def encode(document) -> dict:
    from bson import json_util
    return json.loads(json_util.dumps(document, json_options=json_util.RELAXED_JSON_OPTIONS))


def shape(documents) -> tuple[dict, int]:
    """Field paths (nested objects joined with '.', array items as '[]') with their types and how often they occur."""
    seen: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)

    def walk(value, path: str, depth: int) -> None:
        kind = {dict: 'object', list: 'array', type(None): 'null', bool: 'bool', str: 'string', float: 'double',
                int: 'int', datetime.datetime: 'date'}.get(type(value), type(value).__name__)
        seen[path][kind] += 1
        if depth >= 4:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, f'{path}.{key}' if path else key, depth + 1)
        elif isinstance(value, list) and value:
            walk(value[0], path + '[]', depth + 1)

    count = 0
    for document in documents:
        count += 1
        for key, item in document.items():
            walk(item, key, 1)
    fields = {path: {'types': dict(kinds), 'present': round(sum(kinds.values()) / count, 2)}
              for path, kinds in sorted(seen.items())}
    return dict(list(fields.items())[:MAX_FIELDS]), count


def query_of(request: dict, database, hidden: set[str]):
    """The collection and decoded query parts of a request, refusing hidden collections, writes and code."""
    from bson import json_util

    name = request.get('collection')
    if not isinstance(name, str) or not COLLECTION.fullmatch(name) or name.startswith('system.'):
        raise Refused('name a collection')
    if name in hidden:
        raise Refused(f'{name} holds or exposes live override codes and is never read')
    # Extended JSON in, so filters can say {"$oid": ...} or {"$date": ...}.
    query = json_util.loads(json.dumps({key: request[key] for key in ('filter', 'projection', 'sort', 'pipeline')
                                        if request.get(key) is not None}))
    if mentions(query, FORBIDDEN, hidden):
        raise Refused('the query writes, runs code or reads override codes')
    if 'pipeline' in query and (not isinstance(query['pipeline'], list) or
                                not all(isinstance(stage, dict) for stage in query['pipeline'])):
        raise Refused('the pipeline must be a list of stages')
    return database[name], query


def bounded(value: object, low: int, high: int, default: int, what: str) -> int:
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise Refused(f'{what} must be {low} to {high}')
    return value


def cursor(collection, query: dict, limit: int, timeout_ms: int, batch: int | None = None):
    if 'pipeline' in query:
        return collection.aggregate([*query['pipeline'], {'$limit': limit}], maxTimeMS=timeout_ms,
                                    **({'batchSize': batch} if batch else {}))
    return collection.find(query.get('filter') or {}, query.get('projection'), limit=limit,
                           sort=list((query.get('sort') or {}).items()) or None, max_time_ms=timeout_ms,
                           **({'batch_size': batch} if batch else {}))


def run_query(database, request: dict, hidden: set[str] | None = None):
    """A result, or for an export a generator of document batches that returns its summary."""
    hidden = hidden_names(database) if hidden is None else hidden
    action = request.get('action')
    if action == 'collections':
        names = sorted(name for name in database.list_collection_names()
                       if name not in hidden and not name.startswith('system.'))
        return {'collections': {name: database[name].estimated_document_count() for name in names}}
    collection, query = query_of(request, database, hidden)
    export = action == 'export'
    timeout_ms = 1000 * bounded(request.get('timeout'), 1, TIMEOUT_S['export_max' if export else 'max'],
                                TIMEOUT_S['export_default' if export else 'default'], 'timeout')
    if action == 'count':
        return {'count': collection.count_documents(query.get('filter') or {}, maxTimeMS=timeout_ms)}
    if action == 'describe':
        fields, sampled = shape(collection.aggregate([{'$sample': {'size': SAMPLE}}], maxTimeMS=timeout_ms))
        return {'count': collection.estimated_document_count(), 'sampled': sampled,
                'indexes': [dict(index['key']) for index in collection.list_indexes()], 'fields': fields}
    if action == 'export':
        limit = bounded(request.get('limit'), 1, EXPORT_DOCUMENTS, EXPORT_DOCUMENTS, 'limit')
        return stream(cursor(collection, query, limit + 1, timeout_ms, EXPORT_BATCH), limit)
    if action not in ('find', 'aggregate') or (action == 'aggregate') != ('pipeline' in query):
        raise Refused('action must be collections, describe, count, find (with --filter) or aggregate (with --pipeline)')
    limit = bounded(request.get('limit'), 1, MAX_DOCUMENTS, 50 if action == 'find' else MAX_DOCUMENTS, 'limit')
    documents, size, truncated = [], 0, False
    for document in cursor(collection, query, limit + 1, timeout_ms):
        encoded = encode(document)
        size += len(json.dumps(encoded, separators=(',', ':')))
        if len(documents) == limit or size > MAX_BYTES:
            truncated = True
            break
        documents.append(encoded)
    return {'documents': documents, 'truncated': truncated}


def stream(documents, limit: int):
    batch, count, size, batch_size = [], 0, 0, 0
    for document in documents:
        encoded = encode(document)
        length = len(json.dumps(encoded, separators=(',', ':')))
        size += length
        if count == limit or size > EXPORT_BYTES:
            break
        batch.append(encoded)
        count, batch_size = count + 1, batch_size + length
        if len(batch) == EXPORT_BATCH or batch_size >= EXPORT_BATCH_BYTES:
            yield batch
            batch, batch_size = [], 0
    else:
        if batch:
            yield batch
        return {'exported': count, 'truncated': False}
    if batch:
        yield batch
    return {'exported': count, 'truncated': True}


class Reader:
    """State shared by the connection threads: the database, the per-message budget and the verification caches."""

    def __init__(self, database, fetch=get_json, clock=time.monotonic):
        self.database, self.fetch, self.clock = database, fetch, clock
        self.lock = threading.Lock()
        self.reads: dict[str, collections.deque] = collections.defaultdict(collections.deque)
        self.anchors: dict[tuple, tuple[str, datetime.datetime, float]] = {}
        self.privileges_checked = None
        self.hidden = set(HIDDEN)

    def verify(self, anchor: object, config: dict) -> str:
        if not isinstance(anchor, dict) or set(anchor) != {'channel', 'message'} or \
                not all(isinstance(anchor[key], str) and ID.fullmatch(anchor[key]) for key in anchor):
            raise Refused('--for must name a Discord channel and message')
        # The settings are part of the key, so removing a trusted user or channel takes effect at once.
        key = (anchor['channel'], anchor['message'], json.dumps(config, sort_keys=True))
        cached = self.anchors.get(key)
        if cached is None or self.clock() - cached[2] > ANCHOR_RECHECK_S:
            author, sent = check_anchor(anchor, config, self.fetch)
            cached = self.anchors[key] = (author, sent, self.clock())
        if datetime.datetime.now(datetime.timezone.utc) - cached[1] > ANCHOR_AGE:
            raise Refused('the conversation message is more than a day old; read for a current message')
        return cached[0]

    def take(self, key: str) -> None:
        with self.lock:
            now, times = self.clock(), self.reads[key]
            while times and now - times[0] > 3600:
                times.popleft()
            if len(times) >= PER_ANCHOR_HOUR:
                raise Refused(f'more than {PER_ANCHOR_HOUR} reads for this message in an hour')
            times.append(now)

    def check_privileges(self) -> None:
        if self.privileges_checked is None or self.clock() - self.privileges_checked > PRIVILEGE_RECHECK_S:
            check_database(self.database)
            self.hidden = hidden_names(self.database)
            self.privileges_checked = self.clock()

    def handle(self, request: object, config: dict):
        if request == {'action': 'health'}:
            check_database(self.database)
            self.privileges_checked = self.clock()
            return {'status': 'ready', 'database': DATABASE}, None
        if not isinstance(request, dict) or not set(request) <= {'for', 'action', 'collection', 'filter', 'projection',
                                                                 'sort', 'limit', 'pipeline', 'timeout'}:
            raise Refused('invalid request')
        author = self.verify(request.get('for'), config)
        self.take(f"{request['for']['channel']}/{request['for']['message']}")
        self.check_privileges()
        return run_query(self.database, request, self.hidden), author


def audit(path: Path, lock: threading.Lock, entry: dict) -> None:
    if 'request' in entry:  # bounded as a string, so a long pipeline still leaves a valid JSON line
        entry = {**entry, 'request': json.dumps(entry['request'], separators=(',', ':'), default=str)[:3000]}
    line = json.dumps({'at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'), **entry},
                      separators=(',', ':'), default=str)
    with lock, open(path, 'a', encoding='utf-8') as stream:
        stream.write(line + '\n')


def peer_allowed(pid: int, uid: int, required_uid: int, scope: str = SCOPE) -> bool:
    if uid != required_uid:
        return False
    try:
        return any(line.split(':', 2) == ['0', '', scope] for line in Path(f'/proc/{pid}/cgroup').read_text().splitlines())
    except OSError:
        return False


def receive(conn, count: int) -> bytes:
    data = b''
    while len(data) < count:
        part = conn.recv(count - len(data))
        if not part:
            raise Refused('short request')
        data += part
    return data


def frame(conn, message: dict) -> None:
    payload = json.dumps(message, separators=(',', ':')).encode()
    conn.sendall(struct.pack('!I', len(payload)) + payload)


def load_config(path: Path) -> dict:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o027:
        raise Refused('unsafe service configuration')
    config = json.loads(path.read_text())
    if not isinstance(config, dict) or set(config) != {'token', 'owner', 'trusted', 'channels'} or not config['token'] or \
            not isinstance(config['owner'], str) or not ID.fullmatch(config['owner']) or \
            not all(isinstance(config[key], list) and all(isinstance(x, str) and ID.fullmatch(x) for x in config[key])
                    for key in ('trusted', 'channels')):
        raise Refused('invalid service configuration')
    return config


def connect(path: Path):
    from dotenv import dotenv_values
    from pymongo import MongoClient

    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise Refused('unsafe credential file')
    uri = dotenv_values(path).get('MONGO_DB_URL')
    if not uri:
        raise Refused('missing credential')
    # A secondary answers when there is one, so reads never compete with the bot on the primary.
    client = MongoClient(uri, tls=True, readPreference='secondaryPreferred', serverSelectionTimeoutMS=7000,
                         connectTimeoutMS=7000, maxPoolSize=CONCURRENT + 2)
    check_database(client[DATABASE])
    return client


def serve_one(conn, reader: Reader, allowed_uid: int, config_path: Path, audit_path: Path, audit_lock, slots, exports,
              scope: str):
    from pymongo.errors import OperationFailure, PyMongoError

    entry: dict = {}
    with conn:
        try:
            conn.settimeout(30)
            pid, uid, _ = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if not peer_allowed(pid, uid, allowed_uid, scope):
                raise Refused('unapproved peer')
            count = struct.unpack('!I', receive(conn, 4))[0]
            if not 0 < count <= MAX_REQUEST:
                raise Refused('request too large')
            request = json.loads(receive(conn, count))
            entry['request'] = request
            conn.settimeout(TIMEOUT_S['export_max'] + 60)
            exporting = isinstance(request, dict) and request.get('action') == 'export'
            if exporting and not exports.acquire(timeout=120):
                raise Refused(f'{EXPORT_SLOTS} exports are already running; try again shortly')
            if not slots.acquire(timeout=120):
                if exporting:
                    exports.release()
                raise Refused(f'{CONCURRENT} reads are already running; try again shortly')
            try:
                result, entry['author'] = reader.handle(request, load_config(config_path))
                if isinstance(result, dict):
                    entry['returned'] = len(result['documents']) if 'documents' in result else 'ok'
                    response = {'ok': True, 'result': result}
                else:
                    while True:
                        try:
                            frame(conn, {'batch': next(result)})
                        except StopIteration as done:
                            response = {'ok': True, 'result': done.value}
                            entry['returned'] = done.value['exported']
                            break
            finally:
                slots.release()
                if exporting:
                    exports.release()
        except Refused as error:
            response = {'ok': False, 'error': str(error)}
        except OperationFailure as error:
            # MongoDB's own message names the operator or limit at fault; it never contains the credential.
            reason = str((error.details or {}).get('errmsg') or error)[:300]
            response = {'ok': False, 'error': 'MongoDB refused the query: ' + reason}
        except PyMongoError:
            response = {'ok': False, 'error': 'the production database did not answer; try again shortly'}
        except (ValueError, TypeError, KeyError, AttributeError):
            response = {'ok': False, 'error': 'invalid request'}
        except OSError:
            response = {'ok': False, 'error': 'the connection failed during the read'}
        except Exception:
            # Malformed Extended JSON and other library errors; the reader still gets an answer and the log an entry.
            response = {'ok': False, 'error': 'the read failed; check the query and try again'}
        if not response['ok']:
            entry['refused'] = response['error']
        if entry.get('request') != {'action': 'health'}:
            try:
                audit(audit_path, audit_lock, entry)
            except OSError:
                pass
        try:
            frame(conn, response)
        except OSError:
            pass


def serve(socket_path: Path, allowed_uid: int, socket_gid: int, config_path: Path, database, audit_path: Path,
          scope: str = SCOPE, fetch=get_json) -> None:
    if socket_path.exists() or socket_path.is_symlink():
        raise Refused('socket path already exists')
    parent = socket_path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o022:
        raise Refused('unsafe socket directory')
    os.chown(socket_path.parent, -1, socket_gid)
    server, identity = socket.socket(socket.AF_UNIX), None
    reader, audit_lock = Reader(database, fetch), threading.Lock()
    slots, exports = threading.BoundedSemaphore(CONCURRENT), threading.BoundedSemaphore(EXPORT_SLOTS)
    connections = threading.BoundedSemaphore(MAX_CONNECTIONS)
    try:
        server.bind(str(socket_path))
        info = socket_path.lstat()
        identity = (info.st_dev, info.st_ino)
        os.chown(socket_path, -1, socket_gid)
        os.chmod(socket_path, 0o660)
        server.listen(16)
        while True:
            conn, _ = server.accept()
            if not connections.acquire(blocking=False):
                conn.close()  # more callers than Helio's lead and lanes can produce: refuse rather than queue threads
                continue

            def run(conn=conn):
                try:
                    serve_one(conn, reader, allowed_uid, config_path, audit_path, audit_lock, slots, exports, scope)
                finally:
                    connections.release()
            threading.Thread(target=run, daemon=True).start()
    finally:
        server.close()
        if identity is not None:
            try:
                info = socket_path.lstat()
                if stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) == identity:
                    socket_path.unlink()
            except FileNotFoundError:
                pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('socket', 'config', 'credentials', 'audit'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--allowed-uid', type=int, required=True)
    parser.add_argument('--socket-gid', type=int, required=True)
    args = parser.parse_args()
    load_config(args.config)
    client = connect(args.credentials)
    try:
        serve(args.socket, args.allowed_uid, args.socket_gid, args.config, client[DATABASE], args.audit)
    finally:
        client.close()


if __name__ == '__main__':
    try:
        main()
    except Refused as error:
        print(f'PROD_READ_SERVICE_ERROR: {error}', file=sys.stderr)
        sys.exit(1)
