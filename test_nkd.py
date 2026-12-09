#!/usr/bin/env python3
"""
Tests of nkd with the test client, on this machine: python3 test_nkd.py

They start a server on a free port and need p8c in the PATH.
"""

import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "nkc"))
import json  # noqa: E402

import nkc  # noqa: E402
import nkd  # noqa: E402
import nkproto  # noqa: E402

HELLO = """%import textio
%import module
%zeropage basicsafe

main {
    sub start() {
        ; braces {}, a pipe |, a tilde ~, a backslash \\ and an under_score
        txt.print("Hello, World!\\n")
        module.dowork()
    }
}
"""
MODULE = """module {
    sub dowork() {
    }
}
"""
BAD = """main {
    sub start() {
        ubyte x = nosuch
    }
}
"""
OVERLAY = """%import textio
%zeropage basicsafe

main {
    sub start() {
        far.away()
    }
}

far {
    %overlay 1
    sub away() {
        txt.print("far")
    }
}
"""


class Quiet:
    def __call__(self, line):
        pass


@unittest.skipUnless(shutil.which("p8c"), "p8c is not in the PATH")
class NkdTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="nkdtest"))
        cls.src = cls.tmp / "src"
        cls.src.mkdir()
        for name, text in (("hello.p8", HELLO), ("module.p8", MODULE), ("bad.p8", BAD), ("ovl.p8", OVERLAY)):
            (cls.src / name).write_text(text)
        cls.server = nkd.Server(("127.0.0.1", 0), nkd.Handler)
        cls.server.targets = json.loads((HERE / "targets.json").read_text())
        cls.server.work = cls.tmp / "work"
        cls.server.allow_args = False
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp)

    def build(self, main, extras=(), target="c64p8c", charset=nkproto.CHARSET_PETSCII, project=None):
        return nkc.build(
            "127.0.0.1", self.port, target, charset, project or Path(main).stem,
            self.src / main, [self.src / e for e in extras], show=Quiet(),
        )

    def local(self, main, target):
        """The same program built here, for comparison."""
        out = self.tmp / f"local_{target}_{Path(main).stem}"
        out.mkdir(exist_ok=True)
        for path in self.src.iterdir():
            shutil.copy(path, out)
        subprocess.run(["p8c", "-target", target, main], cwd=out, check=True, capture_output=True)
        return out

    def test_charset_round_trip(self):
        text = bytes(range(0x20, 0x7F)) + b"\n"
        for charset in (nkproto.CHARSET_PETSCII, nkproto.CHARSET_OSCII, nkproto.CHARSET_ASCII):
            self.assertEqual(nkproto.to_host(nkproto.to_client(text, charset), charset), text)
        self.assertEqual(nkproto.to_client(b"Ab\n", nkproto.CHARSET_PETSCII), b"\xc1\x42\x0d")

    def test_build_from_each_charset(self):
        for charset in (nkproto.CHARSET_PETSCII, nkproto.CHARSET_OSCII, nkproto.CHARSET_ASCII):
            status, _, errors, outputs, message = self.build("hello.p8", ["module.p8"], charset=charset)
            self.assertEqual((status, errors), (nkproto.STATUS_OK, []))
            self.assertRegex(message, r"^built in \d+\.\d{3} s by p8c, no errors$")
            self.assertEqual(list(outputs), ["hello.prg"])
            self.assertEqual(outputs["hello.prg"], (self.local("hello.p8", "c64") / "hello.prg").read_bytes())

    def test_cx16_target(self):
        status, _, _, outputs, _ = self.build("hello.p8", ["module.p8"], target="cx16p8c")
        self.assertEqual(status, nkproto.STATUS_OK)
        self.assertEqual(outputs["hello.prg"], (self.local("hello.p8", "cx16") / "hello.prg").read_bytes())

    def test_overlays_come_back_too(self):
        status, _, _, outputs, _ = self.build("ovl.p8")
        self.assertEqual(status, nkproto.STATUS_OK)
        self.assertEqual(sorted(outputs), ["ovl.non", "ovl.prg"])
        self.assertEqual(outputs["ovl.non"], (self.local("ovl.p8", "c64") / "ovl.non").read_bytes())

    def test_compile_error(self):
        status, lines, errors, outputs, _ = self.build("bad.p8")
        self.assertEqual(status, nkproto.STATUS_FAILED)
        self.assertEqual(outputs, {})
        self.assertEqual(errors, [("bad.p8", 3, 19, "undefined symbol: nosuch")])
        self.assertIn("bad.p8:3:19: error: undefined symbol: nosuch", lines)

    def test_missing_import(self):
        status, _, _, outputs, _ = self.build("hello.p8")  # without module.p8
        self.assertEqual(status, nkproto.STATUS_FAILED)
        self.assertEqual(outputs, {})

    def test_unknown_target(self):
        status, _, _, _, message = self.build("hello.p8", target="nosuch")
        self.assertEqual(status, nkproto.STATUS_ERROR)
        self.assertIn("no target", message)

    def raw(self, records):
        """Sends records as they are; the end record's (status, message)."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            for kind, payload in records:
                nkproto.send_record(sock, kind, payload)
            while True:
                record = nkproto.recv_record(sock)
                if record is None:
                    return None
                if record[0] == nkproto.END:
                    return record[1][0], record[1][3:].decode()

    def test_names_stay_in_the_work_directory(self):
        hello = (nkproto.HELLO, bytes([nkproto.VERSION, nkproto.CHARSET_ASCII]) + b"t")
        for project in (b"../../x", b"/etc", b".hidden", b"a/b", b""):
            status, message = self.raw([hello, (nkproto.PROJECT, project + b"\0c64p8c")])
            self.assertEqual(status, nkproto.STATUS_ERROR, project)
        project = (nkproto.PROJECT, b"ok\0c64p8c")
        for name in (b"../evil.p8", b"/tmp/evil.p8", b"..", b"a\\b"):
            status, message = self.raw([hello, project, (nkproto.FILE, b"\x03" + name)])
            self.assertEqual(status, nkproto.STATUS_ERROR, name)
        self.assertFalse((self.tmp / "evil.p8").exists())

    def test_refusals(self):
        hello = (nkproto.HELLO, bytes([nkproto.VERSION, nkproto.CHARSET_ASCII]) + b"t")
        self.assertEqual(self.raw([(nkproto.HELLO, bytes([1, 0]))])[0], nkproto.STATUS_ERROR)
        self.assertEqual(self.raw([(nkproto.BUILD, b"")])[0], nkproto.STATUS_ERROR)
        self.assertEqual(self.raw([hello, (nkproto.PROJECT, b"ok\0c64p8c"), (nkproto.BUILD, b"")])[0], nkproto.STATUS_ERROR)


if __name__ == "__main__":
    unittest.main()
