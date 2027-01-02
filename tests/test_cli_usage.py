#!/usr/bin/env python3
"""Hold every tracked command-line entry point to CODESTYLE.md's argument rule by running it.

The checks below read that rule strictly, so a script can meet its words and still fail here.

Each entry point runs with `--help`, with `-h`, and with an unknown `--bogus-flag`. Stubs ahead of
the real commands on PATH record a call to gh, git, or another command in RECORDED. The variables
in WITHHELD, which hand a script the GitHub tokens, step files, or checkout, are removed. Each
home, config-home, and temporary directory variable in HOMES points into an empty scratch directory.
`TEMP` and `TMP` name the same directory as `TMPDIR`. An entry a run leaves in a scratch directory
is an effect, aside from a pwsh run's startup cache. The proxy is a local listener that records
every connection made to it.

Help exits 0 and prints the same text for both spellings. That text opens on a usage line naming
the script, so a default mode whose report merely mentions usage fails. The unknown flag exits
non-zero without a crash, with a refusal naming it as an unknown option. A script needing a
subcommand or a positional refuses on the missing argument before it reaches the flag. So
BEFORE_FLAG gives it arguments that satisfy its parser, and the run with them must name the flag.
Those arguments alone exit 0 or leave an effect, so a listed script that warns and carries on still
fails. Every other entry point is declared in NO_REQUIRED_ARGUMENT, or in REFUSES_A_LEADING_FLAG
where its parser reads a leading flag before its required argument. Its run with the flag alone
must name the flag. An entry point declared nowhere fails, since one needing an argument could warn
on the flag and then stop on the missing argument.

Each of those runs starts from a private copy of the tree, built once per test run, and works in it.
So a write another process makes in the worktree is not read as a script's. The copy holds the
tracked and untracked files, ignored ones aside, in a git repository with one commit and no remote.

No run reaches a stub or the listener, leaves a process running, or changes that copy. The check
covers every path in it, ignored ones and `.git` included, and a directory created or emptied
anywhere in it. A script writing into the worktree itself by its absolute path is not seen.

The set is discovered from the tree rather than listed, so a new script is held to the rule the
moment it is tracked. An extensionless file opening on a shebang counts. A hook its own host runs,
and a library a script sources, is not a command-line entry point and is listed in NOT_COMMAND_LINE.

A process the run leaves behind is found by a token in the environment it inherited. That token is
read from /proc, so the check runs only on a host that has /proc. On Windows only the PowerShell
entry points run, behind `.cmd` stubs that PowerShell's lookup finds first on PATH. A call naming
its `.exe` explicitly is not shadowed there. Neither is a process Python starts, since that lookup
finds only an `.exe`.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path, PurePosixPath
from unittest import mock

import no_live_gh

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import interrupt
from docker_lint import git_environment, ls_files
from host_capability import bash_or_skip
from test_configure_archived import lift, run_bash
from test_pre_commit_hook import assert_group_ended, end_group, wait_until_started

ROOT = Path(__file__).resolve().parents[1]

NOT_COMMAND_LINE = {
    "catalog/snippets/devcontainer/dotnet/post-create.sh": "a devcontainer lifecycle hook",
    "catalog/snippets/devcontainer/python/post-create.sh": "a devcontainer lifecycle hook",
    "catalog/snippets/husky/pre-commit": "a Git hook",
    "host-setup/agent-safety/claude/gh-write-guard.py": "a Claude Code hook",
    "host-setup/agent-safety/claude/stray-process-sweep.py": "a Claude Code hook",
    "host-setup/agent-safety/claude/tool-containment.py": "a Claude Code hook",
    "host-setup/agent-safety/claude/model-tier-guard.py": "a Claude Code hook",
    "host-setup/agent-safety/claude/prose-ask-guard.py": "a Claude Code hook",
    "host-setup/agent-safety/claude/test_install.py": "a test module",
    "host-setup/agent-safety/claude/test_model_tier_guard.py": "a test module",
    "lib/sh/secrets.sh": "a library a script sources",
}

BEFORE_FLAG = {
    "scripts/agent_policy.py": (
        "facts",
        "--registry",
        "registry/repos.json",
        "--name",
        "Example",
        "--model",
        "release",
    ),
    "repo-config/configure.sh": ("check",),
    "scripts/canonical_review.py": ("list",),
    "scripts/central_config.py": (
        "precondition",
        "--repo",
        "ptr727/coderabbit",
        "--registry",
        "registry/repos.json",
    ),
    "scripts/carry.py": ("check", "Example", "--target", "."),
    "scripts/handoff.py": ("current", "--repo", "Example/Example"),
    "scripts/local_review.py": ("status",),
    "scripts/pr_cleanup.py": ("--repo", "Example/Example", "1"),
    "scripts/pr_review.py": ("--repo", "Example/Example", "status", "1"),
    "scripts/secrets_sync.py": ("status",),
    "spec/resolve_description.py": ("registry/repos.json", "Example"),
    "spec/resolve_secrets.py": ("scaffold", "--dry-run"),
}

NO_REQUIRED_ARGUMENT = frozenset(
    {
        ".github/actions/package-consume-nuget/package_consume_nuget.py",
        ".github/actions/package-consume-pypi/package_consume_pypi.py",
        ".github/actions/prose-gate/prose_lint.py",
        ".github/actions/python-directories/python_directories.py",
        ".github/actions/repo-gate/repo_gate.py",
        "host-setup/agent-safety/claude/install.ps1",
        "host-setup/agent-safety/claude/install.py",
        "host-setup/agent-safety/claude/install.sh",
        "host-setup/agent-safety/global_rules.py",
        "host-setup/bootstrap.ps1",
        "host-setup/bootstrap.sh",
        "host-setup/linux/install-agents.sh",
        "host-setup/linux/install-global-rules.sh",
        "host-setup/linux/install-safety-kit.sh",
        "host-setup/linux/install-skills.sh",
        "host-setup/linux/install-tools.sh",
        "host-setup/linux/setup-github.sh",
        "host-setup/linux/upgrade-host.sh",
        "host-setup/menu.ps1",
        "host-setup/menu.sh",
        "host-setup/windows/install-agents.ps1",
        "host-setup/windows/install-global-rules.ps1",
        "host-setup/windows/install-safety-kit.ps1",
        "host-setup/windows/install-skills.ps1",
        "host-setup/windows/install-tools.ps1",
        "host-setup/windows/setup-github.ps1",
        "host-setup/windows/setup-wsl.ps1",
        "host-setup/windows/upgrade-host.ps1",
        "scripts/backlog_metrics.py",
        "scripts/build_dist.py",
        "scripts/docker_lint.py",
        "scripts/enable_hooks.py",
        "scripts/host_gate.py",
        "scripts/package_consume_nuget_selftest.py",
        "scripts/package_consume_pypi_selftest.py",
        "scripts/pr_review_copilot.py",
        "scripts/prose_lint.py",
        "scripts/repo_gate.py",
        "scripts/skills_install.ps1",
        "scripts/skills_install.py",
        "scripts/skills_install.sh",
        "scripts/toc_lint.py",
        "spec/audit.py",
        "spec/fidelity_honesty.py",
        "spec/validate.py",
        "spec/workflow_reuse.py",
    }
)

REFUSES_A_LEADING_FLAG = {
    "catalog/snippets/hub_fetch_run.py": "forwards every argument after its hub path",
    "host-setup/linux/restore-secrets.sh": "reads its options before it requires a bucket",
    "host-setup/windows/restore-secrets.ps1": "binds its parameters before it requires a bucket",
}

REFUSED_AS_OPTION = re.compile(
    r"((unknown|unrecogni[sz]ed) (option|argument|flag|parameter)"
    r"|cannot be found that matches parameter name)[^\n]*(?<![\w-])-{0,2}bogus-flag(?![\w-])",
    re.IGNORECASE,
)

RECORDED = (
    "git",
    "gh",
    "curl",
    "wget",
    "ssh",
    "sudo",
    "apt-get",
    "winget",
    "docker",
    "uv",
    "uvx",
    "wsl",
    "fsutil",
    "op",
)

HOMES = (
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
    "GH_CONFIG_DIR",
    "CLAUDE_HOME",
    "CLAUDE_CONFIG_DIR",
    "AGENTS_HOME",
    "CODEX_HOME",
    "TMPDIR",
)

WITHHELD = (
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_OUTPUT",
    "GITHUB_ENV",
    "GITHUB_PATH",
    "GITHUB_STEP_SUMMARY",
    "GITHUB_WORKSPACE",
    "OLDPWD",
)

RUN_TOKEN = "CLI_USAGE_RUN"

PROXY_JOIN_SECONDS = 30.0


def has_shebang(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(2) == b"#!"


def index_modes(root: Path) -> dict[str, str]:
    """Each path tracked in `root`, with its index mode."""
    records = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-s", "-z"],
        capture_output=True,
        check=True,
        env=git_environment(),
    ).stdout.decode("utf-8")
    return {
        record.split("\t", 1)[1]: record.split(" ", 1)[0]
        for record in records.split("\0")
        if record
    }


def entry_points(root: Path) -> list[str]:
    """Every tracked script run by name, tests and hooks aside.

    A script is a `.sh` or `.ps1` file, or a `.py` file that is executable or guards a main. A file
    with no extension that opens on a shebang is one too.
    """
    found = []
    for path, mode in index_modes(root).items():
        if mode not in ("100644", "100755"):
            continue
        if path.startswith(("tests/", ".husky/")) or path in NOT_COMMAND_LINE:
            continue
        suffix = PurePosixPath(path).suffix
        if suffix == ".py" and mode != "100755":
            text = (root / path).read_text(encoding="utf-8")
            if 'if __name__ == "__main__":' not in text:
                continue
        elif suffix not in (".py", ".sh", ".ps1") and (suffix or not has_shebang(root / path)):
            continue
        found.append(path)
    return sorted(found)


def undeclared(paths: list[str]) -> list[str]:
    """The entry points declared in none of the sets that say how the flag alone is refused."""
    declared = BEFORE_FLAG.keys() | NO_REQUIRED_ARGUMENT | REFUSES_A_LEADING_FLAG.keys()
    return [path for path in paths if path not in declared]


def interpreter(root: Path, path: str) -> str | None:
    """The runtime an entry point needs, from its extension or else its shebang, or None.

    An `env` shebang is read past its own flags and `NAME=VALUE` assignments to the command.
    """
    by_suffix = {".py": "python", ".sh": "bash", ".ps1": "pwsh"}
    suffix = PurePosixPath(path).suffix
    if suffix:
        return by_suffix.get(suffix)
    with (root / path).open(encoding="utf-8", errors="replace") as handle:
        words = handle.readline()[2:].split()
    name = PurePosixPath(words[0]).name if words else ""
    if name == "env":
        name = next((word for word in words[1:] if word[0] != "-" and "=" not in word), "")
    if name.startswith("python"):
        return "python"
    if name in ("bash", "sh"):
        return "bash"
    return "pwsh" if name == "pwsh" else None


def opens_on_usage(stdout: str, path: str) -> bool:
    """Whether the output's very first line is a usage line with the script's name as a word."""
    words = (stdout.splitlines() or [""])[0].split()
    stem = PurePosixPath(path).stem.lower()
    return (
        bool(words)
        and words[0].lower() == "usage:"
        and any(PurePosixPath(word.lower()).stem == stem for word in words[1:])
    )


def copy_tree(source: Path, into: Path) -> Path:
    """A git repository at `into` holding `source`'s tracked and untracked files as they are now.

    It has one commit, of the tracked files with their index modes, and no remote. Ignored files are
    left out. `docker_lint.stage_snapshot` is not used, since it fails on a file that vanishes while
    it copies, which another process can cause at any time.
    """
    # The source is read under the host's git configuration, for its ignores and `safe.directory`.
    listed = ls_files(source)
    modes = index_modes(source)
    into.mkdir()
    copied = []
    for name in dict.fromkeys(listed):
        origin, target = source / name, into / name
        # A directory here is a nested repository or a submodule.
        if origin.is_dir() and not origin.is_symlink():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(origin, target, follow_symlinks=False)
        except FileNotFoundError:
            continue  # Removed by another process since the listing.
        copied.append(name)
    # The copy is written under no host configuration, so no hook or filter of the host's runs.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(*args: str, paths: list[str] | None = None) -> None:
        # With `core.filemode` off, the disk's executable bits stay out of the copy's index.
        settings = ("-c", "core.longpaths=true", "-c", "core.filemode=false")
        subprocess.run(
            ["git", "-C", str(into), *settings, *args],
            input=None if paths is None else "".join(f"{p}\0" for p in paths).encode("utf-8"),
            capture_output=True,
            check=True,
            env=env,
        )

    git("init", "--quiet", "--template=")
    tracked = [name for name in copied if name in modes]
    git("update-index", "--add", "-z", "--stdin", paths=tracked)
    executable = [name for name in tracked if modes[name] == "100755"]
    git("update-index", "--chmod=+x", "-z", "--stdin", paths=executable)
    identity = ("-c", "user.name=Example", "-c", "user.email=example@example.invalid")
    # Automatic maintenance would go on writing under `.git` while a run is being checked.
    quiet = ("-c", "gc.auto=0", "-c", "maintenance.auto=false")
    git(*identity, *quiet, "commit", "--quiet", "--allow-empty", "--message", "Copy")
    git("repack", "-a", "-d", "--quiet")  # Every run walks `.git`, so keep it small.
    return into


@cache
def sandbox_root() -> Path:
    """The copy of ROOT that every sandboxed run works in, built on first use."""
    holder = tempfile.TemporaryDirectory()

    def remove() -> None:
        # The first signal can land in the first call, which leaves the rest to the second.
        try:
            holder.cleanup()
        finally:
            holder.cleanup()

    unittest.addModuleCleanup(remove)
    unittest.addModuleCleanup(sandbox_root.cache_clear)
    return copy_tree(ROOT, Path(holder.name).resolve() / "tree")


def setUpModule() -> None:
    """Give SIGINT and SIGTERM one handler while this module's tests run.

    The first signal raises KeyboardInterrupt and a later one is passed over, so it cannot cut short
    the removal of temporary directories as Python exits. Under `python -m unittest`, the exit
    status after a SIGTERM is then the interrupt's rather than SIGTERM's own.
    """
    interrupt.received.clear()
    for signum, default in (
        (signal.SIGINT, signal.default_int_handler),
        (signal.SIGTERM, signal.SIG_DFL),
    ):
        if signal.getsignal(signum) == default:
            signal.signal(signum, interrupt.on_signal)
            unittest.addModuleCleanup(signal.signal, signum, default)


def sandboxed_entry_points() -> list[str]:
    """The entry points of the copy, so the list and the files run come from one snapshot."""
    return entry_points(sandbox_root())


def host_scripts() -> list[Path]:
    """The copy's `host-setup/linux` entry points."""
    root = sandbox_root()
    return [root / path for path in entry_points(root) if path.startswith("host-setup/linux/")]


def tree_state(root: Path) -> dict[str, tuple[int, ...]]:
    """Every path under `root`, and `root` itself, with its mode, size, and times.

    A directory's time moves when an entry in it is created or removed. That catches an entry that
    is gone again by the time the run ends. A script can rewrite a file and then restore its size and
    modification time. Off Windows, the file's change time still moves. Windows reports the creation
    time there instead, so each regular file's content is compared too.
    """
    state: dict[str, tuple[int, ...]] = {}
    prefix = len(os.path.join(root, ""))
    # `os.lstat` rather than a `scandir` entry's stat, which on Windows can report a stale time.
    for directory, subdirectories, files in os.walk(root):
        for path in (directory, *(os.path.join(directory, n) for n in (*subdirectories, *files))):
            status = os.lstat(path)
            name = path[prefix:].replace(os.sep, "/")
            if not stat.S_ISDIR(status.st_mode):
                times = (status.st_mtime_ns, status.st_ctime_ns)
                content: tuple[int, ...] = ()
                if os.name == "nt" and stat.S_ISREG(status.st_mode):
                    with open(path, "rb") as handle:
                        digest = hashlib.file_digest(handle, "sha256").digest()
                    content = (int.from_bytes(digest),)
                state[name] = (status.st_mode, status.st_size, *times, *content)
            elif path == directory:
                state[name + "/"] = (status.st_mode, 0, status.st_mtime_ns)
    return state


def tree_changes(root: Path, before: dict[str, tuple[int, ...]]) -> str:
    after = tree_state(root)
    changed = sorted(
        path for path in before.keys() | after.keys() if before.get(path) != after.get(path)
    )
    return "".join(f"changed {path}\n" for path in changed)


def tagged_processes(token: str) -> list[int]:
    """Every live process whose inherited environment carries this run's token.

    It reads /proc, so it finds nothing on a host without one.
    """
    proc = Path("/proc")
    if not proc.is_dir():
        return []
    needle = f"{RUN_TOKEN}={token}".encode()
    found = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            environ = (entry / "environ").read_bytes()
        except OSError:
            continue
        if needle in environ.split(b"\0"):
            found.append(int(entry.name))
    return found


def stop_survivors(token: str) -> str:
    """Kill every process the run left behind and name each one, until a scan finds none.

    Scanning again after each kill catches a child a survivor forked before it died. The loop is
    bounded, and a process still found when it ends is named as one that would not stop.
    """
    named: dict[int, str] = {}
    deadline = time.monotonic() + 10
    while (survivors := tagged_processes(token)) and time.monotonic() < deadline:
        for pid in survivors:
            try:
                command = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode()
                os.kill(pid, signal.SIGKILL)
            except OSError:
                continue
            named.setdefault(pid, f"left running: {command.strip()}\n")
        time.sleep(0.05)
    stuck = "".join(f"would not stop: {pid}\n" for pid in tagged_processes(token))
    return "".join(named.values()) + stuck


def write_stubs(stubs: Path, calls: Path) -> None:
    stubs.mkdir()
    for name in RECORDED:
        if os.name == "nt":
            stub = stubs / f"{name}.cmd"
            stub.write_bytes(f'@>>"{calls}" echo {name} %*\r\n@exit /b 1\r\n'.encode())
        else:
            stub = stubs / name
            stub.write_text(f'#!/bin/sh\necho "{name} $*" >>"{calls}"\nexit 1\n', encoding="utf-8")
            stub.chmod(0o755)


@contextmanager
def signals_held() -> Iterator[None]:
    """Keep SIGINT and SIGTERM pending while the block runs, off Windows."""
    if sys.platform == "win32":
        yield
        return
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, ())
    try:
        signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM))
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


@contextmanager
def recording_proxy() -> Iterator[tuple[str, list[int]]]:
    """A proxy URL whose listener counts each connection and answers none, so every fetch fails."""
    connections: list[int] = []
    # A list, not an `Event`, whose lock a signal landing inside `set` can leave taken.
    stopped: list[bool] = []
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.settimeout(0.1)

        def accept() -> None:
            while not stopped:
                try:
                    peer, _ = server.accept()
                except TimeoutError:
                    continue
                connections.append(1)
                peer.close()

        worker = threading.Thread(target=accept, daemon=True)

        def finish() -> None:
            stopped.append(True)
            # A thread a cut-short start left not yet alive finds `stopped` set and never accepts.
            if worker.is_alive():
                # Signals can be held around this, so an unbounded wait would leave only SIGKILL.
                worker.join(PROXY_JOIN_SECONDS)
                if worker.is_alive():
                    raise AssertionError("the proxy thread did not end")

        try:
            # A signal inside `start`'s own wait can surface as a RuntimeError from its lock.
            with signals_held():
                worker.start()
            yield f"http://127.0.0.1:{server.getsockname()[1]}", connections
        finally:
            # The socket closes only once the thread has ended, or its `accept` fails on it.
            # The first signal can land in the first call, which leaves the rest to the second.
            try:
                finish()
            finally:
                finish()


def home_writes(homes: dict[str, Path], pwsh: bool) -> str:
    """Every entry a run left in a scratch home, each home starting empty.

    A pwsh run's startup cache is set aside, with the directories leading to it. Off Windows it is
    the `powershell` directory under XDG_CACHE_HOME, and on Windows it sits under USERPROFILE. Only
    this host's own cache is set aside, so a write into the other host's tree is still an entry.
    """
    if os.name == "nt":
        cache = homes["USERPROFILE"] / "AppData" / "Local" / "Microsoft" / "PowerShell"
    else:
        cache = homes["XDG_CACHE_HOME"] / "powershell"
    written = []
    for name, home in homes.items():
        for path in sorted(home.rglob("*")):
            related = path == cache or cache in path.parents or path in cache.parents
            if not (pwsh and related):
                written.append(f"wrote ${name}/{path.relative_to(home).as_posix()}\n")
    return "".join(written)


def run_sandboxed(command: list[str]) -> tuple[subprocess.CompletedProcess[str], str]:
    """The run's result and its effects, one line per stub call, connection, survivor, or change.

    The run works in `sandbox_root()`, so a command naming a script names it there.

    Output goes to files rather than pipes, so a survivor holding an inherited stream cannot keep
    the run waiting. A run that times out is an effect too.
    """
    root = sandbox_root()
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        calls = scratch / "calls"
        write_stubs(scratch / "bin", calls)
        homes = {name: scratch / name for name in HOMES}
        for home in homes.values():
            home.mkdir()
        token = secrets.token_hex(16)
        env = {key: value for key, value in os.environ.items() if key not in WITHHELD}
        env.update({name: str(home) for name, home in homes.items()})
        env.update(
            PATH=f"{scratch / 'bin'}{os.pathsep}{os.environ.get('PATH', os.defpath)}",
            GIT_CONFIG_GLOBAL=str(homes["HOME"] / ".gitconfig"),
            PYTHONDONTWRITEBYTECODE="1",
            PWD=str(root),
            # PowerShell on Windows reads these rather than TMPDIR for its temporary directory.
            TEMP=str(homes["TMPDIR"]),
            TMP=str(homes["TMPDIR"]),
            # A pwsh run past 30 seconds would send its telemetry through the recording proxy.
            POWERSHELL_TELEMETRY_OPTOUT="1",
            NO_PROXY="",
            no_proxy="",
        )
        env[RUN_TOKEN] = token
        out, err = scratch / "stdout", scratch / "stderr"
        effects = ""
        returncode = None
        before = tree_state(root)
        with recording_proxy() as (proxy, connections):
            env.update(HTTP_PROXY=proxy, HTTPS_PROXY=proxy, http_proxy=proxy, https_proxy=proxy)
            with out.open("wb") as stdout, err.open("wb") as stderr:
                try:
                    returncode = subprocess.run(
                        command,
                        stdout=stdout,
                        stderr=stderr,
                        stdin=subprocess.DEVNULL,
                        timeout=120,
                        check=False,
                        env=env,
                        cwd=root,
                    ).returncode
                except subprocess.TimeoutExpired:
                    effects += "timed out\n"
                finally:
                    with signals_held():
                        effects += stop_survivors(token)
        result = subprocess.CompletedProcess(
            command,
            -1 if returncode is None else returncode,
            out.read_text(encoding="utf-8", errors="replace"),
            err.read_text(encoding="utf-8", errors="replace"),
        )
        recorded = calls.read_text(encoding="utf-8") if calls.exists() else ""
        effects = (
            recorded
            + "proxy connection\n" * len(connections)
            + effects
            + home_writes(homes, Path(command[0]).stem.lower() == "pwsh")
        )
    return result, effects + tree_changes(root, before)


class EntryPointCase(unittest.TestCase):
    """Help answers with usage and exit 0, and `--bogus-flag` is refused, each touching nothing."""

    def command(self, path: str) -> list[str]:
        root = sandbox_root()
        kind = interpreter(root, path)
        if kind is None:
            self.fail(f"{path} names no runtime this case knows, by extension or by shebang")
        if os.name == "nt" and kind != "pwsh":
            raise unittest.SkipTest(
                "a stub shadows a command only for PowerShell's lookup on Windows"
            )
        if kind == "python":
            return [sys.executable, str(root / path)]
        if kind == "bash":
            return [bash_or_skip(), str(root / path)]
        pwsh = shutil.which("pwsh")
        if pwsh is None:
            raise unittest.SkipTest("no pwsh on PATH to run a PowerShell entry point")
        return [pwsh, "-NoProfile", "-NonInteractive", "-File", str(root / path)]

    def run_entry(self, path: str, *args: str) -> tuple[subprocess.CompletedProcess[str], str]:
        return run_sandboxed([*self.command(path), *args])

    def test_help_prints_usage_and_exits_zero(self) -> None:
        for path in sandboxed_entry_points():
            outputs = {}
            for flag in ("--help", "-h"):
                with self.subTest(path=path, flag=flag):
                    result, effects = self.run_entry(path, flag)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(opens_on_usage(result.stdout, path), result.stdout)
                    self.assertEqual(effects, "")
                    if path.startswith("host-setup/linux/"):
                        # The contract CODESTYLE.md "Command-Line Arguments" asks the help to state.
                        self.assertIn("No other failure exits 64.", " ".join(result.stdout.split()))
                    outputs[flag] = result.stdout
            if len(outputs) == 2:
                with self.subTest(path=path, flag="both"):
                    self.assertEqual(outputs["-h"], outputs["--help"])

    def test_an_unknown_flag_is_refused(self) -> None:
        for path in sandboxed_entry_points():
            before_flag = BEFORE_FLAG.get(path, ())
            for before in dict.fromkeys(((), before_flag)):
                with self.subTest(path=path, before=" ".join(before)):
                    result, effects = self.run_entry(path, *before, "--bogus-flag")
                    output = result.stdout + result.stderr
                    self.assertNotEqual(result.returncode, 0, output)
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertEqual(effects, "")
                    if before == before_flag:
                        self.assertRegex(output, REFUSED_AS_OPTION)
                    if path.startswith("host-setup/linux/"):
                        # The status CODESTYLE.md "Command-Line Arguments" reserves for a refused argument.
                        self.assertEqual(result.returncode, 64, output)

    def test_before_flag_alone_would_expose_a_script_that_carries_on(self) -> None:
        """The control: each BEFORE_FLAG set alone exits 0 or leaves an effect.

        Either one fails the flagged run, so a script that carries on past the flag cannot pass.
        """
        for path, before in BEFORE_FLAG.items():
            with self.subTest(path=path):
                result, effects = self.run_entry(path, *before)
                self.assertTrue(result.returncode == 0 or effects, result.stdout + result.stderr)

    def test_discovery_finds_each_kind(self) -> None:
        """The control: a discovery that matched nothing would pass both cases above vacuously."""
        found = sandboxed_entry_points()
        for expected in (
            "repo-config/configure.sh",
            "scripts/handoff.py",
            "scripts/prose_lint.py",
            "catalog/snippets/hub_fetch_run.py",
            "host-setup/bootstrap.ps1",
            *BEFORE_FLAG,
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, found)
        for excluded in NOT_COMMAND_LINE:
            with self.subTest(excluded=excluded):
                self.assertTrue(
                    (sandbox_root() / excluded).is_file(),
                    "an exclusion names a file the tree no longer has",
                )

    def test_each_entry_point_declares_how_the_flag_alone_is_refused(self) -> None:
        found = sandboxed_entry_points()
        self.assertEqual(
            undeclared(found),
            [],
            "declare each entry point above in BEFORE_FLAG if it needs an argument,"
            " or in NO_REQUIRED_ARGUMENT if it takes none, or in REFUSES_A_LEADING_FLAG if it"
            " refuses a leading flag before reading its required argument",
        )
        sets = (BEFORE_FLAG.keys(), NO_REQUIRED_ARGUMENT, REFUSES_A_LEADING_FLAG.keys())
        for index, declared in enumerate(sets):
            with self.subTest(index=index):
                self.assertEqual(sorted(set(declared) - set(found)), [], "a stale declaration")
                for other in sets[index + 1 :]:
                    self.assertEqual(sorted(set(declared) & set(other)), [], "declared twice")

    def test_discovery_finds_an_extensionless_shebang_script(self) -> None:
        """The hub tracks no such script yet, so a constructed tree stands in for one."""
        files = {
            "bin/example": "#!/usr/bin/env -S python3 -u\n",
            "bin/example-notes": "Example notes, not a script.\n",
            "tests/example": "#!/bin/sh\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            subprocess.run(["git", "-C", tmp, "init", "-q"], check=True)
            subprocess.run(["git", "-C", tmp, "add", "--", *files], check=True)
            self.assertEqual(entry_points(root), ["bin/example"])
            self.assertEqual(interpreter(root, "bin/example"), "python")


class Cut(BaseException):
    """Stands for the KeyboardInterrupt of a signal, so no test takes a real one for its own."""


class ControlCase(unittest.TestCase):
    """The controls for the hardened checks: each catches the shape it exists for."""

    def test_an_undeclared_entry_point_is_named(self) -> None:
        self.assertEqual(undeclared(["scripts/carry.py", "bin/example"]), ["bin/example"])

    def test_a_global_git_config_write_is_seen(self) -> None:
        write = "import os; open(os.environ['GIT_CONFIG_GLOBAL'], 'w')"
        _, effects = run_sandboxed([sys.executable, "-c", write])
        self.assertIn("wrote $HOME/.gitconfig", effects)

    def test_a_refusal_must_name_the_flag_as_an_option(self) -> None:
        self.assertIsNone(REFUSED_AS_OPTION.search("cannot read --bogus-flag"))
        self.assertIsNotNone(
            REFUSED_AS_OPTION.search("error: unrecognized arguments: --bogus-flag")
        )
        self.assertIsNotNone(REFUSED_AS_OPTION.search("getopt: unrecognized option '--bogus-flag'"))
        self.assertIsNotNone(REFUSED_AS_OPTION.search("unrecognized flag '--bogus-flag'"))
        self.assertIsNotNone(
            REFUSED_AS_OPTION.search(
                "A parameter cannot be found that matches parameter name 'bogus-flag'."
            )
        )
        self.assertIsNone(REFUSED_AS_OPTION.search("unknown option --bogus-flag-extra"))
        self.assertIsNone(REFUSED_AS_OPTION.search("unrecognized flag --not-bogus-flag"))

    def test_help_must_open_on_a_usage_line_naming_the_script(self) -> None:
        self.assertFalse(opens_on_usage("Disk usage report: nothing to do\n", "bin/example.py"))
        self.assertFalse(opens_on_usage("usage: other.py [-h]\n", "bin/example.py"))
        self.assertFalse(opens_on_usage("usage: other-example.py [-h]\n", "bin/example.py"))
        self.assertFalse(opens_on_usage("\nusage: example.py [-h]\n", "bin/example.py"))
        self.assertTrue(opens_on_usage("usage: example.py [-h]\n", "bin/example.py"))

    def test_a_pwsh_run_sets_aside_only_its_startup_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            homes = {name: Path(tmp) / name for name in HOMES}
            local = homes["USERPROFILE"] / "AppData" / "Local"
            for made in (
                local / "Microsoft" / "PowerShell" / "example",
                homes["XDG_CACHE_HOME"] / "powershell" / "example",
                local / "Example",
                local / "Microsoft" / "Example",
                homes["XDG_CACHE_HOME"] / "example",
                homes["XDG_CONFIG_HOME"] / "powershell",
            ):
                made.mkdir(parents=True)
            if os.name == "nt":
                expected = (
                    "wrote $USERPROFILE/AppData/Local/Example\n"
                    "wrote $USERPROFILE/AppData/Local/Microsoft/Example\n"
                    "wrote $XDG_CONFIG_HOME/powershell\n"
                    "wrote $XDG_CACHE_HOME/example\n"
                    "wrote $XDG_CACHE_HOME/powershell\n"
                    "wrote $XDG_CACHE_HOME/powershell/example\n"
                )
            else:
                expected = (
                    "wrote $USERPROFILE/AppData\n"
                    "wrote $USERPROFILE/AppData/Local\n"
                    "wrote $USERPROFILE/AppData/Local/Example\n"
                    "wrote $USERPROFILE/AppData/Local/Microsoft\n"
                    "wrote $USERPROFILE/AppData/Local/Microsoft/Example\n"
                    "wrote $USERPROFILE/AppData/Local/Microsoft/PowerShell\n"
                    "wrote $USERPROFILE/AppData/Local/Microsoft/PowerShell/example\n"
                    "wrote $XDG_CONFIG_HOME/powershell\n"
                    "wrote $XDG_CACHE_HOME/example\n"
                )
            self.assertEqual(home_writes(homes, pwsh=True), expected)

    def test_a_write_into_a_scratch_home_is_seen(self) -> None:
        """A file, an empty directory, and a non-pwsh write where pwsh caches each count."""
        write = (
            "import os; env = os.environ; "
            "open(os.path.join(env['XDG_CONFIG_HOME'], 'example'), 'w'); "
            "os.mkdir(os.path.join(env['XDG_STATE_HOME'], 'example')); "
            "os.mkdir(os.path.join(env['XDG_CACHE_HOME'], 'powershell'))"
        )
        _, effects = run_sandboxed([sys.executable, "-c", write])
        self.assertIn("wrote $XDG_CONFIG_HOME/example", effects)
        self.assertIn("wrote $XDG_STATE_HOME/example", effects)
        self.assertIn("wrote $XDG_CACHE_HOME/powershell", effects)

    def test_a_temporary_directory_left_behind_is_seen(self) -> None:
        leave = "import tempfile; tempfile.mkdtemp(prefix='left-')"
        _, effects = run_sandboxed([sys.executable, "-c", leave])
        self.assertIn("wrote $TMPDIR/left-", effects)

    def test_a_run_gets_one_temporary_directory_and_no_powershell_telemetry(self) -> None:
        read = (
            "import os; print(*(os.environ.get(name) for name in"
            " ('TMPDIR', 'TEMP', 'TMP', 'POWERSHELL_TELEMETRY_OPTOUT')), sep='\\n')"
        )
        # A host that sets these itself, as a CI runner can, would pass without the override.
        host = {"TEMP": "host", "TMP": "host", "POWERSHELL_TELEMETRY_OPTOUT": "0"}
        with mock.patch.dict(os.environ, host):
            result, effects = run_sandboxed([sys.executable, "-c", read])
        self.assertEqual(effects, "")
        temporary, temp, tmp, optout = result.stdout.splitlines()
        self.assertEqual(Path(temporary).name, "TMPDIR")
        self.assertEqual((temp, tmp, optout), (temporary, temporary, "1"))

    def test_a_file_powershell_leaves_in_its_temporary_directory_is_seen(self) -> None:
        pwsh = shutil.which("pwsh")
        if pwsh is None:
            self.skipTest("no pwsh on PATH")
        leave = "$null = New-Item (Join-Path ([IO.Path]::GetTempPath()) 'left-example')"
        _, effects = run_sandboxed([pwsh, "-NoProfile", "-NonInteractive", "-Command", leave])
        self.assertIn("wrote $TMPDIR/left-example\n", effects)

    @unittest.skipIf(os.name == "nt", "signals are not held on Windows")
    def test_a_held_signal_waits_for_the_block_to_end(self) -> None:
        # The child signals itself, so no signal reaches the test run.
        driver = (
            "import os, signal, sys, test_cli_usage\n"
            "signum = int(sys.argv[1])\n"
            "signal.signal(signum, signal.SIG_DFL)\n"
            "signal.pthread_sigmask(signal.SIG_UNBLOCK, (signum,))\n"
            "with test_cli_usage.signals_held():\n"
            "    os.kill(os.getpid(), signum)\n"
            "    print('held', flush=True)\n"
            "print('passed', flush=True)\n"
        )
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum.name):
                ran = subprocess.run(
                    [sys.executable, "-c", driver, str(int(signum))],
                    cwd=Path(__file__).resolve().parent,
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                    timeout=60,
                )
                self.assertEqual((ran.returncode, ran.stdout), (-signum, "held\n"), ran.stderr)

    def test_a_proxy_thread_that_does_not_end_fails_loudly(self) -> None:
        release = threading.Event()
        threads: list[threading.Thread] = []

        def stuck(server: socket.socket) -> None:
            threads.append(threading.current_thread())
            # Bounded, so an unbounded join fails this test rather than hanging it.
            release.wait(10)
            raise TimeoutError

        # A real signal waits, or the expected failure would replace its KeyboardInterrupt.
        with (
            signals_held(),
            mock.patch.object(sys.modules[__name__], "PROXY_JOIN_SECONDS", 0.1),
            mock.patch.object(socket.socket, "accept", stuck),
        ):
            try:
                with (
                    self.assertRaisesRegex(AssertionError, "proxy thread did not end"),
                    recording_proxy(),
                ):
                    deadline = time.monotonic() + 10
                    while not threads and time.monotonic() < deadline:
                        time.sleep(0.01)
            finally:
                release.set()
                for thread in threads:
                    thread.join(10)

    def test_powershell_finds_the_stub_ahead_of_the_real_command(self) -> None:
        """On Windows this is the `.cmd` stub the PowerShell entry points rely on."""
        pwsh = shutil.which("pwsh")
        if pwsh is None:
            self.skipTest("no pwsh on PATH")
        _, effects = run_sandboxed([pwsh, "-NoProfile", "-NonInteractive", "-Command", "git probe"])
        self.assertIn("git probe", effects)

    @unittest.skipUnless(Path("/proc").is_dir(), "the survivor check reads /proc")
    def test_a_detached_grandchild_holding_the_output_is_named(self) -> None:
        detach = (
            "import subprocess, sys; subprocess.Popen([sys.executable, '-c', "
            "'import time; time.sleep(60)'], start_new_session=True)"
        )
        started = time.monotonic()
        _, effects = run_sandboxed([sys.executable, "-c", detach])
        self.assertIn("left running:", effects)
        self.assertLess(time.monotonic() - started, 60)

    def test_a_script_writing_into_its_own_tree_is_seen(self) -> None:
        """A new ignored directory, a rewritten ignored file, and a directory's time each count."""
        cache_dir = sandbox_root() / ".ruff_cache"
        cache_dir.mkdir(exist_ok=True)
        own = Path(tempfile.mkdtemp(prefix="cli-usage-", dir=cache_dir))
        self.addCleanup(shutil.rmtree, own)
        script = own / "writes.py"
        script.write_text(
            "import os, sys\n"
            "here = os.path.dirname(os.path.abspath(__file__))\n"
            "target = os.path.join(here, 'example')\n"
            "if sys.argv[1] == 'make':\n"
            "    os.mkdir(target)\n"
            "elif sys.argv[1] == 'append':\n"
            "    open(os.path.join(target, 'file'), 'a').write('after')\n"
            "elif sys.argv[1] == 'restore':\n"
            "    name = os.path.join(target, 'file')\n"
            "    was = os.stat(name)\n"
            "    open(name, 'r+').write('B')\n"
            "    os.utime(name, ns=(was.st_atime_ns, was.st_mtime_ns))\n"
            "else:\n"
            "    open(os.path.join(target, 'gone'), 'w').close()\n"
            "    os.remove(os.path.join(target, 'gone'))\n",
            encoding="utf-8",
        )
        made = (own / "example").relative_to(sandbox_root()).as_posix()

        _, effects = run_sandboxed([sys.executable, str(script), "make"])
        self.assertIn(f"changed {made}/\n", effects)
        (own / "example" / "file").write_text("before\n", encoding="utf-8")
        _, effects = run_sandboxed([sys.executable, str(script), "append"])
        self.assertEqual(effects, f"changed {made}/file\n")
        # A time an earlier step set could tie with this one where the filesystem's clock is coarse.
        os.utime(own / "example", ns=(0, 0))
        _, effects = run_sandboxed([sys.executable, str(script), "gone"])
        self.assertEqual(effects, f"changed {made}/\n")
        _, effects = run_sandboxed([sys.executable, str(script), "restore"])
        self.assertEqual(effects, f"changed {made}/file\n")

    def test_an_interrupt_in_the_proxy_start_or_stop_ends_its_thread_cleanly(self) -> None:
        join = threading.Thread.join
        # The interrupted method, and whether the thread is started when the interrupt lands.
        for method, started in (("start", True), ("start", False), ("join", True)):
            with self.subTest(method=method, started=started):
                real: Callable[..., None] = getattr(threading.Thread, method)
                threads: list[threading.Thread] = []

                def interrupted(
                    thread: threading.Thread,
                    *limit: float,
                    method: str = method,
                    started: bool = started,
                    real: Callable[..., None] = real,
                    threads: list[threading.Thread] = threads,
                ) -> None:
                    first = not threads
                    threads.append(thread)
                    # The interrupted start may have started its thread, and the interrupted join has not joined.
                    if (method == "start" and started) or not first:
                        real(thread, *limit)
                    if first:
                        raise Cut

                # A real signal waits, since beside the constructed one it would be a second.
                with signals_held(), mock.patch.object(threading, "excepthook") as failed:
                    with (
                        mock.patch.object(
                            threading.Thread, method, autospec=True, side_effect=interrupted
                        ),
                        self.assertRaises(Cut),
                        recording_proxy(),
                    ):
                        pass
                    if started:
                        join(threads[0], 5)
                    self.assertFalse(threads[0].is_alive())
                    failed.assert_not_called()

    def test_a_run_works_outside_the_worktree(self) -> None:
        result, effects = run_sandboxed([sys.executable, "-c", "import os; print(os.getcwd())"])
        self.assertEqual(effects, "")
        self.assertEqual(Path(result.stdout.strip()).resolve(), sandbox_root())
        self.assertFalse(sandbox_root().is_relative_to(ROOT))

    def test_the_copy_holds_the_tree_as_it_stands(self) -> None:
        """Uncommitted and untracked files are copied, ignored ones are not, and no remote is set."""
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            source.mkdir()
            git = ["git", "-C", str(source)]
            subprocess.run([*git, "init", "-q"], check=True)
            (source / ".gitignore").write_text("ignored/\n", encoding="utf-8")
            (source / "staged").write_text("staged\n", encoding="utf-8")
            (source / "deleted").write_text("deleted\n", encoding="utf-8")
            subprocess.run([*git, "add", "--", ".gitignore", "staged", "deleted"], check=True)
            (source / "staged").write_bytes(b"edited\r\n")
            (source / "deleted").unlink()
            (source / "untracked").write_text("untracked\n", encoding="utf-8")
            (source / "ignored").mkdir()
            (source / "ignored" / "file").write_text("ignored\n", encoding="utf-8")

            copy = copy_tree(source, Path(tmp) / "copy")

            self.assertEqual(
                sorted(path.name for path in copy.iterdir()),
                [".git", ".gitignore", "staged", "untracked"],
            )
            self.assertEqual((copy / "staged").read_bytes(), b"edited\r\n")
            for args, expected in ((("remote",), ""), (("rev-list", "--count", "HEAD"), "1\n")):
                with self.subTest(args=args):
                    ran = subprocess.run(
                        ["git", "-C", str(copy), *args],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        check=True,
                    )
                    self.assertEqual(ran.stdout, expected)


class GateControlCase(unittest.TestCase):
    """Each assertion the entry point checks make fails on the outcome it exists to refuse.

    The checks run against a constructed set of entry points and outcomes, so no script is started.
    The extensionless-shebang case builds its own tree and is not held here.
    """

    SCRIPT = "host-setup/linux/example.sh"
    USAGE = "usage: example.sh\nNo other failure exits 64.\n"
    REFUSAL = "unknown option --bogus-flag\n"

    def failures(
        self,
        test: str,
        found: list[str],
        outcomes: dict[str, tuple[int, str, str, str]],
    ) -> int:
        """How many assertions of `test` fail, given each flag's status, output, errors, and effects."""

        def run_entry(
            case: EntryPointCase, path: str, *args: str
        ) -> tuple[subprocess.CompletedProcess[str], str]:
            status, out, err, effects = outcomes[args[-1] if args else ""]
            return subprocess.CompletedProcess([path, *args], status, out, err), effects

        result = unittest.TestResult()
        here = sys.modules[__name__]
        with (
            mock.patch.object(here, "sandboxed_entry_points", return_value=found),
            mock.patch.object(EntryPointCase, "run_entry", run_entry),
        ):
            EntryPointCase(test).run(result)
        self.assertEqual(result.errors, [])
        return len(result.failures)

    def assert_each_fails(
        self,
        test: str,
        good: dict[str, tuple[int, str, str, str]],
        bad: dict[str, dict[str, tuple[int, str, str, str]]],
    ) -> None:
        self.assertEqual(self.failures(test, [self.SCRIPT], good), 0, "the good outcome")
        for name, changed in bad.items():
            with self.subTest(name):
                self.assertGreater(self.failures(test, [self.SCRIPT], {**good, **changed}), 0)

    def test_an_unknown_runtime_is_refused(self) -> None:
        here = sys.modules[__name__]
        with (
            mock.patch.object(here, "sandbox_root", return_value=ROOT),
            mock.patch.object(here, "interpreter", return_value=None),
            self.assertRaisesRegex(AssertionError, "names no runtime"),
        ):
            EntryPointCase("test_discovery_finds_each_kind").command(self.SCRIPT)

    def test_the_help_check(self) -> None:
        good = (0, self.USAGE, "", "")
        both = ("--help", "-h")
        self.assert_each_fails(
            "test_help_prints_usage_and_exits_zero",
            dict.fromkeys(both, good),
            {
                "status": dict.fromkeys(both, (1, self.USAGE, "", "")),
                "usage line": dict.fromkeys(both, (0, "No other failure exits 64.\n", "", "")),
                "effects": {"-h": (0, self.USAGE, "", "git probe\n")},
                "status sentence": dict.fromkeys(both, (0, "usage: example.sh\n", "", "")),
                "spellings differ": {"-h": (0, self.USAGE + "more\n", "", "")},
            },
        )

    def test_the_unknown_flag_check(self) -> None:
        def outcome(
            status: int = 64, err: str = self.REFUSAL, effects: str = ""
        ) -> dict[str, tuple[int, str, str, str]]:
            return {"--bogus-flag": (status, "", err, effects)}

        self.assert_each_fails(
            "test_an_unknown_flag_is_refused",
            outcome(),
            {
                "traceback": outcome(err=self.REFUSAL + "Traceback\n"),
                "effects": outcome(effects="git probe\n"),
                "refusal": outcome(err="cannot read --bogus-flag\n"),
                "reserved status": outcome(status=2),
            },
        )
        # Off the reserved-status tree, an exit of 0 is the status assertion's alone.
        with mock.patch.object(self, "SCRIPT", "bin/example.py"):
            self.assert_each_fails(
                "test_an_unknown_flag_is_refused",
                outcome(status=2),
                {"status": outcome(status=0)},
            )

    def test_the_before_flag_check(self) -> None:
        test = "test_before_flag_alone_would_expose_a_script_that_carries_on"
        with mock.patch.dict(BEFORE_FLAG, {self.SCRIPT: ("check",)}, clear=True):
            self.assert_each_fails(
                test, {"check": (0, "", "", "")}, {"silent refusal": {"check": (1, "", "", "")}}
            )

    def test_the_discovery_check(self) -> None:
        test = "test_discovery_finds_each_kind"
        declared = sorted({*BEFORE_FLAG, *NO_REQUIRED_ARGUMENT, *REFUSES_A_LEADING_FLAG})
        missing = [path for path in declared if path != "host-setup/bootstrap.ps1"]
        with mock.patch.object(sys.modules[__name__], "sandbox_root", return_value=ROOT):
            self.assertEqual(self.failures(test, declared, {}), 0)
            self.assertEqual(self.failures(test, missing, {}), 1, "an expected script not found")
            with mock.patch.dict(NOT_COMMAND_LINE, {"bin/example": "example"}):
                self.assertEqual(self.failures(test, declared, {}), 1, "a stale exclusion")

    def test_the_declaration_check(self) -> None:
        test = "test_each_entry_point_declares_how_the_flag_alone_is_refused"
        declared = sorted({*BEFORE_FLAG, *NO_REQUIRED_ARGUMENT, *REFUSES_A_LEADING_FLAG})
        self.assertEqual(self.failures(test, declared, {}), 0)
        self.assertEqual(self.failures(test, [*declared, "bin/example"], {}), 1, "undeclared")
        self.assertEqual(self.failures(test, declared[1:], {}), 1, "stale")
        with mock.patch.dict(REFUSES_A_LEADING_FLAG, {next(iter(BEFORE_FLAG)): "example"}):
            self.assertEqual(self.failures(test, declared, {}), 1, "declared twice")


class SandboxCase(unittest.TestCase):
    """The controls for the private copy the runs work in."""

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.dir / "source"
        self.source.mkdir()
        self.git("init", "-q")

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.source), *args], check=True, env=git_environment())

    def test_the_source_is_listed_under_the_host_configuration(self) -> None:
        excludes = self.dir / "excludes"
        excludes.write_text("globally-ignored\n", encoding="utf-8")
        config = self.dir / "gitconfig"
        config.write_text(f"[core]\n\texcludesFile = {excludes.as_posix()}\n", encoding="utf-8")
        (self.source / "globally-ignored").write_text("ignored\n", encoding="utf-8")
        (self.source / "untracked").write_text("untracked\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(config)}):
            copy = copy_tree(self.source, self.dir / "copy")
        self.assertEqual(sorted(path.name for path in copy.iterdir()), [".git", "untracked"])

    def test_the_list_and_the_files_run_come_from_one_snapshot(self) -> None:
        """A script staged or removed after the copy changes neither."""
        (self.source / "bin").mkdir()
        (self.source / "bin" / "example").write_text("#!/bin/sh\n", encoding="utf-8")
        # Executable in the index alone, as every script is where `core.filemode` is off.
        (self.source / "bin" / "example.py").write_text("print()\n", encoding="utf-8")
        self.git("add", "--", "bin")
        self.git("update-index", "--chmod=+x", "--", "bin/example.py")
        # Executable on disk alone, as every file is on some mounts where `core.filemode` is off.
        module = self.source / "bin" / "module.py"
        module.write_text("print()\n", encoding="utf-8")
        module.chmod(0o755)
        self.git("-c", "core.filemode=false", "add", "--", "bin/module.py")
        (self.source / "bin" / "untracked").write_text("#!/bin/sh\n", encoding="utf-8")
        copy = copy_tree(self.source, self.dir / "copy")
        (self.source / "bin" / "later").write_text("#!/bin/sh\n", encoding="utf-8")
        self.git("add", "--", "bin/later")
        (self.source / "bin" / "example").unlink()
        here = sys.modules[__name__]
        with (
            mock.patch.object(here, "ROOT", self.source),
            mock.patch.object(here, "sandbox_root", return_value=copy),
        ):
            self.assertEqual(sandboxed_entry_points(), ["bin/example", "bin/example.py"])

    @unittest.skipUnless(sys.platform == "linux", "signals a test that runs on Linux alone")
    def test_an_interrupted_run_leaves_no_temporary_directory(self) -> None:
        """Neither the copy nor the folder the running test holds is left."""
        selected = "HostSetupExitStatusCase.test_each_refusal_exits_the_reserved_status"
        tests = Path(__file__).resolve().parent
        forms = (
            ("file", [str(tests / "test_cli_usage.py"), selected]),
            ("unittest", ["-m", "unittest", f"test_cli_usage.{selected}"]),
        )
        # A background run ignores SIGINT, which a child would inherit; a handler is reset in one.
        previous = signal.signal(signal.SIGINT, interrupt.on_signal)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        for (form, command), signum in itertools.product(forms, (signal.SIGINT, signal.SIGTERM)):
            with self.subTest(run=form, signal=signum.name):
                temporary = self.dir / f"{form}-{signum.name}"
                temporary.mkdir()
                log = temporary.with_suffix(".log")
                with (
                    log.open("wb") as output,
                    subprocess.Popen(
                        [sys.executable, *command],
                        cwd=tests,
                        env={**os.environ, "TMPDIR": str(temporary), "PYTHONIOENCODING": "utf-8"},
                        stdout=output,
                        stderr=output,
                        text=True,
                        encoding="utf-8",
                        start_new_session=True,
                    ) as proc,
                ):
                    try:
                        # A run's own scratch holds the stubs, so the copy is built by then.
                        deadline = time.monotonic() + 60
                        while not any(temporary.rglob("bin/gh")):
                            self.assertIsNone(proc.poll(), log.read_text(encoding="utf-8"))
                            self.assertLess(time.monotonic(), deadline, "no run started")
                            time.sleep(0.01)
                        proc.send_signal(signum)
                        proc.wait(timeout=60)
                    finally:
                        end_group(proc)
                # Only the file's own entry point re-raises the signal it received.
                status = -signum if form == "file" else -signal.SIGINT
                self.assertEqual(proc.returncode, status, log.read_text(encoding="utf-8"))
                self.assertEqual(list(temporary.iterdir()), [])


class SignalCase(unittest.TestCase):
    """What an interrupted run removes on its way out."""

    def test_an_interrupted_run_removes_the_gh_stub_folder_it_built(self) -> None:
        """On Windows the import builds it. Elsewhere the driver runs that builder with no compiler."""
        driver = (
            "import os, sys, unittest\n"
            "from unittest import mock\n"
            "import no_live_gh\n"
            "if os.name != 'nt':\n"
            "    with mock.patch.object(no_live_gh.subprocess, 'run'):\n"
            "        no_live_gh._build_windows_stub()\n"
            "import test_cli_usage\n"
            "def interrupted():\n"
            "    print(*os.listdir(os.environ['TMPDIR']), flush=True)\n"
            "    raise KeyboardInterrupt\n"
            "unittest.main = interrupted\n"
            "interrupt = test_cli_usage.interrupt\n"
            "interrupt.exit_with(interrupt.run('driver', test_cli_usage.main))\n"
        )
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        temporary = directory / "temporary"
        temporary.mkdir()
        env = {key: value for key, value in os.environ.items() if key != no_live_gh.MARKER}
        env.update(TMPDIR=str(temporary), PYTHONIOENCODING="utf-8")
        if os.name != "nt":
            compiler = directory / "Microsoft.NET" / "Framework" / "v4.0" / "csc.exe"
            compiler.parent.mkdir(parents=True)
            compiler.touch()
            env["SystemRoot"] = str(directory)
        ran = subprocess.run(
            [sys.executable, "-c", driver],
            cwd=Path(__file__).resolve().parent,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=300,
        )
        self.assertEqual(ran.returncode, 130 if os.name == "nt" else -signal.SIGINT, ran.stderr)
        self.assertIn("no-live-gh-", ran.stdout, ran.stderr)
        self.assertEqual(list(temporary.iterdir()), [])

    def test_an_interrupt_in_the_stub_removal_leaves_it_to_a_second_call(self) -> None:
        with (
            signals_held(),
            mock.patch.object(unittest, "main"),
            mock.patch.object(no_live_gh, "remove_stub", side_effect=[Cut, None]) as remove,
            self.assertRaises(Cut),
        ):
            main()
        self.assertEqual(remove.call_count, 2)

    @unittest.skipIf(os.name == "nt", "Windows cannot deliver SIGINT or SIGTERM to a script")
    def test_a_second_signal_leaves_the_exit_cleanup_running(self) -> None:
        # The exit step stands in for the finalizers, and holds them open until the second signal.
        driver = (
            "import atexit, os, signal, sys, time, test_cli_usage\n"
            "assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL\n"
            "assert signal.getsignal(signal.SIGINT) is signal.default_int_handler\n"
            "def cleanup():\n"
            "    print('cleaning', flush=True)\n"
            "    deadline = time.monotonic() + 60\n"
            "    while not os.path.exists(sys.argv[1]) and time.monotonic() < deadline:\n"
            "        time.sleep(0.01)\n"
            "    print('cleaned', flush=True)\n"
            "atexit.register(cleanup)\n"
            "test_cli_usage.setUpModule()\n"
            "print('ready', flush=True)\n"
            # A signal landing just before a sleep does not end it, so no one sleep is long.
            "deadline = time.monotonic() + 60\n"
            "while time.monotonic() < deadline:\n"
            "    time.sleep(0.01)\n"
        )
        signals = (signal.SIGINT, signal.SIGTERM)
        previous = signal.signal(signal.SIGINT, interrupt.on_signal)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for first, second in itertools.product(signals, signals):
            with self.subTest(first=first.name, second=second.name):
                log = directory / f"{first.name}-{second.name}.log"
                sent = log.with_suffix(".sent")
                with (
                    log.open("wb") as output,
                    subprocess.Popen(
                        [sys.executable, "-c", driver, str(sent)],
                        cwd=Path(__file__).resolve().parent,
                        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                        stdout=output,
                        stderr=output,
                        text=True,
                        encoding="utf-8",
                        start_new_session=True,
                    ) as proc,
                ):
                    try:
                        for line, signum in (("ready", first), ("cleaning", second)):
                            deadline = time.monotonic() + 60
                            while line not in log.read_text(encoding="utf-8").splitlines():
                                self.assertIsNone(proc.poll(), log.read_text(encoding="utf-8"))
                                self.assertLess(time.monotonic(), deadline, f"never {line}")
                                time.sleep(0.01)
                            proc.send_signal(signum)
                        sent.touch()
                        proc.wait(timeout=60)
                    finally:
                        end_group(proc)
                self.assertIn("cleaned", log.read_text(encoding="utf-8").splitlines())


class DashLeadingNameCase(unittest.TestCase):
    """configure.sh passes `--` to resolve_description.py, so a leading dash stays a name."""

    def test_a_dash_leading_name_resolves_its_description(self) -> None:
        resolution = lift(r'^    if ! description="\$\(.*?^    fi\n')
        with tempfile.TemporaryDirectory() as tmp:
            registry = Path(tmp) / "repos.json"
            registry.write_text(
                json.dumps({"repos": [{"name": "-Example", "description": "A short tagline."}]}),
                encoding="utf-8",
            )
            script = "\n".join(
                (
                    f"py_cmd=({shlex.quote(Path(sys.executable).as_posix())})",
                    f"script_dir={shlex.quote((ROOT / 'repo-config').as_posix())}",
                    f"registry={shlex.quote(registry.as_posix())}",
                    "name=-Example",
                    resolution,
                    'printf "%s" "$description"',
                )
            )
            result = run_bash(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "A short tagline.")


# Marks itself started by moving a file into place where its first argument says, then sleeps until signaled.
SLEEPING_CHILD = '#!/bin/sh\n: > "$1.part"\nmv "$1.part" "$1"\nexec sleep 60\n'


def sourced_copy(script: Path, directory: Path) -> Path:
    """`script` without its closing `main "$@"`, so a body sourcing it runs under its own traps."""
    lines = script.read_text(encoding="utf-8").rstrip("\n").split("\n")
    if lines[-1] != 'main "$@"':
        raise AssertionError(f"{script.name} no longer ends with its main call: {lines[-1]!r}")
    copy = directory / script.name
    copy.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
    return copy


@unittest.skipUnless(sys.platform == "linux", "runs the host-setup/linux scripts")
class HostSetupExitStatusCase(unittest.TestCase):
    """Each host-setup/linux script exits 64 for a refused argument, and for no other failure.

    The set is discovered from the tree, so a new script there is held to it once it is tracked.
    """

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def run_body(self, script: Path, body: str) -> subprocess.CompletedProcess[str]:
        copy = sourced_copy(script, self.dir)
        return subprocess.run(
            [bash_or_skip(), "-c", f'source "{copy}"\n{body}\n'],
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            check=False,
            timeout=30,
        )

    def test_the_set_is_found(self) -> None:
        self.assertGreaterEqual(len(host_scripts()), 8)

    def test_each_refusal_exits_the_reserved_status(self) -> None:
        empty = str(self.dir)
        for name, arguments, message in [
            ("upgrade-host.sh", ("--dryrun",), 'Unknown option "--dryrun"'),
            ("upgrade-host.sh", ("--status", "--packages"), "More than one action"),
            ("install-tools.sh", ("--repo",), "--repo needs a path"),
            ("install-tools.sh", ("--install", "--repo", ""), "--repo needs a path"),
            ("install-tools.sh", ("--list", "--repo", empty), "carries no host-tools.json"),
            ("install-tools.sh", ("--report", "--install"), "More than one action"),
            ("install-tools.sh", ("--sudo-timestamp", "jq"), "takes no tool"),
            ("install-tools.sh", ("--list", "nosuch"), 'Unknown tool "nosuch"'),
            ("install-agents.sh", ("--install", "--all", "claude"), "--all and a tool name"),
            ("setup-github.sh", ("--name",), "--name takes a value"),
            ("setup-github.sh", ("--email",), "--email takes a value"),
            ("setup-github.sh", ("--shared-checkout",), "--shared-checkout takes the path"),
            ("setup-github.sh", ("--name", ""), "--name takes a value"),
            ("setup-github.sh", ("--email", ""), "--email takes a value"),
            ("setup-github.sh", ("--shared-checkout", ""), "--shared-checkout takes the path"),
            ("setup-github.sh", ("--status", "--configure"), "More than one action"),
        ]:
            with self.subTest(script=name, arguments=arguments):
                script = sandbox_root() / "host-setup" / "linux" / name
                result, effects = run_sandboxed([bash_or_skip(), str(script), *arguments])
                self.assertEqual(result.returncode, 64, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(effects, "")

    def test_a_refusal_through_die_usage_exits_the_reserved_status(self) -> None:
        # The control for the case below: the sourced copy keeps a real refusal's status.
        for script in host_scripts():
            with self.subTest(script=script.name):
                result = self.run_body(script, 'die_usage "A constructed refusal"\necho CARRIED ON')
                self.assertEqual(result.returncode, 64, result.stderr)
                self.assertNotIn("CARRIED ON", result.stdout)

    def test_another_failure_carrying_the_reserved_status_exits_1(self) -> None:
        for script in host_scripts():
            with self.subTest(script=script.name):
                result = self.run_body(script, "sh -c 'exit 64'\necho CARRIED ON")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertNotIn("CARRIED ON", result.stdout)

    def test_another_failure_keeps_its_own_status(self) -> None:
        for script in host_scripts():
            with self.subTest(script=script.name):
                result = self.run_body(script, "sh -c 'exit 3'")
                self.assertEqual(result.returncode, 3, result.stderr)


@unittest.skipUnless(
    sys.platform == "linux", "Windows cannot deliver SIGINT or SIGTERM to a script"
)
class HostSetupInterruptCase(unittest.TestCase):
    """A host-setup/linux script holding a temporary directory dies by the signal and leaves nothing.

    The signal goes to the process group while a foreground command runs, as Ctrl-C does.
    """

    HOLDERS = ("install-agents.sh", "install-tools.sh", "setup-github.sh", "upgrade-host.sh")

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_the_holders_are_the_scripts_with_a_temporary_directory(self) -> None:
        holding = {
            script.name
            for script in host_scripts()
            if "TMP_DIR=$(mktemp -d)" in script.read_text(encoding="utf-8")
        }
        self.assertEqual(holding, set(self.HOLDERS))

    def interrupt(self, name: str, signum: signal.Signals) -> tuple[int, str, Path, int]:
        """Signal the sourced script's group mid-run, returning its status, stderr, TMP_DIR, and group."""
        copy = sourced_copy(sandbox_root() / "host-setup" / "linux" / name, self.dir)
        child = self.dir / "child.sh"
        child.write_text(SLEEPING_CHILD, encoding="utf-8")
        child.chmod(0o755)
        # One file per run, since a file left by an earlier run would read as this child having started.
        ready = self.dir / f"{name}-{signum.name}.ready"
        body = f'source "{copy}"\nprintf "%s\\n" "$TMP_DIR"\n"{child}" "{ready}"\n'
        with subprocess.Popen(
            [bash_or_skip(), "-c", body],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            start_new_session=True,
            # An interrupted test kills the script, whose directory then goes with this one.
            env={**os.environ, "TMPDIR": str(self.dir)},
        ) as proc:
            try:
                try:
                    wait_until_started(proc, ready)
                except AssertionError:
                    end_group(proc)
                    _, err = proc.communicate(timeout=20)
                    self.fail(f"{name} never started its child before {signum.name}: {err}")
                os.killpg(proc.pid, signum)
                out, err = proc.communicate(timeout=20)
            finally:
                end_group(proc)
        return proc.returncode, err, Path(out.strip()), proc.pid

    def test_a_signal_mid_run_ends_the_script_by_it_and_removes_the_directory(self) -> None:
        for name in self.HOLDERS:
            for signum in (signal.SIGINT, signal.SIGTERM):
                with self.subTest(script=name, signal=signum.name):
                    status, err, tmp, group = self.interrupt(name, signum)
                    self.assertEqual(status, -signum, err)
                    self.assertIn(f"{name}: interrupted by {signum.name}.", err)
                    self.assertTrue(tmp.is_absolute(), tmp)
                    self.assertFalse(tmp.exists(), tmp)
                    assert_group_ended(group)


def main() -> int:
    """Run the tests with every temporary directory they make inside one removed on the way out.

    The re-raised signal ends the process before Python's finalizers, which would remove the rest.
    It skips `atexit` too, which would remove the `gh` stub folder the import builds on Windows.
    """
    try:
        with (
            tempfile.TemporaryDirectory() as holder,
            mock.patch.object(tempfile, "tempdir", holder),
        ):
            unittest.main()
    finally:
        # The first signal can land in the first call, which leaves the rest to the second.
        try:
            no_live_gh.remove_stub()
        finally:
            no_live_gh.remove_stub()
    return 0


if __name__ == "__main__":
    interrupt.exit_with(interrupt.run("test_cli_usage.py", main))
