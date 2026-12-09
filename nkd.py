#!/usr/bin/env python3
"""
Network Kompile Daemon (nkd): compiles what an 'nk' client on a retro
computer sends, and sends back the toolchain's output as it comes and the
files it built.  Protocol version 2: see PROTOCOL.md.

    nkd.py [--host ADDRESS] [--port 8056] [--work DIR] [--targets FILE]

The toolchains of targets.json have to be in the PATH.
"""

import argparse
import fnmatch
import ipaddress
import json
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

HOST = "0.0.0.0"
PORT = 8056

# Limits of one build.
MAX_FILES = 64
MAX_FILE_SIZE = 4 * 1024 * 1024
MAX_TOTAL_SIZE = 16 * 1024 * 1024
IDLE_TIMEOUT = 60  # seconds without a byte from the client
BUILD_TIMEOUT = 300  # seconds a toolchain may run

# A file, project, client or target name: no directories, no leading dot.
NAME = re.compile(r"[A-Za-z0-9_+\-][A-Za-z0-9_+\-.]{0,63}")

# A toolchain's message about a place in a source: "file:line:col: error: text"
# (p8c, prog8c -plaintext) and "file(line): Error: text" (cc65).
MESSAGE = re.compile(r"^(?P<file>[^:\s(]+)(?::(?P<line>\d+)(?::(?P<col>\d+))?|\((?P<line2>\d+)\)):\s*(?P<kind>[A-Za-z ]*error)\b:?\s*(?P<text>.*)$", re.IGNORECASE)


class Refused(Exception):
    """A request the server does not carry out; the text goes to the client."""


def safe_name(name, what):
    """The name, if it is one this server makes a file or directory of."""
    if not NAME.fullmatch(name) or ".." in name:
        raise Refused(f"not a usable {what} name: {name[:40]!r}")
    return name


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
        command = [self.target["toolchain"]]
        command += shlex.split(self.target.get("tool_args", "").replace("{{output}}", output))
        extra = self.string(payload)
        if extra:
            if self.server.allow_args:
                command += shlex.split(extra)
            else:
                self.log("(the server takes no extra arguments: left out)")
        command.append(self.main)
        self.say("run " + " ".join(command))
        before = self.snapshot()
        began = time.monotonic()
        try:
            process = subprocess.Popen(
                command, cwd=self.directory, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, errors="replace",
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
        # for the end record's message, which is short enough for a line
        # of a 40 column screen (the client's own clock is of no use: it
        # stands still while the client reads and writes)
        took = f"{time.monotonic() - began:.3f} s"
        count = "no errors" if errors == 0 else "1 error" if errors == 1 else f"{errors} errors"
        if code != 0:
            self.say(f"failed ({code}), {errors} errors")
            self.end(nkproto.STATUS_FAILED, errors, 0, f"{command[0]} failed ({code}) in {took}, {count}")
            return
        sent = self.send_outputs(before, output)
        self.say(f"built, {sent} files sent")
        self.end(nkproto.STATUS_OK, errors, sent, f"built in {took} by {command[0]}, {count}")

    def message(self, line):
        """An error record for a line that names a place; 1 if it was one."""
        match = MESSAGE.match(line)
        if not match:
            return 0
        number = int(match["line"] or match["line2"])
        column = int(match["col"] or 0)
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
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=HOST, help="the address to listen on (default: all)")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--work", type=Path, default=Path.cwd() / "output", help="where the builds are made")
    parser.add_argument("--targets", type=Path, default=here / "targets.json")
    parser.add_argument("--allow-args", action="store_true", help="pass a client's extra arguments to the toolchain")
    args = parser.parse_args()
    try:
        targets = json.loads(args.targets.read_text())
    except (OSError, ValueError) as error:
        sys.exit(f"nkd: {args.targets}: {error}")
    args.work.mkdir(parents=True, exist_ok=True)
    with Server((args.host, args.port), Handler) as server:
        server.targets = targets
        server.work = args.work.resolve()
        server.allow_args = args.allow_args
        print(f"nkd: protocol {nkproto.VERSION}, listening on {args.host}:{server.server_address[1]}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("nkd: stopped")


if __name__ == "__main__":
    main()
