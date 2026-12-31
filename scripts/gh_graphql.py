"""One GraphQL transport, one cursor walker, and one absent test, shared by the scripts reading through `gh`.

This is a library module and has no command line. `pr_review.py`, `pr_cleanup.py`,
`backlog_metrics.py`, and `handoff.py` import it as a sibling.
That works from any working directory because Python puts the running script's own directory on `sys.path`.

Every child `run_subprocess` starts runs with `GH_HOST` pinned to github.com, per `pinned_env`.
`run_read` runs a read the same way and runs it again after a failure `transport_failed` names.
Unless its caller hands it a runner, `request` sends a query through `run_read` and a mutation
through `run_subprocess` once.

A failure raises `GraphQLError` and never exits. Each caller maps it to its own exit contract, since the contracts differ.
`pr_review.py` and `backlog_metrics.py` report a failed read as exit 1.
`pr_cleanup.py` and `handoff.py` reserve 1 for a refusal and report a read that did not run as 2.
A transport that exited on its own would pick one of those for both.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Iterator, Sequence
from typing import Any, NamedTuple

from run_deadline import run_with_deadline

DETAIL_CAP = 800
HOST = "github.com"


class GraphQLError(Exception):
    """A read that did not produce an answer.

    `detail` is the stderr or error text worth showing beside the one-line message, and it is
    empty where the message already says everything.
    """

    def __init__(self, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


class NullNodeError(GraphQLError):
    """A response holding a null list item, which GitHub could not resolve at read time.

    GraphQL can return one with no entry in `errors`, so nothing read off the response is
    trustworthy. `where` is the dotted path of the first connection holding one.
    """

    def __init__(self, where: str) -> None:
        super().__init__(f"gh graphql returned a null node GitHub could not resolve under {where}")
        self.where = where


class Response(NamedTuple):
    """The `data` of one response, and the errors it carried that the caller chose to tolerate."""

    data: dict[str, Any]
    tolerated: list[object]


Runner = Callable[[list[str]], "tuple[int, str, str]"]


HTTP_STATUS = re.compile(r"\(HTTP (\d{3})\)")
ABSENT = frozenset({"404", "422"})


def said_absent(stderr: str) -> bool:
    """Whether `gh`'s `stderr` says GitHub answered that the object is not there.

    `HTTP_STATUS` is what `gh` prints only where GitHub answered. Outside `ABSENT`, the two returns
    for an object that is not there, an answer means "not read" rather than "not there".
    """
    m = HTTP_STATUS.search(stderr)
    return m is not None and m.group(1) in ABSENT


ORIGIN = re.compile(r"[:/]([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+?)(?:\.git)?/?$")


def origin_slug(url: str) -> str | None:
    """The lowercase `owner/repo` a git remote URL names, or None where it names none.

    The https, ssh, and scp-like forms read alike, with or without `.git` and a trailing slash.
    """
    m = ORIGIN.search(url)
    return f"{m.group(1)}/{m.group(2)}".lower() if m else None


def pinned_env() -> dict[str, str]:
    """This process's environment with `GH_HOST` naming `HOST`, for the child a `gh` call runs in.

    The registry names every repository on github.com. `gh` reads `GH_HOST` for the host wherever a
    command names none, `gh api` and a `--repo OWNER/REPO` alike. An exported one would move a read,
    or a write, to a host the registry never named. Setting it in the child pins every subcommand
    one way, where `--hostname` exists on `gh api` alone.
    """
    return {**os.environ, "GH_HOST": HOST}


def run_subprocess(argv: list[str]) -> tuple[int, str, str]:
    """Run `argv` on the pinned host and return its exit code, stdout and stderr.

    Every read decodes as UTF-8 rather than as whatever the platform's locale is. `gh` emits UTF-8
    on every platform, where a Windows console locale is cp1252. One typographic quote in a
    review body crashed the decode and left the caller reading a null stdout.

    The child starts under `run_deadline`'s signal hold. `subprocess.run` leaves one running when a
    signal raises inside `Popen`.
    """
    try:
        r = run_with_deadline(argv, None, encoding="utf-8", env=pinned_env())
    except OSError as exc:
        raise GraphQLError(f"could not run {argv[0]}: {exc}") from exc
    return r.returncode, r.stdout, r.stderr


TRANSPORT_FAILURE = re.compile(
    r"stream error|GOAWAY|connection reset|connection lost|connection was aborted|forcibly closed"
    r"|(?-i:\bEOF\b)|HTTP 50[234]\b",
    re.IGNORECASE,
)
TRANSPORT_RETRY_DELAYS = (2.0, 4.0)


def transport_failed(code: int, stderr: str) -> bool:
    """Whether a `gh` call that exited `code` failed in the transport rather than in its answer.

    The markers are a dropped HTTP/2 stream or a GOAWAY, a reset, lost, or aborted connection, and a
    502, 503, or 504 from GitHub's edge. Windows words a reset as a connection the remote host
    forcibly closed. Go reports a connection closed under a request as a bare or unexpected `EOF`.
    That marker matches in capitals alone, so a schema error naming a field `eof` stays an answer.
    Each is usually gone within seconds, which is what `TRANSPORT_RETRY_DELAYS` waits out, and an
    outage lasting longer still fails. Any other failure returns at once, a 4xx or non-JSON output
    among them. So does a transport failure no marker names, such as a TLS or dial timeout.
    """
    return code != 0 and TRANSPORT_FAILURE.search(stderr) is not None


def run_read(
    argv: list[str],
    *,
    run: Runner | None = None,
    sleep: Callable[[float], None] | None = None,
) -> tuple[int, str, str]:
    """Run a read like `run_subprocess`, and run it again after each failure `transport_failed` names.

    It waits `TRANSPORT_RETRY_DELAYS` between attempts and returns the last attempt whatever it
    was. A failure that outlasts them reaches the caller as it would have on the first try.
    Only a read goes through here. A mutation whose connection reset may still have landed on the
    server, and sending it again could write twice.

    `run` and `sleep` default to `run_subprocess` and `time.sleep`, looked up at the call so a
    test replacing either reaches every read.
    """
    attempt = run or run_subprocess
    wait = sleep or time.sleep
    result = attempt(argv)
    for delay in TRANSPORT_RETRY_DELAYS:
        if not transport_failed(result[0], result[2]):
            break
        wait(delay)
        result = attempt(argv)
    return result


def is_read(query: str) -> bool:
    """Whether a GraphQL document is a query, named or in its `{ ... }` shorthand.

    Anything else is treated as a write, so a document this cannot read is never sent twice.
    """
    head = query.lstrip()
    return head.startswith("{") or re.match(r"query\b", head) is not None


def build_argv(query: str, variables: dict[str, object]) -> list[str]:
    """The `gh api graphql` argv for `query` carrying `variables`.

    A string goes through `-f` and an int through `-F`, because `-F` infers a type from the text.
    Under `-F`, a reply body of `123` or `true` arrives as an Int or a Boolean.
    The mutation then fails on a type nobody passed it.
    Under `-F`, a body opening with `@` is read as a filename.
    A list is sent as one `name[]` field per element, which is how `gh` spells a list variable.
    """
    argv = ["gh", "api", "graphql", "-f", f"query={query}"]
    for name, value in variables.items():
        if isinstance(value, list | tuple):
            for item in value:
                argv += ["-F" if isinstance(item, int) else "-f", f"{name}[]={item}"]
        else:
            argv += ["-F" if isinstance(value, int) else "-f", f"{name}={value}"]
    return argv


def workflow_run_error(error: object) -> bool:
    """True where the error is a per-field failure on `workflowRun` and nothing else."""
    path = error.get("path") if isinstance(error, dict) else None
    return isinstance(path, list) and bool(path) and path[-1] == "workflowRun"


def request(
    query: str,
    variables: dict[str, object],
    *,
    run: Runner | None = None,
    tolerate: Callable[[object], bool] | None = None,
) -> Response:
    """Run one GraphQL document and return its `data`, raising rather than reporting a blank.

    `errors` is checked rather than trusted to the exit code, since a GraphQL document can fail
    per-field while the request itself succeeds. The caller would otherwise read the null that leaves.

    `gh api graphql` exits non-zero with the JSON still on stdout when the response carries
    errors, so that stdout is read first. An error is tolerated only where `tolerate` accepts it,
    and the tolerated ones come back beside the data for the caller to report.

    A null item in any `nodes` list raises `NullNodeError`, since every caller would otherwise
    index into it. A caller reading a query may read again before giving up.

    Without a `run`, a query goes through `run_read` and anything else through `run_subprocess`.
    """
    if run is None:
        run = run_read if is_read(query) else run_subprocess
    code, stdout, stderr = run(build_argv(query, variables))
    try:
        payload: object = json.loads(stdout)
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or (code != 0 and not payload.get("errors")):
        raise GraphQLError(f"gh graphql failed rc={code}", stderr[:DETAIL_CAP])
    errors = payload.get("errors")
    if errors and not (tolerate and all(tolerate(e) for e in errors)):
        raise GraphQLError("gh graphql reported errors", json.dumps(errors)[:DETAIL_CAP])
    if payload.get("data") is None:
        raise GraphQLError("gh graphql returned no data", json.dumps(errors)[:DETAIL_CAP])
    if not isinstance(payload["data"], dict):
        raise GraphQLError("gh graphql returned data that is not an object")
    if (where := null_node(payload["data"])) is not None:
        raise NullNodeError(where)
    return Response(payload["data"], list(errors or []))


def mutated(data: dict[str, Any], *path: str) -> dict[str, Any]:
    """The object a mutation returned at `path` under `data`, empty wherever a step is absent."""
    for key in path:
        data = data.get(key) or {}
    return data


def null_node(data: object, path: str = "") -> str | None:
    """The path of the first connection under `data` whose `nodes` holds a null, else None."""
    if isinstance(data, list):
        items = [(path, value) for value in data]
    elif isinstance(data, dict):
        if isinstance(nodes := data.get("nodes"), list) and None in nodes:
            return path or "nodes"
        items = [(f"{path}.{key}".lstrip("."), value) for key, value in data.items()]
    else:
        return None
    return next((found for key, value in items if (found := null_node(value, key))), None)


def _descend(node: object, path: Sequence[str]) -> object:
    for key in path:
        if not isinstance(node, dict) or key not in node:
            raise GraphQLError(f"the response holds no {'.'.join(path)}")
        node = node[key]
    return node


def walk(
    fetch: Callable[[str | None], dict[str, Any]],
    path: Sequence[str],
    after: str | None = None,
    *,
    strict_page: bool = False,
) -> Iterator[dict[str, Any]]:
    """Each page of the connection at `path`, from the one past `after` to the last.

    `fetch` reads one page given the cursor to start after, or `None` for the first, and returns
    that response's `data`. `path` is the keys from `data` down to the connection. What is
    yielded is the object holding the connection, the last key's parent, so a caller reads its
    siblings too. The connection is read for its `pageInfo`, so the walk is one place a fix to how
    a page is followed lands. A caller wanting fewer pages simply stops iterating.

    A page whose `pageInfo` or `hasNextPage` is absent reads as the last page, unless `strict_page`
    is set. Setting it raises instead, for a caller that would otherwise answer from a cut short list.

    A page claiming another without a cursor that moves past the one just sent raises, since the
    same page would otherwise be read forever.
    """
    if not path:
        raise ValueError("a connection path names at least one key")
    while True:
        parent = _descend(fetch(after), path[:-1])
        if not isinstance(parent, dict):
            raise GraphQLError(f"the response holds no {'.'.join(path[:-1])}")
        connection = parent.get(path[-1])
        if not isinstance(connection, dict):
            raise GraphQLError(f"the response holds no {'.'.join(path)}")
        page = connection.get("pageInfo")
        if strict_page and (not isinstance(page, dict) or "hasNextPage" not in page):
            raise GraphQLError(f"the {'.'.join(path)} carries no pageInfo.hasNextPage")
        yield parent
        page = page or {}
        if not page.get("hasNextPage"):
            return
        cursor = page.get("endCursor")
        if not cursor or cursor == after:
            raise GraphQLError(
                f"the {'.'.join(path)} reported another page without a cursor that advances"
            )
        after = cursor
