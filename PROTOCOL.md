# The Network Kompile protocol, version 2

Between `nk` on a retro computer (the client) and `nkd.py` (the server):
the client sends a project's files, the server runs the toolchain and
sends back what it prints, as it prints it, and the files it built.
`nkproto.py` has the constants and the character set tables;
`nkc/nkc.py` is a client in Python, and `test_nkd.py` tries both.

Version 1 (lines that start with `>`, in `nkd_v1.py`) has nothing in
common with it.

## A connection

One TCP connection is one build: the client connects (port 8056), sends
its records, reads records until the end record, and closes.

## Records

Everything, both ways, is a record:

| Bytes | |
|---|---|
| 1 | the type, an ASCII letter |
| 2 | the number of payload bytes, low byte first |
| n | the payload |

A sender puts at most 512 bytes in a payload, so that a record fits in
one read of a C64 Ultimate (892 bytes).  Numbers in a payload are binary,
low byte first.  Nothing is found by looking for text.

## Text

The hello record says which character set the client has.  From then on
every name and every text, in both directions, is in that character set:
the server converts.  The client needs no tables.

| Value | Character set | Line end |
|---|---|---|
| 0 | ASCII / ISO (the Commander X16 in ISO mode) | LF, CR or CR LF in; LF out |
| 1 | PETSCII, the lower case / upper case set | CR ($0d) |
| 2 | PETSCII with the OSCII font | CR ($0d) |

PETSCII's unshifted letters ($41-$5a) are lower case and its shifted ones
($c1-$da, also $61-$7a on the way in) upper case.  The characters PETSCII
lacks are at the codes where the OSCII font draws them: `\` $5c, `^` $5e,
`_` $5f, `` ` `` $60 (and $c0), `{ | } ~` $7b-$7e (and $db-$de).  1 and 2
are converted alike for now; on the way in $a4 is also `_` and $ff `~`.
A byte without an ASCII character becomes `?`.

## Client to server

In this order: hello, project, each file (its record, then its data
records), build.

| Type | Payload | |
|---|---|---|
| `H` hello | version (1 byte: 2), character set (1 byte), the client's name | first.  Another version is refused |
| `P` project | the project's name, a 0 byte, the target (`c64p8c`) | the target is a key of `targets.json` |
| `F` file | flags (1 byte), the file's name | flags: 1 text (to be converted), 2 the main file, which is given to the toolchain.  A binary file (flag 1 off) is stored as it comes |
| `D` data | bytes of the file | any number of them: the file ends at the next record that is not data.  (No size comes first, so that a client can send a file as it reads it from a disk) |
| `B` build | extra arguments for the toolchain, or nothing | the server leaves them out unless it was started with `--allow-args` |

Names are 1 to 64 of
`A-Z a-z 0-9 _ + - .`, not starting with a dot and without `..`; a file's
name is made lower case.  Anything else is refused.

## Server to client

| Type | Payload | |
|---|---|---|
| `L` log | a line of the toolchain's output, without its line end | sent when the toolchain prints it.  A line over 512 bytes comes in several records |
| `E` error | line (2 bytes), column (1 byte, 0 unknown), the file's name, a 0 byte, the message | for a line that names a place (`file:line:col: error: text`).  The line itself also came as a log record |
| `O` output | size (4 bytes), the file's name | a file the toolchain wrote.  There can be several (`hello.prg`, `hello.non`) |
| `D` data | bytes of that file | until `size` bytes came |
| `Z` end | status (1 byte), errors (1 byte), files sent (1 byte), a message | always last.  Then the server closes |

Status: 0 built; 1 the toolchain failed (no files are sent); 2 the server
refused the request or could not carry it out (the message says why).

The message of a build that ran says how long the toolchain took and how
many errors it reported, in a line that fits a 40 column screen (`built in
0.123 s by p8c, no errors`, `p8c failed (1) in 0.101 s, 2 errors`).

## The server

    nkd.py [--host ADDRESS] [--port 8056] [--work DIR] [--targets FILE] [--allow-args] [--version]

It listens on 127.0.0.1, this machine only, unless `--host` names
another address: `--host 0.0.0.0` for all of them, which a retro
computer on the network needs.

A target of `targets.json` has the toolchain's `command` (a list: the
program, in the PATH or with its whole path, then its arguments;
`{{output}}` in an argument is the project's name, and the main file's
name is added at the end), or, the older way, `toolchain` and
`tool_args` (one string, split as a shell would); and `outputs`:
patterns of the files to send back, of those the toolchain wrote
(`*.prg`, `*.non`; without it, the file named like the project).  `env`
and `path` are the toolchain's environment.  `README.md`, "Targets",
has them all.

Each build is made in a directory of its own under `--work`
(`output/` by default), named after the client's address, its name, the
target and the project, and emptied before each build.  A toolchain may
run for 300 seconds.  The server compiles whatever a client that can
reach it sends: it is for a network of your own.

## The control agent

A test build of nk (`nk_features.AGENT`) makes a second connection when
it starts: to the server's host, at the port after nkd's (8057).  There
`nkctl.py` listens, and tells nk what to do: it types keys and reads the
screen.  The records are those above (a type, a length, the payload); a
payload is at most 100 bytes.  This protocol's version is 2.

The agent begins:

| Type | Payload |
|---|---|
| `H` hello | version (2), character set (as in a build's hello), the screen's width and height |

Then the control program asks and the agent answers.  Each request ends
with an `A` record, whose one byte is 0, or 1 for a record the agent does
not know.

| Request | Payload | Answer |
|---|---|---|
| `K` keys | the modifier keys held with all of them (1 shift, 2 C=, 4 CTRL, added up), then up to 64 keys, as nk reads them: characters in nk's character set, and the Commodore's codes for the other keys (`$0d` RETURN, `$85` F1, `$11` cursor down ...) | `A`, when nk asks for the key after the last of these: what the keys started (a build) is done then |
| `S` screen | none | an `S` record for each row (the row's number, then its characters as they are in screen memory: screen codes on the C64), then `A` |
| `I` info | none | `I`: 1 if the text was changed, the last build's status (255: none), its number of errors, the modifier keys nk saw with its last key (as in `K`), the file's name; then `A` |
| `Q` quit | none | none: the agent closes the connection, nk goes on |

nk is one program without tasks: the agent works only while nk waits for
a key.  During a build or while a file is read it answers nothing, and a
request waits.  A key with C= or CTRL is the plain letter (`s` for C=-S).
The modifiers work on the C64; on the Commander X16 they are not passed on
yet.

    nkctl.py [--port 8057] [--timeout 180] [script ...]

runs a script of commands (`key f5 c=-s`, `type text`, `wait text`, `expect
text`, `screen`, `info` ...; the list is at the top of `nkctl.py`), from
the standard input when no file is named; several files run one after the
other in the same connection.

## Trying it

    python3 test_nkd.py                 # needs p8c in the PATH
    python3 test_targets.py             # the targets file; needs no toolchain
    python3 test_nkctl.py               # nkctl with an agent of its own
    ./nkd.py --host 0.0.0.0 --port 8056
    nkc/nkc.py --target cx16p8c --charset petscii hello.p8 module.p8
