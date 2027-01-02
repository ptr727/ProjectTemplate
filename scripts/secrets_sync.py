#!/usr/bin/env python3
"""Sync secret files between a home directory and 1Password through the `op` CLI.

A bucket is a named set of secret files owned by one project or host. Each bucket is one vault
named exactly `Secrets <bucket>`, and each file is one Document item in it. An item's title is the
file's POSIX path relative to the home directory. Its mode and its content time ride as the `mode`
and `mtime` text fields of a `sync` section on the item. They are never tags, since 1Password
lists every distinct tag account-wide. The content time is normally the file's mtime when pushed.
Staleness is judged by that time. A mode-only push keeps it, unless it names the file with
`--overwrite-newer`, which makes that content the newest.

Nothing is tracked locally. The live comparison between the vault and the home directory is the
only truth, so no state file can drift from either side. Consumers keep reading the flat files, and
nothing but this tool reads `op`.

Every `op` call goes through `run_op`, one at a time. The session reaches a child through its
environment and never through its argument list. Output never carries a secret, a full digest, or
any of `op`'s JSON. A digest is shown as eight hex characters of an HMAC keyed per run.

No official page states the `op` behaviors this relies on, so `selftest` measures them in a
scratch vault. On `op` 2.42.0 it measured the byte-exact document round-trip and the item list's
`updated_at` field. The `sync` fields' shape in `op item get` and an `op item edit` assignment
replacing a field rather than adding one are unmeasured against a live `op`. Sign-in is outside
`selftest`. The PowerShell signin form, a desktop-app sign-in, several accounts, and Windows stay
unmeasured. Each shape is read strictly, so a different one fails loudly rather than being guessed.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime
import hashlib
import hmac
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import typing
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path

import interrupt
import run_deadline

VAULT_PREFIX = "Secrets "
HOST_PREFIX = "host-"
BUCKET = re.compile(r"[a-z0-9-]+")
SYNC_SECTION = "sync"
MODE_FIELD = "mode"
CONTENT_FIELD = "mtime"
MODE_TEXT = re.compile(r"[0-7]{3,4}")
EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)
MICROSECOND = datetime.timedelta(microseconds=1)
SESSION_LINE = re.compile(
    r"""\s*(?:export\s+|\$env:)([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(["'])([^"'\r\n]+)\2\s*;?\s*"""
)
RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CONIN$",
        "CONOUT$",
        *(f"{d}{n}" for d in ("COM", "LPT") for n in (*"123456789", "\u00b9", "\u00b2", "\u00b3")),
    }
)
WINDOWS_FORBIDDEN = frozenset('\\:<>"|?*')
SECRETS_DIR = ".secrets"
BY_NAME = "so push it by name with --bucket"
TEMP_PREFIX = ".secrets-sync-"
HASH_SHOWN = 8
RUN_KEY = os.urandom(32)
STDERR_CAP = 2000
STOP_SECONDS = 10
IS_WINDOWS = sys.platform == "win32"
WRITERS = frozenset({"push", "pull", "archive", "selftest"})


class Parser(argparse.ArgumentParser):
    """An `ArgumentParser` whose usage errors exit 1, so 2 means only that the command did not run."""

    def error(self, message: str) -> typing.NoReturn:
        self.print_usage(sys.stderr)
        sys.stderr.write(f"refused: {self.prog}: {message}\n")
        raise SystemExit(1)


class Refusal(Exception):
    """A state the caller can act on, reported at exit 1."""


class Execution(Exception):
    """The command did not run to an answer, reported at exit 2."""


class Outcome(typing.NamedTuple):
    returncode: int
    stdout: bytes
    stderr: bytes


def run_op(
    argv: Sequence[str], env: Mapping[str, str], attached: bool, capture: bool = True
) -> Outcome:
    """Run one `op` command and return its exit status and both streams as bytes.

    Every call reaches `op` here, so the tests replace this one function with a fake.
    Output stays bytes, since a document body is a secret that must round-trip byte-exact.
    An attached call inherits the terminal's stdin and stderr, which is how `op signin` prompts.
    One that does not capture inherits stdout too, for a command whose prompts are its output.
    `run_deadline.stop` stops the child in `finally`, so an interrupt never leaves it running.
    It is killed if it outlasts SIGTERM, since the handler passes over any later signal.
    A signal held while the child started outranks a failure to start it.
    A call made while an interrupt already unwinds, such as the signout, raises no second one.
    """
    child: subprocess.Popen[bytes] | None = None
    try:
        try:
            with run_deadline.hold_signals():
                child = subprocess.Popen(
                    ["op", *argv],
                    stdin=None if attached else subprocess.DEVNULL,
                    stdout=subprocess.PIPE if capture else None,
                    stderr=None if attached else subprocess.PIPE,
                    env=dict(env),
                )
        except OSError as exc:
            raise Execution(f"could not run op: {exc.strerror or type(exc).__name__}") from exc
        out, err = child.communicate()
    finally:
        if child is not None:
            try:
                run_deadline.stop(child, STOP_SECONDS)
            finally:
                run_deadline.stop(child, STOP_SECONDS)
    return Outcome(child.returncode, out or b"", err or b"")


def note(line: str, stream: typing.TextIO | None = None) -> None:
    """Write one line to `stream`, stderr by default, where a dead pipe never raises.

    These lines also run as an interrupt unwinds, and the signal may have ended the reader of `2>&1 | tee log` too.
    A write raising there would replace the interrupt and skip the cleanup after it, such as the signout.
    """
    target = sys.stderr if stream is None else stream
    with contextlib.suppress(OSError):
        target.write(f"{line}\n")
    with contextlib.suppress(OSError):
        target.flush()


def report_stderr(err: bytes) -> None:
    """Print a failed call's stderr, capped, since an unbounded one buries the line that matters."""
    detail = err.decode("utf-8", errors="replace").strip()
    if not detail:
        return
    shown = detail[:STDERR_CAP]
    if len(detail) > STDERR_CAP:
        shown += f" ... {len(detail) - STDERR_CAP} more character(s) not shown"
    note(shown)


class Op:
    """The `op` calls one run makes, with its session and its dry-run switch.

    A dry run prints each write and sends none of it, on the same path every read takes.
    """

    def __init__(self, account: str | None, dry_run: bool) -> None:
        self.account = account
        self.dry_run = dry_run
        self.session: dict[str, str] = {}
        self.warned: set[tuple[str, str]] = set()

    def env(self) -> dict[str, str]:
        return {**os.environ, **self.session}

    def argv(self, args: Sequence[str]) -> list[str]:
        """`args` scoped to the named account, except the listing that counts the accounts."""
        if not self.account or list(args[:2]) == ["account", "list"]:
            return list(args)
        return [*args, "--account", self.account]

    def probe(self, args: Sequence[str]) -> Outcome:
        """One call whose failure is an answer rather than an error, such as `whoami`."""
        note(f"op {' '.join(args[:2])}")
        return run_op(self.argv(args), self.env(), attached=False)

    def call(self, args: Sequence[str], *, write: bool = False, detail: str = "") -> bytes:
        argv = self.argv(args)
        if write and self.dry_run:
            print(f"  would run: op {shlex.join(argv)}")
            return b""
        note(f"op {' '.join(args[:2])}{f' {detail}' if detail else ''}")
        result = run_op(argv, self.env(), attached=False)
        if result.returncode != 0:
            report_stderr(result.stderr)
            raise Execution(f"op {' '.join(args[:2])} failed rc={result.returncode}")
        return result.stdout

    def json(self, args: Sequence[str], detail: str = "") -> object:
        out = self.call(args, detail=detail)
        try:
            return json.loads(out.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise Execution(f"op {' '.join(args[:2])} returned output that is not JSON") from exc


def short(data: bytes | None) -> str:
    """A keyed digest prefix, comparable within one run and useless for guessing a short secret."""
    if data is None:
        return "-"
    return hmac.new(RUN_KEY, data, hashlib.sha256).hexdigest()[:HASH_SHOWN]


def stamp(moment: datetime.datetime | None) -> str:
    return "-" if moment is None else moment.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def stdin_is_tty() -> bool:
    return sys.stdin.isatty()


def home_dir() -> Path:
    return Path(os.path.abspath(Path.home()))


def ask(question: str) -> bool:
    sys.stdout.write(f"{question} [y/N] ")
    sys.stdout.flush()
    return sys.stdin.readline().strip().lower() in {"y", "yes"}


def refuse_root() -> None:
    if running_uid() == 0:
        raise Refusal(
            "this tool does not run as root, since it would write root-owned secret files"
        )


def parse_session(out: bytes) -> tuple[str, str] | None:
    """The one variable assignment `op signin` prints, in its POSIX or its PowerShell form.

    The variable's name is read rather than assumed, since `op` derives it from the account.
    None means no assignment, the output of a sign-in the desktop app holds instead.
    """
    try:
        text = out.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Execution("op signin printed output that is not UTF-8") from exc
    found = [m for line in text.splitlines() if (m := SESSION_LINE.fullmatch(line))]
    if not found:
        return None
    if len(found) > 1:
        raise Execution(
            f"op signin printed {len(found)} session assignment(s) where one was expected"
        )
    return found[0].group(1), found[0].group(3)


def count_accounts(data: object) -> int:
    """The number of configured accounts, from a JSON array whose row shape is an assumption."""
    if not isinstance(data, list):
        raise Execution("op account list returned JSON that is not an array")
    return len(data)


@contextlib.contextmanager
def session(op: Op) -> Iterator[None]:
    """Use the ambient session where `op whoami` accepts it, and otherwise sign in for this run.

    A session this run created is signed out in `finally`, which also runs on SIGINT and SIGTERM.
    An ambient session belongs to the caller and is left alone.
    """
    accounts = count_accounts(op.json(["account", "list", "--format", "json"]))
    if accounts == 0:
        if op.dry_run:
            raise Refusal(
                "no 1Password account is configured, and a dry run adds none, so run 'op account add' first"
            )
        accounts = bootstrap_account(op)
    if accounts > 1 and not op.account:
        raise Refusal(f"{accounts} 1Password accounts are configured, so name one with --account")
    if op.probe(["whoami"]).returncode == 0:
        yield
        return
    if not stdin_is_tty():
        raise Refusal("no 1Password session is active, and signing in needs a terminal on stdin")
    sys.stderr.write("op signin\n")
    signin = run_op(op.argv(["signin"]), op.env(), attached=True)
    if signin.returncode != 0:
        raise Execution(f"op signin failed rc={signin.returncode}")
    parsed = parse_session(signin.stdout)
    if parsed is None:
        if op.probe(["whoami"]).returncode != 0:
            raise Execution("op signin printed no session assignment, and op whoami still refuses")
        yield
        return
    op.session = {parsed[0]: parsed[1]}
    try:
        if op.probe(["whoami"]).returncode != 0:
            raise Execution("op whoami does not accept the session op signin printed")
        yield
    finally:
        signout(op)


def signout(op: Op) -> None:
    """Sign out a session this run created, reporting a failure rather than hiding it."""
    note("op signout")
    result = run_op(op.argv(["signout"]), op.env(), attached=False)
    if result.returncode != 0:
        report_stderr(result.stderr)
        note(
            f"warning: op signout failed rc={result.returncode}, so the session stays valid until it idles out"
        )


def bootstrap_account(op: Op) -> int:
    """Run `op account add` on the terminal, then count the accounts again.

    `op` prints its own prompts, so nothing here names the account it adds.
    """
    if not stdin_is_tty():
        raise Refusal("no 1Password account is configured, so add one with 'op account add' first")
    sys.stderr.write("op account add\n")
    sys.stderr.flush()
    added = run_op(["account", "add"], op.env(), attached=True, capture=False)
    if added.returncode != 0:
        raise Execution(f"op account add failed rc={added.returncode}")
    accounts = count_accounts(op.json(["account", "list", "--format", "json"]))
    if accounts == 0:
        raise Execution("op account add exited 0, yet no account is listed")
    return accounts


def recheck(op: Op) -> None:
    """Confirm the session outlived the prompt, since `op` ends one after 30 idle minutes."""
    if op.probe(["whoami"]).returncode != 0:
        raise Refusal("the 1Password session ended during the prompt, so nothing was written")


def confirm(op: Op, yes: bool, question: str) -> None:
    if yes:
        return
    if not ask(question):
        raise Refusal("not confirmed, so nothing was written")
    recheck(op)


def vault_name(bucket: str) -> str:
    return f"{VAULT_PREFIX}{bucket}"


def validate_title(title: str) -> str:
    """Refuse a title that is not a safe relative path on every platform alike.

    A title becomes a path under the home directory, so a title one platform reads differently
    from another can land a secret somewhere nobody chose.
    """
    if not title:
        raise Refusal("an item title is empty")
    if any(ord(c) < 32 or ord(c) == 127 for c in title):
        raise Refusal(f"item title {title!r} carries a control character")
    if title.startswith("/"):
        raise Refusal(f"item title {title!r} is an absolute path")
    if any(c in WINDOWS_FORBIDDEN for c in title):
        raise Refusal(f"item title {title!r} carries a character Windows forbids in a name")
    for part in title.split("/"):
        if part in {"", ".", ".."}:
            raise Refusal(f"item title {title!r} has an empty, '.', or '..' component")
        if part.endswith((".", " ")):
            raise Refusal(f"item title {title!r} has a component ending in a dot or a space")
        if part.split(".")[0].rstrip(" ").upper() in RESERVED:
            raise Refusal(f"item title {title!r} has a component Windows reserves")
    return title


def local_path(home: Path, title: str) -> Path:
    return home.joinpath(*title.split("/"))


def title_for(home: Path, raw: str) -> str:
    """The title for a path under the home directory, spelled as the directory spells it.

    A case-insensitive file system finds a file under a miscased path, so the title would carry
    that case. A case-sensitive host then writes it where no consumer reads.
    """
    absolute = Path(os.path.abspath(raw))
    try:
        relative = absolute.relative_to(home)
    except ValueError as exc:
        raise Refusal(f"{raw} is not under the home directory {home}") from exc
    current = home
    for part in relative.parts:
        try:
            names = os.listdir(current) if current.is_dir() else []
        except OSError as exc:
            raise Refusal(
                f"{current} cannot be listed: {exc.strerror or type(exc).__name__}"
            ) from exc
        if part not in names and any(n.casefold() == part.casefold() for n in names):
            raise Refusal(f"{raw} differs in case from the name under {current}")
        current = current / part
    return validate_title(relative.as_posix())


def is_link(path: Path) -> bool:
    """A symbolic link, or on Windows a directory junction, which `is_symlink` reads as False.

    Python 3.12 raises where a parent denies search, so that case is refused by name.
    """
    try:
        return path.is_symlink() or path.is_junction()
    except OSError as exc:
        raise Refusal(f"{path} cannot be inspected: {exc.strerror or type(exc).__name__}") from exc


def first_link(home: Path, title: str) -> Path | None:
    """The first link on a title's path below the home directory, or None where it has none."""
    current = home
    for part in title.split("/"):
        current = current / part
        if is_link(current):
            return current
    return None


def refuse_symlinks(home: Path, title: str) -> None:
    """Refuse a title whose path below the home directory passes through a link."""
    link = first_link(home, title)
    if link is not None:
        raise Refusal(
            f"{title}: {link} is a symbolic link, which this tool never reads or writes through"
        )


@dataclasses.dataclass(frozen=True)
class Vault:
    id: str
    name: str


@dataclasses.dataclass(frozen=True)
class Item:
    """One Document item, as its vault's listing shows it.

    `sync` holds the label and value of each field in its `sync` section, in order. It is None
    until `detailed` reads them, since the listing carries no fields.
    """

    id: str
    title: str
    updated: datetime.datetime
    sync: tuple[tuple[str, str], ...] | None = None


@dataclasses.dataclass(frozen=True)
class Local:
    data: bytes | None
    mode: int | None
    mtime: datetime.datetime | None
    gid: int | None = None
    uid: int | None = None


def rows(data: object, what: str, fields: Sequence[str]) -> list[dict[str, object]]:
    """`data` as a list of objects each carrying a string in every one of `fields`."""
    if not isinstance(data, list):
        raise Execution(f"{what} returned JSON that is not an array")
    out: list[dict[str, object]] = []
    for row in data:
        if not isinstance(row, dict) or not all(isinstance(row.get(f), str) for f in fields):
            raise Execution(f"{what} returned a row without string fields {', '.join(fields)}")
        out.append(row)
    return out


def list_vaults(op: Op) -> list[Vault]:
    data = op.json(["vault", "list", "--format", "json"])
    return [
        Vault(str(r["id"]), str(r["name"])) for r in rows(data, "op vault list", ("id", "name"))
    ]


def bucket_of(name: str) -> str | None:
    """The bucket a vault name holds, or None where it is not `Secrets ` and a bucket name."""
    bucket = name[len(VAULT_PREFIX) :]
    return bucket if name.startswith(VAULT_PREFIX) and BUCKET.fullmatch(bucket) else None


def is_host(bucket: str) -> bool:
    """Whether the bucket is host-scoped, so its titles may repeat in another host bucket.

    The bare prefix `host-` names no host, so it is a shared bucket.
    """
    return bucket.startswith(HOST_PREFIX) and len(bucket) > len(HOST_PREFIX)


def find_vault(vaults: Sequence[Vault], bucket: str) -> Vault | None:
    """The vault named exactly for `bucket`, refusing where more than one carries the name."""
    name = vault_name(bucket)
    hits = [v for v in vaults if v.name == name]
    if len(hits) > 1:
        raise Refusal(
            f"{len(hits)} vaults are named {name!r}, so which one holds the bucket is ambiguous"
        )
    return hits[0] if hits else None


def parse_item(row: dict[str, object]) -> Item:
    """One item list row, its `updated_at` field as `selftest` measured it on 2.42.0."""
    updated = row.get("updated_at")
    if not isinstance(updated, str):
        raise Execution("op item list returned a row with no 'updated_at' string, so run selftest")
    try:
        moment = datetime.datetime.fromisoformat(updated)
    except ValueError as exc:
        raise Execution("op item list returned an 'updated_at' that is not ISO 8601") from exc
    if moment.tzinfo is None:
        raise Execution("op item list returned an 'updated_at' with no time zone")
    return Item(str(row["id"]), str(row["title"]), moment)


def list_items(op: Op, vault: Vault) -> list[dict[str, object]]:
    """The vault's Document item rows, each carrying a string id and title."""
    data = op.json(
        ["item", "list", "--vault", vault.id, "--categories", "Document", "--format", "json"],
        detail=vault.name,
    )
    return rows(data, "op item list", ("id", "title"))


def members(op: Op, vault: Vault) -> dict[str, Item]:
    """The vault's Document items by title, refusing an unsafe, duplicated, or case-colliding title."""
    items: dict[str, Item] = {}
    folded: dict[str, str] = {}
    for row in list_items(op, vault):
        item = parse_item(row)
        validate_title(item.title)
        if item.title in items:
            raise Refusal(f"{vault.name} holds more than one item titled {item.title!r}")
        other = folded.setdefault(item.title.casefold(), item.title)
        if other != item.title:
            raise Refusal(
                f"{vault.name} holds {other!r} and {item.title!r}, which collide case-insensitively"
            )
        items[item.title] = item
    return items


def sync_fields(data: object) -> tuple[tuple[str, str], ...]:
    """The label and value of each field in the `sync` section of one item's `op item get` JSON.

    A field is matched by its section's label, since `op` generates the section's id. The label is
    read from the field's own `section` object, or else through the item's `sections` array by
    that object's id. A field outside any section, such as a Document's notes, is passed over.
    This shape is unmeasured against a live `op`, so it is read strictly and a different one fails
    loudly.
    """
    if not isinstance(data, dict):
        raise Execution("op item get returned JSON that is not an object")
    fields = data.get("fields", [])
    if not isinstance(fields, list):
        raise Execution("op item get returned a 'fields' value that is not an array")
    sections = data.get("sections", [])
    if not isinstance(sections, list) or not all(isinstance(s, dict) for s in sections):
        raise Execution("op item get returned a 'sections' value that is not an array of objects")
    named = {s.get("id"): s.get("label") for s in sections}
    found: list[tuple[str, str]] = []
    for field in fields:
        if not isinstance(field, dict):
            raise Execution("op item get returned a field that is not an object")
        section = field.get("section")
        if section is None:
            continue
        if not isinstance(section, dict):
            raise Execution("op item get returned a field whose 'section' is not an object")
        if section.get("label", named.get(section.get("id"))) != SYNC_SECTION:
            continue
        label, value = field.get("label"), field.get("value", "")
        if not isinstance(label, str) or not isinstance(value, str):
            raise Execution("op item get returned a sync field without a string label and value")
        found.append((label, value))
    return tuple(found)


def item_get_args(vault: Vault, item: Item) -> list[str]:
    """The `op item get` call that reads one item's fields, shared with `selftest`."""
    return ["item", "get", item.id, "--vault", vault.id, "--format", "json"]


def detailed(op: Op, vault: Vault, item: Item) -> Item:
    """`item` with its `sync` fields read by `op item get`, which the listing does not carry.

    A malformed or repeated content-time field warns once per item per run.
    """
    data = op.json(item_get_args(vault, item), detail=item.title)
    found = dataclasses.replace(item, sync=sync_fields(data))
    if malformed_content_field(found) and (vault.id, item.title) not in op.warned:
        op.warned.add((vault.id, item.title))
        sys.stderr.write(
            f"warning: {item.title} carries a malformed or repeated {SYNC_SECTION}.{CONTENT_FIELD}"
            " field, so its update time stands in until its next push rewrites the field\n"
        )
    return found


def sync_values(item: Item, label: str) -> list[str]:
    """The values of the item's `sync` fields labeled `label`, which `detailed` must have read."""
    assert item.sync is not None, f"{item.title} was not read with op item get"
    return [value for name, value in item.sync if name == label]


def mode_of(item: Item) -> int:
    """The mode the item's one `sync.mode` field carries, refusing a missing or malformed field."""
    values = sync_values(item, MODE_FIELD)
    if len(values) != 1:
        raise Refusal(
            f"{item.title} carries {len(values)} {SYNC_SECTION}.{MODE_FIELD} field(s)"
            " where exactly one is required"
        )
    value = int(values[0], 8) if MODE_TEXT.fullmatch(values[0]) else -1
    if not 0 <= value <= 0o777:
        raise Refusal(
            f"{item.title} carries the malformed {SYNC_SECTION}.{MODE_FIELD} field {values[0]!r}"
        )
    return value


def mode_or_none(item: Item) -> int | None:
    try:
        return mode_of(item)
    except Refusal:
        return None


def mode_text(mode: int) -> str:
    return f"{mode:04o}"


def content_text(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def field_content_time(item: Item) -> datetime.datetime | None:
    """The moment the item's one well-formed `sync.mtime` field carries, or None."""
    values = sync_values(item, CONTENT_FIELD)
    if len(values) != 1:
        return None
    try:
        moment = datetime.datetime.fromisoformat(values[0])
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def malformed_content_field(item: Item) -> bool:
    return bool(sync_values(item, CONTENT_FIELD)) and field_content_time(item) is None


def content_time(item: Item) -> datetime.datetime:
    """The time the item's content counts as written, from its one `sync.mtime` field.

    A create sets the field from the file's mtime. An update does too where that mtime is strictly
    newer than the content time it replaces, and takes `forced_time` otherwise. A fields-only
    write keeps the field, so a mode-only write moves only `updated_at`. The exception is such a
    write for a file named with `--overwrite-newer`, which takes `forced_time` too. An item
    carrying no such field reads as its `updated_at`, and its next update or fields-only write
    sets the field. One whose field is malformed or repeated reads the same way, with a warning
    from `detailed`. A push rewrites its fields even where nothing else differs.
    """
    return field_content_time(item) or item.updated


def forced_time(replaced: datetime.datetime) -> datetime.datetime:
    """A content time every other host reads as newer than the content it replaces."""
    return max(datetime.datetime.now(datetime.UTC), replaced + MICROSECOND)


def sync_assignments(mode: int, content: datetime.datetime) -> list[str]:
    """The `op item edit` assignments that set the item's two `sync` text fields."""
    return [
        f"{SYNC_SECTION}.{MODE_FIELD}[text]={mode_text(mode)}",
        f"{SYNC_SECTION}.{CONTENT_FIELD}[text]={content_text(content)}",
    ]


def item_edit_args(vault: Vault, item_id: str, mode: int, content: datetime.datetime) -> list[str]:
    """The `op item edit` call that sets one item's `sync` fields, shared with `selftest`."""
    return ["item", "edit", item_id, "--vault", vault.id, *sync_assignments(mode, content)]


def carries(item: Item, mode: int, content: datetime.datetime) -> list[str]:
    """Each way the item's `sync` fields differ from exactly one of each written value."""
    wrong: list[str] = []
    for label, want in ((MODE_FIELD, mode_text(mode)), (CONTENT_FIELD, content_text(content))):
        values = sync_values(item, label)
        if values != [want]:
            wrong.append(f"{SYNC_SECTION}.{label} reads {values}, not [{want!r}]")
    return wrong


def running_uid() -> int | None:
    geteuid: Callable[[], int] | None = getattr(os, "geteuid", None)
    return None if geteuid is None else geteuid()


def from_ns(ns: int) -> datetime.datetime:
    """A file time in nanoseconds as an aware UTC moment, exact to the microsecond."""
    return EPOCH + datetime.timedelta(microseconds=ns // 1000)


def to_ns(moment: datetime.datetime) -> int:
    return (moment - EPOCH) // MICROSECOND * 1000


def download(op: Op, vault: Vault, item: Item) -> bytes:
    return op.call(["document", "get", item.id, "--vault", vault.id], detail=item.title)


def read_local(path: Path) -> Local:
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            raise Refusal(f"{path} is not a regular file")
        data = path.read_bytes()
    except FileNotFoundError:
        return Local(None, None, None)
    except OSError as exc:
        raise Refusal(f"{path} cannot be read: {exc.strerror or type(exc).__name__}") from exc
    return Local(
        data,
        stat.S_IMODE(st.st_mode),
        from_ns(st.st_mtime_ns),
        None if IS_WINDOWS else st.st_gid,
        None if IS_WINDOWS else st.st_uid,
    )


def selected(
    op: Op, vaults: Sequence[Vault], buckets: Sequence[str]
) -> list[tuple[Vault, dict[str, Item]]]:
    """Each named bucket's vault and items, refusing an absent vault or a title two buckets share.

    A title two host buckets hold is not shared, since a host-scoped file repeats on every host.
    """
    chosen: list[tuple[Vault, dict[str, Item]]] = []
    owner: dict[str, str] = {}
    host_owner: dict[str, str] = {}
    for bucket in dict.fromkeys(buckets):
        vault = find_vault(vaults, bucket)
        if vault is None:
            raise Refusal(f"no vault is named {vault_name(bucket)!r}")
        items = members(op, vault)
        for title in items:
            key = title.casefold()
            rivals = [owner] if is_host(bucket) else [owner, host_owner]
            for table in rivals:
                held = table.get(key)
                if held is not None:
                    raise Refusal(f"{title} is held by both {held} and {vault.name}")
            (host_owner if is_host(bucket) else owner)[key] = vault.name
        chosen.append((vault, items))
    return chosen


def refuse_two_host_buckets(buckets: Sequence[str]) -> None:
    """Refuse a pull naming two host buckets, since one host restores one host's files."""
    hosts = [b for b in dict.fromkeys(buckets) if is_host(b)]
    if len(hosts) > 1:
        raise Refusal(
            f"{vault_name(hosts[0])} and {vault_name(hosts[1])} are both host buckets,"
            " so pull one host bucket per run"
        )


def secrets_files(home: Path) -> list[str]:
    """Titles of the regular files under the home's `.secrets` directory, read by name only.

    The list is informational, so an entry that cannot be read is left out rather than failing.
    """
    root = home / SECRETS_DIR
    try:
        if is_link(root) or not root.is_dir():
            return []
    except Refusal:
        return []
    found: list[str] = []
    for directory, _dirs, files in os.walk(root, followlinks=False):
        for name in files:
            path = Path(directory) / name
            with contextlib.suppress(OSError):
                if stat.S_ISREG(os.lstat(path).st_mode):
                    found.append(path.relative_to(home).as_posix())
    return sorted(found)


def compare(local: Local, remote: bytes, mode: int | None) -> str:
    if local.data is None:
        return "only-remote"
    if local.data != remote:
        return "differs"
    if mode is not None and local.mode != mode:
        return "mode-differs"
    return "same"


def inspect(
    op: Op, home: Path, vault: Vault, title: str, item: Item
) -> tuple[Local, bytes, int | None, str]:
    """One item's local and remote copies and their state, as `status` and `pull` both judge it.

    `item` comes from `detailed`, since off Windows its mode field decides the state.
    """
    mode = None if IS_WINDOWS else mode_of(item)
    refuse_symlinks(home, title)
    local = read_local(local_path(home, title))
    remote = download(op, vault, item)
    return local, remote, mode, compare(local, remote, mode)


def push_command(op: Op, args: Sequence[str]) -> str:
    """A `push` command line for the user to run, scoped to the account this run was given."""
    account = ["--account", op.account] if op.account else []
    return shlex.join(["python3", "scripts/secrets_sync.py", "push", *account, *args])


def cmd_status(a: argparse.Namespace, op: Op) -> int:
    home = home_dir()
    vaults = list_vaults(op)
    if a.bucket:
        for vault, items in selected(op, vaults, a.bucket):
            print(f"{vault.name}:")
            for title, item in sorted(items.items()):
                local, remote, _, state = inspect(op, home, vault, title, detailed(op, vault, item))
                print(f"  {state:<12} {title}  remote {short(remote)}  local {short(local.data)}")
        return 0
    held: set[str] = set()
    for name in sorted({v.name for v in vaults if v.name.startswith(VAULT_PREFIX)}):
        bucket = bucket_of(name)
        found = find_vault(vaults, bucket) if bucket is not None else None
        if found is None:
            print(f"{name}: not a bucket name, skipped")
            continue
        items = members(op, found)
        print(f"{found.name}:")
        for title in sorted(items):
            if first_link(home, title) is not None:
                there = "link"
            else:
                there = "present" if os.path.lexists(local_path(home, title)) else "absent"
            print(f"  {there:<8} {title}")
            held.add(title)
    unheld = [t for t in secrets_files(home) if t not in held]
    if unheld:
        print(f"Files under ~/{SECRETS_DIR} that no bucket holds (informational):")
        for title in unheld:
            print(f"  {title}")
    print(f"{len(unheld)} file(s) found under ~/{SECRETS_DIR} with no backup.")
    if unheld:
        mode = ["--mode", "0600"] if IS_WINDOWS else []
        print(f"To back them up, run: {push_command(op, mode)}")
    return 0


@dataclasses.dataclass(frozen=True)
class Plan:
    action: str
    title: str
    path: Path
    local: Local
    item: Item | None
    mode: int | None
    remote: bytes | None = None
    content: datetime.datetime | None = None


def push_mode(local: Local, item: Item | None, override: int | None) -> int:
    """The mode a pushed item's `sync.mode` field carries.

    An existing item's field is read first, so a missing or malformed one refuses unless --mode
    replaces it. On Windows `st_mode` carries no POSIX permission, so the field is never derived
    there.
    """
    if override is not None:
        return override
    try:
        current = mode_of(item) if item is not None else None
    except Refusal as exc:
        raise Refusal(f"{exc}, so push that file by name with --mode to replace it") from exc
    if not IS_WINDOWS:
        assert local.mode is not None
        return local.mode & 0o777
    if current is not None:
        return current
    raise Refusal(
        "on Windows a new item needs --mode, since no POSIX mode can be read from the file"
    )


def warn_carriage_return(title: str, data: bytes) -> None:
    if b"\r" not in data or b"\0" in data:
        return
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return
    sys.stderr.write(
        f"warning: {title} is text carrying a carriage return, which a consumer may read as part of the value\n"
    )


def plan_line(plan: Plan, was: int | None) -> str:
    """One plan line, its mode shown as `was->now` where the write changes it."""
    remote = stamp(content_time(plan.item)) if plan.item else "-"
    mode = "-" if plan.mode is None else f"{plan.mode:04o}"
    if was is not None and plan.mode is not None and was != plan.mode:
        mode = f"{was:04o}->{mode}"
    return (
        f"  {plan.action:<9} {plan.title}  local {stamp(plan.local.mtime)}  remote {remote}"
        f"  sha {short(plan.local.data)}  mode {mode}"
    )


def push_plans(
    a: argparse.Namespace, op: Op, home: Path, vault: Vault | None, items: dict[str, Item]
) -> list[Plan]:
    override = int(a.mode, 8) if a.mode is not None else None
    if override is not None and not a.paths:
        raise Refusal(
            "--mode sets the mode field of each file named, so name the files it applies to"
        )
    if a.paths:
        titles = [title_for(home, p) for p in a.paths]
        if len({t.casefold() for t in titles}) != len(titles):
            raise Refusal("two paths name one title, or titles that differ only in case")
        for title in titles:
            for existing in items:
                if existing != title and existing.casefold() == title.casefold():
                    raise Refusal(f"{title} collides case-insensitively with the item {existing!r}")
    elif vault is None:
        raise Refusal(f"no vault is named {vault_name(a.bucket)!r}, so name the files to push")
    else:
        titles = sorted(items)
    plans: list[Plan] = []
    for title in titles:
        refuse_symlinks(home, title)
        path = local_path(home, title)
        local = read_local(path)
        if local.data is None:
            if a.paths:
                raise Refusal(f"{title} does not exist under {home}")
            print(f"  skip      {title}  absent locally")
            continue
        if not local.data and not a.allow_empty:
            raise Refusal(f"{title} is empty, so pass --allow-empty to push it")
        warn_carriage_return(title, local.data)
        item = items.get(title)
        if item is not None and vault is not None:
            item = detailed(op, vault, item)
        mode = push_mode(local, item, override)
        assert local.mtime is not None
        if item is None or vault is None:
            plans.append(Plan("create", title, path, local, None, mode, content=local.mtime))
            continue
        remote = download(op, vault, item)
        if remote == local.data:
            forced: bool = bool(a.paths) and a.overwrite_newer
            if mode_or_none(item) == mode and not malformed_content_field(item) and not forced:
                print(f"  same      {title}")
            else:
                kept = forced_time(content_time(item)) if forced else content_time(item)
                plans.append(Plan("fields", title, path, local, item, mode, remote, kept))
            continue
        written = content_time(item)
        content = local.mtime if local.mtime > written else forced_time(written)
        if written > local.mtime and not a.overwrite_newer:
            if a.paths:
                raise Refusal(
                    f"{title}: remote {stamp(written)} is newer than local {stamp(local.mtime)},"
                    " so pass --overwrite-newer to replace it"
                )
            print(
                f"  skip      {title}  remote {stamp(written)} is newer than local {stamp(local.mtime)},"
                " so pass --overwrite-newer to replace it"
            )
            continue
        plans.append(Plan("update", title, path, local, item, mode, remote, content))
    return plans


def held_elsewhere(op: Op, vaults: Sequence[Vault], name: str) -> dict[str, str]:
    """Each title another bucket's vault holds, folded for case, mapped to that vault's name.

    A host bucket skips the other host buckets, since a host-scoped file repeats on every host.

    Titles are read as listed, without `members`' checks, so a fault inside an unrelated bucket
    never blocks a push to this one. A pull or status of that bucket still refuses it.
    """
    held: dict[str, str] = {}
    own = bucket_of(name)
    for other in vaults:
        theirs = bucket_of(other.name)
        if other.name == name or theirs is None:
            continue
        if own is not None and is_host(own) and is_host(theirs):
            continue
        for row in list_items(op, other):
            held.setdefault(str(row["title"]).casefold(), other.name)
    return held


def refuse_held_elsewhere(op: Op, vaults: Sequence[Vault], name: str, plans: list[Plan]) -> None:
    """Refuse a create whose title another bucket holds, since two copies of one file drift apart."""
    creates = [p for p in plans if p.action == "create"]
    if not creates:
        return
    held = held_elsewhere(op, vaults, name)
    for plan in creates:
        other = held.get(plan.title.casefold())
        if other is not None:
            raise Refusal(
                f"{plan.title} is already held by {other}, so archive it there before pushing it to {name}"
            )


def create_vault(op: Op, bucket: str) -> Vault:
    """Create the bucket's vault, re-listing after a failure since the create may have landed."""
    name = vault_name(bucket)
    try:
        op.call(["vault", "create", name], write=True, detail="")
    except Execution:
        if not landed(lambda: find_vault(list_vaults(op), bucket) is not None):
            raise
        sys.stderr.write(
            f"op vault create reported a failure, yet {name} is listed, so it is used as created\n"
        )
    if op.dry_run:
        return Vault("<new vault>", name)
    vault = find_vault(list_vaults(op), bucket)
    if vault is None:
        raise Execution(f"{name} is not listed after op vault create")
    return vault


def verify(op: Op, vault: Vault, plan: Plan, expected_id: str | None) -> None:
    """Read the item back and compare its id, its `sync` fields, and its bytes with the plan."""
    item = listed(op, vault, plan.title, "the write")
    if expected_id is not None and item.id != expected_id:
        raise Execution(f"{plan.title} is listed as a different item after an in-place edit")
    assert plan.mode is not None and plan.content is not None
    wrong = carries(detailed(op, vault, item), plan.mode, plan.content)
    if wrong:
        raise Execution(f"{plan.title} after the write: {'; '.join(wrong)}")
    data = download(op, vault, item)
    if data != plan.local.data:
        raise Execution(
            f"{plan.title} reads back as {short(data)} where the plan read {short(plan.local.data)}, so check the file and the item"
        )


def refuse_changed_locally(plan: Plan) -> None:
    """Refuse a write whose local file changed after the plan read it."""
    if read_local(plan.path) != plan.local:
        raise Refusal(
            f"{plan.title} changed locally after the plan was printed, so it was not written"
        )


def refuse_changed(op: Op, vault: Vault, title: str, item: Item | None) -> None:
    """Refuse a write whose target another host changed, archived, or created after the plan."""
    if op.dry_run:
        return
    now = {t.casefold(): i for t, i in members(op, vault).items()}.get(title.casefold())
    seen = None if item is None else (item.id, item.updated)
    if (None if now is None else (now.id, now.updated)) != seen:
        raise Refusal(f"{title} changed remotely after the plan was printed, so it was not written")


def landed(check: typing.Callable[[], bool]) -> bool:
    """Whether a write that reported a failure landed, read back by `check`.

    A read-back whose `op` call fails too answers no, so the caller re-raises the write's own
    error. A read-back that answers with a refusal raises it, since that state is the news.
    """
    try:
        return check()
    except Execution:
        return False


def write_fields(op: Op, vault: Vault, item_id: str, plan: Plan) -> None:
    """Set the item's `sync` fields, reading them back where `op item edit` reports a failure.

    No `--tags` is sent, so a push never writes the item's tags.
    """
    assert plan.mode is not None and plan.content is not None
    mode, content = plan.mode, plan.content

    def written() -> bool:
        item = members(op, vault).get(plan.title)
        return item is not None and not carries(detailed(op, vault, item), mode, content)

    try:
        op.call(item_edit_args(vault, item_id, mode, content), write=True, detail=plan.title)
    except Execution:
        if not landed(written):
            raise
        sys.stderr.write(
            f"op item edit reported a failure, yet {plan.title} carries its {SYNC_SECTION} fields,"
            " so it is verified\n"
        )


def push_one(op: Op, vault: Vault, plan: Plan, fresh: bool) -> None:
    """Write one plan, re-checking its target first unless this push just created the vault.

    `op document create` sets no field, so a create writes the document and then its fields.
    """
    if not fresh:
        refuse_changed(op, vault, plan.title, plan.item)
    if not op.dry_run:
        refuse_changed_locally(plan)
    if plan.action == "create":
        args = ["document", "create", str(plan.path), "--vault", vault.id, "--title", plan.title]
        try:
            try:
                op.call(args, write=True, detail=plan.title)
            except Execution:
                if not landed(lambda: plan.title in members(op, vault)):
                    raise
                sys.stderr.write(
                    f"op document create reported a failure, yet {plan.title} is listed, so it is verified\n"
                )
            created = "<new item>" if op.dry_run else listed(op, vault, plan.title, "the write").id
            write_fields(op, vault, created, plan)
        except BaseException:
            bucket = vault.name.removeprefix(VAULT_PREFIX)
            assert plan.mode is not None
            again = ["--bucket", bucket, "--mode", mode_text(plan.mode)]
            empty = [] if plan.local.data else ["--allow-empty"]
            note(
                f"warning: {plan.title} may be in {vault.name} without its {SYNC_SECTION} fields,"
                f" so once op answers, run: {push_command(op, [*again, *empty, str(plan.path)])}"
            )
            raise
        if not op.dry_run:
            verify(op, vault, plan, None)
        return
    assert plan.item is not None
    try:
        if plan.action == "update":
            op.call(
                ["document", "edit", plan.item.id, str(plan.path), "--vault", vault.id],
                write=True,
                detail=plan.title,
            )
        write_fields(op, vault, plan.item.id, plan)
    except BaseException:
        if plan.action == "update":
            note(
                f"warning: {plan.title} may hold its new content without its new {SYNC_SECTION}"
                " fields, so once op answers, push it again by name with --overwrite-newer"
            )
        raise
    if not op.dry_run:
        verify(op, vault, plan, plan.item.id)


def every_bucket(op: Op, vaults: Sequence[Vault]) -> list[tuple[Vault, dict[str, Item]]]:
    """Every bucket's vault and items, in name order."""
    found: list[tuple[Vault, dict[str, Item]]] = []
    for bucket in sorted({b for v in vaults if (b := bucket_of(v.name)) is not None}):
        vault = find_vault(vaults, bucket)
        assert vault is not None
        found.append((vault, members(op, vault)))
    return found


def name_prefix(title: str) -> str | None:
    """The file name's part before its first `_`, folded for case, or None without one."""
    prefix, separator, _ = title.rpartition("/")[2].partition("_")
    return prefix.casefold() if prefix and separator else None


def bucket_for(title: str, buckets: Sequence[tuple[Vault, dict[str, Item]]]) -> Vault:
    """The one bucket whose files share a new file's name prefix, refusing any doubtful match.

    At least two files in the new file's own directory must carry the prefix, since one name shows
    nothing shared. A file with the prefix in any second bucket, in any directory, is a rival. A
    host bucket is never the answer, since a name does not say which host a file belongs to.
    """
    for vault, items in buckets:
        for existing in items:
            if existing.casefold() == title.casefold():
                raise Refusal(f"{title}: {vault.name} already holds {existing!r}")
    prefix = name_prefix(title)
    if prefix is None:
        raise Refusal(f"{title}: its name has no prefix ending in '_', {BY_NAME}")
    holders = [
        (vault, alike)
        for vault, items in buckets
        if (alike := [t for t in items if name_prefix(t) == prefix])
    ]
    if not holders:
        raise Refusal(f"{title}: no bucket holds a file with the prefix {prefix!r}, {BY_NAME}")
    if len(holders) > 1:
        names = ", ".join(vault.name for vault, _ in holders)
        raise Refusal(
            f"{title}: more than one bucket holds the prefix {prefix!r} ({names}), {BY_NAME}"
        )
    vault, alike = holders[0]
    bucket = bucket_of(vault.name)
    if bucket is not None and is_host(bucket):
        raise Refusal(
            f"{title}: only {vault.name} holds the prefix {prefix!r}, and a host bucket is never"
            f" chosen by prefix, {BY_NAME}"
        )
    directory = title.rpartition("/")[0]
    if sum(t.rpartition("/")[0] == directory for t in alike) < 2:
        raise Refusal(
            f"{title}: {vault.name} holds fewer than two files with the prefix {prefix!r}"
            f" in {directory}, {BY_NAME}"
        )
    return vault


def write_plans(op: Op, writes: Sequence[tuple[Vault, Plan]], fresh: bool) -> None:
    """Write each plan to its vault, in order."""
    for index, (vault, plan) in enumerate(writes, 1):
        sys.stderr.write(f"[{index}/{len(writes)}] {plan.action} {plan.title}\n")
        push_one(op, vault, plan, fresh)
    if not op.dry_run:
        print(f"Pushed and read back {len(writes)} item(s).")


def push_new(a: argparse.Namespace, op: Op) -> int:
    """Push each file under `.secrets` that no bucket holds to the bucket its name prefix picks.

    A file with no clear bucket, or one that cannot be pushed, is listed and left alone.
    """
    home = home_dir()
    override = int(a.mode, 8) if a.mode is not None else None
    buckets = every_bucket(op, list_vaults(op))
    held = {title for _, items in buckets for title in items}
    writes: list[tuple[Vault, Plan]] = []
    left: list[str] = []
    new = [t for t in secrets_files(home) if t not in held]
    folded = [t.casefold() for t in new]
    for title in new:
        path = local_path(home, title)
        try:
            vault = bucket_for(validate_title(title), buckets)
            if folded.count(title.casefold()) > 1:
                raise Refusal(f"{title}: another new file's name differs from it only in case")
            refuse_symlinks(home, title)
            local = read_local(path)
            if local.data is None:
                raise Refusal(f"{title}: it no longer exists")
            if not local.data and not a.allow_empty:
                raise Refusal(f"{title}: it is empty, so pass --allow-empty to push it")
        except Refusal as exc:
            left.append(str(exc))
            continue
        warn_carriage_return(title, local.data)
        mode = push_mode(local, None, override)
        writes.append((vault, Plan("create", title, path, local, None, mode, content=local.mtime)))
    if left:
        print("Left alone:")
        for reason in left:
            print(f"  {reason}")
    if not writes:
        print("Nothing to push.")
        return 0
    targets = [vault for vault, _ in buckets if any(vault == v for v, _ in writes)]
    for target in targets:
        print(f"Plan for {target.name}, chosen by name prefix:")
        for vault, plan in writes:
            if vault == target:
                print(plan_line(plan, None))
    if not op.dry_run:
        names = ", ".join(target.name for target in targets)
        confirm(op, a.yes, f"Push {len(writes)} new file(s) to {names}?")
        if not a.yes:
            now = every_bucket(op, list_vaults(op))
            for vault, plan in writes:
                if bucket_for(plan.title, now) != vault:
                    raise Refusal(f"{plan.title}: its bucket changed after the plan was printed")
    write_plans(op, writes, False)
    return 0


def cmd_push(a: argparse.Namespace, op: Op) -> int:
    if a.bucket is None:
        return push_new(a, op)
    home = home_dir()
    vaults = list_vaults(op)
    vault = find_vault(vaults, a.bucket)
    items = members(op, vault) if vault else {}
    plans = push_plans(a, op, home, vault, items)
    if not plans:
        print("Nothing to push.")
        return 0
    name = vault_name(a.bucket)
    refuse_held_elsewhere(op, vaults, name, plans)
    print(f"Plan for {name}{'' if vault else ', a vault this push creates'}:")
    for plan in plans:
        print(plan_line(plan, mode_or_none(plan.item) if plan.item else None))
    if not op.dry_run:
        confirm(op, a.yes, f"Push {len(plans)} change(s) to {name}?")
        if not a.yes and any(p.action == "create" for p in plans):
            refuse_held_elsewhere(op, list_vaults(op), name, plans)
    fresh = vault is None
    if vault is None:
        vault = create_vault(op, a.bucket)
    write_plans(op, [(vault, plan) for plan in plans], fresh)
    return 0


def check_restore_home(home: Path) -> None:
    """Refuse a restore root that is absent, a link, or not a directory.

    Off Windows it must also be exactly mode 0700, a check NTFS permissions cannot answer.
    """
    try:
        st = os.lstat(home)
    except FileNotFoundError as exc:
        raise Refusal(f"--home {home} does not exist") from exc
    if is_link(home) or not stat.S_ISDIR(st.st_mode):
        raise Refusal(f"--home {home} is not a directory")
    if not IS_WINDOWS and stat.S_IMODE(st.st_mode) != 0o700:
        raise Refusal(
            f"--home {home} is mode {stat.S_IMODE(st.st_mode):04o}, and a restore root must be 0700"
        )


def ensure_parents(home: Path, title: str) -> None:
    """Create each missing parent directory at 0700, never changing one that exists."""
    current = home
    for part in title.split("/")[:-1]:
        current = current / part
        if not current.exists():
            os.mkdir(current, 0o700)


def write_secret(
    path: Path, data: bytes, mode: int | None, group: int | None, written: datetime.datetime
) -> None:
    """Write through a temporary file created exclusively at 0600 beside `path`, then rename it over.

    The group and mode are set on the open descriptor before the rename, so neither changes in view.
    A group it cannot keep is a refusal, since a service may read the file through that group.
    The file's modification time is set to `written`, the item's content time, so a later push or
    pull compares the two sides on one clock. It is set on the closed temporary file before the
    rename, which keeps it, so a failure leaves the target unchanged on every platform.
    The temporary file is removed in `finally`, which also runs on SIGINT and SIGTERM.
    """
    times = (time.time_ns(), to_ns(written))
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=TEMP_PREFIX, suffix=".tmp")
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            if group is not None:
                try:
                    os.fchown(handle.fileno(), -1, group)
                except OSError as exc:
                    raise Refusal(
                        f"{path} cannot keep its group {group}: {exc.strerror or type(exc).__name__}"
                    ) from exc
            if mode is not None:
                os.fchmod(handle.fileno(), mode)
        os.utime(temp, ns=times)
        os.replace(temp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()


def foreign_owner(local: Local) -> bool:
    return local.uid is not None and local.uid != running_uid()


ACTIONS = {
    "create": ("write", "wrote"),
    "overwrite": ("write", "wrote"),
    "chmod": ("re-mode", "re-moded"),
    "retime": ("re-time", "re-timed"),
}


def refuse_foreign_owner(path: Path, local: Local) -> None:
    """Refuse to replace or re-mode a file another user owns.

    An unprivileged user cannot give a file away, so a replaced file would silently become the
    running user's. Off Windows only, since NTFS ownership is not a POSIX uid.
    """
    if not foreign_owner(local):
        return
    raise Refusal(
        f"{path} is owned by uid {local.uid}, not the running user, so pull cannot replace it"
        " without changing its owner"
    )


def cmd_pull(a: argparse.Namespace, op: Op) -> int:
    if a.home is not None:
        home = Path(os.path.abspath(a.home))
        check_restore_home(home)
    else:
        home = home_dir()
    refuse_two_host_buckets(a.bucket)
    plans: list[Plan] = []
    sources: dict[str, Vault] = {}
    for vault, items in selected(op, list_vaults(op), a.bucket):
        for title, listed_item in sorted(items.items()):
            sources[title] = vault
            item = detailed(op, vault, listed_item)
            local, remote, mode, state = inspect(op, home, vault, title, item)
            path = local_path(home, title)
            written = content_time(item)
            if state == "same" and (local.mtime == written or foreign_owner(local)):
                print(f"  same      {title}")
                continue
            if (
                state == "differs"
                and local.mtime
                and local.mtime > written
                and not a.overwrite_newer
            ):
                print(
                    f"  skip      {title}  local {stamp(local.mtime)} is newer than remote {stamp(written)},"
                    " so pass --overwrite-newer to replace it"
                )
                continue
            refuse_foreign_owner(path, local)
            action = {
                "same": "retime",
                "only-remote": "create",
                "differs": "overwrite",
                "mode-differs": "chmod",
            }[state]
            plans.append(Plan(action, title, path, local, item, mode, remote, written))
    if not plans:
        print("Nothing to pull.")
        return 0
    print(f"Plan for {home}:")
    for plan in plans:
        print(plan_line(plan, plan.local.mode))
    if op.dry_run:
        for plan in plans:
            print(f"  would {ACTIONS[plan.action][0]}: {plan.path}")
        return 0
    changes = [p for p in plans if p.action not in {"create", "retime"}]
    if changes:
        confirm(op, a.yes, f"Replace or re-mode {len(changes)} existing local file(s)?")
    for index, plan in enumerate(plans, 1):
        sys.stderr.write(f"[{index}/{len(plans)}] {plan.action} {plan.title}\n")
        refuse_changed(op, sources[plan.title], plan.title, plan.item)
        refuse_changed_locally(plan)
        ensure_parents(home, plan.title)
        assert plan.remote is not None and plan.content is not None
        if plan.action in {"chmod", "retime"}:
            if plan.action == "chmod":
                assert plan.mode is not None
                os.chmod(plan.path, plan.mode)
            os.utime(plan.path, ns=(time.time_ns(), to_ns(plan.content)))
        else:
            write_secret(plan.path, plan.remote, plan.mode, plan.local.gid, plan.content)
        if plan.path.read_bytes() != plan.remote:
            raise Execution(f"{plan.title} reads back differently from what was written")
    done: dict[str, int] = {}
    for plan in plans:
        verb = ACTIONS[plan.action][1]
        done[verb] = done.get(verb, 0) + 1
    print(f"Under {home}: " + ", ".join(f"{verb} {n} file(s)" for verb, n in done.items()) + ".")
    return 0


def cmd_archive(a: argparse.Namespace, op: Op) -> int:
    title = title_for(home_dir(), a.path)
    vault = find_vault(list_vaults(op), a.bucket)
    if vault is None:
        raise Refusal(f"no vault is named {vault_name(a.bucket)!r}")
    item = members(op, vault).get(title)
    if item is None:
        raise Refusal(f"{vault.name} holds no item titled {title!r}")
    print(f"Plan for {vault.name}:\n  archive   {title}  remote {stamp(item.updated)}")
    if not op.dry_run:
        confirm(op, a.yes, f"Archive {title} in {vault.name}?")
    refuse_changed(op, vault, title, item)

    def gone() -> bool:
        still = members(op, vault).get(title)
        return still is None or still.id != item.id

    args = ["item", "delete", item.id, "--vault", vault.id, "--archive"]
    try:
        op.call(args, write=True, detail=title)
    except Execution:
        if not landed(gone):
            raise
        sys.stderr.write(f"op item delete reported a failure, yet {title} is no longer listed\n")
    if op.dry_run:
        return 0
    if not gone():
        raise Execution(f"{title} is still listed after op item delete --archive")
    print(f"Archived {title} from {vault.name}.")
    return 0


class Measured(typing.NamedTuple):
    name: str
    holds: bool | None
    detail: str


SELFTEST_CONTENT = {
    "trailing-newline": b"alpha-selftest-value\n",
    "no-trailing-newline": b"alpha-selftest-value",
    "crlf": b"alpha-line-one\r\nalpha-line-two\r\n",
    "nul-bytes": b"alpha\x00selftest\x00\xff\x01",
}
SELFTEST_STAMP = datetime.datetime(2000, 1, 2, 3, 4, 5, 678901, datetime.UTC)
SELFTEST_RESTAMP = datetime.datetime(2000, 1, 3, 4, 5, 6, 789012, datetime.UTC)
SELFTEST_FIELDS = ((MODE_FIELD, mode_text(0o600)), (CONTENT_FIELD, content_text(SELFTEST_STAMP)))
SELFTEST_REFIELDS = (
    (MODE_FIELD, mode_text(0o640)),
    (CONTENT_FIELD, content_text(SELFTEST_RESTAMP)),
)


def listed(op: Op, vault: Vault, title: str, after: str) -> Item:
    item = members(op, vault).get(title)
    if item is None:
        raise Execution(f"{title} is not listed after {after}")
    return item


def measure_fields(op: Op, vault: Vault, results: list[Measured]) -> None:
    """Read the raw listing's field names before any parse, so a missing field is reported."""
    raw = op.json(
        ["item", "list", "--vault", vault.id, "--categories", "Document", "--format", "json"]
    )
    keys = sorted(raw[0]) if isinstance(raw, list) and raw and isinstance(raw[0], dict) else []
    results.append(
        Measured("item list carries 'updated_at'", "updated_at" in keys, f"row keys {keys}")
    )


def measure_item_get(op: Op, vault: Vault, item: Item, results: list[Measured]) -> Item:
    """`item` with its `sync` fields, its raw key names measured first so a missing one is reported."""
    raw = op.json(item_get_args(vault, item), detail=item.title)
    keys = sorted(raw) if isinstance(raw, dict) else []
    results.append(Measured("item get carries 'fields'", "fields" in keys, f"keys {keys}"))
    return dataclasses.replace(item, sync=sync_fields(raw))


def set_fields(op: Op, vault: Vault, item: Item, mode: int, content: datetime.datetime) -> None:
    op.call(item_edit_args(vault, item.id, mode, content), write=True, detail=item.title)


def fields_measured(name: str, item: Item, want: tuple[tuple[str, str], ...]) -> Measured:
    """Whether the item's `sync` fields are exactly `want`, in any order."""
    got = sorted(item.sync or ())
    return Measured(name, got == sorted(want), f"{SYNC_SECTION} fields read back as {got}")


def selftest_cases(op: Op, vault: Vault, scratch: Path, results: list[Measured]) -> None:
    """Measure each `op` behavior the sync relies on, with constructed content only."""
    created: dict[str, Item] = {}
    for label, content in SELFTEST_CONTENT.items():
        path = scratch / label
        path.write_bytes(content)
        title = f"{SECRETS_DIR}/selftest_{label}"
        op.call(
            ["document", "create", str(path), "--vault", vault.id, "--title", title],
            write=True,
            detail=title,
        )
        if not created:
            measure_fields(op, vault, results)
        item = listed(op, vault, title, "op document create")
        created[label] = item
        back = download(op, vault, item)
        detail = "byte-exact" if back == content else f"{len(content)} bytes became {len(back)}"
        results.append(Measured(f"document round-trip, {label}", back == content, detail))
    first = created["trailing-newline"]
    set_fields(op, vault, first, 0o600, SELFTEST_STAMP)
    fielded = measure_item_get(op, vault, listed(op, vault, first.title, "op item edit"), results)
    results.append(fields_measured("item edit sets the sync fields", fielded, SELFTEST_FIELDS))
    set_fields(op, vault, first, 0o640, SELFTEST_RESTAMP)
    refielded = detailed(op, vault, listed(op, vault, first.title, "op item edit"))
    results.append(
        fields_measured("item edit replaces the sync fields", refielded, SELFTEST_REFIELDS)
    )
    time.sleep(2)
    edited = scratch / "edited"
    edited.write_bytes(b"alpha-selftest-value-2\n")
    op.call(
        ["document", "edit", first.id, str(edited), "--vault", vault.id],
        write=True,
        detail=first.title,
    )
    after = detailed(op, vault, listed(op, vault, first.title, "op document edit"))
    results.append(
        Measured(
            "document edit keeps the item id",
            after.id == first.id,
            "same id" if after.id == first.id else "new id",
        )
    )
    results.append(
        Measured(
            "updated_at advances on document edit",
            after.updated > refielded.updated,
            f"{stamp(refielded.updated)} then {stamp(after.updated)}",
        )
    )
    back = download(op, vault, after)
    results.append(
        Measured(
            "document edit round-trip", back == b"alpha-selftest-value-2\n", f"sha {short(back)}"
        )
    )
    results.append(fields_measured("document edit keeps the sync fields", after, SELFTEST_REFIELDS))
    gone = created["crlf"]
    op.call(
        ["item", "delete", gone.id, "--vault", vault.id, "--archive"], write=True, detail=gone.title
    )
    still = members(op, vault).get(gone.title)
    results.append(
        Measured(
            "archived item leaves the listing",
            still is None,
            "absent" if still is None else "still listed",
        )
    )
    probe = op.probe(["document", "get", gone.id, "--vault", vault.id])
    results.append(Measured("document get on the archived item", None, f"exit {probe.returncode}"))


def cmd_selftest(a: argparse.Namespace, op: Op) -> int:
    bucket = f"selftest-{os.urandom(4).hex()}"
    name = vault_name(bucket)
    print(f"Plan: create the vault {name}, measure constructed documents in it, then delete it.")
    confirm(op, False, f"Create and delete {name}?")
    results: list[Measured] = []
    vault: Vault | None = None
    left_behind = False
    scratch = Path(tempfile.mkdtemp(prefix=TEMP_PREFIX))
    try:
        try:
            op.call(["vault", "create", name], write=True)
        finally:
            try:
                vault = find_vault(list_vaults(op), bucket)
            except BaseException:
                note(f"warning: {name} could not be listed, so delete it by hand if it exists")
                raise
        if vault is None:
            raise Execution(f"{name} is not listed after op vault create")
        selftest_cases(op, vault, scratch, results)
    finally:
        if vault is not None:
            deleted = op.probe(["vault", "delete", vault.id])
            if deleted.returncode != 0:
                left_behind = True
                report_stderr(deleted.stderr)
                note(
                    f"warning: op vault delete failed rc={deleted.returncode}, so delete {name} by hand"
                )
        for result in results:
            verdict = {True: "holds", False: "FAILS", None: "measured"}[result.holds]
            note(f"  {verdict:<9} {result.name}: {result.detail}", sys.stdout)
        shutil.rmtree(scratch)
    if left_behind:
        return 2
    return 1 if any(r.holds is False for r in results) else 0


def add_account(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--account",
        metavar="ACCOUNT",
        help="the op account, required where more than one is configured",
    )


def add_writes(p: argparse.ArgumentParser) -> None:
    p.add_argument("--yes", action="store_true", help="answer the confirmation prompt yes")
    p.add_argument(
        "--dry-run", action="store_true", help="print the plan and the op writes, and send none"
    )


def build_parser() -> argparse.ArgumentParser:
    ap = Parser(prog="secrets_sync.py", description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=Parser)

    p = sub.add_parser(
        "status", help="list the buckets, or compare named buckets with the home directory"
    )
    add_account(p)
    p.add_argument(
        "--bucket",
        action="append",
        metavar="BUCKET",
        help="compare this bucket's content, repeatable",
    )

    p = sub.add_parser("push", help="create or update bucket items from local files")
    add_account(p)
    add_writes(p)
    p.add_argument(
        "--bucket",
        metavar="BUCKET",
        help=f"the bucket to push to, default one chosen by name prefix for each file under"
        f" ~/{SECRETS_DIR} that no bucket holds",
    )
    p.add_argument(
        "paths",
        nargs="*",
        metavar="PATH",
        help="files to add or update in --bucket, default every member that differs",
    )
    p.add_argument(
        "--overwrite-newer",
        action="store_true",
        help="push over a remote copy newer than the local file, with --bucket",
    )
    p.add_argument("--allow-empty", action="store_true", help="push an empty file")
    p.add_argument(
        "--mode",
        metavar="OCTAL",
        help="the mode field to set on each file named, or without --bucket on each new file,"
        " required on Windows for a new item",
    )

    p = sub.add_parser("pull", help="write a bucket's items under the home directory")
    add_account(p)
    add_writes(p)
    p.add_argument("--bucket", action="append", required=True, metavar="BUCKET", help="repeatable")
    p.add_argument("--home", metavar="DIR", help="restore under this mode-700 directory instead")
    p.add_argument(
        "--overwrite-newer",
        action="store_true",
        help="replace a local file newer than the remote copy",
    )

    p = sub.add_parser("archive", help="archive one item in a bucket")
    add_account(p)
    add_writes(p)
    p.add_argument("--bucket", required=True, metavar="BUCKET")
    p.add_argument("path", metavar="PATH")

    p = sub.add_parser(
        "selftest", help="measure op's behavior in a scratch vault this creates and deletes"
    )
    add_account(p)
    return ap


HANDLERS: dict[str, typing.Callable[[argparse.Namespace, Op], int]] = {
    "status": cmd_status,
    "push": cmd_push,
    "pull": cmd_pull,
    "archive": cmd_archive,
    "selftest": cmd_selftest,
}


def main(argv: Sequence[str] | None = None) -> int:
    ap = build_parser()
    a = ap.parse_args(argv)
    named: list[str] | str | None = getattr(a, "bucket", None)
    for bucket in named if isinstance(named, list) else [] if named is None else [named]:
        if not BUCKET.fullmatch(bucket):
            ap.error(f"--bucket takes lowercase letters, digits, and hyphens, not {bucket!r}")
    if a.cmd == "push" and a.bucket is None and (a.paths or a.overwrite_newer):
        ap.error("push takes a PATH or --overwrite-newer only with --bucket")
    if a.account == "":
        ap.error("--account takes an account, not an empty string")
    if getattr(a, "home", None) == "":
        ap.error("--home takes a directory, not an empty string")
    if getattr(a, "mode", None) is not None and (
        not MODE_TEXT.fullmatch(a.mode) or int(a.mode, 8) > 0o777
    ):
        ap.error(f"--mode takes an octal permission such as 0600, not {a.mode!r}")
    dry_run = bool(getattr(a, "dry_run", False))
    try:
        refuse_root()
        if a.cmd in WRITERS and not dry_run and not stdin_is_tty():
            raise Refusal(f"{a.cmd} writes, so it runs only with a terminal on stdin")
        op = Op(a.account, dry_run)
        with session(op):
            return HANDLERS[a.cmd](a, op)
    except Refusal as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except Execution as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"failed: unmodeled {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    interrupt.exit_with(interrupt.run("secrets_sync", lambda: main(sys.argv[1:])))
