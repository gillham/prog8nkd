#!/usr/bin/env python3
"""
A test client for nkd (protocol version 2): what 'nk' does on a retro
computer, from this machine.

    nkc.py [--host H] [--port P] [--target c64p8c] [--charset petscii]
           [--project NAME] [--out DIR] main.p8 [extra files ...]

The files are ASCII text here.  As a retro client would have them in its
own character set, they are converted to --charset before they are sent,
so that the server's conversion is tried too.  A file with --binary is
sent as it is.  The toolchain's lines are printed as they come, and the
files that come back are written to --out.

Exit status: 0 built, 1 the build failed, 2 the server refused or the
connection broke.
"""

import argparse
import socket
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import nkproto  # noqa: E402


def build(host, port, target, charset, project, main, extras, binaries=(), client="nkc", out=None, show=print):
    """One build.  Returns (status, log lines, errors, {name: bytes}, message)."""
    lines, errors, outputs = [], [], {}

    def text(string):
        return nkproto.to_client(string.encode("ascii"), charset)

    def host_text(data):
        return nkproto.to_host(data, charset).decode("ascii", "replace")

    with socket.create_connection((host, port), timeout=30) as sock:
        nkproto.send_record(sock, nkproto.HELLO, bytes([nkproto.VERSION, charset]) + text(client))
        nkproto.send_record(sock, nkproto.PROJECT, text(project) + b"\0" + text(target))
        for path in [main, *extras, *binaries]:
            path = Path(path)
            data = path.read_bytes()
            flags = 0
            if path not in map(Path, binaries):
                flags |= nkproto.FILE_TEXT
                data = nkproto.to_client(data, charset)
            if path == Path(main):
                flags |= nkproto.FILE_MAIN
            nkproto.send_record(sock, nkproto.FILE, bytes([flags]) + text(path.name))
            nkproto.send_data(sock, data)
        nkproto.send_record(sock, nkproto.BUILD)

        sock.settimeout(330)
        name, left, data = None, 0, bytearray()
        while True:
            record = nkproto.recv_record(sock)
            if record is None:
                return nkproto.STATUS_ERROR, lines, errors, outputs, "the server closed the connection"
            kind, payload = record
            if kind == nkproto.LOG:
                lines.append(host_text(payload))
                show(lines[-1])
            elif kind == nkproto.ERROR:
                line, column = struct.unpack("<HB", payload[:3])
                file, _, message = payload[3:].partition(b"\0")
                errors.append((host_text(file), line, column, host_text(message)))
            elif kind == nkproto.OUTPUT:
                left = struct.unpack("<I", payload[:4])[0]
                name, data = host_text(payload[4:]), bytearray()
                if left == 0:
                    outputs[name] = b""
            elif kind == nkproto.DATA:
                data += payload
                if len(data) >= left:
                    outputs[name] = bytes(data)
            elif kind == nkproto.END:
                status, message = payload[0], host_text(payload[3:])
                if out is not None:
                    Path(out).mkdir(parents=True, exist_ok=True)
                    for output, content in outputs.items():
                        (Path(out) / Path(output).name).write_bytes(content)
                return status, lines, errors, outputs, message
            else:
                return nkproto.STATUS_ERROR, lines, errors, outputs, f"an unknown record {kind!r}"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8056)
    parser.add_argument("--target", default="c64p8c")
    parser.add_argument("--charset", default="petscii", choices=sorted(nkproto.CHARSETS))
    parser.add_argument("--project", help="the project's name (default: the main file's, without its ending)")
    parser.add_argument("--client", default="nkc")
    parser.add_argument("--out", default="out", help="the directory for the files that come back")
    parser.add_argument("--binary", action="append", default=[], help="a file sent as it is (may be repeated)")
    parser.add_argument("main")
    parser.add_argument("extra", nargs="*")
    args = parser.parse_args()
    project = args.project or Path(args.main).stem
    try:
        status, _, errors, outputs, message = build(
            args.host, args.port, args.target, nkproto.CHARSETS[args.charset], project,
            args.main, args.extra, args.binary, args.client, args.out,
        )
    except (OSError, nkproto.ProtocolError) as error:
        sys.exit(f"nkc: {error}")
    for file, line, column, text in errors:
        print(f"error: {file} line {line} column {column}: {text}")
    for name, content in outputs.items():
        print(f"received {name}, {len(content)} bytes -> {args.out}/")
    print(f"status {status}: {message}")
    sys.exit(status)


if __name__ == "__main__":
    main()
