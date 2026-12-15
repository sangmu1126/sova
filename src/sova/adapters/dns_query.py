"""Ask one name server for the A records of one name, over DNS itself.

What a zone's own authoritative servers answer is the observation a route
store needs where the provider has no answer-testing API (Cloud DNS). The
query asks without recursion, so only what that server is authoritative for
comes back. Only the standard library is used: one UDP datagram out, one in,
with the reply's ID, flags and question checked before any record is taken.
A truncated reply is not trusted (no records are returned for it).
"""

import ipaddress
import math
import secrets
import socket
import struct
import time

from sova.domain.contracts import ContractError

RCODES = {0: "NOERROR", 1: "FORMERR", 2: "SERVFAIL", 3: "NXDOMAIN", 4: "NOTIMP", 5: "REFUSED"}
_A, _CNAME, _IN = 1, 5, 1


def _encode(name):
    labels = name.rstrip(".").split(".")
    if not labels or any(not 0 < len(label) < 64 for label in labels):
        raise ContractError("DNS name required")
    return b"".join(bytes([len(label)]) + label.encode("ascii") for label in labels) + b"\0"


def _skip_name(message, offset):
    while True:
        if offset >= len(message):
            raise ValueError("name runs past the message")
        length = message[offset]
        if length & 0xC0 == 0xC0:
            return offset + 2
        if length == 0:
            return offset + 1
        offset += 1 + length


def _read_name(message, offset, depth=0):
    labels = []
    while True:
        if depth > 16 or offset >= len(message):
            raise ValueError("bad name")
        length = message[offset]
        if length & 0xC0 == 0xC0:
            if offset + 2 > len(message):
                raise ValueError("incomplete name pointer")
            pointer = struct.unpack("!H", message[offset:offset + 2])[0] & 0x3FFF
            labels.append(_read_name(message, pointer, depth + 1))
            return ".".join(label for label in labels if label)
        if length == 0:
            return ".".join(labels)
        if length & 0xC0 or offset + 1 + length > len(message):
            raise ValueError("incomplete name label")
        labels.append(message[offset + 1:offset + 1 + length].decode("ascii").lower())
        offset += 1 + length


def parse_reply(message, query_id, name):
    """``(rcode, authoritative, addresses)`` from a reply to our query."""
    if len(message) < 12:
        raise ValueError("short reply")
    ident, flags, qd, an, _, _ = struct.unpack("!6H", message[:12])
    if ident != query_id or not flags & 0x8000 or flags & 0x7800 or qd != 1:
        raise ValueError("not the reply to this query")
    if _read_name(message, 12) != name.rstrip(".").lower():
        raise ValueError("reply for another question")
    offset = _skip_name(message, 12)
    if message[offset:offset + 4] != struct.pack("!HH", _A, _IN):
        raise ValueError("reply for another question type or class")
    if flags & 0x0200:  # a truncated answer is not taken as the answer
        return "TRUNCATED", bool(flags & 0x0400), []
    offset += 4
    addresses = []
    for _ in range(an):
        owner = _read_name(message, offset)
        offset = _skip_name(message, offset)
        if offset + 10 > len(message):
            raise ValueError("incomplete answer header")
        rtype, rclass, _, length = struct.unpack("!HHIH", message[offset:offset + 10])
        offset += 10
        if offset + length > len(message):
            raise ValueError("incomplete answer data")
        data = message[offset:offset + length]
        offset += length
        if rclass == _IN and owner == name.rstrip(".").lower():
            if rtype == _CNAME:
                return "CNAME", bool(flags & 0x0400), []
            if rtype == _A:
                if length != 4:
                    raise ValueError("invalid IPv4 answer data")
                addresses.append(str(ipaddress.IPv4Address(data)))
    return RCODES.get(flags & 0x000F, str(flags & 0x000F)), bool(flags & 0x0400), sorted(addresses)


def query_a(server, name, *, timeout=3.0, port=53):
    """Ask ``server`` (host name or address) for ``name`` A, without recursion."""
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ContractError("DNS query timeout must be finite and positive")
    query_id = secrets.randbits(16)
    question = struct.pack("!6H", query_id, 0, 1, 0, 0, 0) + _encode(name) + struct.pack(
        "!HH", _A, _IN)
    family, _, _, _, address = socket.getaddrinfo(server, port, type=socket.SOCK_DGRAM)[0]
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.connect(address)
        sock.send(question)
        deadline = time.monotonic() + timeout
        while True:  # ignore anything that is not the reply to this query
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("No matching authoritative DNS reply before the deadline")
            sock.settimeout(remaining)
            reply = sock.recv(4096)
            try:
                return parse_reply(reply, query_id, name)
            except ValueError:
                continue
