#!/usr/bin/env python3
"""Read-only production Elo Bot data for conversations the owner or a trusted user holds in the trusted chat.

Runs as its own account with a credential the agent never sees. Every query names the Discord message it serves;
the service re-reads that message and refuses unless the owner or a trusted user sent it within the last day in a
trusted channel or one of its threads. Before each query MongoDB must report that the credential can only read
elo_bot, and only find, count and aggregate run, without stages that write or execute code.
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
import time
import urllib.error
import urllib.request
from pathlib import Path

SCOPE = '/system.slice/helio-isolated.scope'
DATABASE = 'elo_bot'
ID = re.compile(r'[0-9]{5,30}')
COLLECTION = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,119}')
# The actions of MongoDB's built-in read role; anything else means the credential could change data.
READ_ACTIONS = {'changeStream', 'collStats', 'dbHash', 'dbStats', 'find', 'killCursors', 'listCollections',
                'listIndexes', 'listSearchIndexes'}
# Live admin override codes: holding one is holding the override.
HIDDEN = {'override_codes'}
# Stages and operators that write or run code. The credential already cannot write; this keeps the request honest.
FORBIDDEN = {'$out', '$merge', '$where', '$function', '$accumulator'}
ANCHOR_AGE = datetime.timedelta(hours=24)
PER_ANCHOR_HOUR = 60
MAX_DOCUMENTS = 200
MAX_BYTES = 1024 * 1024
MAX_REQUEST = 256 * 1024
QUERY_MS = 15000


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


def check_anchor(anchor: object, config: dict, fetch=get_json, now: datetime.datetime | None = None) -> str:
    """The author of a qualifying conversation message, or Refused saying why it does not qualify."""
    if not isinstance(anchor, dict) or set(anchor) != {'channel', 'message'} or \
            not all(isinstance(anchor[key], str) and ID.fullmatch(anchor[key]) for key in anchor):
        raise Refused('--for must name a Discord channel and message')
    token = config['token']
    message = fetch(f"/channels/{anchor['channel']}/messages/{anchor['message']}", token)
    author = message.get('author') or {}
    if message.get('id') != anchor['message'] or message.get('channel_id') != anchor['channel']:
        raise Refused('the conversation message was not found')
    if author.get('bot') or message.get('webhook_id') or str(author.get('id')) not in {config['owner'], *config['trusted']}:
        raise Refused('the conversation message is not from the owner or a trusted user')
    sent = datetime.datetime.fromisoformat(str(message.get('timestamp')))
    if (now or datetime.datetime.now(datetime.timezone.utc)) - sent > ANCHOR_AGE:
        raise Refused('the conversation message is more than a day old; read for a current message')
    if anchor['channel'] not in config['channels']:
        # Only a thread has a text channel as its parent, and threads never nest.
        parent = str(fetch(f"/channels/{anchor['channel']}", token).get('parent_id'))
        if parent not in config['channels']:
            raise Refused('the conversation is not in the trusted chat')
    return str(author['id'])


def mentions(value: object, names: set[str]) -> bool:
    """Whether a query uses one of these operator names as a key or names a hidden collection anywhere."""
    if isinstance(value, dict):
        return any(key in names or mentions(item, names) for key, item in value.items())
    if isinstance(value, list):
        return any(mentions(item, names) for item in value)
    return isinstance(value, str) and value in HIDDEN


def run_query(database, request: dict) -> dict:
    from bson import json_util

    action = request.get('action')
    if action == 'collections':
        names = sorted(name for name in database.list_collection_names()
                       if name not in HIDDEN and not name.startswith('system.'))
        return {'collections': {name: database[name].estimated_document_count() for name in names}}
    name = request.get('collection')
    if not isinstance(name, str) or not COLLECTION.fullmatch(name) or name.startswith('system.'):
        raise Refused('name a collection')
    if name in HIDDEN:
        raise Refused(f'{name} holds live override codes and is never read')
    # Extended JSON in, so filters can say {"$oid": ...} or {"$date": ...}.
    query = json_util.loads(json.dumps({key: request[key] for key in ('filter', 'projection', 'sort', 'pipeline')
                                        if request.get(key) is not None}))
    if mentions(query, FORBIDDEN):
        raise Refused('the query writes, runs code or reads override codes')
    collection = database[name]
    if action == 'count':
        return {'count': collection.count_documents(query.get('filter') or {}, maxTimeMS=QUERY_MS)}
    if action == 'find':
        limit = request.get('limit', 50)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 0 < limit <= MAX_DOCUMENTS:
            raise Refused(f'limit must be 1 to {MAX_DOCUMENTS}')
        cursor = collection.find(query.get('filter') or {}, query.get('projection'), limit=limit + 1,
                                 sort=list((query.get('sort') or {}).items()) or None, max_time_ms=QUERY_MS)
    elif action == 'aggregate':
        pipeline = query.get('pipeline')
        if not isinstance(pipeline, list) or not all(isinstance(stage, dict) for stage in pipeline):
            raise Refused('the pipeline must be a list of stages')
        limit = MAX_DOCUMENTS
        cursor = collection.aggregate([*pipeline, {'$limit': limit + 1}], maxTimeMS=QUERY_MS)
    else:
        raise Refused('action must be collections, count, find or aggregate')
    documents, size, truncated = [], 0, False
    for document in cursor:
        encoded = json.loads(json_util.dumps(document, json_options=json_util.RELAXED_JSON_OPTIONS))
        size += len(json.dumps(encoded, separators=(',', ':')))
        if len(documents) == limit or size > MAX_BYTES:
            truncated = True
            break
        documents.append(encoded)
    return {'documents': documents, 'truncated': truncated}


class Limiter:
    """At most PER_ANCHOR_HOUR queries per conversation message in any hour."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.seen = clock, collections.defaultdict(collections.deque)

    def take(self, key: str) -> None:
        now, times = self.clock(), self.seen[key]
        while times and now - times[0] > 3600:
            times.popleft()
        if len(times) >= PER_ANCHOR_HOUR:
            raise Refused(f'more than {PER_ANCHOR_HOUR} reads for this message in an hour')
        times.append(now)


def handle(request: object, database, config: dict, limiter: Limiter, fetch=get_json) -> tuple[dict, str | None]:
    if request == {'action': 'health'}:
        check_database(database)
        return {'status': 'ready', 'database': DATABASE}, None
    if not isinstance(request, dict) or not set(request) <= {'for', 'action', 'collection', 'filter', 'projection',
                                                             'sort', 'limit', 'pipeline'}:
        raise Refused('invalid request')
    author = check_anchor(request.get('for'), config, fetch)
    limiter.take(f"{request['for']['channel']}/{request['for']['message']}")
    check_database(database)
    return run_query(database, request), author


def audit(path: Path, entry: dict) -> None:
    line = json.dumps({'at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'), **entry},
                      separators=(',', ':'), default=str)[:4000]
    with open(path, 'a', encoding='utf-8') as stream:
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
    # A secondary answers when there is one, so debugging reads never compete with the bot on the primary.
    client = MongoClient(uri, tls=True, readPreference='secondaryPreferred', serverSelectionTimeoutMS=7000,
                         connectTimeoutMS=7000)
    check_database(client[DATABASE])
    return client


def serve(socket_path: Path, allowed_uid: int, socket_gid: int, config_path: Path, database, audit_path: Path,
          scope: str = SCOPE, fetch=get_json) -> None:
    from pymongo.errors import OperationFailure, PyMongoError

    if socket_path.exists() or socket_path.is_symlink():
        raise Refused('socket path already exists')
    parent = socket_path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o022:
        raise Refused('unsafe socket directory')
    os.chown(socket_path.parent, -1, socket_gid)
    server, identity, limiter = socket.socket(socket.AF_UNIX), None, Limiter()
    try:
        server.bind(str(socket_path))
        info = socket_path.lstat()
        identity = (info.st_dev, info.st_ino)
        os.chown(socket_path, -1, socket_gid)
        os.chmod(socket_path, 0o660)
        server.listen(8)
        while True:
            conn, _ = server.accept()
            with conn:
                conn.settimeout(QUERY_MS / 1000 + 15)
                entry: dict = {}
                try:
                    pid, uid, _ = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if not peer_allowed(pid, uid, allowed_uid, scope):
                        raise Refused('unapproved peer')
                    count = struct.unpack('!I', receive(conn, 4))[0]
                    if not 0 < count <= MAX_REQUEST:
                        raise Refused('request too large')
                    request = json.loads(receive(conn, count))
                    entry['request'] = request
                    result, entry['author'] = handle(request, database, load_config(config_path), limiter, fetch)
                    entry['returned'] = len(result.get('documents', [])) if 'documents' in result else 'ok'
                    response = {'ok': True, 'result': result}
                except Refused as error:
                    response = {'ok': False, 'error': str(error)}
                except OperationFailure as error:
                    # MongoDB's own message names the operator or limit at fault; it never contains the credential.
                    response = {'ok': False, 'error': 'MongoDB refused the query: ' + str((error.details or {}).get('errmsg') or error.code_name)[:300]}
                except PyMongoError:
                    response = {'ok': False, 'error': 'the production database did not answer; try again shortly'}
                except (ValueError, TypeError, KeyError, OSError):
                    response = {'ok': False, 'error': 'invalid request'}
                if not response['ok']:
                    entry['refused'] = response['error']
                if entry.get('request') != {'action': 'health'}:
                    try:
                        audit(audit_path, entry)
                    except OSError:
                        pass
                payload = json.dumps(response, separators=(',', ':')).encode()
                try:
                    conn.sendall(struct.pack('!I', len(payload)) + payload)
                except OSError:
                    pass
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
