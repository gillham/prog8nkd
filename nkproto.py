"""
The Network Kompile protocol, version 2: records and character sets.

Shared by the server (nkd.py) and the Python test client (nkc/nkc.py).
PROTOCOL.md describes the protocol.
"""

import struct

VERSION = 2

# The most payload bytes a sender puts in one record.  The C64 Ultimate
# moves at most 892 bytes a read, so a record always fits in one.
MAX_PAYLOAD = 512

# Record types, client to server.
HELLO = b"H"
PROJECT = b"P"
FILE = b"F"
DATA = b"D"  # both ways
BUILD = b"B"

# Record types, server to client.
LOG = b"L"
ERROR = b"E"
OUTPUT = b"O"
END = b"Z"

# Character sets of a client (the byte in the hello record).
CHARSET_ASCII = 0  # ASCII or ISO 8859-15: the Commander X16 in ISO mode
CHARSET_PETSCII = 1  # PETSCII, lower case / upper case set
CHARSET_OSCII = 2  # PETSCII with the OSCII font's ASCII characters
CHARSETS = {"ascii": CHARSET_ASCII, "iso": CHARSET_ASCII, "petscii": CHARSET_PETSCII, "oscii": CHARSET_OSCII}

# Flags of a file record.
FILE_TEXT = 1  # convert it from the client's character set
FILE_MAIN = 2  # the file given to the toolchain

# Status of an end record.
STATUS_OK = 0
STATUS_FAILED = 1  # the toolchain reported errors
STATUS_ERROR = 2  # the server could not do it: a bad request, no such target


class ProtocolError(Exception):
    """The other side sent something that is not the protocol."""


def recv_exact(sock, count):
    """Exactly count bytes, or None when the peer closed before any."""
    data = bytearray()
    while len(data) < count:
        piece = sock.recv(count - len(data))
        if not piece:
            if not data:
                return None
            raise ProtocolError("the connection closed inside a record")
        data += piece
    return bytes(data)


def recv_record(sock):
    """The next record as (type, payload), or None when the peer closed."""
    header = recv_exact(sock, 3)
    if header is None:
        return None
    length = struct.unpack("<H", header[1:])[0]
    payload = recv_exact(sock, length) if length else b""
    if payload is None:
        raise ProtocolError("the connection closed inside a record")
    return header[:1], payload


def send_record(sock, kind, payload=b""):
    """One record.  The payload is at most 65535 bytes; senders keep to MAX_PAYLOAD."""
    sock.sendall(kind + struct.pack("<H", len(payload)) + payload)


def send_data(sock, data):
    """Bytes of a file as data records of at most MAX_PAYLOAD bytes."""
    for start in range(0, len(data), MAX_PAYLOAD):
        send_record(sock, DATA, data[start : start + MAX_PAYLOAD])


# ---- character sets ----
#
# PETSCII here is the lower case / upper case set, as a C64 program that
# calls txt.lowercase() has it.  The OSCII font draws ASCII's characters at
# the PETSCII codes whose screen codes it replaced:
#   \ at $5c (the pound sign), ^ at $5e (arrow up), _ at $5f (arrow left),
#   ` at $60 and $c0, { | } ~ at $7b-$7e and $db-$de.
# Plain PETSCII has no such characters; the same codes are used for it, so
# that a text survives the way there and back.  PETSCII also has $a4 for _
# and $ff for ~ by an older convention, which are taken on the way in.


def _petscii_to_ascii_table():
    table = [ord("?")] * 256
    for code in range(0x20, 0x41):  # space, punctuation, digits, @
        table[code] = code
    for code in range(0x41, 0x5B):  # unshifted letters: lower case
        table[code] = code + 0x20
    for code in range(0xC1, 0xDB):  # shifted letters: upper case
        table[code] = code - 0x80
    for code in range(0x61, 0x7B):  # the same letters at their other codes
        table[code] = code - 0x20
    table[0x5B] = ord("[")
    table[0x5C] = ord("\\")
    table[0x5D] = ord("]")
    table[0x5E] = ord("^")
    table[0x5F] = ord("_")
    table[0x60] = table[0xC0] = ord("`")
    for offset, char in enumerate("{|}~"):
        table[0x7B + offset] = table[0xDB + offset] = ord(char)
    table[0xA4] = ord("_")
    table[0xFF] = ord("~")
    table[0xA0] = ord(" ")  # shifted space
    table[0x0D] = 0x0A  # RETURN ends a line
    table[0x0A] = 0x0A
    table[0x09] = 0x09
    return bytes(table)


def _ascii_to_petscii_table():
    table = [ord("?")] * 256
    for code in range(0x20, 0x41):
        table[code] = code
    for code in range(0x61, 0x7B):  # lower case: unshifted letters
        table[code] = code - 0x20
    for code in range(0x41, 0x5B):  # upper case: shifted letters
        table[code] = code + 0x80
    for char in "[\\]^_`{|}~":  # (the same codes: see above)
        table[ord(char)] = ord(char)
    table[0x0A] = 0x0D
    table[0x09] = 0x20
    return bytes(table)


_FROM_PETSCII = _petscii_to_ascii_table()
_TO_PETSCII = _ascii_to_petscii_table()


def to_host(data, charset):
    """Text of a client, as bytes, to the host's: ASCII with LF line ends."""
    if charset == CHARSET_ASCII:
        return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return data.translate(_FROM_PETSCII)


def to_client(data, charset):
    """Host text, as bytes, to a client's character set and line ends."""
    data = data.replace(b"\r\n", b"\n")
    if charset == CHARSET_ASCII:
        return data
    return data.translate(_TO_PETSCII)
