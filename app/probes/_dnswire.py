"""Minimal, strict DNS message encoding and decoding (RFC 1035) for A/AAAA probes.

Only what a probe needs: one question, RD set, no EDNS. Responses are checked
for ID, QR, opcode and an exact echo of the question; compressed names may
only point backwards (so they always terminate) and may not exceed 255 octets;
every length is bounds-checked. Only address records owned by the query name
or by a CNAME chain that starts at it are returned ("validated answers").
"""
from __future__ import annotations

import ipaddress
import struct
from dataclasses import dataclass, field

QTYPES = {"A": 1, "AAAA": 28}
TYPE_CNAME = 5
CLASS_IN = 1
RCODES = {0: "NOERROR", 1: "FORMERR", 2: "SERVFAIL", 3: "NXDOMAIN", 4: "NOTIMP",
          5: "REFUSED"}
MAX_NAME = 255
MAX_LABEL = 63
MAX_RECORDS = 256
MAX_CHAIN = 8
MAX_ANSWERS_REPORTED = 16
_HEADER = struct.Struct("!HHHHHH")
_LABEL_OK = frozenset(b"abcdefghijklmnopqrstuvwxyz0123456789-_")


class Mismatch(Exception):
    """Not a reply to our query (wrong ID or question). UDP callers ignore these."""


class Malformed(Exception):
    """A reply to our query that cannot be parsed safely."""


@dataclass
class Reply:
    rcode: str
    truncated: bool
    answers: list[str] = field(default_factory=list)
    ttl: int | None = None
    cnames: int = 0
    authoritative: bool = False
    recursion_available: bool = False
    ignored_records: int = 0
    question_echoed: bool = True


def encode_name(domain) -> tuple[bytes, tuple[bytes, ...]]:
    """Return (wire name, lower-case labels). Raises ValueError on invalid names."""
    if not isinstance(domain, str):
        raise ValueError("domain_not_text")
    text = domain.strip()
    if text.endswith("."):
        text = text[:-1]
    if not text or len(text) > 253 or ".." in text or text.startswith("."):
        raise ValueError("invalid_domain")
    try:
        ascii_name = text.encode("idna")
    except UnicodeError:
        raise ValueError("invalid_domain")
    labels = tuple(label.lower() for label in ascii_name.split(b"."))
    wire = bytearray()
    for label in labels:
        if not 0 < len(label) <= MAX_LABEL or not set(label) <= _LABEL_OK:
            raise ValueError("invalid_domain")
        wire.append(len(label))
        wire += label
    wire.append(0)
    if len(wire) > MAX_NAME:
        raise ValueError("invalid_domain")
    return bytes(wire), labels


def display_name(labels: tuple[bytes, ...]) -> str:
    return b".".join(labels).decode("ascii")


def build_query(qid: int, name_wire: bytes, qtype: int) -> bytes:
    if not 0 <= qid <= 0xFFFF:
        raise ValueError("qid")
    return _HEADER.pack(qid, 0x0100, 1, 0, 0, 0) + name_wire + struct.pack("!HH", qtype,
                                                                            CLASS_IN)


def read_name(msg: bytes, offset: int) -> tuple[tuple[bytes, ...], int]:
    """Decode a possibly compressed name. Returns (lower-case labels, offset after it)."""
    labels: list[bytes] = []
    total = 1
    pos = offset
    segment = offset          # start of the run of labels currently being read
    end_offset = None
    hops = 0
    while True:
        if pos >= len(msg):
            raise Malformed("name_out_of_bounds")
        length = msg[pos]
        kind = length & 0xC0
        if kind == 0xC0:
            if pos + 1 >= len(msg):
                raise Malformed("pointer_out_of_bounds")
            target = ((length & 0x3F) << 8) | msg[pos + 1]
            # Each jump must land strictly before the segment it leaves, so segment
            # starts strictly decrease and decoding always terminates.
            if target >= segment or target < _HEADER.size:
                raise Malformed("pointer_not_backwards")
            if end_offset is None:
                end_offset = pos + 2
            hops += 1
            if hops > 127:
                raise Malformed("pointer_chain_too_long")
            pos = segment = target
            continue
        if kind:
            raise Malformed("bad_label_type")
        if length == 0:
            if end_offset is None:
                end_offset = pos + 1
            return tuple(labels), end_offset
        if pos + 1 + length > len(msg):
            raise Malformed("label_out_of_bounds")
        total += length + 1
        if total > MAX_NAME:
            raise Malformed("name_too_long")
        labels.append(msg[pos + 1:pos + 1 + length].lower())
        pos += 1 + length


def _read_record(msg: bytes, offset: int):
    owner, pos = read_name(msg, offset)
    if pos + 10 > len(msg):
        raise Malformed("record_out_of_bounds")
    rtype, rclass, ttl, rdlength = struct.unpack_from("!HHIH", msg, pos)
    pos += 10
    if pos + rdlength > len(msg):
        raise Malformed("rdata_out_of_bounds")
    if ttl & 0x80000000:                         # RFC 2181 section 8
        ttl = 0
    return owner, rtype, rclass, ttl, pos, rdlength, pos + rdlength


def parse_reply(msg: bytes, qid: int, labels: tuple[bytes, ...], qtype: int,
                allow_missing_question: bool = True) -> Reply:
    """Validate msg as the reply to (qid, labels, qtype)."""
    if not isinstance(msg, (bytes, bytearray)) or len(msg) < _HEADER.size:
        raise Malformed("short_message")
    msg = bytes(msg)
    rid, flags, qdcount, ancount, _nscount, _arcount = _HEADER.unpack_from(msg, 0)
    if rid != qid:
        raise Mismatch("id")
    if not flags & 0x8000:
        raise Mismatch("not_a_response")
    if (flags >> 11) & 0xF:
        raise Malformed("bad_opcode")
    rcode_value = flags & 0xF
    rcode = RCODES.get(rcode_value, f"RCODE{rcode_value}")
    truncated = bool(flags & 0x0200)
    reply = Reply(rcode=rcode, truncated=truncated,
                  authoritative=bool(flags & 0x0400), recursion_available=bool(flags & 0x0080))
    pos = _HEADER.size
    if qdcount == 0 and rcode_value != 0 and allow_missing_question and not ancount:
        reply.question_echoed = False             # some servers omit it on errors
        return reply
    if qdcount != 1:
        raise Mismatch("question_count")
    qlabels, pos = read_name(msg, pos)
    if pos + 4 > len(msg):
        raise Malformed("question_out_of_bounds")
    rqtype, rqclass = struct.unpack_from("!HH", msg, pos)
    pos += 4
    if qlabels != labels or rqtype != qtype or rqclass != CLASS_IN:
        raise Mismatch("question")
    if truncated:
        return reply                              # caller retries over TCP
    if ancount > MAX_RECORDS:
        raise Malformed("too_many_records")
    records = []
    for _ in range(ancount):
        owner, rtype, rclass, ttl, rdata, rdlength, pos = _read_record(msg, pos)
        records.append((owner, rtype, rclass, ttl, rdata, rdlength))
    # Follow the CNAME chain from the query name, then accept address records it owns.
    names = {labels}
    ttls: list[int] = []
    used = set()
    for _ in range(MAX_CHAIN + 1):
        grown = False
        for i, (owner, rtype, rclass, ttl, rdata, rdlength) in enumerate(records):
            if i in used or rtype != TYPE_CNAME or rclass != CLASS_IN or owner not in names:
                continue
            target, after = read_name(msg, rdata)
            if after != rdata + rdlength:
                raise Malformed("cname_length")
            used.add(i)
            reply.cnames += 1
            if reply.cnames > MAX_CHAIN:
                raise Malformed("cname_chain_too_long")
            ttls.append(ttl)
            if target not in names:
                names.add(target)
                grown = True
        if not grown:
            break
    want = 4 if qtype == QTYPES["A"] else 16
    seen = set()
    for i, (owner, rtype, rclass, ttl, rdata, rdlength) in enumerate(records):
        if i in used:
            continue
        if rtype != qtype or rclass != CLASS_IN or owner not in names:
            reply.ignored_records += 1
            continue
        if rdlength != want:
            raise Malformed("address_length")
        raw = msg[rdata:rdata + rdlength]
        ip = str(ipaddress.IPv4Address(raw) if want == 4 else ipaddress.IPv6Address(raw))
        ttls.append(ttl)
        if ip not in seen:
            seen.add(ip)
            reply.answers.append(ip)
    if reply.answers:
        reply.ttl = min(ttls)
    return reply


def build_reply(query: bytes, *, rcode: int = 0, answers=(), tc: bool = False,
                qr: bool = True, qid: int | None = None, question: bytes | None = None,
                aa: bool = False) -> bytes:
    """Test/diagnostic helper: build a reply echoing query's question.

    answers: iterable of raw resource-record bytes (see rr()).
    """
    rid = struct.unpack_from("!H", query, 0)[0] if qid is None else qid
    flags = (0x8000 if qr else 0) | 0x0100 | 0x0080 | (0x0200 if tc else 0) | \
        (0x0400 if aa else 0) | (rcode & 0xF)
    q = query[12:] if question is None else question
    answers = list(answers)
    return _HEADER.pack(rid, flags, 1 if q else 0, len(answers), 0, 0) + q + b"".join(answers)


def rr(owner: bytes, rtype: int, rdata: bytes, ttl: int = 300, rclass: int = CLASS_IN) -> bytes:
    """Test/diagnostic helper: one resource record with an already-encoded owner."""
    return owner + struct.pack("!HHIH", rtype, rclass, ttl, len(rdata)) + rdata
