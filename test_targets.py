#!/usr/bin/env python3
"""
Tests of nkd's targets file and of what does not need a toolchain: the
keys of a target, its command and environment, names that Windows takes
for devices, and a build by a "toolchain" that is this Python.

    python3 test_targets.py
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "nkc"))

import nkc  # noqa: E402
import nkd  # noqa: E402
import nkproto  # noqa: E402

# a toolchain: writes <output>.prg with its arguments, the variable
# NKD_TEST and the first directory of PATH in it, or fails for "bad"
TOOL = """import os, sys
if sys.argv[1] == "--say-version":
    print("Fake compiler v7.4.1-beta (c) nobody; license 3.0")
    sys.exit(0)
output, main = sys.argv[1], sys.argv[-1]
text = open(main).read()
if "bad" in text:
    print(main + ":2:5: error: this is bad")
    sys.exit(1)
first = os.environ["PATH"].split(os.pathsep)[0]
last = os.environ["PATH"].split(os.pathsep)[-1]
open(output + ".prg", "w").write("|".join([sys.argv[2], os.environ.get("NKD_TEST", ""), first, last]))
print("made " + output + ".prg")
"""


class TargetsFile(unittest.TestCase):
    def test_the_targets_of_the_repository(self):
        nkd.check_targets(json.loads((HERE / "targets.json").read_text()))

    def test_what_is_wrong_is_said(self):
        for target in (
            [], {}, {"toolchain": 1}, {"command": "p8c -target c64"}, {"command": []}, {"command": ["p8c", 1]},
            {"command": ["p8c"], "toolchain": "p8c"}, {"command": ["p8c"], "env": []}, {"command": ["p8c"], "env": {"A": 1}},
            {"command": ["p8c"], "path": "/bin"}, {"command": ["p8c"], "path": {"first": "/bin"}},
            {"command": ["p8c"], "path": {"pre": 1}}, {"command": ["p8c"], "outputs": "*.prg"},
            {"command": ["p8c"], "version": "--version"}, {"command": ["p8c"], "name": 1},
        ):
            with self.assertRaises(nkd.TargetError, msg=target) as raised:
                nkd.check_targets({"t": target})
            self.assertIn("target t", str(raised.exception))
        with self.assertRaises(nkd.TargetError):
            nkd.check_targets([])

    def test_messages(self):
        """The places that toolchains name in their messages."""
        places = {
            "hello.p8:4:9: error: undefined symbol: foo": ("hello.p8", 4, 9),
            "e.c:1: Error: Undeclared identifier 'x'": ("e.c", 1, 0),
            "main.s(12): Error: Unexpected trailing garbage": ("main.s", 12, 0),
            "e.asm(2) : error 5: missing operand at col 6": ("e.asm", 2, 0),
            "e.a(3) : Error (Zone <untitled>): No value given.": ("e.a", 3, 0),
            "/work/dir/e2.c(1, 25) : error 3005: Unknown identifier 'x'": ("/work/dir/e2.c", 1, 25),
        }
        for line, (name, number, column) in places.items():
            match = nkd.MESSAGE.match(line)
            self.assertTrue(match, line)
            self.assertEqual(match["file"], name)
            self.assertEqual(int(match["line"] or match["line2"]), number)
            self.assertEqual(int(match["col"] or match["col2"] or 0), column)
        for line in ("1 errors and 0 warnings generated.", "cl65 failed (1)", "hello.c(5): Warning: unused"):
            self.assertFalse(nkd.MESSAGE.match(line), line)

    def test_command(self):
        old = {"toolchain": "cl65", "tool_args": "-t c64 -o {{output}}"}
        self.assertEqual(nkd.target_command(old, "hello"), ["cl65", "-t", "c64", "-o", "hello"])
        new = {"command": [r"C:\Program Files\Java\bin\java.exe", "-jar", r"C:\My Tools\prog8c.jar", "-out", "{{output}}.prg"]}
        self.assertEqual(
            nkd.target_command(new, "hello"),
            [r"C:\Program Files\Java\bin\java.exe", "-jar", r"C:\My Tools\prog8c.jar", "-out", "hello.prg"],
        )

    def test_env(self):
        base = {"PATH": "/usr/bin", "HOME": "/home/x"}
        self.assertIsNone(nkd.target_env({"toolchain": "p8c"}, base))
        env = nkd.target_env({"env": {"HOME": "/other", "NEW": "1"}}, base)
        self.assertEqual(env, {"PATH": "/usr/bin", "HOME": "/other", "NEW": "1"})
        env = nkd.target_env({"path": {"pre": "/a", "post": ["/y", "/z"]}}, base)
        self.assertEqual(env["PATH"], os.pathsep.join(["/a", "/usr/bin", "/y", "/z"]))
        # "env" first, then "path" around it; Windows' name for it is kept
        env = nkd.target_env({"env": {"Path": "/set"}, "path": {"pre": ["/a"]}}, {"Path": "/usr/bin"})
        self.assertEqual(env, {"Path": os.pathsep.join(["/a", "/set"])})
        self.assertEqual(nkd.target_env({"path": {"pre": "/a"}}, {})["PATH"], "/a")
        self.assertEqual(base, {"PATH": "/usr/bin", "HOME": "/home/x"})

    def test_names_of_devices(self):
        for name in ("con", "NUL", "nul.p8", "Aux.txt", "com1", "lpt9.prg", "prn.a.b", "hello."):
            with self.assertRaises(nkd.Refused, msg=name):
                nkd.safe_name(name, "file")
        for name in ("console.p8", "null", "com10.p8", "contest", "a.con", "hello.p8"):
            self.assertEqual(nkd.safe_name(name, "file"), name)


class BuildByCommand(unittest.TestCase):
    """A whole build, through a target with "command", "env" and "path"."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="nkd targets "))  # (a space in every path)
        (cls.tmp / "tool.py").write_text(TOOL)
        (cls.tmp / "good.p8").write_text("fine\n")
        (cls.tmp / "wrong.p8").write_text("bad\n")
        cls.server = nkd.Server(("127.0.0.1", 0), nkd.Handler)
        cls.server.targets = nkd.check_targets({
            "fake": {
                "command": [sys.executable, str(cls.tmp / "tool.py"), "{{output}}", "an argument with spaces"],
                "env": {"NKD_TEST": "set by the target"},
                "path": {"pre": str(cls.tmp / "first dir"), "post": [str(cls.tmp / "last dir")]},
                "outputs": ["*.prg"],
                "version": [str(cls.tmp / "tool.py"), "--say-version"],
                "name": "fakec",
            },
            "plain": {"command": [sys.executable, str(cls.tmp / "tool.py"), "{{output}}", "x"], "outputs": ["*.prg"]},
            "missing": {"command": [str(cls.tmp / "no such program")], "version": ["--version"]},
            "later": {"command": [str(cls.tmp / "later.cmd" if os.name == "nt" else cls.tmp / "later"), "{{output}}"]},
        })
        cls.server.work = cls.tmp / "work"
        cls.server.allow_args = False
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp)

    def build(self, main, target="fake"):
        return nkc.build("127.0.0.1", self.port, target, nkproto.CHARSET_ASCII, "proj", self.tmp / main, [], show=lambda line: None)

    def test_build(self):
        status, lines, errors, outputs, message = self.build("good.p8")
        self.assertEqual(status, nkproto.STATUS_OK, lines)
        self.assertEqual(list(outputs), ["proj.prg"])
        argument, variable, first, last = outputs["proj.prg"].decode().split("|")
        self.assertEqual(argument, "an argument with spaces")
        self.assertEqual(variable, "set by the target")
        self.assertEqual(first, str(self.tmp / "first dir"))
        self.assertEqual(last, str(self.tmp / "last dir"))
        # the client's lines: the toolchain's name and version, then
        # the end's message with the name
        self.assertEqual(lines[0], "fakec 7.4.1-beta")
        self.assertIn(" by fakec,", message)

    def test_a_target_without_name_and_version(self):
        status, lines, errors, outputs, message = self.build("good.p8", target="plain")
        self.assertEqual(status, nkproto.STATUS_OK, lines)
        self.assertEqual(lines[0], "made proj.prg")
        # the program, not its directories
        self.assertIn(" by " + Path(sys.executable).stem + ",", message)

    def test_probe(self):
        targets = self.server.targets
        self.assertEqual(nkd.probe(targets["fake"]), (True, "7.4.1-beta"))
        self.assertEqual(nkd.probe(targets["plain"]), (True, ""))
        self.assertEqual(nkd.probe(targets["missing"]), (False, ""))
        self.assertEqual(nkd.target_label(targets["fake"]), "fakec")
        self.assertEqual(nkd.target_label(targets["missing"]), "no such program")

    def test_a_program_installed_later(self):
        status, lines, errors, outputs, message = self.build("good.p8", target="later")
        self.assertEqual(status, nkproto.STATUS_ERROR)
        self.assertIn("not installed", message)
        if os.name == "nt":
            (self.tmp / "later.cmd").write_text("@echo made\r\n@echo x> %1\r\n")
        else:
            path = self.tmp / "later"
            path.write_text("#!/bin/sh\necho made\necho x > $1\n")
            path.chmod(0o755)
        status, lines, errors, outputs, message = self.build("good.p8", target="later")
        self.assertEqual(status, nkproto.STATUS_OK, lines)

    def test_error_then_build(self):
        status, lines, errors, outputs, message = self.build("wrong.p8")
        self.assertEqual(status, nkproto.STATUS_FAILED)
        self.assertEqual(outputs, {})
        self.assertEqual(self.build("good.p8")[0], nkproto.STATUS_OK)

    def test_a_program_that_is_not_there(self):
        status, lines, errors, outputs, message = self.build("good.p8", target="missing")
        self.assertEqual(status, nkproto.STATUS_ERROR)
        self.assertIn("no such program is not installed", message)
        self.assertEqual(self.build("good.p8")[0], nkproto.STATUS_OK)


if __name__ == "__main__":
    unittest.main()
