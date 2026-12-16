# Network Kompile Daemon (nkd)

nkd is the server of [SpeedStudio](https://github.com/p8ug/speedstudio)
and its command line program nk (Network Kompile): an editor on a
retro computer (a C64 Ultimate, a Commander X16) sends a project's
source files to nkd on a modern machine, nkd runs a compiler there, and
the built program or the compiler's errors come back.

It is one Python program (`nkd.py`, with `nkproto.py`) that needs
Python 3 and nothing else.  `PROTOCOL.md` is the protocol,
version 2.

## Running it

    nkd.py [--host ADDRESS] [--port 8056] [--work DIR] [--targets FILE] [--allow-args] [--version]

| Option | Default | |
|--------|---------|---|
| `--host` | `127.0.0.1` | The address to listen on.  The default is this machine only (an emulator on it).  A retro computer on the network needs an address it can reach: `--host 0.0.0.0` listens on all of them. |
| `--port` | `8056` | `0` lets the system choose; the first line nkd prints names the port. |
| `--work` | `./output` | Where the builds are made: a directory for each client, target and project, emptied before each build. |
| `--targets` | `targets.json` beside nkd | The targets file (below). |
| `--allow-args` | off | Pass the extra arguments a client sends to the toolchain.  Without it they are left out, and the client's log says so. |
| `--version` | | Prints nkd's version and the protocol's (`nkd 0.1.0, protocol 2`). |

When it listens, nkd prints one line, then a line for each target that
says whether its toolchain is there and which version it is, and then a
line for every step of a build:

    nkd 0.1.0: protocol 2, listening on 127.0.0.1:8056
    nkd: target cx16p8c: p8c 0.11.2-dev
    nkd: target cx16cc65: cc65 is not there
    192.168.1.20 x16: project hello for cx16p8c
    192.168.1.20 x16: file hello.p8, 70 bytes (main)
    192.168.1.20 x16: run p8c -target cx16 hello.p8
    192.168.1.20 x16: built, 1 files sent

nkd starts whatever toolchains are missing.  A client that asks for a
target whose toolchain is not there is told so (`cc65 is not installed
on the server`); nkd looks again each time, so one that is installed
later works without a restart.  A build that fails and a client that
goes away end that build only.  A toolchain may run for 300 seconds.
Ctrl-C stops nkd.

**nkd compiles whatever a client that can reach it sends, and a source
file can name other files of the machine nkd runs on** (an assembler's
include of a file by its path, for one).  Let it listen only on a
network of your own.

## Targets

A client asks for a target by name (`target=cx16p8c` in nk's settings).
The targets file says what each one runs:

```json
{
    "cx16p8c": {
        "command": ["p8c", "-target", "cx16"],
        "version": ["--version"],
        "outputs": ["*.prg", "*.non"]
    },
    "cx16prog8": {
        "command": ["C:\\Program Files\\Java\\bin\\java.exe", "-jar", "C:\\Prog8\\prog8c.jar",
                    "-quiet", "-quietasm", "-asmlist", "-plaintext", "-target", "cx16"],
        "env": {"JAVA_TOOL_OPTIONS": "-Xmx512m"},
        "version": ["-jar", "C:\\Prog8\\prog8c.jar", "-version"],
        "name": "prog8c",
        "path": {"pre": "C:\\Tools\\64tass"},
        "outputs": ["*.prg", "*.non"]
    }
}
```

| Key | |
|-----|---|
| `command` | A list: the program, then its arguments, each one as it is (no shell, no quoting: a path may have spaces).  The program is looked for in the PATH unless it has its whole path.  `{{output}}` in an argument is the project's name.  The main file's name is added at the end. |
| `toolchain`, `tool_args` | The older way, in place of `command`: the program, and its arguments in one string, which is split as a Unix shell would (so it is of no use for Windows paths). |
| `env` | Variables for the toolchain, set or replaced.  The rest of its environment is nkd's. |
| `path` | Directories for the toolchain's PATH: `pre` before those of nkd's PATH, `post` after them; each a directory or a list of them. |
| `version` | The arguments, after the program, that make it say its version (`["--version"]`; for a Java program `["-jar", "...\\prog8c.jar", "-version"]`).  nkd asks when it starts and takes the first thing like `14.0` or `0.11.2-dev` of what is printed.  The client's log begins with the toolchain and that version.  Without it no version is told. |
| `name` | What the toolchain is called in messages, in place of the program's name (`"prog8c"` for a `java` command). |
| `outputs` | Patterns of the files to send back, of those the toolchain wrote.  Without it: the file named like the project. |

The `targets.json` of this repository has a target for each of p8c's
targets (`<target>p8c`: `c64p8c`, `mega65p8c`, `hostp8c`, ...; `p8c
-target list` names them), prog8c for the C64 and the X16, cc65 and cl65,
tmpx, 64tass (`c64tass`, `c128tass`, `cx16tass`, `mega65tass`), oscar64
(`c64oscar`, `c128oscar`, `cx16oscar`, `mega65oscar`) and acme
(`c64acme`).  A client may ask for any of them: an editor on a C64 can
build for a C128, a MEGA65 or the server's own machine.  What comes back
is what the toolchain wrote for that target (a `.prg`, a `.nes`, a
`.tap`, a program of the server's machine), which the client then has to
have room for.

A line of the toolchain's output that names a place becomes an error for
the client, with its file, line and column: `file:line:col: error:` (p8c,
prog8c, 64tass), `file:line: Error:` and `file(line): Error:` (cc65),
`file(line) : error 5:` (tmpx; acme with `--msvc`) and `file(line, col) :
error 3005:` (oscar64).

nkd reads the file when it starts and says what is wrong with it.  The
line of a build on the client's screen names the program without its
directories, or by its `name` (`built in 0.123 s by p8c, no errors`).

## Tests

    python3 test_targets.py     # the targets file and a whole build; needs no toolchain
    python3 test_nkd.py         # builds with p8c, which has to be in the PATH
    python3 test_nkctl.py       # nkctl, the control program of nk's test agent

## Releases

A tag `v<version>` makes a release with `nkd-<version>-windows-x64.zip`
(`.github/workflows/release.yml`): `nkd.exe` with its own Python, made
with PyInstaller, `targets.json`, this file, `PROTOCOL.md` and
`LICENSE`, and the ZIP's SHA-256 beside it.  It needs no Python on the
machine.  The version is `VERSION` in `nkd.py`; the tag has to name it.

## License

MIT: see `LICENSE`.
