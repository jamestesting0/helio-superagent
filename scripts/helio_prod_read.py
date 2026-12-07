#!/usr/bin/env python3
"""Read production Elo Bot data (never writes) for a conversation the owner or a trusted user holds in the trusted chat.

--for is that conversation's latest message from them: a Discord message link or CHANNEL/MESSAGE. JSON arguments
take Extended JSON ({"$oid": ...}, {"$date": ...}) inline or as @FILE.
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import struct
import sys
from pathlib import Path

SOCKET = '/run/helio-prod-read/read.sock'
EXAMPLE = 'helio prod find --for 1218071208197623880/1570186341193482241 --collection matches --filter \'{"status": "open"}\' --limit 20'


class ReadError(Exception):
    pass


def anchor(text: str) -> dict:
    found = re.fullmatch(r'(?:https://(?:\w+\.)?discord(?:app)?\.com/channels/\d+/)?(\d{5,30})/(\d{5,30})/?', text.strip())
    if not found:
        raise argparse.ArgumentTypeError('expected a Discord message link or CHANNEL/MESSAGE')
    return {'channel': found.group(1), 'message': found.group(2)}


def document(text: str) -> object:
    raw = Path(text[1:]).read_text(encoding='utf-8') if text.startswith('@') else text
    try:
        return json.loads(raw)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f'invalid JSON: {error}') from None


def exchange(request: dict, path: str = SOCKET, timeout: float = 45) -> dict:
    data = json.dumps(request, separators=(',', ':')).encode()
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(timeout)
            sock.connect(path)
            sock.sendall(struct.pack('!I', len(data)) + data)
            reply = b''
            while len(reply) < 4 or len(reply) < 4 + struct.unpack('!I', reply[:4])[0]:
                part = sock.recv(65536)
                if not part:
                    raise ReadError('the production read service closed the connection')
                reply += part
    except OSError as error:
        raise ReadError('the production read service is unavailable (not configured, or helio-prod-read.service is down)') from error
    response = json.loads(reply[4:])
    if not response.get('ok'):
        raise ReadError(str(response.get('error', 'refused')))
    return response['result']


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     epilog='example: ' + EXAMPLE)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('health', help='is the service up with a read-only credential')
    commands = {name: sub.add_parser(name) for name in ('collections', 'count', 'find', 'aggregate')}
    for name, command in commands.items():
        command.add_argument('--for', dest='anchor', type=anchor, required=True)
        if name != 'collections':
            command.add_argument('--collection', required=True)
    for name in ('count', 'find'):
        commands[name].add_argument('--filter', type=document)
    commands['find'].add_argument('--projection', type=document)
    commands['find'].add_argument('--sort', type=document, help='{"field": -1, ...}')
    commands['find'].add_argument('--limit', type=int, default=50, help='1 to 200 (default 50)')
    commands['aggregate'].add_argument('--pipeline', type=document, required=True)
    args = parser.parse_args(argv)
    request = {'action': args.action}
    if args.action != 'health':
        request['for'] = args.anchor
    for key in ('collection', 'filter', 'projection', 'sort', 'limit', 'pipeline'):
        if getattr(args, key, None) is not None:
            request[key] = getattr(args, key)
    try:
        result = exchange(request)
    except ReadError as error:
        print(f'PROD_READ_REFUSED {error}', file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=1))
    if result.get('truncated'):
        print('PROD_READ_TRUNCATED narrow the filter, project fewer fields or aggregate instead', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
