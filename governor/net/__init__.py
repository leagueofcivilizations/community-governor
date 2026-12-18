"""Own one local training world or a live ws/wss connection (RFC 6455 + deflate)."""

import base64
from contextlib import contextmanager, closing
import hashlib
from http.client import parse_headers
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import subprocess
from time import perf_counter
from urllib.parse import urlsplit
from urllib.request import urlopen
import zlib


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
def connection(url, *, compress=False):
    address = urlsplit(url)
    if address.scheme not in ('ws', 'wss') or not address.hostname:
        raise ValueError('expected a ws:// or wss:// WebSocket URL')
    port = address.port or (443 if address.scheme == 'wss' else 80)
    raw = socket.create_connection((address.hostname, port), timeout=30)
    raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    if address.scheme == 'wss':
        try:
            sock = ssl.create_default_context().wrap_socket(raw, server_hostname=address.hostname)
        except Exception:
            raw.close()
            raise
    else:
        sock = raw
    with closing(sock):
        client = WebSocket(sock)
        client.upgrade(address, compress=compress)
        try:
            yield client
        finally:
            if not client.closed:
                try:
                    client.frame(8, struct.pack('!H', 1000))
                except OSError:
                    pass


class WebSocket:
    def __init__(self, sock, reader=None):
        self.sock = sock
        self.reader = reader
        self.buf = bytearray()
        self.offset = 0
        self.closed = False
        self.deflate = False
        self.no_context_takeover = False
        self.inflater = None
        self.decode_seconds = 0

    def has_buffered(self):
        if self.offset < len(self.buf):
            return True
        pending = getattr(self.sock, 'pending', None)
        return bool(pending and pending() > 0)

    def _fill(self, timeout=None):
        if timeout is not None:
            self.sock.settimeout(timeout)
        try:
            chunk = self.sock.recv(65536)
        except (TimeoutError, BlockingIOError, ssl.SSLWantReadError):
            return False
        finally:
            if timeout is not None:
                self.sock.settimeout(30)
        if not chunk:
            raise ConnectionError('world disconnected')
        self.buf.extend(chunk)
        return True

    def _readline(self):
        if self.reader is not None:
            return self.reader.readline()
        while True:
            pos = self.buf.find(b'\n', self.offset)
            if pos != -1:
                line = bytes(self.buf[self.offset:pos + 1])
                self.offset = pos + 1
                if self.offset == len(self.buf):
                    self.buf.clear()
                    self.offset = 0
                return line
            self._fill()

    def upgrade(self, address, compress=False):
        nonce = base64.b64encode(os.urandom(16)).decode()
        target = (address.path or '/') + (f'?{address.query}' if address.query else '')
        extra = 'Sec-WebSocket-Extensions: permessage-deflate\r\n' if compress else ''
        self.sock.sendall((f'GET {target} HTTP/1.1\r\nHost: {address.netloc}\r\n'
                           'Upgrade: websocket\r\nConnection: Upgrade\r\n'
                           f'Sec-WebSocket-Key: {nonce}\r\nSec-WebSocket-Version: 13\r\n{extra}\r\n').encode())
        status = self._readline().split()
        if self.reader is not None:
            headers = parse_headers(self.reader)
        else:
            raw_headers = bytearray()
            while True:
                line = self._readline()
                raw_headers.extend(line)
                if line in (b'\r\n', b'\n', b''):
                    break
            headers = parse_headers(BytesIO(raw_headers))
        challenge = nonce + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
        expected = base64.b64encode(hashlib.sha1(challenge.encode()).digest()).decode()
        if (status[1:2] != [b'101'] or headers.get('Upgrade', '').lower() != 'websocket'
                or 'upgrade' not in headers.get('Connection', '').lower()
                or headers.get('Sec-WebSocket-Accept') != expected):
            raise ConnectionError('WebSocket upgrade failed')
        ext = headers.get('Sec-WebSocket-Extensions', '').lower()
        if 'permessage-deflate' in ext:
            self.deflate = True
            self.no_context_takeover = 'server_no_context_takeover' in ext
            self.inflater = zlib.decompressobj(-zlib.MAX_WBITS)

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

    def read(self, size, timeout=None, boundary=False):
        if self.reader is not None:
            data = self.reader.read(size)
            if len(data) != size:
                raise ConnectionError('world disconnected')
            return data
        if boundary and timeout is not None and self.offset == len(self.buf):
            if not self._fill(timeout):
                return None
        while len(self.buf) - self.offset < size:
            self._fill()
        end = self.offset + size
        data = bytes(self.buf[self.offset:end])
        self.offset = end
        if self.offset == len(self.buf):
            self.buf.clear()
            self.offset = 0
        elif self.offset >= 65536:
            del self.buf[:self.offset]
            self.offset = 0
        return data

    def receive(self, timeout=None):
        parts = []
        compressed = False
        while True:
            header = self.read(2, timeout=timeout, boundary=not parts)
            if header is None:
                return None
            first, size = header
            opcode = first & 15
            final = first & 128
            rsv1 = first & 64
            if (first & 48 or (rsv1 and (not self.deflate or parts or opcode >= 8))
                    or size & 128 or (opcode >= 8 and (not final or size > 125))):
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
                if not parts:
                    compressed = bool(rsv1)
                parts.append(payload)
                if final:
                    start = perf_counter()
                    raw = b''.join(parts)
                    if compressed:
                        inflater = zlib.decompressobj(-zlib.MAX_WBITS) if self.no_context_takeover else self.inflater
                        raw = inflater.decompress(raw + b'\x00\x00\xff\xff')
                    message = json.loads(raw)
                    self.decode_seconds = perf_counter() - start
                    return message
            else:
                raise ConnectionError('expected JSON text')
