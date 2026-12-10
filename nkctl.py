#!/usr/bin/env python3
"""
nkctl: the control program for nk's agent.

A test build of nk (its nk_features.AGENT) connects to this program, on
the port after nkd's, and then does what it is told: types keys, sends
its screen as text, says what it has open.  PROTOCOL.md, "The control
agent", has the records.

    nkctl.py [--port 8057] [--timeout 180] [script ...]

waits for nk to connect and runs the scripts (files, one after the other,
or the standard input when none is named), a command a line:

    key f1 down return      keys by name (see KEYS), a number ($85, 133; of
                            two digits or more) or a character; with c=-,
                            ctrl- or shift- before it for the modifier keys
                            held: c=-s, shift-down
    type some text          the rest of the line, typed
    line some text          the same and RETURN after it
    screen                  prints nk's screen
    wait some text          until the screen has the text (--timeout)
    expect some text        fails unless the screen has the text now
    absent some text        fails if the screen has the text now
    when some text: key y   the command after the colon, if the screen has
                            the text now (a question that may come or not)
    info                    prints the file's name, whether it was changed,
                            and how the last build went
    sleep 2                 seconds
    quit                    ends the agent's connection; nk goes on

Empty lines and lines that begin with # are skipped.  Keys are answered
when nk asks for its next key, so a command after "key f5" runs when the
build is over.  The exit status is 0 when every wait and expect held.
"""

import argparse
import socket
import sys
import time

import nkproto

VERSION = 2
DEFAULT_PORT = 8057
MAX_KEYS = 64

HELLO = b"H"
KEYS_RECORD = b"K"
SCREEN = b"S"
INFO = b"I"
QUIT = b"Q"
ACK = b"A"

# Key names: the Commodore's codes, which nk's user interface (uilib)
# uses on every machine.
KEYS = {
    "return": 0x0D, "enter": 0x0D, "stop": 0x03, "esc": 0x03, "space": 0x20,
    "up": 0x91, "down": 0x11, "left": 0x9D, "right": 0x1D,
    "home": 0x13, "clr": 0x93, "del": 0x14, "ins": 0x94, "tab": 0x09, "backtab": 0x18,
    "f1": 0x85, "f2": 0x89, "f3": 0x86, "f4": 0x8A, "f5": 0x87, "f6": 0x8B, "f7": 0x88, "f8": 0x8C,
}  # fmt: skip

# Modifier keys before a key's name, and their bits (uilib's MOD_ bits).
MODIFIERS = {"shift-": 1, "c=-": 2, "ctrl-": 4}


# PETSCII's box lines as screen codes: the horizontal and the vertical
# line, and corners, tees and the cross.
PETSCII_LINES = {0x40: "-", 0x5D: "|"}
PETSCII_LINES.update(dict.fromkeys((0x5B, 0x6B, 0x6D, 0x6E, 0x70, 0x71, 0x72, 0x73, 0x7D), "+"))


class AgentError(Exception):
    """The agent went away, or a wait or an expect did not hold."""


def screen_text(codes, charset):
    """A row of screen codes as text."""
    if charset == nkproto.CHARSET_ASCII:
        return "".join(chr(code) if 0x20 <= code < 0x7F else "." for code in codes)
    text = []
    for code in codes:
        code &= 0x7F  # (the high bit is reverse video)
        if charset == nkproto.CHARSET_PETSCII and code in PETSCII_LINES:
            char = PETSCII_LINES[code]  # box lines, where OSCII has ` { | } ~
        elif code == 0:
            char = "@"
        elif code <= 26:
            char = chr(code + 0x60)
        elif code <= 31:
            char = "[\\]^_"[code - 27]
        elif code <= 63:
            char = chr(code)
        elif code == 64:
            char = "`"
        elif code <= 90:
            char = chr(code)
        elif code <= 94:
            char = "{|}~"[code - 91]
        elif code == 0x60:
            char = " "  # shifted space
        elif charset == nkproto.CHARSET_OSCII and code >= 0x77:
            char = "++++-|+++"[code - 0x77]  # nk's box lines in the font
        else:
            char = "."
        text.append(char)
    return "".join(text)


class Agent:
    """A connected agent of nk."""

    def __init__(self, sock, timeout=180):
        self.sock = sock
        self.timeout = timeout
        sock.settimeout(timeout)
        record = nkproto.recv_record(sock)
        if record is None or record[0] != HELLO or len(record[1]) < 4:
            raise AgentError("no hello from the agent")
        self.version, self.charset, self.width, self.height = record[1][:4]

    def _record(self):
        try:
            record = nkproto.recv_record(self.sock)
        except socket.timeout:
            raise AgentError(f"no answer from nk in {self.timeout} seconds") from None
        if record is None:
            raise AgentError("nk closed the agent's connection")
        return record

    def _ack(self):
        kind, payload = self._record()
        if kind != ACK:
            raise AgentError(f"record {kind!r} where an answer was expected")
        if payload[:1] != b"\0":
            raise AgentError("the agent does not know that record")

    def keys(self, codes, mods=0):
        """Types the keys, with the modifier keys held (MODIFIERS' bits);
        returns when nk asks for the key after them."""
        codes = bytes(codes)
        for start in range(0, len(codes), MAX_KEYS):
            nkproto.send_record(self.sock, KEYS_RECORD, bytes([mods]) + codes[start : start + MAX_KEYS])
            self._ack()

    def type(self, text):
        # (RETURN is the key at a line's end, whatever a text file has there)
        self.keys(nkproto.to_client(text.encode("ascii"), self.charset).replace(b"\n", b"\r"))

    def screen(self):
        """The screen's rows as text."""
        nkproto.send_record(self.sock, SCREEN)
        rows = [""] * self.height
        while True:
            kind, payload = self._record()
            if kind == ACK:
                return rows
            if kind == SCREEN and payload and payload[0] < self.height:
                rows[payload[0]] = screen_text(payload[1:], self.charset)

    def info(self):
        """What nk has open: name, changed, the last build's status and
        errors, and the modifier keys nk saw with its last key."""
        nkproto.send_record(self.sock, INFO)
        kind, payload = self._record()
        if kind != INFO or len(payload) < 4:
            raise AgentError("no info from the agent")
        self._ack()
        name = nkproto.to_host(payload[4:], self.charset).decode("ascii", "replace")
        return {"name": name, "changed": bool(payload[0]), "status": payload[1], "errors": payload[2], "mods": payload[3]}

    def has(self, text):
        return any(text in row for row in self.screen())

    def wait(self, text):
        """Until the screen has the text; AgentError after the timeout."""
        end = time.monotonic() + self.timeout
        while not self.has(text):
            if time.monotonic() > end:
                raise AgentError(f"the screen did not show {text!r} in {self.timeout} seconds")
            time.sleep(0.5)

    def quit(self):
        nkproto.send_record(self.sock, QUIT)


def key_codes(words, charset=nkproto.CHARSET_ASCII):
    """The keys of a key command, as (modifiers, code) pairs."""
    keys = []
    for word in words:
        name = word
        mods = 0
        while True:
            for prefix, bit in MODIFIERS.items():
                if name.lower().startswith(prefix) and len(name) > len(prefix):
                    mods |= bit
                    name = name[len(prefix) :]
                    break
            else:
                break
        if name.lower() in KEYS:
            code = KEYS[name.lower()]
        elif name.startswith("$") and len(name) > 1:
            code = int(name[1:], 16)
        elif name.isdigit() and len(name) > 1:
            code = int(name)
        elif len(name) == 1 and name.isascii():
            code = nkproto.to_client(name.encode("ascii"), charset)[0]
        else:
            raise AgentError(f"no such key: {word}")
        keys.append((mods, code))
    return keys


def run_line(agent, line, out=sys.stdout):
    """One command of a script; False after quit."""
    line = line.strip("\r\n")
    command, _, rest = line.lstrip().partition(" ")
    if not command or command.startswith("#"):
        return True
    if command == "key":
        # keys that follow each other with the same modifiers go together
        row, held = [], 0
        for mods, code in key_codes(rest.split(), agent.charset) + [(None, 0)]:
            if mods != held and row:
                agent.keys(row, held)
                row = []
            held = mods
            row.append(code)
    elif command == "type":
        agent.type(rest)
    elif command == "line":
        agent.type(rest + "\n")
    elif command == "screen":
        print("\n".join(agent.screen()), file=out)
    elif command == "wait":
        agent.wait(rest)
    elif command == "expect":
        if not agent.has(rest):
            raise AgentError(f"the screen does not show {rest!r}")
    elif command == "absent":
        if agent.has(rest):
            raise AgentError(f"the screen shows {rest!r}")
    elif command == "when":
        text, colon, then = rest.partition(": ")
        if not colon:
            raise AgentError("when: no command after a colon and a space")
        if agent.has(text):
            return run_line(agent, then, out)
    elif command == "info":
        print(agent.info(), file=out)
    elif command == "sleep":
        time.sleep(float(rest))
    elif command == "quit":
        agent.quit()
        return False
    else:
        raise AgentError(f"no such command: {command}")
    return True


def accept(host, port, timeout):
    """Waits for nk's agent to connect."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((host, port))
        server.listen(1)
        server.settimeout(timeout)
        try:
            sock, address = server.accept()
        except socket.timeout:
            raise AgentError(f"nk did not connect in {timeout} seconds") from None
    print(f"nkctl: agent of {address[0]}", file=sys.stderr)
    return sock


def main():
    parser = argparse.ArgumentParser(description="control nk through its agent")
    parser.add_argument("--host", default="0.0.0.0", help="the address to listen on")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="the port: nkd's and one (8057)")
    parser.add_argument("--timeout", type=float, default=180, help="seconds to wait for nk (180)")
    parser.add_argument("script", nargs="*", help="files of commands; the standard input without any")
    args = parser.parse_args()
    name, number = "", 0
    try:
        with accept(args.host, args.port, args.timeout) as sock:
            agent = Agent(sock, args.timeout)
            going = True
            for name in args.script or ["-"]:
                with sys.stdin if name == "-" else open(name, encoding="ascii") as lines:
                    for number, line in enumerate(lines, 1):
                        going = run_line(agent, line)
                        if not going:
                            break
                if not going:
                    break
    except (AgentError, nkproto.ProtocolError, OSError) as error:
        print(f"nkctl: {name} line {number}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
