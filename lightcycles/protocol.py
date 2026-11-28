"""Newline-delimited JSON messages. Every message is a dict with a "t" type."""

import json

DEFAULT_PORT = 7777
MAX_LINE = 1 << 20


def encode(msg):
    return (json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8")


def decode(line):
    if isinstance(line, bytes):
        line = line.decode("utf-8")
    line = line.strip()
    if not line:
        return None
    msg = json.loads(line)
    if not isinstance(msg, dict) or "t" not in msg:
        raise ValueError("message must be an object with a 't' field")
    return msg


class LineBuffer:
    """Accumulates bytes from a socket and yields complete decoded messages."""

    def __init__(self):
        self.buf = b""

    def feed(self, data):
        self.buf += data
        if len(self.buf) > MAX_LINE and b"\n" not in self.buf:
            raise ValueError("line too long")
        out = []
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            msg = decode(line)
            if msg is not None:
                out.append(msg)
        return out
