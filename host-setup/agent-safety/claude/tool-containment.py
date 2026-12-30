#!/usr/bin/env python3
"""Shell prefix: run every Bash tool call inside a scope with a task and memory ceiling.

Registered as `CLAUDE_CODE_SHELL_PREFIX` in the user settings.json `env`. Claude Code then runs each
Bash tool call, each shell-form hook, and each stdio MCP server launch as `<this file> '<command string>'`,
one argument holding the whole string.
An exec-form hook, which is how the kit registers its own, runs without the prefix.
For a tool call this file starts a transient systemd user scope carrying `TasksMax`, `MemoryMax`, and `MemorySwapMax=0`.
The last is there so a runaway at the memory ceiling is killed rather than spilled into the host's swap.
The file then runs the string under a shell inside the scope.

Everything else runs under its shell directly, with no scope.
A shell-form PreToolUse hook of the host's own runs through this file, and one that exits 1 is a non-blocking error.
A scope that failed to start would therefore let the very command such a hook denies go ahead.
An MCP server is long-lived and started outside any session.
A scope would therefore bound it for its whole life and outlive the session that named it.
A tool call is told apart by the Claude Code shell snapshot it sources first or by the cwd bookkeeping appended last, either one enough.
Where a later Claude Code drops both, tool calls run bare too, and the SessionEnd
sweep's report of surviving processes is what remains.

A `claude` session started from a tool call runs its own tool calls in scopes of its own.
Those scopes are named for it.
Each is under its own ceiling.
That is because sharing the parent's one ceiling would let a heavy build make the kernel kill the nested `claude` instead.
Every scope of the tree also joins one slice named for the root session, which carries a total ceiling for the whole tree.
A chain of agents calling agents therefore meets that ceiling however few processes each level adds.
The root's id travels to nested sessions in
`AGENT_CONTAINMENT_ROOT`, which the command inherits and a nested `claude` passes to its own tool calls.
Each scope also records the pid of the agent that ran it.
The sweep can therefore tell a scope whose session has ended from one whose session still runs.

A runaway fan-out then meets the ceiling and fails with a visible error, instead of growing until the
host has to be reset.
The ceiling belongs to the scope's cgroup rather than to the foreground wait.
It therefore still holds after the tool moves a timed-out command to the background.
It therefore also holds after the command's own shell has exited and its children were reparented to init.
See host-setup/agent-safety/README.md requirement 9.

The ceilings default to `DEFAULT_TASKS_MAX` and `DEFAULT_MEMORY_MAX` per scope, and to
`DEFAULT_TREE_TASKS_MAX` and `DEFAULT_TREE_MEMORY_MAX` for the tree.
The maintainer raises them with
`AGENT_CONTAINMENT_TASKS_MAX`, `AGENT_CONTAINMENT_MEMORY_MAX`, `AGENT_CONTAINMENT_TREE_TASKS_MAX`, and
`AGENT_CONTAINMENT_TREE_MEMORY_MAX` in the same `env` block.
An inline `VAR=x` in the command cannot change them, since this process reads them before the command runs.
The tree's ceiling is applied
when its slice is first created, so a changed tree override reaches the next root session.
The ceilings bound an accident rather than an adversary.
A command can still raise its own scope's
properties through `systemctl --user set-property`, or start a scope of its own outside this one.

Each scope is named for its session plus a random suffix.
The SessionEnd hook therefore stops what a session's tool calls left running and nothing else.
A reused pid therefore never collides with a scope still loaded.

Where no systemd user manager is reachable, a tool call runs without a ceiling and one line on stderr says so.
That is because a silent fallback would read as a contained command.
Linux only: the installer does not
register this prefix on a host without a user manager.

Run `tool-containment.py --selftest` to verify the decision matrix without Claude Code.
"""

from __future__ import annotations

import os
import sys

# A contained tool call starts this file twice, so it does not import `typing` or `collections.abc` to run.
# A type checker reads this name as true, and no annotation below is evaluated at run time.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from typing import NoReturn

    Which = Callable[[str], str | None]
    Exists = Callable[[str], bool]
    Process = tuple[int, list[str]]

DEFAULT_TASKS_MAX = "8192"
DEFAULT_MEMORY_MAX = "25%"

# The tree's ceilings sit above one scope's, so a single scope always meets its own ceiling first.
# Twice the memory means one heavy build alone never trips the tree's out-of-memory kill, which could pick a nested `claude`.
# Four times the tasks leaves room for several workers building at once, while still ending a recursive chain far below the host's pid limit.
DEFAULT_TREE_TASKS_MAX = "32768"
DEFAULT_TREE_MEMORY_MAX = "50%"

TOOL_UNIT = "claude-tool"
TREE_UNIT = "claude-tree"
TREE_PARENTS = "claude.slice/claude-tree.slice"

ROOT_VAR = "AGENT_CONTAINMENT_ROOT"

# Since version 254, systemd-run expands `${VAR}` in a scope's arguments by default, rewriting a command before its shell sees it.
# The flag turning that off is an error on an older systemd, so the command travels in the environment instead.
COMMAND_VAR = "AGENT_CONTAINMENT_COMMAND"
SHELL_VAR = "AGENT_CONTAINMENT_SHELL"
RESTORE_VAR = "AGENT_CONTAINMENT_RUNTIME_RESTORE"

UNREACHABLE = "no systemd user manager is reachable"
NO_SYSTEMD_RUN = "systemd-run is not installed"
UNDELEGATED = "the user manager is not delegated the pids and memory controllers"

# How long a stop waits on SIGTERM before SIGKILL, so the session-end stop fits its hook's budget.
STOP_TIMEOUT = "2s"

_SNAPSHOT = "/shell-snapshots/snapshot-"


_SHELLS = ("sh", "bash", "zsh", "ksh", "dash", "fish")
_AGENT_EXE = ("claude", "claude.exe")
_AGENT_PARTS = {f"{n}{x}" for n in ("claude", "claude-code") for x in ("", ".js", ".exe")}


def is_agent(args: Sequence[str]) -> bool:
    """Whether a process with these arguments is an agent, judged as the sweep judges it.

    Its executable is named for the agent, or, for a launcher that is not a shell, a path component of
    an argument is. A shell is never the agent, since every tool shell names a `.claude` path.
    """
    if not args:
        return False
    first = args[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    if first in _AGENT_EXE:
        return True
    if first.removesuffix(".exe").lstrip("-") in _SHELLS:
        return False
    return any(
        part in _AGENT_PARTS
        for arg in args
        for word in arg.lower().split()
        for part in word.replace("\\", "/").split("/")
    )


def _proc(pid: int) -> Process | None:
    """(parent pid, arguments) of a running process read from /proc, or None where it cannot be read."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
            ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        with open(f"/proc/{pid}/cmdline", "rb") as raw:
            args = raw.read().decode("utf-8", "replace").split("\0")
    except (OSError, ValueError, IndexError):
        return None
    return ppid, [a for a in args if a]


def find_agent(
    start: int, proc: Callable[[int], Process | None] = _proc, depth: int = 4
) -> int | None:
    """The pid of the nearest agent among `start` and its ancestors, or None where none is near.

    Claude Code runs this file as its own child, so the first step is the usual answer. A scope that
    records no agent is never judged ended, so a miss costs a report rather than a wrong stop.
    """
    pid = start
    for _ in range(depth):
        found = proc(pid) if pid > 1 else None
        if found is None:
            return None
        if is_agent(found[1]):
            return pid
        pid = found[0]
    return None


def which(name: str, path: str | None = None) -> str | None:
    """The executable `name` resolves to on PATH, or None, without importing `shutil`."""
    for d in (path if path is not None else os.environ.get("PATH", "")).split(os.pathsep):
        candidate = os.path.join(d or ".", name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def session_token(session_id: str | None) -> str:
    """The session id as it appears in a unit name, or "" where there is none to name."""
    return "".join(c for c in session_id or "" if c.isascii() and (c.isalnum() or c == "-"))[:64]


def tree_root(env: Mapping[str, str]) -> str:
    """The token of the session at the root of this command's tree: the inherited root, else this session."""
    return session_token(env.get(ROOT_VAR)) or session_token(env.get("CLAUDE_CODE_SESSION_ID"))


def tree_slice(root: str | None) -> str | None:
    """The slice holding every scope of the tree rooted at `root`, or None where there is no root to name.

    A dash in a slice name is a level of the slice hierarchy, so the id's own dashes are dropped.
    Otherwise each root would leave a chain of empty parent slices behind.
    """
    name = (root or "").replace("-", "")
    return f"{TREE_UNIT}-{name}.slice" if name else None


def snapshot_shell(command: str) -> str | None:
    """The shell named by the snapshot a Bash tool call sources first, or None where it sources none.

    Only the leading `source` clause is read, since the command after it may name any snapshot file.
    """
    if not command.startswith("source "):
        return None
    lead = command.split("&&", 1)[0]
    for name in ("bash", "zsh"):
        if f"{_SNAPSHOT}{name}-" in lead:
            return name
    return None


def is_tool_call(command: str) -> bool:
    """Whether Claude Code runs `command` as a Bash tool call rather than as a hook or an MCP server.

    Either sign is enough: the shell snapshot sourced first, or the cwd bookkeeping appended last, so a
    session whose snapshot failed is still contained.
    """
    tail = command.rstrip().rsplit("&&", 1)[-1].strip()
    if not tail.startswith("pwd -P >| "):
        return snapshot_shell(command) is not None
    # A sandboxed session writes `<sandbox tmp>/cwd-<id>`, and the path may arrive shell-quoted.
    name = tail[len("pwd -P >| ") :].strip().strip("'\"").rsplit("/", 1)[-1]
    cwd_tail = name.startswith("cwd-") or (name.startswith("claude-") and name.endswith("-cwd"))
    return snapshot_shell(command) is not None or cwd_tail


def pick_shell(command: str, which: Which = which) -> str:
    """The shell the command string was written for.

    A tool call sources a snapshot named for the shell Claude Code chose, so that name decides. Any
    other string is a hook command, which is plain enough for bash.
    """
    return which(snapshot_shell(command) or "bash") or which("bash") or "/bin/sh"


# The override grammar is one canonical form rather than everything systemd parses.
# Systemd reads a leading zero as octal, rejects some percentages per property, and varies by version.
MIN_TASKS = 64
MIN_MEMORY = 256 * 1024**2
MAX_LIMIT = 2**63
_UNITS = {"M": 1024**2, "G": 1024**3, "T": 1024**4}


def _count(text: str) -> int | None:
    """`text` as an int when it is decimal digits with no leading zero, else None."""
    if not (text.isascii() and text.isdigit()) or text.startswith("0"):
        return None
    return int(text)


def valid_tasks(value: str) -> bool:
    """Whether `value` is `infinity` or a count from `MIN_TASKS` up, the only `TasksMax` forms accepted."""
    count = _count(value)
    return value == "infinity" or (count is not None and MIN_TASKS <= count < MAX_LIMIT)


def valid_memory(value: str) -> bool:
    """Whether `value` is `infinity`, a whole `1%` to `99%` of RAM, or a whole count of M, G, or T.

    A unitless count is bytes to systemd, and one written meaning megabytes kills every command at its start.
    So a unit is required, and the size floor is `MIN_MEMORY`.
    """
    if value == "infinity":
        return True
    count = _count(value[:-1])
    if count is None:
        return False
    if value.endswith("%"):
        return 1 <= count <= 99
    unit = _UNITS.get(value[-1])
    return unit is not None and MIN_MEMORY <= count * unit < MAX_LIMIT


def ceilings(env: Mapping[str, str], tree: bool = False) -> tuple[str, str, list[str]]:
    """(tasks, memory, notices): the scope's ceilings, or the tree's, and a line for each override refused.

    A malformed override falls back to the default rather than to no ceiling, and says so.
    That is because systemd would otherwise reject it and the command would not run at all.
    """
    prefix = "AGENT_CONTAINMENT_TREE_" if tree else "AGENT_CONTAINMENT_"
    tasks_default = DEFAULT_TREE_TASKS_MAX if tree else DEFAULT_TASKS_MAX
    memory_default = DEFAULT_TREE_MEMORY_MAX if tree else DEFAULT_MEMORY_MAX
    notices: list[str] = []
    tasks = env.get(f"{prefix}TASKS_MAX") or tasks_default
    if not valid_tasks(tasks):
        notices.append(f"{prefix}TASKS_MAX={tasks!r} is not a task count")
        tasks = tasks_default
    memory = env.get(f"{prefix}MEMORY_MAX") or memory_default
    if not valid_memory(memory):
        notices.append(f"{prefix}MEMORY_MAX={memory!r} is not a memory size")
        memory = memory_default
    return tasks, memory, notices


def manager_runtime(
    env: Mapping[str, str],
    platform: str = sys.platform,
    which: Which = which,
    exists: Exists = os.path.exists,
    uid: int | None = None,
) -> str | None:
    """The runtime directory holding this account's systemd user manager socket, or None where there is none.

    `XDG_RUNTIME_DIR` is read first and `/run/user/<uid>` second.
    That is because WSLg points the variable at a
    directory of its own while the user manager listens in the standard one.
    """
    if not platform.startswith("linux") or not which("systemd-run"):
        return None
    uid = os.getuid() if uid is None else uid
    for runtime in (env.get("XDG_RUNTIME_DIR"), f"/run/user/{uid}"):
        if runtime and exists(os.path.join(runtime, "systemd", "private")):
            return runtime
    return None


def delegated(uid: int | None = None, read: Callable[[str], str] | None = None) -> bool:
    """Whether the user manager holds the pids and memory controllers, without which a scope enforces neither ceiling."""
    uid = os.getuid() if uid is None else uid
    path = f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/cgroup.controllers"
    try:
        if read:
            text = read(path)
        else:
            with open(path, encoding="utf-8") as f:
                text = f.read()
    except OSError:
        return False
    return {"pids", "memory"} <= set(text.split())


def _spawn(argv: list[str], env: Mapping[str, str]) -> int | str:
    """The exit code of `argv` run to completion, without importing `subprocess`."""
    try:
        pid = os.posix_spawn(argv[0], argv, env)
        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    except OSError as e:
        return f"{argv[0]}: {e.strerror}"


def ensure_tree(
    name: str,
    tasks: str,
    memory: str,
    runtime: str,
    which: Which = which,
    exists: Exists = os.path.isdir,
    spawn: Callable[[list[str], Mapping[str, str]], int | str] = _spawn,
    uid: int | None = None,
) -> str:
    """An empty string once the tree's slice carries its ceiling, else why it does not.

    The ceiling goes on before the first scope joins, as a runtime drop-in the sweep reverts when the
    root session ends. A slice whose cgroup already exists was set up by an earlier command, since a
    scope joins it only after this succeeds.
    So the common case costs one `stat` and no process.
    """
    uid = os.getuid() if uid is None else uid
    if exists(
        f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/{TREE_PARENTS}/{name}"
    ):
        return ""
    systemctl = which("systemctl")
    if not systemctl:
        return "systemctl is not installed"
    code = spawn(
        [
            systemctl,
            "--user",
            "--no-ask-password",
            "set-property",
            "--runtime",
            name,
            f"TasksMax={tasks}",
            f"MemoryMax={memory}",
        ],
        {**os.environ, "XDG_RUNTIME_DIR": runtime},
    )
    return "" if code == 0 else f"setting the ceiling on {name} failed ({code})"


def plan(
    command: str,
    env: Mapping[str, str],
    suffix: str,
    runtime: str | None,
    which: Which = which,
    why: str = UNREACHABLE,
    tree: str | None = None,
    agent: int | None = None,
) -> tuple[list[str], dict[str, str], list[str]]:
    """(argv, extra_env, notices) for the outer stage, which the caller execs.

    For a tool call with a manager, argv starts the scope and re-enters this file as the inner stage.
    The command and its shell are carried in `extra_env`.
    A hook command, or a tool call with no manager, gets the shell itself.
    Only the tool call is told it runs with no ceiling. `tree` is the slice
    the scope joins, already carrying its ceiling, and `agent` the pid recorded as the scope's agent.
    """
    shell = pick_shell(command, which)
    if not is_tool_call(command):
        return [shell, "-c", command], {}, []
    if runtime is None:
        return (
            [shell, "-c", command],
            {},
            [f"{why}, so this command runs with no task or memory ceiling"],
        )
    tasks, memory, notices = ceilings(env)
    token = session_token(env.get("CLAUDE_CODE_SESSION_ID")) or "nosession"
    described = f"Claude Code command, agent pid {agent}" if agent else "Claude Code command"
    argv = [
        which("systemd-run") or "systemd-run",
        "--user",
        "--scope",
        "--collect",
        "--quiet",
        f"--unit={TOOL_UNIT}-{token}-{suffix}",
        *([f"--slice={tree}"] if tree else []),
        f"--description={described}",
        f"--property=TasksMax={tasks}",
        f"--property=MemoryMax={memory}",
        # Without it a runaway at the memory ceiling spills into the host's swap rather than being killed.
        "--property=MemorySwapMax=0",
        f"--property=TimeoutStopSec={STOP_TIMEOUT}",
        "--",
        sys.executable,
        "-I",
        "-S",
        os.path.abspath(__file__),
        "--inner",
    ]
    extra = {COMMAND_VAR: command, SHELL_VAR: shell}
    # A `claude` this command starts reads it, so its own commands join this tree rather than starting one.
    root = tree_root(env)
    if root:
        extra[ROOT_VAR] = root
    # The scope finds the manager through this variable, and the command gets its original value back.
    if env.get("XDG_RUNTIME_DIR") != runtime:
        extra["XDG_RUNTIME_DIR"] = runtime
        extra[RESTORE_VAR] = (
            "set:" + env["XDG_RUNTIME_DIR"] if "XDG_RUNTIME_DIR" in env else "unset:"
        )
    return argv, extra, notices


def decide(
    command: str,
    env: Mapping[str, str],
    suffix: str,
    runtime: str | None,
    is_delegated: Callable[[], bool],
    which: Which = which,
    ensure: Callable[[str, str, str, str], str] | None = None,
    agent: int | None = None,
) -> tuple[list[str], dict[str, str], list[str]]:
    """`plan` for this host: a tool call that cannot be contained runs bare, and says which reason applies.

    A contained tool call joins its tree's slice once `ensure` has put the tree's ceiling on it. Where
    that fails, the command still runs under its own scope's ceiling, and says the tree has none.
    """
    why = UNREACHABLE if which("systemd-run") else NO_SYSTEMD_RUN
    if runtime and is_tool_call(command) and not is_delegated():
        runtime, why = None, UNDELEGATED
    tree = None
    notices: list[str] = []
    name = tree_slice(tree_root(env))
    if runtime and name and is_tool_call(command):
        tasks, memory, notices = ceilings(env, tree=True)
        failed = (ensure or ensure_tree)(name, tasks, memory, runtime)
        if failed:
            notices.append(f"{failed}, so this command's session tree has no total ceiling")
        else:
            tree = name
    argv, extra, more = plan(command, env, suffix, runtime, which, why=why, tree=tree, agent=agent)
    return argv, extra, notices + more


def inner(env: Mapping[str, str]) -> tuple[list[str] | None, dict[str, str]]:
    """(argv, env) for the inner stage: the shell, with the hand-off variables removed."""
    own = dict(env)
    command = own.pop(COMMAND_VAR, None)
    shell = own.pop(SHELL_VAR, None) or "/bin/sh"
    state, _sep, original = own.pop(RESTORE_VAR, "").partition(":")
    if state == "set":
        own["XDG_RUNTIME_DIR"] = original
    elif state == "unset":
        own.pop("XDG_RUNTIME_DIR", None)
    if command is None:
        return None, own
    return [shell, "-c", command], own


def main(argv: list[str]) -> int:
    if argv[1:] == ["--inner"]:
        run, env = inner(os.environ)
        if run is None:
            print(f"tool-containment: --inner reached with no {COMMAND_VAR}", file=sys.stderr)
            return 2
        os.execve(run[0], run, env)
    if len(argv) != 2:
        print("usage: tool-containment.py '<command string>' | --selftest", file=sys.stderr)
        return 2
    suffix = f"{os.getpid()}-{os.urandom(4).hex()}"
    run, extra, notices = decide(
        argv[1],
        os.environ,
        suffix,
        manager_runtime(os.environ),
        delegated,
        agent=find_agent(os.getppid()),
    )
    for note in notices:
        print(f"tool-containment: {note}", file=sys.stderr)
    os.execve(run[0], run, {**os.environ, **extra})
    return 2  # unreachable, since execve either replaces this process or raises


def _selftest() -> int:
    tool = (
        "source /opt/agent/.claude/shell-snapshots/snapshot-bash-1-x.sh 2>/dev/null || true && "
        "eval 'echo ${HOME}' < /dev/null && pwd -P >| /tmp/claude-1-cwd"
    )
    ztool = tool.replace("snapshot-bash-", "snapshot-zsh-")
    hook = '"python3" "/opt/agent/.claude/hooks/gh-write-guard.py"'
    mcp = "'npx' '-y' 'example-mcp-server'"

    def fake_which(name: str) -> str | None:
        return {
            "bash": "/usr/bin/bash",
            "zsh": "/usr/bin/zsh",
            "systemd-run": "/usr/bin/systemd-run",
            "systemctl": "/usr/bin/systemctl",
        }.get(name)

    import shutil
    import tempfile

    scratch = tempfile.mkdtemp()
    empty, bindir = os.path.join(scratch, "empty"), os.path.join(scratch, "bin")
    os.mkdir(empty)
    os.mkdir(bindir)
    probe = os.path.join(bindir, "probe-tool")
    with open(probe, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\n")
    os.chmod(probe, 0o755)

    RUN = "/run/user/1000"
    env = {"CLAUDE_CODE_SESSION_ID": "0a1b-2c3d", "XDG_RUNTIME_DIR": RUN}
    wslg = dict(env, XDG_RUNTIME_DIR="/mnt/wslg/runtime-dir")
    wslg_extra = plan(tool, wslg, "50", RUN, fake_which)[1]
    restored = inner({**wslg, **wslg_extra})[1]
    unset_extra = plan(tool, {"CLAUDE_CODE_SESSION_ID": "x"}, "51", RUN, fake_which)[1]

    def socket_in(*dirs: str) -> Exists:
        return lambda path: any(path == os.path.join(d, "systemd", "private") for d in dirs)

    hook_env = dict(env, CLAUDE_PROJECT_DIR="/opt/agent/project")
    # A zsh tool call whose own command names a bash snapshot file after the leading clause.
    mixed = ztool.replace("eval 'echo", "eval 'ls /x/shell-snapshots/snapshot-bash-1.sh; echo")
    argv, extra, notes = plan(tool, env, "42-ab", RUN, fake_which)
    hook_plan = plan(hook, hook_env, "43-cd", RUN, fake_which)
    bare, bare_extra, bare_notes = plan(tool, env, "44-ef", None, fake_which)
    raised = ceilings(
        {"AGENT_CONTAINMENT_TASKS_MAX": "20000", "AGENT_CONTAINMENT_MEMORY_MAX": "64G"}
    )
    refused = ceilings({"AGENT_CONTAINMENT_TASKS_MAX": "0", "AGENT_CONTAINMENT_MEMORY_MAX": "lots"})
    inner_argv, inner_env = inner({"PATH": "/bin", COMMAND_VAR: tool, SHELL_VAR: "/usr/bin/bash"})

    # The tree: a root session, then a session nested in one of its commands, as the nested `claude` runs it.
    ensured: list[tuple[str, ...]] = []

    def fine(*args: str) -> str:
        ensured.append(args)
        return ""

    def uncalled(*args: object) -> NoReturn:
        raise AssertionError("a case that runs nothing made a call")

    root_run, root_extra, root_notes = decide(
        tool, env, "60", RUN, lambda: True, which=fake_which, ensure=fine, agent=4242
    )
    nested_env = {**env, **root_extra, "CLAUDE_CODE_SESSION_ID": "5e6f-7a8b"}
    nested_run, nested_extra, _ = decide(
        tool, nested_env, "61", RUN, lambda: True, which=fake_which, ensure=fine, agent=4343
    )
    deeper_env = {**nested_env, **nested_extra, "CLAUDE_CODE_SESSION_ID": "9c0d"}
    deeper_run = decide(tool, deeper_env, "62", RUN, lambda: True, which=fake_which, ensure=fine)[0]
    unset_tree = decide(
        tool, env, "63", RUN, lambda: True, which=fake_which, ensure=lambda *a: "boom (exit 1)"
    )
    joined = list(ensured)
    ensured.clear()
    rootless_run = decide(tool, {}, "64", RUN, lambda: True, fake_which, fine)[0]
    spawned: list[tuple[list[str], Mapping[str, str]]] = []

    def spawn_ok(argv: list[str], env: Mapping[str, str]) -> int:
        spawned.append((argv, env))
        return 0

    made = ensure_tree(
        "claude-tree-x.slice", "32768", "50%", RUN, fake_which, lambda p: False, spawn_ok, uid=1000
    )
    procs: dict[int, Process] = {
        40: (30, ["/usr/bin/systemd-run", "--user"]),
        30: (20, ["claude", "--resume"]),
        41: (31, ["sh", "-c", "x"]),
        31: (1, ["/usr/lib/systemd/systemd", "--user"]),
        50: (51, ["/bin/bash", "-c", "cd /x/claude/y"]),
        51: (1, ["tmux"]),
    }
    tree_checks = [
        (
            "--slice=claude-tree-0a1b2c3d.slice" in root_run
            and root_extra[ROOT_VAR] == "0a1b-2c3d",
            "a root session's command joins a slice named for it, and hands its id down",
        ),
        (
            "--unit=claude-tool-5e6f-7a8b-61" in nested_run
            and "--slice=claude-tree-0a1b2c3d.slice" in nested_run
            and nested_extra[ROOT_VAR] == "0a1b-2c3d",
            "a nested session's command keeps its own scope name and joins the root's slice",
        ),
        (
            "--slice=claude-tree-0a1b2c3d.slice" in deeper_run,
            "and so does one nested two levels down",
        ),
        (
            all(
                a[:3]
                == ("claude-tree-0a1b2c3d.slice", DEFAULT_TREE_TASKS_MAX, DEFAULT_TREE_MEMORY_MAX)
                for a in joined
            )
            and len(joined) == 3,
            "every command puts the tree's own ceiling on the root's slice before joining it",
        ),
        (
            "--description=Claude Code command, agent pid 4242" in root_run,
            "each scope records the agent that ran it",
        ),
        (
            f"--property=TasksMax={DEFAULT_TASKS_MAX}" in nested_run,
            "and keeps its own ceiling inside the tree",
        ),
        (
            not any(a.startswith("--slice=") for a in unset_tree[0])
            and "--unit=claude-tool-0a1b-2c3d-63" in unset_tree[0]
            and any("no total ceiling" in n for n in unset_tree[2]),
            "a tree whose ceiling cannot be set is never joined uncapped, and the command says so",
        ),
        (root_notes == [], "a command joining its tree prints nothing extra"),
        (
            tree_root({ROOT_VAR: "r00t-1", "CLAUDE_CODE_SESSION_ID": "own"}) == "r00t-1"
            and tree_root({"CLAUDE_CODE_SESSION_ID": "own"}) == "own"
            and tree_root({ROOT_VAR: "/;", "CLAUDE_CODE_SESSION_ID": "own"}) == "own",
            "an inherited root wins, and an unusable one falls back to the session itself",
        ),
        (
            tree_slice("a-b-c") == "claude-tree-abc.slice"
            and tree_slice("--") is None
            and tree_slice("") is None,
            "the id's dashes are dropped, so no root leaves parent slices behind",
        ),
        (
            "--slice" not in " ".join(rootless_run) and ensured == [],
            "a command with no session id joins no tree",
        ),
        (
            decide(hook, hook_env, "65", RUN, lambda: True, fake_which, uncalled)[1] == {},
            "a hook command never sets up a tree, nor hands a root down",
        ),
        (
            made == ""
            and spawned[0][0]
            == [
                "/usr/bin/systemctl",
                "--user",
                "--no-ask-password",
                "set-property",
                "--runtime",
                "claude-tree-x.slice",
                "TasksMax=32768",
                "MemoryMax=50%",
            ]
            and spawned[0][1]["XDG_RUNTIME_DIR"] == RUN,
            "a new tree's ceiling is set as a runtime drop-in, through the manager found",
        ),
        (
            ensure_tree("s.slice", "1", "1", RUN, fake_which, lambda p: True, uncalled, uid=1000)
            == "",
            "a tree whose slice already runs costs no process",
        ),
        (
            "failed (1)"
            in ensure_tree(
                "s.slice", "1", "1", RUN, fake_which, lambda p: False, lambda *a: 1, uid=1000
            ),
            "a failed set-property is reported",
        ),
        (
            ensure_tree(
                "s.slice", "1", "1", RUN, lambda n: None, lambda p: False, spawn_ok, uid=1000
            )
            == "systemctl is not installed",
            "and so is a missing systemctl",
        ),
        (
            ceilings({}, tree=True)[:2] == (DEFAULT_TREE_TASKS_MAX, DEFAULT_TREE_MEMORY_MAX)
            and ceilings(
                {"AGENT_CONTAINMENT_TREE_TASKS_MAX": "65536", "AGENT_CONTAINMENT_TASKS_MAX": "100"},
                tree=True,
            )[0]
            == "65536"
            and len(ceilings({"AGENT_CONTAINMENT_TREE_MEMORY_MAX": "lots"}, tree=True)[2]) == 1,
            "the tree's ceilings are overridden apart from a scope's, with the same refusals",
        ),
        (
            int(DEFAULT_TREE_TASKS_MAX) > int(DEFAULT_TASKS_MAX)
            and int(DEFAULT_TREE_MEMORY_MAX[:-1]) > int(DEFAULT_MEMORY_MAX[:-1]),
            "the tree's defaults sit above a scope's, so one scope meets its own ceiling first",
        ),
        (
            ROOT_VAR in inner({"PATH": "/bin", ROOT_VAR: "r", COMMAND_VAR: tool})[1],
            "the inner stage passes the root on to the command",
        ),
        (
            find_agent(40, procs.get) == 30 and find_agent(41, procs.get) is None,
            "the agent is the nearest ancestor named for it, and a chain naming none records none",
        ),
        (
            find_agent(50, procs.get) is None,
            "a shell naming a claude path is never taken for the agent",
        ),
        (
            is_agent(["node", "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"])
            and is_agent(["/opt/agent/bin/claude", "-p"])
            and not is_agent(["/bin/bash", "-c", "cd /x/claude && make"])
            and not is_agent(["python3", "/h/.claude/hooks/x.py"])
            and not is_agent([]),
            "an agent is named by its executable or a launcher's path, never by a .claude directory",
        ),
    ]
    checks = tree_checks + [
        (
            "--unit=claude-tool-0a1b-2c3d-42-ab" in argv,
            "a tool call's scope is named for its session",
        ),
        (
            hook_plan == (["/usr/bin/bash", "-c", hook], {}, []),
            "a hook command runs under its shell with no scope, so no systemd failure reaches it",
        ),
        (
            plan(hook, hook_env, "43-cd", None, fake_which)[2] == [],
            "and prints nothing where no manager is reachable",
        ),
        (
            plan(mcp, env, "48-ab", RUN, fake_which) == (["/usr/bin/bash", "-c", mcp], {}, []),
            "an MCP server launch, sourcing no snapshot, runs under its shell with no scope",
        ),
        (
            "--unit=claude-tool-0a1b-2c3d-49-ab"
            in plan(tool, hook_env, "49-ab", RUN, fake_which)[0],
            "and so is one sourcing a snapshot whatever its environment",
        ),
        (f"--property=TasksMax={DEFAULT_TASKS_MAX}" in argv, "the task ceiling is applied"),
        (f"--property=MemoryMax={DEFAULT_MEMORY_MAX}" in argv, "the memory ceiling is applied"),
        (
            f"--property=TimeoutStopSec={STOP_TIMEOUT}" in argv,
            "a stop escalates to SIGKILL quickly",
        ),
        (tool not in argv and extra[COMMAND_VAR] == tool, "the command travels in the environment"),
        (not any("$" in a for a in argv), "no argument carries a `$` for systemd-run to expand"),
        (extra[SHELL_VAR] == "/usr/bin/bash", "a bash snapshot runs under bash"),
        (
            plan(ztool, env, "45", RUN, fake_which)[1][SHELL_VAR] == "/usr/bin/zsh",
            "a zsh one under zsh",
        ),
        (
            plan(mixed, env, "46", RUN, fake_which)[1][SHELL_VAR] == "/usr/bin/zsh",
            "only the leading source clause picks the shell",
        ),
        (notes == [], "a contained command prints nothing extra"),
        (
            bare == ["/usr/bin/bash", "-c", tool] and bare_extra == {},
            "no manager runs the shell bare",
        ),
        (len(bare_notes) == 1 and "no task or memory ceiling" in bare_notes[0], "and says so"),
        (
            UNDELEGATED in plan(tool, env, "52", None, fake_which, why=UNDELEGATED)[2][0],
            "a manager lacking the controllers is named as the reason, per command",
        ),
        (
            decide(tool, env, "53", RUN, lambda: False, which=fake_which)
            == (
                ["/usr/bin/bash", "-c", tool],
                {},
                [f"{UNDELEGATED}, so this command runs with no task or memory ceiling"],
            ),
            "a manager that lost the controllers runs a tool call bare and says why",
        ),
        (
            "--unit=claude-tool-0a1b-2c3d-54"
            in decide(tool, env, "54", RUN, lambda: True, which=fake_which, ensure=fine)[0],
            "a manager holding them contains it",
        ),
        (
            decide(hook, hook_env, "55", RUN, uncalled, which=fake_which)[2] == [],
            "a hook command never reads the controllers",
        ),
        (
            "--property=MemorySwapMax=0" in argv,
            "a runaway at the memory ceiling is killed rather than spilled into swap",
        ),
        (
            is_tool_call("eval 'ls' < /dev/null && pwd -P >| /tmp/claude-9d32-cwd")
            and is_tool_call("eval 'ls' < /dev/null && pwd -P >| '/tmp/sandbox dir/cwd-9d32'")
            and not is_tool_call("eval 'ls' && pwd -P >| /tmp/elsewhere.txt")
            and not is_tool_call(mcp),
            "a tool call without its snapshot is still recognised by its cwd bookkeeping, sandboxed or quoted",
        ),
        (
            NO_SYSTEMD_RUN
            in decide(
                tool,
                env,
                "57",
                None,
                lambda: True,
                which=lambda n: None if n == "systemd-run" else fake_which(n),
            )[2][0]
            and UNREACHABLE in decide(tool, env, "58", None, lambda: True, which=fake_which)[2][0],
            "a missing systemd-run is named as such, apart from an unreachable manager",
        ),
        (
            delegated(1000, read=lambda p: "cpu memory pids\n")
            and not delegated(1000, read=lambda p: "cpu\n"),
            "delegation needs both the pids and the memory controller",
        ),
        (
            raised[:2] == ("20000", "64G") and raised[2] == [],
            "the maintainer can raise both ceilings",
        ),
        (
            refused[:2] == (DEFAULT_TASKS_MAX, DEFAULT_MEMORY_MAX),
            "a malformed override keeps the default",
        ),
        (len(refused[2]) == 2, "and names each refusal"),
        (
            ceilings({"AGENT_CONTAINMENT_MEMORY_MAX": "40%"})[1] == "40%",
            "a percentage is a memory size",
        ),
        (session_token("a/b c;d") == "abcd", "a session id cannot inject into a unit name"),
        (
            all(map(valid_memory, ("16G", "512M", "1T", "25%", "99%", "infinity")))
            and not any(
                map(
                    valid_memory,
                    (
                        "0",
                        "1024",
                        "1.5G",
                        "0.5G",
                        "08G",
                        "1K",
                        "1P",
                        "100%",
                        "050%",
                        "08%",
                        "0.25%",
                        "16GB",
                        "G",
                        "lots",
                        "99999999999T",
                    ),
                )
            ),
            "only the canonical memory forms are accepted",
        ),
        (
            all(map(valid_tasks, ("64", "8192", "infinity")))
            and not any(
                map(
                    valid_tasks,
                    (
                        "0",
                        "1",
                        "1.5",
                        "1e3",
                        "-5",
                        ".5%",
                        "\u0663",
                        "99999999999999999999",
                        "08192",
                        "0100",
                        "50%",
                        "100%",
                    ),
                )
            ),
            "and so is a task count",
        ),
        (
            which("probe-tool", path=os.pathsep.join((empty, bindir))) == probe
            and which("no-such-tool-xyz", path=bindir) is None,
            "PATH is searched in order, and a miss is None",
        ),
        (
            "--unit=claude-tool-nosession-47" in plan(tool, {}, "47", RUN, fake_which)[0],
            "a missing session id names no session the sweep would stop",
        ),
        (inner_argv == ["/usr/bin/bash", "-c", tool], "the inner stage runs the command verbatim"),
        (
            COMMAND_VAR not in inner_env and SHELL_VAR not in inner_env,
            "and does not leak the hand-off",
        ),
        (
            inner({"PATH": "/bin"})[0] is None,
            "an inner stage with no command refuses rather than runs",
        ),
        (
            manager_runtime(env, "darwin", fake_which, lambda p: True, uid=1000) is None,
            "a non-Linux host has no manager",
        ),
        (
            manager_runtime(env, "linux", fake_which, socket_in(RUN), uid=1000) == RUN,
            "a Linux session with a manager socket has one",
        ),
        (
            manager_runtime(wslg, "linux", fake_which, socket_in(RUN), uid=1000) == RUN,
            "a runtime directory lacking the socket falls back to the account's standard one",
        ),
        (
            manager_runtime({}, "linux", fake_which, socket_in(), uid=1000) is None,
            "and no socket anywhere is no manager",
        ),
        (
            wslg_extra.get("XDG_RUNTIME_DIR") == RUN
            and restored.get("XDG_RUNTIME_DIR") == "/mnt/wslg/runtime-dir"
            and RESTORE_VAR not in restored,
            "systemd-run is pointed at the manager, and the command gets the original directory back",
        ),
        (
            "XDG_RUNTIME_DIR" not in inner({"PATH": "/bin", **unset_extra})[1],
            "and an unset directory stays unset for the command",
        ),
        (
            RESTORE_VAR not in extra and "XDG_RUNTIME_DIR" not in extra,
            "a session already pointing at the manager carries no restore",
        ),
    ]
    shutil.rmtree(scratch)
    ok = True
    for passed, label in checks:
        ok = ok and passed
        print(f"  {'ok  ' if passed else 'FAIL'} {label}")
    print("SELFTEST PASS" if ok else "SELFTEST FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_selftest() if sys.argv[1:] == ["--selftest"] else main(sys.argv))
