#!/usr/bin/env python3
"""Write the fleet's host-wide agent rules to Codex's and opencode's global instruction files.

The rules are the ones the Claude kit renders into the user CLAUDE.md: the safety block, the fleet
block, and the host-local file. This script writes the same rendered content to each other agent's
global file, so every agent on the host reads one set of rules. Only the top differs: the header comment
names this script, and a note says no hook guards this agent yet. It writes rules and registers no hook. Codex and opencode have no hook
installer yet.

An agent counts as present when its CLI is on PATH or its configuration directory exists.
Under WSL, a CLI on a Windows drive does not count.
A missing agent is skipped, so running this never creates a directory for an agent nobody installed.

Usage: python3 global_rules.py                 (write the file of each present agent).
       python3 global_rules.py --agent codex   (one agent only).
       python3 global_rules.py --dry-run       (say what would be written, change nothing).
       python3 global_rules.py --report        (read-only: CURRENT, STALE, EDITED, or ABSENT per agent, plus SHADOWED where a Codex override hides the file).
       CODEX_HOME=/x python3 global_rules.py   (override the Codex directory, for testing).
       XDG_CONFIG_HOME=/x python3 global_rules.py   (override the opencode config root, for testing).
       AGENT_FLEET_LOCAL_INSTRUCTIONS=/x.md python3 global_rules.py   (override the host-local file).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import importlib.util
import os
import pathlib
import re
import shutil
import signal
import sys
import types
from dataclasses import dataclass
from types import FrameType

HERE = pathlib.Path(__file__).resolve().parent
KIT_INSTALL = HERE / "claude" / "install.py"

# What in_wsl and windows_drives read.
PROC_VERSION = pathlib.Path("/proc/version")
MOUNT_TABLE = pathlib.Path("/proc/self/mountinfo")
# The mount table lines of a Windows drive, in the two patterns host-setup/linux/install-agents.sh explains.
NAMED_DRIVE = re.compile(
    r"^[^ ]+ [^ ]+ [^ ]+ / ([^ ]+) .* - (drvfs [A-Za-z]:([\\/]|\\134)? "
    r"|9p [^ ]+ ([^ ]*,)?aname=drvfs;path=[A-Za-z]:([\\/]|\\134)?([;, ]|$))"
)
UNNAMED_DRIVE = re.compile(r"^[^ ]+ [^ ]+ [^ ]+ /[0-9A-Fa-f-]* ([^ ]*/[a-z]) .* - virtiofs ")

# What a file written by this script opens with.
# A prior file without it was written by a person or another tool, so it is backed up before it is replaced.
WRITER_MARKER = "<!-- Written by ProjectTemplate host-setup/agent-safety/global_rules.py"


@dataclass(frozen=True)
class Agent:
    name: str
    command: str
    config_dir: pathlib.Path
    target: pathlib.Path
    # A file the agent reads in place of the target whenever it exists and is not blank.
    # This script never writes or deletes it.
    override: pathlib.Path | None = None


def load_kit() -> types.ModuleType:
    """The Claude installer module, loaded by path so its rendering and file writes are reused rather than copied."""
    spec = importlib.util.spec_from_file_location("agent_safety_claude_install", KIT_INSTALL)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {KIT_INSTALL}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def codex_dir() -> pathlib.Path:
    override = os.environ.get("CODEX_HOME")
    if override:
        return pathlib.Path(override).expanduser().absolute()
    return pathlib.Path.home() / ".codex"


def opencode_dir() -> pathlib.Path:
    # The XDG spec treats a relative value as unset, as the kit's host-local file path does.
    root = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or "").expanduser()
    base = root if root.is_absolute() else pathlib.Path.home() / ".config"
    return base / "opencode"


def agents(which: str) -> list[Agent]:
    every = [
        Agent(
            "codex",
            "codex",
            codex_dir(),
            codex_dir() / "AGENTS.md",
            codex_dir() / "AGENTS.override.md",
        ),
        Agent("opencode", "opencode", opencode_dir(), opencode_dir() / "AGENTS.md"),
    ]
    return [a for a in every if which in ("all", a.name)]


# The WSL lookup from in_wsl through find_cli follows scripts/skills_install.py.
# They are a copy, since the installers under agent-safety/ import nothing from scripts/.
def in_wsl() -> bool:
    """Whether this is Linux under WSL, decided as host-setup/linux/install-agents.sh decides it."""
    if os.name != "posix":
        return False
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        return b"microsoft" in PROC_VERSION.read_bytes().lower()
    except OSError:
        return False


def windows_drives() -> list[str]:
    """Where the Windows drives are mounted under WSL, empty where the mount table cannot be read."""
    try:
        table = os.fsdecode(MOUNT_TABLE.read_bytes())
    except OSError:
        return []
    drives = []
    for line in table.split("\n"):
        found = NAMED_DRIVE.match(line) or UNNAMED_DRIVE.match(line)
        if found:
            # The kernel writes a space or a backslash in a path as a backslash and three octal digits.
            drives.append(
                re.sub(r"\\([0-7]{3})", lambda octal: chr(int(octal.group(1), 8)), found.group(1))
            )
    return drives


def is_windows_path(path: str, drives: list[str]) -> bool:
    """Whether `path` is on a Windows drive, one of `drives` or a letter under `/mnt`.

    The letter always counts, so an unreadable mount table hides no drive in the default place.
    """
    return re.match(r"/mnt/[a-z](/|\Z)", path) is not None or any(
        path == drive or path.startswith(f"{drive}/") for drive in drives
    )


def find_cli(command: str) -> str | None:
    """`command` on `PATH`, or None. Under WSL the Windows folders on `PATH` are passed over."""
    if not in_wsl():
        return shutil.which(command)
    entries = os.environ.get("PATH", os.defpath).split(os.pathsep)
    drives = windows_drives()
    linux = os.pathsep.join(entry for entry in entries if not is_windows_path(entry, drives))
    return shutil.which(command, path=linux)


def cli_missing(agent: Agent) -> str:
    """What to say where `find_cli` finds no CLI for the agent."""
    if in_wsl():
        return f"no Linux `{agent.command}` found on PATH, and a Windows copy is not counted"
    return f"no {agent.command} CLI on PATH"


def present(agent: Agent) -> bool:
    return find_cli(agent.command) is not None or agent.config_dir.is_dir()


def presence_note(agent: Agent) -> str:
    """Why a present agent counts when its CLI is not found, or "" where the CLI is."""
    if find_cli(agent.command) is not None:
        return ""
    return f" (config directory present, {cli_missing(agent)})"


# Said under the header because the blocks below describe Claude Code's hooks as the mechanical layer.
# Neither agent has such a hook, so a session of either would otherwise read a backstop that is not there.
NOTE = (
    "Note for this agent: no hook guards its sessions yet. "
    "Sentences below that name a hook describe Claude Code only."
)


# The header records a digest of the body under it, so a later run can tell this script's own output from a hand edit.
DIGEST_FIELD = re.compile(r" body=([0-9a-f]{16}) -->")


def header(local_path: pathlib.Path, digest: str) -> str:
    comment = (
        f"{WRITER_MARKER}, which rewrites this whole file on every run. "
        f"Put host-specific content in {local_path}, appended below. "
        f"Edits below the note are backed up first. body={digest} -->"
    )
    return f"{comment}\n\n{NOTE}"


def body_of(text: str) -> str | None:
    """Everything after the header comment and the note, or None where the file has no such shape."""
    parts = text.split("\n\n", 2)
    return parts[2] if len(parts) == 3 else None


def render(kit: types.ModuleType, local_path: pathlib.Path, local_text: str) -> str:
    """The file this script writes, its header carrying the digest of the body the kit renders."""
    draft: str = kit.render_instructions(
        local_path, local_text, header=header(local_path, "0" * 16)
    )
    body = body_of(draft)
    assert body is not None
    rendered: str = kit.render_instructions(
        local_path, local_text, header=header(local_path, kit.text_digest(body))
    )
    return rendered


def read_state(kit: types.ModuleType, agent: Agent, rendered: str) -> tuple[str, bytes | None, str]:
    """The agent's file as (state, raw bytes, reason), the state being CURRENT, STALE, EDITED, or ABSENT."""
    try:
        raw: bytes | None = kit.read_regular_file(agent.target)
    except FileNotFoundError:
        return "ABSENT", None, ""
    except OSError as e:
        return "STALE", None, f"{agent.target} cannot be read ({e})"
    if raw is None:
        return "STALE", None, f"{agent.target} is not a regular file"
    if kit.normalized(raw.decode("utf-8", errors="replace")) == rendered:
        return "CURRENT", raw, ""
    if not raw.startswith(WRITER_MARKER.encode("utf-8")):
        return "STALE", raw, "not written by this script, so a write backs it up first"
    text: str = kit.normalized(raw.decode("utf-8", errors="replace"))
    body = body_of(text)
    held = DIGEST_FIELD.search(text.split("\n", 1)[0])
    if held is not None:
        # A digest that matches its own body means nothing changed since this script wrote it.
        edited = body is None or kit.text_digest(body) != held.group(1)
    else:
        # Written by a release that recorded no digest.
        # The reading chosen is that only a body differing from today's render is an edit.
        edited = body is None or body != body_of(rendered)
    if edited:
        return (
            "EDITED",
            raw,
            "changed since this script wrote it, the next run backs it up and rewrites it",
        )
    return (
        "STALE",
        raw,
        "this script's own output, and the rules or the host-local file have changed",
    )


def shadow(agent: Agent) -> str | None:
    """The warning where the agent reads an override file instead of the target, else None."""
    if agent.override is None or not agent.override.is_file():
        return None
    # Codex skips an override holding only whitespace and reads AGENTS.md instead.
    try:
        if not agent.override.read_text(encoding="utf-8", errors="replace").strip():
            return None
    except OSError:
        return None
    return f"{agent.override.name} takes precedence, so Codex does not read these rules"


def write_agent(
    kit: types.ModuleType, agent: Agent, rendered: str, raw: bytes | None, state: str, dry_run: bool
) -> int:
    """Write one agent's file, backing up a prior file that is not this script's unedited output. Returns 0 or 1."""
    ours = raw is not None and raw.startswith(WRITER_MARKER.encode("utf-8"))
    backup = raw is not None and (not ours or state == "EDITED")
    if dry_run:
        verb = "updated" if raw is not None else "written"
        note = ", the prior file backed up first" if backup else ""
        print(f"  {agent.name}: {agent.target} would be {verb}{note}{presence_note(agent)}")
        return 0
    # A CRLF file keeps its line endings, as the kit keeps CLAUDE.md's.
    newline = "\r\n" if raw is not None and b"\r\n" in raw else "\n"
    encoded = rendered.replace("\n", newline).encode("utf-8")
    backups: list[pathlib.Path] = []
    try:
        agent.target.parent.mkdir(parents=True, exist_ok=True)
        kit.write_regular_file(
            agent.target,
            encoded,
            before=(lambda: backups.append(kit.write_backup(agent.target, raw)))
            if backup
            else None,
        )
    except OSError as e:
        kept = f" Its prior content is backed up at {backups[0]}." if backups else ""
        sys.stderr.write(f"{agent.name}: {agent.target} could not be written ({e}).{kept}\n")
        return 1
    if backups:
        print(
            f"  {agent.name}: {agent.target} rewritten, the prior file backed up to {backups[0]}"
            f"{presence_note(agent)}"
        )
    else:
        print(
            f"  {agent.name}: {agent.target} {'updated' if raw is not None else 'written'}"
            f"{presence_note(agent)}"
        )
    return 0


def run(args: argparse.Namespace) -> int:
    # The kit module is loaded only once an agent is present, so a host with none runs this on any python3.
    wanted = [agent for agent in agents(args.agent) if present(agent)]
    for agent in agents(args.agent):
        if agent not in wanted:
            why = f" ({cli_missing(agent)})" if in_wsl() else ""
            print(f"  {agent.name}: not installed, skipped{why}")
    if not wanted:
        return 0
    # A capability probe rather than a version tuple, which the linter reads as dead code under the py313 target.
    if not hasattr(datetime, "UTC"):
        sys.stderr.write(
            "Python 3.11+ is needed to write the rules for an installed agent. Run this with a newer python3.\n"
        )
        return 1
    kit = load_kit()
    local_path: pathlib.Path = kit.local_instructions_path()
    local_text: str
    problem: str | None
    local_text, problem = kit.read_local_instructions(local_path)
    if problem:
        sys.stderr.write(f"Nothing was written: {problem}.\n")
        return 1
    rendered = render(kit, local_path, local_text)

    status = 0
    for agent in wanted:
        state, raw, reason = read_state(kit, agent, rendered)
        warning = shadow(agent)
        if args.report:
            print(
                f"  {agent.name}: {state} {agent.target}"
                + (f" ({reason})" if reason else "")
                + presence_note(agent)
            )
            if state != "CURRENT":
                status = 1
            if warning is not None:
                print(f"  {agent.name}: SHADOWED: {warning}")
                status = 1
        elif state == "CURRENT":
            print(f"  {agent.name}: {agent.target} already current{presence_note(agent)}")
        elif raw is None and state == "STALE":
            # Not a regular file, or unreadable.
            # A write would fail or swallow, so it is refused.
            sys.stderr.write(f"{agent.name}: {reason}. Move it aside and re-run.\n")
            status = 1
        elif write_agent(kit, agent, rendered, raw, state, args.dry_run):
            status = 1
        if warning is not None and not args.report:
            print(f"  {agent.name}: SHADOWED: {warning}")
    return status


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Write the fleet's host-wide agent rules to Codex's and opencode's global files."
    )
    parser.add_argument(
        "--agent",
        choices=("codex", "opencode", "all"),
        default="all",
        help="which agent to write or report, default all",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--report",
        action="store_true",
        help="read-only: CURRENT, STALE, EDITED, or ABSENT per present agent, plus SHADOWED where a Codex override hides the file, non-zero unless all are CURRENT and unshadowed",
    )
    mode.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="say what would be written, change nothing",
    )
    return parser


received: list[int] = []


def on_signal(signum: int, frame: FrameType | None) -> None:
    """Record the signal and raise KeyboardInterrupt, so both signals unwind one path.

    A later signal is passed over, since it would cut the unwinding short. One is the SIGTERM that
    `uv run` forwards to a process group the terminal's SIGINT already reached.
    A later signal can start inside this handler, so a call from this frame returns too.
    """
    if received or (frame is not None and frame.f_code is on_signal.__code__):
        return
    received.append(signum)
    raise KeyboardInterrupt


def main() -> int | signal.Signals:
    """Run the script, returning its status, or the signal that interrupted it.

    A SIGINT inherited as ignored, as a background child's is, stays ignored.
    Each interrupt write can reach a pipe whose reader the same signal ended.
    So each has a suppression of its own, and one failing skips no other.
    """
    signal.signal(signal.SIGTERM, on_signal)
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, on_signal)
    args = build_parser().parse_args()
    try:
        return run(args)
    except KeyboardInterrupt:
        signum = signal.Signals(received[0] if received else signal.SIGINT)
        with contextlib.suppress(OSError):
            sys.stdout.flush()
        with contextlib.suppress(OSError):
            sys.stderr.write(f"Interrupted by {signum.name}, no further file was written.\n")
        with contextlib.suppress(OSError):
            sys.stderr.flush()
        return signum


def reraise(signum: signal.Signals) -> None:
    """End this process by `signum`, so a caller sees the signal rather than an exit status.

    Where the signal does not end it, as on Windows or as PID 1, it leaves through `os._exit`.
    A normal exit's shutdown flush would retry a write `main` gave up on, and exit 120.
    """
    if sys.platform == "win32":
        os._exit(130)
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)
    os._exit(128 + signum)


if __name__ == "__main__":
    status = main()
    if isinstance(status, signal.Signals):
        reraise(status)
    sys.exit(status)
