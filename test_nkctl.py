#!/usr/bin/env python3
"""
Tests of nkctl with an agent played by this program: python3 test_nkctl.py
"""

import io
import socket
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nkctl  # noqa: E402
import nkproto  # noqa: E402

WIDTH, HEIGHT = 40, 3


def fake_agent(sock, typed, held=None):
    """nk's side: a screen whose first row is what was typed."""
    ack = lambda result=0: nkproto.send_record(sock, nkctl.ACK, bytes([result]))  # noqa: E731
    nkproto.send_record(sock, nkctl.HELLO, bytes([1, nkproto.CHARSET_OSCII, WIDTH, HEIGHT]))
    while True:
        record = nkproto.recv_record(sock)
        if record is None or record[0] == nkctl.QUIT:
            break
        kind, payload = record
        if kind == nkctl.KEYS_RECORD:
            typed += payload[1:]
            if held is not None:
                held += payload[:1] * (len(payload) - 1)
            ack()
        elif kind == nkctl.SCREEN:
            # PETSCII to screen codes: $40-$5f to $00-$1f, $60-$7f to $40-$5f
            row = bytes(code - 0x40 if 0x40 <= code < 0x60 else code - 0x20 if code >= 0x60 else code for code in typed if 0x20 <= code < 0x80)
            for number in range(HEIGHT):
                codes = (row if number == 0 else b"\x77\x7b\x78").ljust(WIDTH, b" ")
                nkproto.send_record(sock, nkctl.SCREEN, bytes([number]) + codes[:WIDTH])
            ack()
        elif kind == nkctl.INFO:
            nkproto.send_record(sock, nkctl.INFO, bytes([1, 0, 2, 4]) + b"HELLO.P8")
            ack()
        else:
            ack(1)
    sock.close()


class NkctlTest(unittest.TestCase):
    def setUp(self):
        ours, theirs = socket.socketpair()
        self.typed = bytearray()
        self.held = bytearray()
        self.thread = threading.Thread(target=fake_agent, args=(theirs, self.typed, self.held), daemon=True)
        self.thread.start()
        self.agent = nkctl.Agent(ours, timeout=1)
        self.addCleanup(ours.close)

    def run_script(self, text):
        out = io.StringIO()
        for line in text.splitlines():
            if not nkctl.run_line(self.agent, line, out):
                break
        return out.getvalue()

    def test_hello(self):
        self.assertEqual((self.agent.charset, self.agent.width, self.agent.height), (nkproto.CHARSET_OSCII, WIDTH, HEIGHT))

    def test_keys_and_text(self):
        self.run_script("# a comment\n\nkey f5 down $0d $03\ntype ab {\nline x")
        self.assertEqual(bytes(self.typed), b"\x87\x11\x0d\x03AB {X\x0d")

    def test_modifiers(self):
        self.run_script("key c=-s c=-o x ctrl-s shift-down shift-c=-z c=-- 7 13")
        self.assertEqual(bytes(self.typed), b"SOXS\x11Z-7\x0d")
        self.assertEqual(bytes(self.held), bytes([2, 2, 0, 4, 1, 3, 2, 0, 0]))

    def test_long_text_is_sent_in_pieces(self):
        self.agent.type("a" * 150)
        self.assertEqual(bytes(self.typed), b"A" * 150)

    def test_screen(self):
        out = self.run_script("type main {\nscreen")
        rows = out.splitlines()
        self.assertEqual(rows[0].rstrip(), "main {")
        self.assertEqual(rows[1].rstrip(), "+-+")

    def test_expect_and_wait(self):
        self.run_script("type hello\nexpect hello\nwait hello\nabsent world")
        with self.assertRaises(nkctl.AgentError):
            self.run_script("expect world")
        with self.assertRaises(nkctl.AgentError):
            self.run_script("absent hello")
        with self.assertRaises(nkctl.AgentError):
            self.run_script("wait world")

    def test_when(self):
        self.run_script("type hello\nwhen hello: type 1\nwhen world: type 2")
        self.assertEqual(bytes(self.typed), b"HELLO1")
        with self.assertRaises(nkctl.AgentError):
            self.run_script("when hello")

    def test_info(self):
        self.assertEqual(self.agent.info(), {"name": "hello.p8", "changed": True, "status": 0, "errors": 2, "mods": 4})

    def test_bad_commands(self):
        with self.assertRaises(nkctl.AgentError):
            self.run_script("key nosuch")
        with self.assertRaises(nkctl.AgentError):
            self.run_script("nosuch")

    def test_quit(self):
        self.assertFalse(nkctl.run_line(self.agent, "quit"))
        self.thread.join(2)
        self.assertFalse(self.thread.is_alive())


if __name__ == "__main__":
    unittest.main()
