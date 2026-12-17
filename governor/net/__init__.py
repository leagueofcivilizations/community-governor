"""Own one local training world and its uncompressed RFC 6455 connection."""

import base64
from contextlib import contextmanager, closing
import hashlib
from http.client import parse_headers
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
from time import perf_counter
from urllib.parse import urlsplit
from urllib.request import urlopen


@contextmanager
def training(seed, port):
    home = Path('.train').resolve()
    home.mkdir(exist_ok=True, mode=0o700)
    env = dict(os.environ, HOME=str(home), TMPDIR=str(home))
    command = ['lociv', 'train', '--json', '--port', str(port), '--seed', str(seed)]
    process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL)
    try:
        line = process.stdout.readline()
        if not line:
            raise RuntimeError('lociv train failed; check access, network and port')
        info = json.loads(line)
        with urlopen(info['http_url'] + '/api/content', timeout=30) as reply:
            content = json.load(reply)
        with connection(info['ws_url']) as client:
            client.send(info['auth'] | {'options': ['events_now', 'stock',
                                                    'kinds:resource,building']})
            yield client, content
    finally:
        process.stdout.close()
        process.terminate()
        process.wait()


@contextmanager
def connection(url):
    address = urlsplit(url)
    if address.scheme != 'ws' or address.hostname != '127.0.0.1':
        raise ValueError('only local training worlds are supported')
    with closing(socket.create_connection((address.hostname, address.port), timeout=30)) as sock:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with sock.makefile('rb') as reader:
            client = WebSocket(sock, reader)
            client.upgrade(address)
            try:
                yield client
            finally:
                if not client.closed:
                    try:
                        client.frame(8, struct.pack('!H', 1000))
                    except OSError:
                        pass


class WebSocket:
    def __init__(self, sock, reader):
        self.sock = sock
        self.reader = reader
        self.closed = False
        self.decode_seconds = 0

    def upgrade(self, address):
        nonce = base64.b64encode(os.urandom(16)).decode()
        target = (address.path or '/') + (f'?{address.query}' if address.query else '')
        self.sock.sendall((f'GET {target} HTTP/1.1\r\nHost: {address.netloc}\r\n'
                           'Upgrade: websocket\r\nConnection: Upgrade\r\n'
                           f'Sec-WebSocket-Key: {nonce}\r\nSec-WebSocket-Version: 13\r\n\r\n').encode())
        status = self.reader.readline().split()
        headers = parse_headers(self.reader)
        challenge = nonce + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
        expected = base64.b64encode(hashlib.sha1(challenge.encode()).digest()).decode()
        if (status[1:2] != [b'101'] or headers.get('Upgrade', '').lower() != 'websocket'
                or 'upgrade' not in headers.get('Connection', '').lower()
                or headers.get('Sec-WebSocket-Accept') != expected):
            raise ConnectionError('WebSocket upgrade failed')

    def frame(self, opcode, payload):
        size = len(payload)
        if size < 126:
            length = bytes([128 | size])
        elif size <= 65535:
            length = struct.pack('!BH', 128 | 126, size)
        else:
            length = struct.pack('!BQ', 128 | 127, size)
        mask = os.urandom(4)
        repeated = (mask * ((size + 3) // 4))[:size]
        masked = int.from_bytes(payload) ^ int.from_bytes(repeated)
        self.sock.sendall(bytes([128 | opcode]) + length + mask + masked.to_bytes(size))

    def send(self, message):
        self.frame(1, json.dumps(message, separators=(',', ':')).encode())

    def read(self, size):
        data = self.reader.read(size)
        if len(data) != size:
            raise ConnectionError('world disconnected')
        return data

    def receive(self):
        parts = []
        while True:
            first, size = self.read(2)
            opcode = first & 15
            final = first & 128
            if first & 112 or size & 128 or (opcode >= 8 and (not final or size > 125)):
                raise ConnectionError('invalid server frame')
            if size == 126:
                size = int.from_bytes(self.read(2))
            elif size == 127:
                size = int.from_bytes(self.read(8))
            payload = self.read(size)
            if opcode == 8:
                self.closed = True
                self.frame(8, payload)
                raise ConnectionError('world closed the connection')
            if opcode == 9:
                self.frame(10, payload)
            elif opcode == 10:
                continue
            elif opcode == (0 if parts else 1):
                parts.append(payload)
                if final:
                    start = perf_counter()
                    message = json.loads(b''.join(parts))
                    self.decode_seconds = perf_counter() - start
                    return message
            else:
                raise ConnectionError('expected JSON text')
