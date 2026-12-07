#!/usr/bin/env python3
"""Read production Elo Bot data (never writes) for a conversation the owner or a trusted user holds in the trusted chat.

--for is that person's latest message in the conversation: a Discord message link or CHANNEL/MESSAGE. JSON arguments
take Extended JSON ({"$oid": ...}, {"$date": ...}) inline or as @FILE. Results print one document per line; a long
result is saved to a file and only its start is printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import socket
import struct
import sys
import time
from pathlib import Path

SOCKET = '/run/helio-prod-read/read.sock'
MAX_FRAME = 64 * 1024 * 1024  # an export batch is about 4 MB, plus at most one large document
# Under state/ so it survives a lane's worktree cleanup; files older than KEEP_DAYS are removed on the next save.
DATA = Path.home() / '.dori/elobot/state/prod-data'
KEEP_DAYS = 3
PRINT_BYTES = 24 * 1024
PREVIEW = 15
EXAMPLE = 'helio prod find --for 1218071208197623880/1570186341193482241 --collection matches --filter \'{"status": "open"}\' --limit 20'


class ReadError(Exception):
    pass


def anchor(text: str) -> dict:
    found = re.fullmatch(r'(?:https://(?:\w+\.)?discord(?:app)?\.com/channels/(?:\d+|@me)/)?(\d{5,30})/(\d{5,30})/?', text.strip())
    if not found:
        raise argparse.ArgumentTypeError('expected a Discord message link or CHANNEL/MESSAGE')
    return {'channel': found.group(1), 'message': found.group(2)}


def document(text: str) -> object:
    raw = Path(text[1:]).read_text(encoding='utf-8') if text.startswith('@') else text
    try:
        return json.loads(raw)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f'invalid JSON: {error}') from None


def frames(request: dict, path: str | None = None):
    """Yield every framed message the service sends for one request; the last one carries "ok"."""
    data = json.dumps(request, separators=(',', ':')).encode()
    timeout = (request.get('timeout') or 600) + 90
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(timeout)
            sock.connect(path or SOCKET)
            sock.sendall(struct.pack('!I', len(data)) + data)
            stream = sock.makefile('rb')
            while True:
                header = stream.read(4)
                if len(header) < 4:
                    raise ReadError('the production read service closed the connection')
                length = struct.unpack('!I', header)[0]
                body = stream.read(length) if length <= MAX_FRAME else b''
                try:
                    message = json.loads(body) if len(body) == length else None
                except ValueError:
                    message = None
                if not isinstance(message, dict):
                    raise ReadError('the production read service sent a broken reply')
                yield message
                if 'ok' in message:
                    return
    except OSError as error:
        raise ReadError('the production read service is unavailable (not configured, or helio-prod-read.service is down)') from error


def finish(message: dict) -> dict:
    if not message.get('ok'):
        raise ReadError(str(message.get('error', 'refused')))
    return message['result']


def save_path(label: str) -> Path:
    DATA.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - KEEP_DAYS * 86400
    for old in DATA.iterdir():
        if old.is_file() and old.stat().st_mtime < cutoff:
            old.unlink()
    # The random part keeps two lanes reading the same collection in the same second apart.
    return DATA / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}-{re.sub(r'[^A-Za-z0-9_.-]', '_', label)}.jsonl"


def write_lines(path: Path, documents) -> None:
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as out:
        for item in documents:
            out.write(json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n')


def show(result: dict, label: str) -> None:
    documents = result.get('documents')
    if documents is None:
        fields = result.pop('fields', None)
        print(json.dumps(result, ensure_ascii=False, separators=(',', ':')))
        for path, seen in (fields or {}).items():
            print(f"{path}: {seen['types']} present {seen['present']:.0%}")
        return
    lines = [json.dumps(item, ensure_ascii=False, separators=(',', ':')) for item in documents]
    if sum(len(line) + 1 for line in lines) > PRINT_BYTES:
        path = save_path(label)
        write_lines(path, documents)
        print('\n'.join(lines[:PREVIEW]))
        print(f'PROD_READ_SAVED {len(documents)} documents in {path}; first {PREVIEW} shown. '
              'Analyse the file rather than printing it whole.')
    else:
        print('\n'.join(lines))
    if result.get('truncated'):
        print('PROD_READ_TRUNCATED: more documents matched. Aggregate, narrow the filter or use export.')


def export(request: dict, out: Path | None) -> int:
    path = out or save_path(request['collection'])
    # Written beside the destination and renamed only once the service confirms, so a failed export never leaves
    # a partial file that reads as complete, nor destroys an existing --out file.
    partial = path.with_name(f'.{path.name}.{secrets.token_hex(4)}.partial')
    stream = frames(request)
    try:
        with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w', encoding='utf-8') as handle:
            for message in stream:
                if 'ok' in message:
                    summary = finish(message)
                    break
                for item in message['batch']:
                    handle.write(json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n')
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)
    print(f"PROD_READ_EXPORTED {summary['exported']} documents to {path}"
          + (' (stopped at the limit: more matched)' if summary['truncated'] else ''))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     epilog='example: ' + EXAMPLE)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('health', help='is the service up with a read-only credential')
    commands = {
        'collections': sub.add_parser('collections', help='collection names with approximate counts'),
        'describe': sub.add_parser('describe', help='count, indexes, and field types from a random sample'),
        'count': sub.add_parser('count', help='documents matching --filter'),
        'find': sub.add_parser('find', help='up to 200 documents'),
        'aggregate': sub.add_parser('aggregate', help='a pipeline, up to 200 result documents'),
        'export': sub.add_parser('export', help='up to 100,000 documents to a JSONL file, for analysis in Python'),
    }
    for name, command in commands.items():
        command.add_argument('--for', dest='anchor', type=anchor, required=True)
        if name != 'collections':
            command.add_argument('--collection', required=True)
        if name not in ('collections', 'describe'):
            command.add_argument('--timeout', type=int, help='seconds: up to 120 (default 30); export up to 600 (default 300)')
    for name in ('count', 'find', 'export'):
        commands[name].add_argument('--filter', type=document)
    for name in ('find', 'export'):
        commands[name].add_argument('--projection', type=document, help='{"field": 1, ...}: fetch only what you need')
        commands[name].add_argument('--sort', type=document, help='{"field": -1, ...}')
    commands['find'].add_argument('--limit', type=int, help='1 to 200 (default 50)')
    commands['aggregate'].add_argument('--pipeline', type=document, required=True)
    commands['export'].add_argument('--pipeline', type=document, help='export a pipeline result instead of --filter')
    commands['export'].add_argument('--limit', type=int, help='1 to 100000 (default 100000)')
    commands['export'].add_argument('--out', type=Path, help='file to write (default: under state/prod-data)')
    args = parser.parse_args(argv)
    request = {'action': args.action}
    if args.action != 'health':
        request['for'] = args.anchor
    for key in ('collection', 'filter', 'projection', 'sort', 'limit', 'pipeline', 'timeout'):
        if getattr(args, key, None) is not None:
            request[key] = getattr(args, key)
    try:
        if args.action == 'export':
            return export(request, args.out)
        result = finish(list(frames(request))[-1])
    except ReadError as error:
        print(f'PROD_READ_REFUSED {error}', file=sys.stderr)
        return 1
    show(result, request.get('collection') or args.action)
    return 0


if __name__ == '__main__':
    sys.exit(main())
