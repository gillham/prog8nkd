#!/usr/bin/env python3
"""
Network Kompile Daemon (nkd): compiles what an 'nk' client on a retro
computer sends, and sends back the toolchain's output as it comes and the
files it built.  Protocol version 2: see PROTOCOL.md.

    nkd.py [--host ADDRESS] [--port 8056] [--work DIR] [--targets FILE]

It listens on this machine only (127.0.0.1) unless --host names another
address: 0.0.0.0 for all of them, which a retro computer on the network
needs.  The toolchains of targets.json have to be in the PATH, or named
there with their whole path (README.md, "Targets").
"""

import argparse
import fnmatch
import ipaddress
import json
import os
import re
import shlex
import shutil
import socketserver
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import nkproto

# nkd's own version (the protocol's is nkproto.VERSION)
VERSION = "0.1.0"

HOST = "127.0.0.1"
PORT = 8056

# Limits of one build.
MAX_FILES = 64
MAX_FILE_SIZE = 4 * 1024 * 1024
MAX_TOTAL_SIZE = 16 * 1024 * 1024
IDLE_TIMEOUT = 60  # seconds without a byte from the client
BUILD_TIMEOUT = 300  # seconds a toolchain may run
VERSION_TIMEOUT = 15  # seconds a toolchain may take to say its version

# A version in what a toolchain prints of itself: the first thing like
# 2.19, 14.0 or 0.11.2-dev
VERSION_TEXT = re.compile(r"\d+(?:\.\d+)+[A-Za-z0-9.\-]*")

# A file, project, client or target name: no directories, no leading dot.
NAME = re.compile(r"[A-Za-z0-9_+\-][A-Za-z0-9_+\-.]{0,63}")

# A toolchain's message about a place in a source:
#   file:line:col: error: text          p8c, prog8c -plaintext, 64tass
#   file:line: Error: text              cc65
#   file(line): Error: text             cc65's assembler
#   file(line) : error 5: text          tmpx, acme --msvc ("Error - File ...": not read)
#   /dir/file(line, col) : error 3005: text     oscar64
MESSAGE = re.compile(
    r"^(?P<file>[^:\s(]+)"
    r"(?::(?P<line>\d+)(?::(?P<col>\d+))?|\((?P<line2>\d+)(?:,\s*(?P<col2>\d+))?\))\s*:\s*"
    r"(?P<kind>[A-Za-z ]*error)(?:\s+[A-Za-z]?\d+)?\b:?\s*(?P<text>.*)$",
    re.IGNORECASE,
)


# Names that are devices on Windows, whatever follows a dot: no file or
# directory is made of one, on any system.
DEVICES = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])", re.IGNORECASE)


class Refused(Exception):
    """A request the server does not carry out; the text goes to the client."""


def safe_name(name, what):
    """The name, if it is one this server makes a file or directory of."""
    if not NAME.fullmatch(name) or ".." in name or name.endswith(".") or DEVICES.fullmatch(name.split(".")[0]):
        raise Refused(f"not a usable {what} name: {name[:40]!r}")
    return name


class TargetError(Exception):
    """A target of the targets file that cannot be used."""


def check_targets(targets):
    """The targets of a targets file, each one looked over: TargetError
    says what is wrong with the first that cannot be used."""
    if not isinstance(targets, dict):
        raise TargetError("not an object of targets")
    for name, target in targets.items():
        def wrong(what):
            return TargetError(f"target {name}: {what}")
        if not isinstance(target, dict):
            raise wrong("not an object")
        command = target.get("command")
        if command is not None:
            if not isinstance(command, list) or not command or not all(isinstance(c, str) for c in command):
                raise wrong('"command" has to be a list of strings, the program first')
            if "toolchain" in target or "tool_args" in target:
                raise wrong('"command" stands in place of "toolchain" and "tool_args"')
        elif not isinstance(target.get("toolchain"), str) or not isinstance(target.get("tool_args", ""), str):
            raise wrong('needs "command", a list, or "toolchain" (and "tool_args"), strings')
        env = target.get("env", {})
        if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
            raise wrong('"env" has to be an object of strings')
        path = target.get("path", {})
        if not isinstance(path, dict) or set(path) - {"pre", "post"}:
            raise wrong('"path" has to be an object with "pre" and "post"')
        for key, value in path.items():
            if not isinstance(value, str) and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
                raise wrong(f'"path": "{key}" has to be a directory or a list of them')
        version = target.get("version")
        if version is not None and not (isinstance(version, list) and all(isinstance(v, str) for v in version)):
            raise wrong('"version" has to be a list of strings: the arguments that make the program say its version')
        if not isinstance(target.get("name", ""), str):
            raise wrong('"name" has to be a string')
        outputs = target.get("outputs", [])
        if not isinstance(outputs, list) or not all(isinstance(o, str) for o in outputs):
            raise wrong('"outputs" has to be a list of strings')
    return targets


def target_command(target, output):
    """The toolchain's command without the main file: the program and its
    arguments, with the output's name where {{output}} stands."""
    if "command" in target:
        program, arguments = target["command"][0], target["command"][1:]
    else:
        # (the older way: one string, split as a shell would)
        program, arguments = target["toolchain"], shlex.split(target.get("tool_args", ""))
    return [program] + [a.replace("{{output}}", output) for a in arguments]


def target_env(target, base=None):
    """The toolchain's environment: this process's, with the target's
    "env" (variables set or replaced) and its "path" (directories before
    and after those of PATH).  None when the target has neither."""
    if "env" not in target and "path" not in target:
        return None
    env = dict(os.environ if base is None else base)
    env.update(target.get("env", {}))
    path = target.get("path", {})
    def directories(key):
        value = path.get(key, [])
        return [value] if isinstance(value, str) else list(value)
    # (Windows has it as "Path" or "PATH": the one that is there)
    name = next((key for key in env if key.upper() == "PATH"), "PATH")
    parts = directories("pre") + [p for p in [env.get(name, "")] if p] + directories("post")
    if path:
        env[name] = os.pathsep.join(p for p in parts if p)
    return env


def target_label(target):
    """What a target's toolchain is called in messages: its "name", or
    the program without its directories."""
    return target.get("name") or Path(target_command(target, "")[0]).stem


def probe(target):
    """Looks for a target's program, in the PATH the target gives it,
    and asks it for its version if the target says how ("version": the
    arguments after the program).  Returns (found, version); the version
    is "" when there is none to tell."""
    program = target_command(target, "")[0]
    env = target_env(target)
    path = next((value for key, value in (env or os.environ).items() if key.upper() == "PATH"), None)
    if shutil.which(program, path=path) is None:
        return False, ""
    if "version" not in target:
        return True, ""
    try:
        done = subprocess.run(
            [program] + target["version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, errors="replace", env=env, timeout=VERSION_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True, ""
    found = VERSION_TEXT.search(done.stdout)
    return True, found[0][:16] if found else ""


class Tools:
    """What is known of the targets' toolchains: for each target whether
    its program is there, and its version.  Targets with the same
    program, environment and version arguments are looked at once."""

    def __init__(self, targets):
        self.targets = targets
        self.known = {}  # a target's key -> (found, version)
        self.lock = threading.Lock()

    @staticmethod
    def key(target):
        return json.dumps([target_command(target, "")[0], target.get("version"), target.get("env"), target.get("path")], sort_keys=True)

    def look(self, name):
        """(found, version) of a target; a program that was not there is
        looked for again, as it may have been installed since."""
        target = self.targets[name]
        key = self.key(target)
        with self.lock:
            state = self.known.get(key)
            if state is None or not state[0]:
                state = self.known[key] = probe(target)
            return state

    def report(self):
        """A line for each target, for the server's own output."""
        for name in self.targets:
            found, version = self.look(name)
            label = target_label(self.targets[name])
            if found:
                print(f"nkd: target {name}: {label}{' ' + version if version else ''}", flush=True)
            else:
                print(f"nkd: target {name}: {label} is not there", flush=True)


def tools_of(server):
    """The server's Tools (made at the first use when the server was
    set up without)."""
    if getattr(server, "tools", None) is None or server.tools.targets is not server.targets:
        server.tools = Tools(server.targets)
    return server.tools


class Build:
    """One connection: a project's files, the toolchain's run, the results."""

    def __init__(self, sock, address, server):
        self.sock = sock
        self.address = address
        self.server = server
        self.charset = nkproto.CHARSET_ASCII
        self.client = "unknown"
        self.project = None
        self.target = None
        self.target_name = None
        self.directory = None
        self.files = {}  # name -> flags
        self.main = None
        self.total = 0

    # ---- to the client ----

    def text(self, string):
        return nkproto.to_client(string.encode("ascii", "replace"), self.charset)

    def log(self, line):
        """A line for the client's log (long lines in several records)."""
        data = self.text(line)
        for start in range(0, max(len(data), 1), nkproto.MAX_PAYLOAD):
            nkproto.send_record(self.sock, nkproto.LOG, data[start : start + nkproto.MAX_PAYLOAD])

    def end(self, status, errors=0, files=0, message=""):
        payload = bytes([status, min(errors, 255), min(files, 255)]) + self.text(message)
        nkproto.send_record(self.sock, nkproto.END, payload[: nkproto.MAX_PAYLOAD])

    def say(self, message):
        print(f"{self.address[0]} {self.client}: {message}", flush=True)

    # ---- from the client ----

    def string(self, data):
        """A name or other short text of the client, as a str."""
        return nkproto.to_host(data, self.charset).decode("ascii", "replace").strip("\n")

    def hello(self, payload):
        if len(payload) < 2:
            raise Refused("a short hello record")
        if payload[0] != nkproto.VERSION:
            raise Refused(f"protocol version {payload[0]} is not this server's ({nkproto.VERSION})")
        if payload[1] not in nkproto.CHARSETS.values():
            raise Refused(f"character set {payload[1]} is not known")
        self.charset = payload[1]
        self.client = safe_name(self.string(payload[2:]) or "unknown", "client")

    def set_project(self, payload):
        parts = payload.split(b"\0")
        if len(parts) < 2:
            raise Refused("a project record needs a project and a target")
        self.project = safe_name(self.string(parts[0]), "project")
        self.target_name = self.string(parts[1])
        self.target = self.server.targets.get(self.target_name)
        if self.target is None:
            known = ", ".join(sorted(self.server.targets))
            raise Refused(f"no target {self.target_name[:40]!r}; there are: {known}")
        # a directory of this client's project, emptied for each build
        packed = ipaddress.ip_address(self.address[0]).packed.hex()
        self.directory = self.server.work / f"{packed}_{self.client}_{self.target_name}_{self.project}"
        if self.directory.exists():
            shutil.rmtree(self.directory)
        self.directory.mkdir(parents=True)
        self.say(f"project {self.project} for {self.target_name}")

    def receive_file(self, payload):
        """A file: its record, then data records up to the next other record,
        which is returned."""
        if self.directory is None:
            raise Refused("a file before the project record")
        if len(payload) < 2:
            raise Refused("a short file record")
        flags = payload[0]
        name = safe_name(self.string(payload[1:]).lower(), "file")
        if len(self.files) >= MAX_FILES:
            raise Refused(f"{name}: too many files")
        data = bytearray()
        while True:
            record = nkproto.recv_record(self.sock)
            if record is None or record[0] != nkproto.DATA:
                break
            data += record[1]
            if len(data) > MAX_FILE_SIZE or self.total + len(data) > MAX_TOTAL_SIZE:
                raise Refused(f"{name}: too many bytes")
        size = len(data)
        self.total += size
        if flags & nkproto.FILE_TEXT:
            data = nkproto.to_host(bytes(data), self.charset)
        (self.directory / name).write_bytes(data)
        self.files[name] = flags
        if flags & nkproto.FILE_MAIN:
            self.main = name
        self.say(f"file {name}, {size} bytes" + (" (main)" if flags & nkproto.FILE_MAIN else ""))
        return record

    # ---- the build ----

    def build(self, payload):
        if self.main is None:
            raise Refused("no main file was sent")
        output = self.project
        command = target_command(self.target, output)
        # (for the client's screen: the target's name for its toolchain,
        # or the program without its directories)
        tool = target_label(self.target)
        found, version = tools_of(self.server).look(self.target_name)
        if not found:
            raise Refused(f"{tool} is not installed on the server")
        extra = self.string(payload)
        if extra:
            if self.server.allow_args:
                command += shlex.split(extra)
            else:
                self.log("(the server takes no extra arguments: left out)")
        command.append(self.main)
        self.say("run " + " ".join(command))
        if version:
            # (a line of its own: the end's message has no room for it
            # on a 40 column screen)
            self.log(f"{tool} {version}")
        before = self.snapshot()
        began = time.monotonic()
        try:
            process = subprocess.Popen(
                command, cwd=self.directory, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, errors="replace", env=target_env(self.target),
            )
        except OSError as error:
            raise Refused(f"the toolchain did not start: {error}") from None
        killer = threading.Timer(BUILD_TIMEOUT, process.kill)
        killer.start()
        errors = 0
        try:
            for line in process.stdout:
                line = line.rstrip("\r\n")
                self.log(line)
                errors += self.message(line)
            code = process.wait()
        finally:
            killer.cancel()
            if process.poll() is None:
                process.kill()
            process.stdout.close()
        # for the end record's message, which is short enough for a line
        # of a 40 column screen (the client's own clock is of no use: it
        # stands still while the client reads and writes)
        took = f"{time.monotonic() - began:.3f} s"
        count = "no errors" if errors == 0 else "1 error" if errors == 1 else f"{errors} errors"
        if code != 0:
            self.say(f"failed ({code}), {errors} errors")
            self.end(nkproto.STATUS_FAILED, errors, 0, f"{tool} failed ({code}) in {took}, {count}")
            return
        sent = self.send_outputs(before, output)
        self.say(f"built, {sent} files sent")
        self.end(nkproto.STATUS_OK, errors, sent, f"built in {took} by {tool}, {count}")

    def message(self, line):
        """An error record for a line that names a place; 1 if it was one."""
        match = MESSAGE.match(line)
        if not match:
            return 0
        number = int(match["line"] or match["line2"])
        column = int(match["col"] or match["col2"] or 0)
        payload = struct.pack("<HB", min(number, 65535), min(column, 255))
        payload += self.text(Path(match["file"]).name) + b"\0" + self.text(match["text"])
        nkproto.send_record(self.sock, nkproto.ERROR, payload[: nkproto.MAX_PAYLOAD])
        return 1

    def snapshot(self):
        return {path.name: path.stat().st_mtime_ns for path in self.directory.iterdir() if path.is_file()}

    def send_outputs(self, before, output):
        """The files the toolchain wrote that the target's outputs name."""
        patterns = [p.replace("{{output}}", output) for p in self.target.get("outputs", ["{{output}}"])]
        sent = 0
        for path in sorted(self.directory.iterdir()):
            if not path.is_file() or path.name in self.files:
                continue
            if before.get(path.name) == path.stat().st_mtime_ns:
                continue
            if not any(fnmatch.fnmatch(path.name, pattern) for pattern in patterns):
                continue
            data = path.read_bytes()
            nkproto.send_record(self.sock, nkproto.OUTPUT, struct.pack("<I", len(data)) + self.text(path.name))
            nkproto.send_data(self.sock, data)
            sent += 1
        return sent

    def run(self):
        """Records until the build is done or the client goes."""
        self.sock.settimeout(IDLE_TIMEOUT)
        try:
            record = nkproto.recv_record(self.sock)
            if record is None:
                return
            if record[0] != nkproto.HELLO:
                raise Refused("the first record has to be the hello record")
            self.hello(record[1])
            record = nkproto.recv_record(self.sock)
            while record is not None:
                kind, payload = record
                if kind == nkproto.FILE:
                    record = self.receive_file(payload)
                    continue
                if kind == nkproto.PROJECT:
                    self.set_project(payload)
                elif kind == nkproto.BUILD:
                    self.build(payload)
                    return
                else:
                    raise Refused(f"a record of type {kind!r} is not expected here")
                record = nkproto.recv_record(self.sock)
        except Refused as refused:
            self.say(f"refused: {refused}")
            self.end(nkproto.STATUS_ERROR, 0, 0, str(refused))
        except nkproto.ProtocolError as error:
            self.say(f"protocol: {error}")
        except OSError as error:  # a timeout, a reset
            self.say(f"connection: {error}")


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        Build(self.request, self.client_address, self.server).run()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    # (a packaged nkd, made with PyInstaller, has its files beside the
    # program, not beside this module)
    here = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=HOST, help=f"the address to listen on (default: {HOST}, this machine only; 0.0.0.0 for all)")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--work", type=Path, default=Path.cwd() / "output", help="where the builds are made")
    parser.add_argument("--targets", type=Path, default=here / "targets.json")
    parser.add_argument("--allow-args", action="store_true", help="pass a client's extra arguments to the toolchain")
    parser.add_argument("--version", action="version", version=f"nkd {VERSION}, protocol {nkproto.VERSION}")
    args = parser.parse_args()
    try:
        targets = check_targets(json.loads(args.targets.read_text()))
    except (OSError, ValueError, TargetError) as error:
        sys.exit(f"nkd: {args.targets}: {error}")
    args.work.mkdir(parents=True, exist_ok=True)
    try:
        server = Server((args.host, args.port), Handler)
    except OSError as error:
        sys.exit(f"nkd: {args.host}:{args.port}: {error}")
    with server:
        server.targets = targets
        server.work = args.work.resolve()
        server.allow_args = args.allow_args
        server.tools = Tools(targets)
        print(f"nkd {VERSION}: protocol {nkproto.VERSION}, listening on {args.host}:{server.server_address[1]}", flush=True)
        server.tools.report()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("nkd: stopped")


if __name__ == "__main__":
    main()
