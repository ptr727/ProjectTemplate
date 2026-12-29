#!/usr/bin/env python3
# /// script
# requires-python = ">=3.13"
# dependencies = ["markdown-it-py==4.3.0", "mdurl==0.1.2"]
# ///
"""Validate the registry and spec cross-references.

Checks that every cataloged repo classifies against the spec: its types resolve,
its publish mechanisms are recognized, and its secrets are consistent with
spec/secrets.json. Exits non-zero on any failure. This is the classification
dry-run the hub's validate hook runs in CI, under `uv run --no-project --script`.

The Markdown checks read through spec/fidelity_text.py, which imports markdown-it-py. They import
it only on the path main() reaches, so spec/resolve_description.py still imports this module under
whatever plain python3 repo-config/configure.sh finds.
"""

import argparse
import ast
import collections
import fnmatch
import functools
import importlib
import json
import pathlib
import posixpath
import re
import subprocess
import sys
from collections.abc import Callable, Collection, Container, Iterable, Iterator, Mapping
from collections.abc import Set as AbstractSet
from types import ModuleType
from typing import Any, TypeGuard

import secret_names  # sibling, standard library only

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Scope-selector vocabularies, per spec/scope-model.md, kept in sync with the $defs in registry/repos.schema.json.
# The namespaces, meaning project types plus the tuples below, must stay disjoint so a flat appliesTo token set in spec/files.json is unambiguous.
WORKFLOW_MODELS = ("release", "operational")
RELEASE_TRIGGERS = ("dispatch-only", "scheduled", "scheduled-upstream-pin", "bot-push")
CONSUMER_MODELS = ("push", "pull")
PUBLIC_INTERACTIONS = ("collaborators", "issues", "community")
IN_PLACE_CONSUMER_KINDS = ("service", "tool", "maintainer")
# The deployment-branch-policy forms a repo's `environments` entry may declare, kept in sync with the $defs in registry/repos.schema.json.
# This is not a scope selector: it names no audit scope and selects nothing in spec/files.json, so it sits outside the disjointness rule above.
# GitHub's "protected branches only" form is deliberately absent, since it counts classic branch protection and this fleet configures rulesets instead.
BRANCH_POLICIES = ("custom", "none")
# Positive grammars for the registry values a consumer resolves by exact comparison and then puts into a request path.
# A negative whitespace test cannot state any of these.
# This is because str.strip() removes the 29 characters Python calls whitespace and leaves U+200B, U+2060, U+FEFF and U+00AD standing.
# Each of those is invisible and each is exactly as unmatchable by an exact comparison as a trailing space.
# Refusing padding therefore admits the zero-width twin that fails in the same place for the same reason.
# Stated positively a grammar admits nothing invisible, needs no notion of whitespace at all, and cannot drift when a Python release changes what str.isspace() answers.
# Each pattern below means the same thing in Python re and in ECMA-262, the engine an editor resolving registry/repos.schema.json actually uses.
# That schema therefore carries these exact strings, and tests/test_spec_validate.py asserts that it still does.
# The portability is what makes an editor-side copy safe at all.
# This is because an earlier attempt was reverted for leaving the editor refusing values the gate allowed.
# `$` is end-of-string in only one of the two, since Python's also matches just before a trailing newline.
# `(?![\s\S])` is end-of-string in both, because `\s` and `\S` name different sets in the two engines while their union is every character in each.
# One line of printable ASCII with no leading or trailing space, for a deployment environment `name`.
# The check mode in repo-config/configure.sh resolves that name with `select(.name == $n)` and then percent-encodes it into one URL path segment.
# An interior space is admitted, since GitHub documents no character restriction on the name beyond length and uniqueness.
# Nothing downstream splits the value on one either.
# The ASCII floor is this fleet's rule rather than GitHub's, per GOVERNANCE.md "Documentation Style Conventions" and its "Character Set" rule.
# A non-ASCII environment name is legal on GitHub, and repo-config/configure.sh percent-encodes one correctly.
# It is refused here because the registry is agent-authored text, and an environment name is an identifier compared exactly.
# It is not prose read by a person.
# That is why the `description` field's own pattern stays looser.
# Its tier-2 and tier-3 characters carry meaning their ASCII form loses, where an identifier's do not.
# A repo that genuinely needs one is a decision for the maintainer.
# A refusal naming the shape is a better place to raise it than a silent mismatch against the live environment.
ENVIRONMENT_NAME_PATTERN = r"^[!-~](?:[ -~]*[!-~])?(?![\s\S])"
# A deployment branch policy name is a ref pattern rather than a ref, so `releases/*` is a legitimate declaration.
# This admits every visible ASCII character rather than the alphabet the three names the registry declares today happen to use.
# A grammar fitted to those three would pass every test and every live value, and refuse the first adopter declaring a release line.
# The space is the one printable character excluded, since a git ref name cannot carry one.
DEPLOYMENT_BRANCH_PATTERN = r"^[!-~]+(?![\s\S])"
# A ground-truth branch name reaches spec/audit.py raw, as the `{ground}` in `repos/{slug}/branches/{ground}` and as the value of a `?ref=` query parameter.
# So it admits only characters that are both unreserved in RFC 3986 and legal in a git ref name, plus `/`.
# A branch name may carry that `/`.
# A `?` or a `#` there would re-parse the URL into a different request rather than fail.
# That is why the url field's own grammar excludes both and why this one has to as well.
# `..` is refused for the same reason and it is the sharpest case.
# Measured against the live API, `branches/a/../../../../../zen` returns GitHub's /zen body with a 200.
# A value the gate accepted would therefore have this repository's ground-truth head read out of a different endpoint entirely.
# The leading lookahead is what refuses it, since a positive character class cannot say "no two of these adjacent" and `(?![\s\S]*\.\.)` is a whole-string negation both engines read identically.
# `~` is excluded although RFC 3986 calls it unreserved, because `git check-ref-format refs/heads/~x` rejects it.
# Admitting it would therefore refuse nothing and promise a name no repository can hold.
# Neither end may be a `.` or a `/`, which is git's rule rather than a whitespace one.
# Every other admitted character is allowed at either end so that `_wip` and `wip-` both pass.
GROUND_TRUTH_BRANCH_PATTERN = (
    r"^(?![\s\S]*\.\.)[A-Za-z0-9_-](?:[A-Za-z0-9._/-]*[A-Za-z0-9_-])?(?![\s\S])"
)
# The one statement of the grammar in words, so the message spec/audit.py prints for its `--branch` override cannot drift from the one printed here.
GROUND_TRUTH_BRANCH_SHAPE = (
    "ASCII letters, digits, and . _ - /, with neither end a . or a /, and no .."
)
# A `requiredSecrets` name is resolved against each repository secrets store by an exact comparison.
# It is therefore the same class of value as the three above and takes the same treatment.
# This is the shape a name must have to be resolvable against the stores spec/audit.py compares it to.
# It is not a shape fitted to the names the registry declares today.
# That comparison is an exact set difference against the names GitHub's API returns.
# A declaration that is not character-for-character one of them is therefore unresolvable rather than merely untidy.
# Upper case is part of the shape for that reason.
# Measured across the fleet's repositories, every stored name is upper case.
# GitHub documents a secret name as case-insensitive when referenced and stored upper case however it was entered.
# A lower-case declaration therefore matches no stored name and cannot be made to.
# So it is reported missing from the store on every run against a repository whose store is correct.
# Where no mechanism maps the name, the stored one it was meant to be is reported as claimed by nothing as well.
# This is because requiredSecrets is unioned into the claimed set and a misspelling withdraws the only claim on it.
# A name a mechanism already requires keeps its claim and yields the missing-from-the-store finding alone.
# The reserved GITHUB_ prefix is the other half, and it is the same never-satisfiable shape one clause away.
# GitHub refuses to store such a name at all.
# A repo declaring one therefore collects a missing-from-the-store finding that nothing it can do retires.
# Refusing lower case outright is what makes that prefix clause exact rather than approximate.
# This is because a case-insensitive prefix needs no case-insensitive test once no lower-case name is admitted.
# A negative lookahead rather than a second check, so the schema's advisory copy stays one pattern and cannot express less than the gate.
SECRET_NAME_PATTERN = r"^(?!GITHUB_)[A-Z_][A-Z0-9_]*(?![\s\S])"
SECRET_NAME_SHAPE = (
    "upper-case ASCII letters, digits and _, not opening with a digit, and not opening with GITHUB_"
)
SHORT_NAME_PATTERN = r"^[a-z0-9]+(?![\s\S])"
SHORT_NAME_SHAPE = "lower-case ASCII letters and digits only, with no _ and no -"
RESERVED_SHORT_NAMES = frozenset(
    {secret_names.FILE_PREFIX.rstrip("_"), *secret_names.SECRET_SCOPES}
)
# A short name is permanent once a host secret uses it, because changing it renames files on every host.
# So a change to one is a migration, and only the maintainer's go-ahead edits a line here.
# It is a table rather than a comparison against an earlier revision, since a shallow clone has no revision to compare.
SHORT_NAME_PINS = {
    "ProjectTemplate": "hub",
    "Utilities": "utilities",
    "LanguageTags": "languagetags",
    "aiopurpleair": "aiopurpleair",
    "homeassistant-purpleair": "hapurpleair",
    "homeassistant-vantage-diagnostics": "havantagediag",
    "Financial-Modeling": "finmod",
    "PlexCleaner": "plexcleaner",
    "ESPHome-NonRoot": "esphomenonroot",
    "VSCode-Server-DotNetCore": "vscodedotnet",
    "NxWitness": "nxwitness",
    "HomeAutomation-Config": "homelab",
    "KiCadLibrary": "kicad",
    "EspDinIoT": "espdin",
    "ESPHome-Config": "esphomeconfig",
    "HomeAssistant-Config": "haconfig",
    "DevKitCIoT": "devkitc",
    "PhotoCleaner": "photocleaner",
    "AudioCleaner": "audiocleaner",
    "Vantage-Config": "vantage",
    "HolidayLights": "holidaylights",
    "Blog": "blog",
    "Employment": "employment",
    "ImmichMerge": "immichmerge",
    "DiskSpeedTest": "diskspeedtest",
    "GEM-Echo-Server": "gemecho",
    "GoogleTo1Password": "google1password",
    "coderabbit": "coderabbit",
    "pr-agent-settings": "pragent",
}
CARRIED_PATH_PINS = frozenset(
    {
        ".codecov.yml",
        ".dockerignore",
        ".editorconfig",
        ".editorconfig-checker.json",
        ".gitattributes",
        ".github/copilot-instructions.md",
        ".github/dependabot.yml",
        ".github/workflows/build-release-task.yml",
        ".github/workflows/deploy-site-task.yml",
        ".github/workflows/deploy-site.yml",
        ".github/workflows/merge-bot-pull-request.yml",
        ".github/workflows/publish-release.yml",
        ".github/workflows/test-pull-request.yml",
        ".github/workflows/validate-task.yml",
        ".gitignore",
        ".markdownlint-cli2.jsonc",
        ".python-version",
        ".vscode/tasks.json",
        "AGENTS.md",
        "AUDIT.md",
        "CLAUDE.md",
        "CODESTYLE.md",
        "CONTRIBUTING.md",
        "Docker/README.md",
        "GOVERNANCE.md",
        "HISTORY.md",
        "OPERATIONS.md",
        "README.md",
        "WORKFLOW.md",
        "codecov.yml",
        "cspell.json",
        "global.json",
        "host-tools.json",
        "repo-config/README.md",
        "repo-config/configure.sh",
        "repo-config/develop.json",
        "repo-config/main.json",
        "repo-config/operational/develop.json",
        "repo-config/settings.json",
        "spec/secrets.json",
        "version.json",
    }
)
CARRIED_TREE_PINS = frozenset({".github/skills", "lib/fleet/sh"})
ENVIRONMENT_NAME_RE = re.compile(ENVIRONMENT_NAME_PATTERN)
DEPLOYMENT_BRANCH_RE = re.compile(DEPLOYMENT_BRANCH_PATTERN)
GROUND_TRUTH_BRANCH_RE = re.compile(GROUND_TRUTH_BRANCH_PATTERN)
SECRET_NAME_RE = re.compile(SECRET_NAME_PATTERN)
SHORT_NAME_RE = re.compile(SHORT_NAME_PATTERN)
# Parses owner/repo, lowercased, from a repo's url.
# A trailing .git is stripped so it still matches GitHub's own full_name.
# A query character or a fragment character is excluded from both groups too.
# Otherwise a query string or fragment folds into the repo name instead of failing to match.
# A duplicate identity here would let spec/audit.py's fleet membership check silently shadow one entry with the other.
# `(?![\s\S])` rather than `$`, for the reason given below at the grammars.
# `$` also matches just before a trailing newline in Python.
# So a newline-padded url parsed here while a space-padded one did not, and the padding reached spec/audit.py's request path either way.
# The two segments name GitHub's own character sets rather than "anything that is not a delimiter".
# GitHub restricts an owner to letters, digits and hyphens and a repository name to letters, digits, `.`, `_` and `-`.
# It replaces anything else at creation time.
# Naming those sets therefore refuses no url that can exist.
GITHUB_URL_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?(?![\s\S])"
)
# The version-literal scan reads the four instruction documents a repo owns prose in.
# .github/copilot-instructions.md is left out, since its disproved-claims records name the revision a proof was read against by design.
VERSION_LITERAL_SCANNED = ("AGENTS.md", "GOVERNANCE.md", "CODESTYLE.md", "WORKFLOW.md")

# A three-part version, a full commit SHA, or an abbreviated one standing alone as a token.
# The lookarounds keep a dotted quad, such as an address, from matching as a version.
# An abbreviated SHA must mix a digit and a letter, so an all-letter word such as "facade" is not one.
VERSION_LITERAL = re.compile(
    r"(?<![\d.])\d+\.\d+\.\d+(?!\.?\d)"
    r"|\b[0-9a-fA-F]{40}\b"
    r"|(?<![0-9A-Za-z#_])(?=[0-9a-fA-F]{7,12}(?![0-9A-Za-z_-]))(?=[a-fA-F]*[0-9])(?=[0-9]*[a-fA-F])[0-9a-fA-F]{7,12}(?![0-9A-Za-z_-])"
)
# How faithfully a carried unit is checked, per spec/fidelity-model.md, defaulting to presence.
FIDELITIES = ("presence", "intent", "verbatim", "interface")
# The keys an interface unit's `contract` may carry (kept in sync with files.schema.json).
CONTRACT_KEYS = {
    "requiredJobKeys",
    "requiredCheckName",
    "artifactNameToken",
    "requireTokens",
    "requireEventTypes",
    "requireTokensInJob",
    "forbidTokensInJob",
    "verbatimJobs",
}

# A driftNote names a check as a parenthesized id, "(hugo.generator.pinned)", anywhere in the note.
CHECK_ID_RE = re.compile(r"\(([a-z][a-z0-9-]*(?:\.[a-z0-9-]+)+)\)")
FILE_NAME_EXTENSIONS = frozenset(
    (
        *("json", "jsonc", "json5", "yml", "yaml", "md", "toml", "py", "sh", "ps1", "txt"),
        *("cfg", "ini", "lock", "xml", "config", "props", "targets", "csproj", "mjs", "js"),
        *("zip", "ts", "cs", "sln", "slnx", "ruleset", "editorconfig", "gitignore"),
        *("code-workspace", "psm1", "psd1", "html", "css"),
    )
)


def driftnote_check_ids(note: str, is_known: Callable[[str], bool]) -> list[str]:
    """The check ids a driftNote names in parentheses, leaving out a file name such as (cspell.json).

    A file name has an id's dotted shape. A token is an id where `is_known` accepts it.
    Otherwise it is a file name where its last segment is a file extension, and an id for any other ending.
    So a known id ending in an extension stays an id, and a misspelled id still fails.
    """
    named: list[str] = CHECK_ID_RE.findall(note)
    return [
        cid for cid in named if is_known(cid) or cid.rsplit(".", 1)[-1] not in FILE_NAME_EXTENSIONS
    ]


CHECK_SCOPES = ("repo", "baseline", "file")
CHECK_KEYS = {"id", "family", "description", "spec", "hub", "scope", "ground", "suppression"}
CHECK_KEYS |= {"module", "function", "helpers"}
CHECK_ARITY = {"repo": 1, "baseline": 2, "file": 2}


@functools.cache
def _parsed_functions(path: pathlib.Path) -> dict[str, list[tuple[str, str]]]:
    """`{name: [(parameter, kind)]}` for each top-level function in the file at `path`, kind being posonly, positional, or kwonly."""
    out: dict[str, list[tuple[str, str]]] = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.FunctionDef):
            out[node.name] = [(a.arg, "posonly") for a in node.args.posonlyargs]
            out[node.name] += [(a.arg, "positional") for a in node.args.args]
            out[node.name] += [(a.arg, "kwonly") for a in node.args.kwonlyargs]
    return out


def spec_functions(module: str) -> dict[str, list[tuple[str, str]]] | None:
    """Each top-level function spec/<module>.py defines with its parameters, read without importing it.

    None where no such file exists, so a registry naming a module that is absent is reported, not raised.
    """
    path = ROOT / "spec" / f"{module}.py"
    if not path.is_file():
        return None
    return _parsed_functions(path.resolve())


def check_callable(check: dict[str, Any]) -> tuple[Any, Any]:
    """`(module, function)` a checks.json entry names, spec/audit.py's check_function and the shape check both reading it here.

    An absent module is `audit`, spec/audit.py itself. An absent function is `check_<id>`, each dot and hyphen as an underscore.
    """
    derived = f"check_{re.sub(r'[.-]', '_', str(check.get('id')))}"
    return check.get("module", "audit"), check.get("function", derived)


def check_callable_errors(
    check: dict[str, Any],
    where: str,
    functions: Callable[[str], dict[str, list[tuple[str, str]]] | None] = spec_functions,
) -> list[str]:
    """A checks.json entry's module, function, and helpers, each resolving as spec/audit.py's check_function reads them."""
    module: object
    name: object
    cid: object
    (module, name), cid = check_callable(check), check.get("id")
    if (
        not isinstance(module, str)
        or not module.isidentifier()
        or "module" in check
        and module == "audit"
    ):
        return [
            f"{where} module must name a spec/ module other than audit, which leaving module out names"
        ]
    defined = functions(module)
    if defined is None:
        return [f"{where} module '{module}' is not a file spec/{module}.py"]
    if "function" not in check and not isinstance(cid, str):
        return []
    if not isinstance(name, str) or not name.isidentifier():
        return [f"{where} function must be a Python identifier"]
    if name not in defined:
        return [f"{where} names function '{name}', which spec/{module}.py does not define"]
    helpers: object = check.get("helpers", [])
    if not isinstance(helpers, list) or not all(isinstance(h, str) for h in helpers):
        return [f"{where} helpers must be a list of spec/audit.py function names"]
    if helpers and "module" not in check:
        return [f"{where} helpers applies only to a check naming a module"]
    kinds = dict(defined[name])
    for helper in helpers:
        if helper not in (functions("audit") or {}):
            return [f"{where} helper '{helper}' is no function spec/audit.py defines"]
        if helper not in kinds:
            return [f"{where} helper '{helper}' is no parameter of {name}"]
        if kinds[helper] == "posonly":
            return [
                f"{where} helper '{helper}' is positional-only in {name}, so no keyword reaches it"
            ]
    scope: object = check.get("scope")
    arity = CHECK_ARITY.get(scope) if isinstance(scope, str) else None
    positional = [a for a, kind in defined[name] if kind != "kwonly"]
    rest = [a for a in kinds if a not in helpers]
    if arity is not None and (len(rest) != arity or positional[:arity] != rest):
        called = "the run" if arity == 1 else "the run, then the path"
        return [
            f"{where} {name} must take {called} as its first positional parameter(s) and nothing else besides its helpers, since a {scope} check is called that way"
        ]
    return []


TEMPLATE_REPOSITORY_URL = "https://github.com/ptr727/ProjectTemplate"


def is_sentence(text: str) -> bool:
    """True where text opens with a capital and closes with a full stop, the form a tool description takes."""
    return text[0].isupper() and text.endswith(".")


def _bracket_matches(text: str, open_char: str, close_char: str) -> dict[int, int]:
    """Map from each open_char index in text to the index just past its balanced close_char.

    A character class like `[^\\]]*` cannot count depth. It stops at the first close and misses a link
    label carrying its own nested brackets, e.g. `[API [docs]](url)`. Counting only open_char/close_char
    nesting, ignoring the other bracket type, needs one such map per bracket type rather than one pass
    mixing both. Built with a single left-to-right stack pass over the whole text rather than one depth-
    counting scan per open position. Re-scanning from every unmatched open is what made a prior version of
    this walk O(N^2) on a run of N unmatched opens. A close pops the most recently pushed open. That is the same pairing a fresh depth count from
    that open would find. So this is one pass rather than N passes. An open with no closing partner, or a close with
    nothing open, is left out of the map, same as before.

    A backslash-escaped delimiter (`\\[`, `\\]`, `\\(`, `\\)`) is skipped rather than pushed or popped,
    matching Markdown's own escaping rule. So a literal bracket inside a label does not corrupt the nesting
    count.
    """
    stack: list[int] = []
    matches: dict[int, int] = {}
    escaped = False
    for i, c in enumerate(text):
        if escaped:
            escaped = False
        elif c == "\\":
            escaped = True
        elif c == open_char:
            stack.append(i)
        elif c == close_char and stack:
            matches[stack.pop()] = i + 1
    return matches


def contains_description_markdown_link(text: str) -> bool:
    """Whether `text` carries a `[text](url)` or `[text][ref]` use, brackets/parens balanced.

    A description-shaped link use inside one short string, not the carried-link regexes above, which find a
    definition's target inside a whole document.
    """
    bracket_close = _bracket_matches(text, "[", "]")
    paren_close = _bracket_matches(text, "(", ")")
    i, n = 0, len(text)
    while i < n:
        if text[i] != "[":
            i += 1
            continue
        label_end = bracket_close.get(i)
        if label_end is None:
            i += 1
            continue
        if label_end < n and text[label_end] == "(" and label_end in paren_close:
            return True
        if label_end < n and text[label_end] == "[" and label_end in bracket_close:
            return True
        # This span is not itself a link.
        # A nested bracket run starting inside it may still be one, e.g. `[[docs](url)]`.
        # Retry one character in rather than skipping past the whole span.
        i += 1
    return False


def load(rel: str) -> Any:
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def is_str_list(v: object) -> TypeGuard[list[str]]:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def investigate_tracking_errors(label: str, entry: dict[str, Any]) -> list[str]:
    """Require a tracking value on an `investigate` disposition, the one disposition that names no outcome.

    Every other value in the vocabulary states what happens to the divergence, where this one states that nobody has decided yet. With `tracking` null beside it the ledger records a decision as owed while naming nowhere it is being made. The deferral therefore reads as an omission instead. The field stays optional under every other disposition, which already names its own outcome.
    """
    if entry.get("disposition") != "investigate":
        return []
    tracking: object = entry.get("tracking")
    if isinstance(tracking, str) and tracking.strip():
        return []
    return [
        f"divergences.json: {label} disposition 'investigate' requires a non-empty tracking value naming where the pending decision is being made, such as 'owner/repo#123'. Where no decision is pending, record the disposition that names the outcome rather than a tracking value written to satisfy this check"
    ]


def escapes_repo_root(value: str) -> bool:
    """Whether `ROOT / value` could resolve outside ROOT on some host.

    `PurePosixPath` alone misses a backslash (Windows treats it as a separator, though POSIX reads it as one filename). It also misses a Windows drive letter such as `C:`.
    A drive is refused in any component rather than only the first.
    This is because joining one Windows reads as a drive, such as `C:x` or `1:x`, onto a Windows path discards everything joined before it.
    """
    parts = pathlib.PurePosixPath(value).parts
    return (
        not value
        or value.startswith("/")
        or "\\" in value
        or any(pathlib.PureWindowsPath(part).drive for part in parts)
        or ".." in parts
    )


def reduces_to_repo_root(value: str) -> bool:
    """Whether `value` reduces to the repository root under POSIX path rules.

    A raw-string compare against "." accepts "./" and ".///.", which the schema also allows and which `scripts/carry.py` then refuses. So a manifest author gets a green validator and a failing carrier. Backslash and drive-letter spellings are `escapes_repo_root`'s subject and are not read here.
    """
    return pathlib.PurePosixPath(value) == pathlib.PurePosixPath(".")


def symlinked_component(root: pathlib.Path, value: str) -> str | None:
    """The first component of `root / value`, as a path relative to `root`, that is a symlink, or None.

    `scripts/carry.py` refuses a tree path with any symlinked component, while `is_dir()` follows one. So without this the validator accepts a source the carrier refuses on every host.
    """
    current = root
    for part in pathlib.PurePosixPath(value).parts:
        current /= part
        if current.is_symlink():
            return current.relative_to(root).as_posix()
    return None


def canonical_file_in_root(rel_path: str) -> bool:
    """Whether `ROOT / rel_path` resolves, symlinks followed, to an existing file under ROOT.

    A tracked symlink whose target escapes ROOT passes a bare `Path.is_file()` the same way a real file would, since both follow the link.
    """
    try:
        resolved = (ROOT / rel_path).resolve(strict=True)
    except OSError:
        return False
    return resolved.is_file() and resolved.is_relative_to(ROOT)


def scripts_module(name: str) -> ModuleType:
    """The hub's `scripts/<name>.py`, imported on first use rather than at module import.

    Lazily, because the scripts directory is not on the path of a plain `python3 spec/resolve_description.py`.
    """
    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.append(scripts)
    return importlib.import_module(name)


def agent_policy_module() -> ModuleType:
    """`scripts/agent_policy.py`, through scripts_module."""
    return scripts_module("agent_policy")


def agent_policy_errors_for_repo(repo: dict[str, Any], name: str, model: str) -> list[str]:
    """The renderer's refusal for a registry entry's optional `agentPolicy`, which repo-config/configure.sh would otherwise meet at apply time.

    Presence is the test rather than truthiness, so a declared null reaches the renderer and is refused there.
    """
    if "agentPolicy" not in repo:
        return []
    module = agent_policy_module()
    try:
        module.render({"repos": [repo]}, name, model)
    except module.Refusal as exc:
        text = str(exc)
        prefix = f"{name}: "
        return [text if text.startswith(prefix + "agentPolicy") else f"{prefix}agentPolicy {text}"]
    return []


def environment_errors_for_repo(repo: dict[str, Any], name: str) -> list[str]:
    """Shape errors for a registry entry's optional `environments` (a repo using no deployment environment declares none).

    Absence is not checked, since most of the fleet uses no environment. What is checked is that:
    - a declared entry carries the `name` and `branchPolicy` that repo-config/configure.sh's check mode always reads
    - `branches` is present exactly when `branchPolicy` is "custom"
    - a `secrets` or `variables` list, where declared, holds GitHub names

    That check mode reads that condition in both directions.
    "none" names no branch set, since it admits every ref, so a `branches` beside it would be a declaration
    nothing compares against.

    Presence (`"branches" in env`) is the test rather than truthiness. So a declared empty list under "custom" is
    read as declaring that the environment allows nothing, rather than as absent. configure.sh then asserts that the environment allows nothing.
    Presence is the test for the field itself too, matching description_errors_for_repo. An explicit
    `"environments": null` is declared-but-invalid, not absent, so it reaches the list check below rather than
    passing as a repo that declares none.
    """
    if "environments" not in repo:
        return []
    envs: object = repo["environments"]
    if not isinstance(envs, list):
        return [f"{name}: environments must be a list"]
    errors: list[str] = []
    seen: set[str] = set()
    for i, env in enumerate(envs):
        where = f"{name}: environments[{i}]"
        if not isinstance(env, dict):
            errors.append(f"{where} must be an object")
            continue
        env_name: object = env.get("name")
        if not isinstance(env_name, str) or not env_name:
            errors.append(f"{where} missing or empty 'name'")
        # The grammar rather than a padding test, per ENVIRONMENT_NAME_PATTERN, because what reaches the consumer depends on which padding it is.
        # A trailing space survives into a name that matches no live environment.
        # A trailing newline is eaten by command substitution on the way.
        # A zero-width space fails exactly like the first while no whitespace test names it.
        # A blank name lands here rather than on the branch above.
        # This is because it is a non-empty string of the wrong shape.
        # Reading it as absent needs the notion of whitespace this grammar exists to drop.
        elif not ENVIRONMENT_NAME_RE.search(env_name):
            errors.append(
                f"{where} name {env_name!r} is not one line of printable ASCII with no leading or trailing space"
            )
        elif env_name in seen:
            # Two entries for one environment would have configure.sh assert the same live state twice, against declarations that may disagree.
            errors.append(f"{where} duplicate environment '{env_name}'")
        else:
            seen.add(env_name)
        errors.extend(environment_name_list_errors(env, where))
        # Absence is reported as absence rather than through the value branch.
        # That branch's repr of a missing field differs from the valid value "none" by case alone.
        if "branchPolicy" not in env:
            errors.append(f"{where} missing 'branchPolicy' (expected {', '.join(BRANCH_POLICIES)})")
            continue
        policy: object = env["branchPolicy"]
        if policy not in BRANCH_POLICIES:
            errors.append(
                f"{where} branchPolicy {policy!r} invalid (expected {', '.join(BRANCH_POLICIES)})"
            )
            continue
        branches: object = env.get("branches")
        if policy == "custom":
            if "branches" not in env:
                errors.append(f"{where} branchPolicy custom must declare 'branches'")
            elif not isinstance(branches, list) or not all(
                isinstance(b, str) and b for b in branches
            ):
                errors.append(f"{where} branches must be a list of non-empty strings")
            # A declared branch name reaches its comparison the same way.
            # It therefore takes a grammar of its own for the reason given at DEPLOYMENT_BRANCH_PATTERN rather than one borrowed from the name above.
            elif malformed := [b for b in branches if not DEPLOYMENT_BRANCH_RE.search(b)]:
                errors.append(
                    f"{where} branches {malformed!r} are not printable ASCII with no spaces"
                )
            # Both sides are sorted and joined by configure.sh before comparing.
            # A name declared twice therefore makes the joined declaration longer than any live set can be.
            # Such a name reports as drift on an environment that has none.
            elif duplicates := sorted(
                b for b, count in collections.Counter(branches).items() if count > 1
            ):
                errors.append(f"{where} branches {duplicates!r} are declared more than once")
        elif "branches" in env:
            errors.append(
                f"{where} branchPolicy {policy} names no branch set, so it must not declare 'branches'"
            )
    return errors


def name_list_errors(names: object, label: str, kind: str) -> list[str]:
    """Shape errors for one declared list of GitHub secret or variable names, which `label` names."""
    if not isinstance(names, list):
        return [f"{label} must be an array of {kind} names"]
    return [
        f"{label} entry {s!r} is not a GitHub {kind} name ({SECRET_NAME_SHAPE})"
        for s in names
        if not isinstance(s, str) or not SECRET_NAME_RE.search(s)
    ]


def forbidden_environment_names(repo: dict[str, Any], forbids: Iterable[str]) -> list[str]:
    """Each forbidden name a registry entry's environment lists declare, sorted.

    spec/audit_environments.py reports such a name missing until it is stored, and forbidden once it is.
    A declaration naming one can never pass, so it is refused here, as a requiredSecrets one is.
    """
    envs: object = repo.get("environments")
    declared = {
        s
        for env in (envs if isinstance(envs, list) else [])
        if isinstance(env, dict)
        for key in ("secrets", "variables")
        if isinstance(env.get(key), list)
        for s in env[key]
        if isinstance(s, str)
    }
    return sorted(declared & set(forbids))


def environment_name_list_errors(env: dict[str, Any], where: str) -> list[str]:
    """Shape errors for one environment entry's optional `secrets` and `variables` name lists.

    spec/audit_environments.py compares each list exactly against the names the environment's store holds.
    So a padded or lower-case name would be reported missing on every run, as a requiredSecrets one would be.
    GitHub names a variable by the rules it names a secret by, so SECRET_NAME_PATTERN shapes both lists.
    Presence is the test, for the reason requiredSecrets gives: absence declares that the store holds nothing.
    """
    errors: list[str] = []
    for key, kind in (("secrets", "secret"), ("variables", "variable")):
        if key not in env:
            continue
        errors.extend(name_list_errors(env[key], f"{where} {key}", kind))
    return errors


def ground_truth_branch_errors_for_repo(repo: Any, name: str) -> list[str]:
    """Shape errors for a registry entry's optional `groundTruthBranch` (a repo reading "main" declares none).

    Presence is the test rather than truthiness, matching description_errors_for_repo.
    That is because spec/audit.py's ground_branch_of() also defaults only on absence, at both the entry level
    and the registry defaults level it resolves through.
    A declared `""` is returned and then addressed, rather than being replaced by "main".

    spec/audit.py, spec/fidelity_honesty.py and spec/workflow_reuse.py each concatenate the value straight into a
    request path and a `?ref=` query value. So the grammar is what makes the declared value and the addressed one
    the same string.
    """
    if "groundTruthBranch" not in repo:
        return []
    ground: object = repo["groundTruthBranch"]
    if not isinstance(ground, str) or not GROUND_TRUTH_BRANCH_RE.search(ground):
        shape = GROUND_TRUTH_BRANCH_SHAPE
        return [f"{name}: groundTruthBranch {ground!r} does not address unencoded ({shape})"]
    return []


def in_place_consumer_errors_for_repo(repo: dict[str, Any], name: str, model: object) -> list[str]:
    """Errors in a registry entry's `inPlaceConsumer`, which an operational repo owes and no other repo declares.

    A service or a tool carries the `name` spec/audit.py looks for in the repo's own declaration.
    The maintainer kind names itself, so it carries none.
    """
    if model != "operational":
        if "inPlaceConsumer" in repo:
            return [
                f"{name}: inPlaceConsumer is declared with workflowModel {model!r}, and only an operational repo declares one"
            ]
        return []
    kinds = " or ".join(IN_PLACE_CONSUMER_KINDS)
    if "inPlaceConsumer" not in repo:
        return [f"{name}: operational repo must declare inPlaceConsumer (kind {kinds})"]
    consumer: object = repo["inPlaceConsumer"]
    if not isinstance(consumer, dict) or consumer.get("kind") not in IN_PLACE_CONSUMER_KINDS:
        return [f"{name}: inPlaceConsumer {consumer!r} must be an object whose kind is {kinds}"]
    if consumer["kind"] == "maintainer":
        return (
            [f"{name}: inPlaceConsumer of kind maintainer takes no key but kind"]
            if set(consumer) != {"kind"}
            else []
        )
    label: object = consumer.get("name")
    if set(consumer) != {"kind", "name"} or not isinstance(label, str) or not label.strip():
        return [
            f"{name}: inPlaceConsumer of kind {consumer['kind']} takes a non-empty name and no other key"
        ]
    return []


def check_registry_errors(
    registry: object, types: dict[str, Any], repos: dict[str, Any]
) -> list[str]:
    """spec/checks.json's shape, and every check id a driftNote names resolving against it or the catalog."""
    checks: object = registry.get("checks") if isinstance(registry, dict) else None
    if not isinstance(checks, list):
        return ["checks.json: 'checks' must be an array"]
    errors: list[str] = []
    ids: set[str] = set()
    # A file check runs only on what a baseline check before it in its run has read, on the hub's filtered run too.
    unread: dict[int, str] = {}
    for hub_run in (False, True):
        read = False
        for i, check in enumerate(checks):
            if not isinstance(check, dict) or (hub_run and check.get("hub") is not True):
                continue
            read = check.get("scope") == "baseline" or (read and check.get("scope") == "file")
            if check.get("scope") == "file" and not read:
                unread.setdefault(i, "the hub's run" if hub_run else "its run")
    for i, run in sorted(unread.items()):
        errors.append(
            f"checks.json: checks[{i}] is a file check with no baseline check before it in {run}"
        )
    for i, check in enumerate(checks):
        where = f"checks.json: checks[{i}]"
        if not isinstance(check, dict):
            errors.append(f"{where} must be an object")
            continue
        cid: object = check.get("id")
        if not isinstance(cid, str) or not CHECK_ID_RE.fullmatch(f"({cid})"):
            errors.append(f"{where} id {cid!r} is not a dotted lowercase check id")
        elif cid in ids:
            errors.append(f"{where} id '{cid}' is declared more than once")
        else:
            ids.add(cid)
        for key in ("family", "description", "spec"):
            value: object = check.get(key)
            if not isinstance(value, str) or not value.strip() or "\n" in value:
                errors.append(f"{where} {key} must be a one-line, non-empty string")
        if isinstance(check.get("spec"), str) and not (ROOT / check["spec"]).is_file():
            errors.append(f"{where} spec '{check['spec']}' is not a file in this repository")
        if not isinstance(check.get("hub"), bool):
            errors.append(f"{where} hub must be true or false")
        if check.get("scope") not in CHECK_SCOPES:
            errors.append(f"{where} scope must be one of {', '.join(CHECK_SCOPES)}")
        if not isinstance(check.get("ground", True), bool):
            errors.append(f"{where} ground must be true or false")
        elif check.get("ground") is False and check.get("scope") != "repo":
            errors.append(f"{where} ground false applies only to a repo check")
        unknown = sorted(set(check) - CHECK_KEYS)
        if unknown:
            errors.append(f"{where} carries unknown key(s) {', '.join(unknown)}")
        errors.extend(check_callable_errors(check, where))
        suppression: object = check.get("suppression")
        ending: object = suppression.get("endsWithType", 0) if isinstance(suppression, dict) else 0
        named = isinstance(ending, str) and ending in types.get("types", {})
        if "suppression" in check and not (ending is None or named):
            errors.append(f"{where} suppression.endsWithType must name a project type or be null")
    catalog: set[object] = {
        c.get("id") for t in types.get("types", {}).values() for c in t.get("checks", [])
    }
    catalog |= {
        c.get("id") for d in types.get("crossCutting", {}).values() for c in d.get("checks", [])
    }
    for repo in repos.get("repos", []):
        notes: object = repo.get("driftNotes") if isinstance(repo, dict) else None
        for note in notes if isinstance(notes, list) else []:
            for cid in driftnote_check_ids(
                note if isinstance(note, str) else "", (ids | catalog).__contains__
            ):
                if cid not in ids | catalog:
                    errors.append(
                        f"{repo.get('name')}: driftNote names check '{cid}', which neither spec/checks.json nor spec/project-types.json defines"
                    )
    return errors


def python_directories_errors_for_repo(repo: dict[str, Any], name: str) -> list[str]:
    """Shape errors for a registry entry's optional `pythonDirectories` (a repo declaring none passes none).

    Each entry must already be the canonical, repository-relative form that
    .github/actions/python-directories/python_directories.py's normalize() would resolve it to.
    This is because spec/audit.py's cross-check compares the registry value against a caller's declared
    `python-directories` value with no further normalization on the registry side. A value this
    function would accept but normalize() would rewrite (a trailing slash, a redundant `./`)
    would read as clean here. It would then mismatch every caller that already wrote it in canonical
    form. That is why the checks below mirror normalize()'s refusals plus an exact-normpath
    equality test rather than reusing normalize() itself and trusting its rewrite.

    Presence is the test rather than truthiness, matching description_errors_for_repo, so a
    declared `pythonDirectories: []` is reported rather than read as an undeclared field.
    """
    if "pythonDirectories" not in repo:
        return []
    dirs: object = repo["pythonDirectories"]
    if not isinstance(dirs, list) or not dirs:
        return [f"{name}: pythonDirectories must be a non-empty array of directory paths"]
    errors: list[str] = []
    seen: set[str] = set()
    for d in dirs:
        if not isinstance(d, str) or not d.strip():
            errors.append(f"{name}: pythonDirectories entry {d!r} must be a non-empty string")
            continue
        if d != d.strip():
            errors.append(
                f"{name}: pythonDirectories entry {d!r} carries leading/trailing whitespace"
            )
            continue
        if "\t" in d:
            errors.append(f"{name}: pythonDirectories entry {d!r} must not hold a tab")
            continue
        if d.startswith("/") or "\\" in d:
            errors.append(
                f"{name}: pythonDirectories entry '{d}' must be a repository-relative path with forward slashes"
            )
            continue
        if ".." in d.split("/"):
            errors.append(
                f"{name}: pythonDirectories entry '{d}' must not step outside the repository"
            )
            continue
        if d != posixpath.normpath(d):
            errors.append(
                f"{name}: pythonDirectories entry '{d}' is not normalized (expected '{posixpath.normpath(d)}')"
            )
            continue
        if d in seen:
            errors.append(f"{name}: pythonDirectories entry '{d}' is declared more than once")
            continue
        seen.add(d)
    types_decl: object = repo.get("types")
    types_list = types_decl if isinstance(types_decl, list) else []
    if "python" not in types_list:
        errors.append(f"{name}: pythonDirectories declared but types does not include 'python'")
    return errors


def description_errors_for_repo(repo: dict[str, Any], name: str) -> list[str]:
    """The per-repo optional-field guard: an explicit `"description": null` is declared-but-invalid, not absent.

    Presence (`"description" in repo`) is the test, not `repo.get("description") is not None`, so a `null` reaches
    description_errors() rather than being read as though the field were never declared.
    """
    if "description" not in repo:
        return []
    return description_errors(name, repo["description"])


def profile_errors(
    name: str, profiles_decl: object, repo_types: Container[str], type_defs: Any
) -> list[str]:
    """Errors for a cataloged entry's `profiles`, each naming one of the repo's types and a profile it allows.

    Python is refused by name rather than by its empty allowed list, per spec/type-model.md. Its profile belongs to
    each declared directory and is read from that directory's pyproject.toml shape, so a registry value can only
    restate or contradict it. CI runs no JSON-schema validation, so the shape is guarded here rather than crashing on
    .items().
    """
    if not isinstance(profiles_decl, dict):
        return [f"{name}: profiles must be an object mapping a type to its profile"]
    errors = []
    for tname, prof in profiles_decl.items():
        allowed: Any = type_defs.get(tname, {}).get("profiles", [])
        if tname == "python":
            errors.append(
                f"{name}: profiles declares 'python', but a Python profile belongs to each pythonDirectories "
                "entry and is read from its pyproject.toml shape, so remove it"
            )
        elif tname not in repo_types:
            errors.append(f"{name}: profile declared for '{tname}', not one of the repo's types")
        elif tname in type_defs and prof not in allowed:
            errors.append(
                f"{name}: type '{tname}' profile '{prof}' not in its allowed profiles {allowed or '[]'}"
            )
    return errors


def description_errors(name: str, desc: object) -> list[str]:
    """Shape errors for a registry entry's optional `description` (GOVERNANCE.md "Repository Details").

    Absence is not checked here, since the field is optional. `desc` is only passed in once a repo declares it.

    Link-free is enforced because of an asymmetry in spec/audit_markdown.py's description_findings().
    It strips Markdown links from the README's own tagline before comparing. It never re-strips the declared field it compares that tagline against. A
    declared value carrying a link would therefore report as a permanent readme mismatch. In addition, repo-config/
    configure.sh would push the literal Markdown source to GitHub's About panel, which does not render it.

    Already trimmed and single-line is enforced so the registry's own text already reads as exactly what every
    mirror carries. The check does so rather than relying on the whitespace-stripping spec/audit.py and repo-config/configure.sh
    each do defensively to keep agreeing with each other.
    """
    if not isinstance(desc, str) or not desc.strip():
        return [f"{name}: description must be a non-empty string"]
    if desc != desc.strip() or "\n" in desc or "\r" in desc:
        return [
            f"{name}: description must be plain single-line text with no leading or trailing whitespace"
        ]
    if contains_description_markdown_link(desc):
        return [f"{name}: description carries Markdown links - keep it link-free plain text"]
    if len(desc) > 100:
        return [f"{name}: description is {len(desc)} characters, over the 100-char limit"]
    return []


def github_identity(url: object) -> str | None:
    """The `<owner>/<repo>` spec/audit.py addresses, or None where the url is not one this fleet can address.

    One definition rather than two. spec/audit.py's repo_slug() took the last two path segments of the raw value.
    A trailing `.git`, which GITHUB_URL_RE makes optional and strips for the identity, therefore survived into every
    `repos/{slug}/...` request. A padded url also passed a check made on `.strip()` while the request kept the
    padding. A validator can only be as strict as its consumer where the two read the value the same way.
    So the consumer calls this rather than re-deriving a looser answer of its own.

    Case is preserved, since the slug is what the audit prints and addresses. The identity comparison that dedupes
    the registry lowercases this result itself, at the one place that needs a case-insensitive answer.
    """
    match = GITHUB_URL_RE.match(url) if isinstance(url, str) else None
    if match is None:
        return None
    owner, repo = match.group(1), match.group(2)
    # GitHub decodes and then normalizes a dot segment, so a segment that is nothing but dots is refused rather than addressed.
    # The owner class above already refuses one, which is the position it mattered in.
    # Measured against the live API, `repos/../rate_limit` returned 200 with the rate-limit document and `repos/../..` returned the API root.
    # Percent-encoding is no defense, since `repos/%2e%2e/rate_limit` returned 200 the same way.
    # The repo class admits `.`, so only that position reaches this check.
    # It is refused for a narrower reason.
    # `repos/ptr727/../rate_limit` returned 404 rather than a different document.
    # But the normalization eats a segment either way.
    # What a read addresses therefore stops being decided by the declaration and starts being decided by the shape of that read.
    # The check is here rather than in the pattern because a character class cannot say "not only dots".
    # Only `.` and `..` normalize, so refusing a segment that is nothing but dots is the whole of it.
    # `..a`, `.github` and `v1.0` are untouched.
    if repo.strip(".") == "":
        return None
    return f"{owner}/{repo}"


def fidelity_text_module() -> ModuleType:
    """`spec/fidelity_text.py`, imported on first use rather than at module import.

    Lazily, because it imports markdown-it-py and spec/resolve_description.py imports this module
    under a plain `python3` for description_errors alone.
    """
    import fidelity_text

    return fidelity_text


def markdown_section(text: str, name: str) -> str:
    """Return one level-two Markdown section, excluding its heading, or "" where `text` has none."""
    span: tuple[int, int | None] | None = fidelity_text_module().section_span(text, name)
    if span is None:
        return ""
    return "\n".join(text.split("\n")[span[0] + 1 : span[1]])


def carried_link_errors(root: pathlib.Path, baseline: Collection[object]) -> list[str]:
    """Reject links that stop being truthful when their Markdown source is carried.

    The text read is the hub copy a carrier adapts, and its links resolve where the carried file lands.
    """
    universal = {
        item["path"]
        for item in baseline
        if isinstance(item, dict)
        and isinstance(item.get("path"), str)
        and item.get("appliesTo", "*") == "*"
    }
    errors = []
    for item in baseline:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            continue
        source: str = item["path"]
        read = hub_copy(item, source)
        path = root / read
        if not source.endswith(".md") or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        sections: object = item.get("sections", [])
        regions: list[tuple[str, str]] = []
        if item.get("fidelity") in ("intent", "verbatim") and (
            item.get("whole") is True or not sections
        ):
            regions.append(("whole file", text))
        for section in sections if isinstance(sections, list) else []:
            if isinstance(section, dict) and section.get("fidelity") == "verbatim":
                name: object = section.get("name")
                if isinstance(name, str):
                    regions.append((f"section '{name}'", markdown_section(text, name)))
        for region, body in regions:
            targets: list[str] = fidelity_text_module().link_targets(body)
            for target in targets:
                repository_target = target.split("#", 1)[0]
                is_template_link = (
                    repository_target == TEMPLATE_REPOSITORY_URL
                    or repository_target.startswith(f"{TEMPLATE_REPOSITORY_URL}/")
                )
                if is_template_link:
                    errors.append(
                        f"files.json: {read} {region} links to the template repository "
                        f"at '{target}'"
                    )
                    continue
                relative_target = target.split("#", 1)[0]
                if (
                    not relative_target
                    or "://" in relative_target
                    or relative_target.startswith(("mailto:", "#"))
                ):
                    continue
                resolved = posixpath.normpath(
                    posixpath.join(posixpath.dirname(source), relative_target)
                )
                if resolved not in universal:
                    errors.append(
                        f"files.json: {read} {region} links to relative target "
                        f"'{relative_target}', which is not universally carried"
                    )
    return errors


def hub_copy(item: dict[str, Any], path: str) -> str:
    """The hub file a carrier adapts for this entry, its `reference` where it names one and otherwise its own path."""
    reference: object = item.get("reference")
    return reference if isinstance(reference, str) and reference else path


def placeholder_errors(root: pathlib.Path, baseline: Iterable[object]) -> list[str]:
    """Reject a declared placeholder its canonical file does not contain.

    A carrier fills each declared token per repository, so a token the hub's text has dropped asks for a substitution nothing can make.
    The tokens sit in the hub copy a carrier adapts, its reference or else its own path, never the intentRef rationale.
    """
    errors = []
    for item in baseline:
        if not isinstance(item, dict) or "placeholders" not in item:
            continue
        path: object = item.get("path")
        if not isinstance(path, str):
            continue
        declared: object = item["placeholders"]
        if not is_str_list(declared):
            errors.append(f"files.json: {path} placeholders must be an array of strings")
            continue
        source = hub_copy(item, path)
        canonical = root / source
        if not canonical.is_file():
            errors.append(f"files.json: {path} declares placeholders but {source} is not a file")
            continue
        text = canonical.read_text(encoding="utf-8", errors="replace")
        for token in declared:
            if token not in text:
                errors.append(
                    f"files.json: {path} placeholder '{token}' does not occur in {source}"
                )
    return errors


def version_literal_errors(root: pathlib.Path) -> list[str]:
    """Reject a three-part version or commit SHA anywhere in the hub's own instruction documents.

    Verbatim sections are scanned too, since spec/audit.py excises them on every downstream run and
    every carrier inherits their bytes. So a literal there has to be stopped before it merges here.
    """
    errors = []
    for source in VERSION_LITERAL_SCANNED:
        path = root / source
        if not path.is_file():
            continue
        literals: list[str] = sorted(
            set(VERSION_LITERAL.findall(path.read_text(encoding="utf-8", errors="replace")))
        )
        if literals:
            errors.append(
                f"{source}: names a three-part version or a commit SHA ({', '.join(literals)}); "
                "write the example with a placeholder such as 1.0.N "
                "(GOVERNANCE.md, Documentation Style Conventions)"
            )
    return errors


def model_tier_errors(root: pathlib.Path) -> list[str]:
    """Hold spec/model-tiers.json to its own invariants and AGENTS.md's tier table to it.

    The table is prose a session reads, and the JSON is data the model-tier-guard hook reads. A
    model release editing only one would leave the hook refusing a model the rule no longer names,
    or allowing the one it now names. AGENTS.md is carried, so the table cannot be
    a generated include region, and an equality check is what keeps the two in step instead.
    """
    try:
        config: Any = json.loads((root / "spec/model-tiers.json").read_text(encoding="utf-8"))
        tiers: object = config["tiers"]
        reserved: object = config["maintainerOnly"]
        default: object = config["defaultTier"]
        tools: object = config["tools"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [
            f"spec/model-tiers.json: cannot read tiers, maintainerOnly, defaultTier, and tools ({exc})"
        ]
    if not is_str_list(tiers) or not isinstance(tools, dict):
        return ["spec/model-tiers.json: tiers must be a list of strings and tools an object"]
    errors = []
    if len(set(tiers)) != len(tiers):
        errors.append("spec/model-tiers.json: tiers must not repeat a name")
    if reserved not in tiers:
        errors.append(f"spec/model-tiers.json: maintainerOnly {reserved!r} is not a declared tier")
    # The default is what an orchestrator dispatches at without being told otherwise, so it can never be the tier only the maintainer selects.
    if default not in tiers or default == reserved:
        errors.append(
            f"spec/model-tiers.json: defaultTier {default!r} must be a declared tier other than maintainerOnly"
        )
    rows = [
        "| Tool | " + " | ".join(f"`{t}`" for t in tiers) + " |",
        "| --- |" + " --- |" * len(tiers),
    ]
    for tool, entry in tools.items():
        if not isinstance(entry, dict):
            errors.append(f"spec/model-tiers.json: tool {tool!r} needs a name and a models object")
            continue
        models: object = entry.get("models")
        if not isinstance(models, dict) or not isinstance(entry.get("name"), str):
            errors.append(f"spec/model-tiers.json: tool {tool!r} needs a name and a models object")
            continue
        # A row with a hole leaves a tier resolving to whatever the session runs on.
        # For the default tier, that is the leak this file exists to close.
        if set(models) != set(tiers):
            errors.append(
                f"spec/model-tiers.json: tool {tool!r} must map exactly the declared tiers"
            )
            continue
        if not all(isinstance(m, str) and m for m in models.values()):
            errors.append(
                f"spec/model-tiers.json: tool {tool!r} must map each tier to a non-empty model name"
            )
            continue
        if (
            isinstance(reserved, str)
            and reserved in models
            and any(
                t != reserved and m.lower() == models[reserved].lower() for t, m in models.items()
            )
        ):
            errors.append(
                f"spec/model-tiers.json: tool {tool!r} must give maintainerOnly a model no other tier shares"
            )
            continue
        inheriting: object = entry.get("inheritingAgentTypes", [])
        if (
            not is_str_list(inheriting)
            or not all(inheriting)
            or len({t.lower() for t in inheriting}) != len(inheriting)
        ):
            errors.append(
                f"spec/model-tiers.json: tool {tool!r} inheritingAgentTypes must be a list of "
                "distinct non-empty agent type names"
            )
        rows.append(f"| {entry['name']} | " + " | ".join(f"`{models[t]}`" for t in tiers) + " |")
    agents_path = root / "AGENTS.md"
    if not agents_path.is_file():
        return errors
    agents = agents_path.read_text(encoding="utf-8").splitlines()
    try:
        start = agents.index(rows[0])
    except ValueError:
        return [*errors, f"AGENTS.md: no tier table whose header is {rows[0]!r}"]
    table = []
    for line in agents[start:]:
        if not line.startswith("|"):
            break
        table.append(line)
    if table != rows:
        errors.append(
            "AGENTS.md: the Model Tiers table does not match spec/model-tiers.json, expected "
            + " / ".join(rows[2:])
        )
    return errors


def utf8_console() -> None:
    """Write the console streams as UTF-8, whatever the host code page is.

    A registry name or a quoted path can carry a character a Windows ANSI code page cannot encode,
    which would crash the report naming it. A stream without `reconfigure` is one a test harness
    substituted.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def secret_scope_errors(secrets: dict[str, Any], repos: dict[str, Any]) -> list[str]:
    """Each secret name a baseline, a mechanism, or a registry requiredSecrets list requires has a declared scope.

    A name with none is an error, so a new secret is classified explicitly and never by a silent default.
    A scope outside secret_names.SECRET_SCOPES is an error too, since configure.sh derives a file name from it.
    """
    scopes: object = secrets.get("secretScopes")
    if not isinstance(scopes, dict):
        return ["secrets.json: 'secretScopes' is not an object"]
    errors = [
        f"secrets.json: secretScopes['{name}'] must be one of {', '.join(secret_names.SECRET_SCOPES)}"
        for name, scope in scopes.items()
        if scope not in secret_names.SECRET_SCOPES
    ]
    required: dict[str, str] = {}
    sets: list[tuple[str, object]] = [("baseline", secrets.get("baseline"))]
    mechanisms: object = secrets.get("mechanisms")
    sets += [
        (f"mechanism '{m}'", v)
        for m, v in (mechanisms if isinstance(mechanisms, dict) else {}).items()
    ]
    for label, entry in sets:
        requires: object = entry.get("requires") if isinstance(entry, dict) else None
        for name in requires if isinstance(requires, list) else []:
            if isinstance(name, str):
                required.setdefault(name, label)
    repo_list: object = repos.get("repos")
    for repo in repo_list if isinstance(repo_list, list) else []:
        # A malformed list is reported by the per-entry checks, so it is skipped here rather than raised on.
        declared: object = repo.get("requiredSecrets") if isinstance(repo, dict) else None
        for name in declared if isinstance(declared, list) else []:
            if isinstance(name, str):
                required.setdefault(name, f"registry entry {repo.get('name')} requiredSecrets")
    errors += [
        f"secrets.json: {name} is required by {label} but has no secretScopes entry"
        for name, label in required.items()
        if name not in scopes
    ]
    # A cataloged repo owing a repository-scoped name needs a repository name field.
    # A name carrying '_' or '.' cannot form one, so configure.sh and scaffold would stop on it.
    # It is refused here first.
    # The plan reads no tree, so a test-carrying type keeps its Codecov claim, the conservative answer.
    for repo in repo_list if isinstance(repo_list, list) else []:
        if not isinstance(repo, dict) or repo.get("status") != "cataloged":
            continue
        name = repo.get("name")
        if not isinstance(name, str) or secret_names.forms_repository_field(name):
            continue
        # A malformed requiredSecrets or publish is reported by the per-entry checks, so it is skipped here.
        # The plan reads both fields bare, so it would raise rather than add to the error list.
        declared = repo.get("requiredSecrets", [])
        publish: object = repo.get("publish", [])
        if not is_str_list(declared):
            continue
        if not isinstance(publish, list) or not all(isinstance(p, dict) for p in publish):
            continue
        try:
            secret_names.secret_plan(secrets, repo, None, name)
        except secret_names.SecretNameError as e:
            errors.append(f"registry entry {name}: {e}")
    return errors


def repos_errors(label: str, repos: object, repo_names: Container[object]) -> list[str]:
    """A ledger row's `repos` is a non-empty array of registry names."""
    if not is_str_list(repos) or not repos:
        return [f"divergences.json: {label} repos must be a non-empty array of strings"]
    return [
        f"divergences.json: {label} repo '{rn}' not in the registry"
        for rn in repos
        if rn not in repo_names
    ]


def gap_scope_errors(
    gaps: Iterable[object], repo_names: Container[object], cataloged: Container[object]
) -> tuple[list[str], dict[str, object]]:
    """Errors in the `gaps` rows' scoping, and each path's fleet-wide disposition.

    A row scoped by `repos` records those repositories keeping their own copy, so it may only accept.
    It names cataloged repositories only, since the audit reads no other repository's copy.
    A path holds at most one fleet-wide row, since the audit reads one disposition per path.
    """
    errors: list[str] = []
    fleet: dict[str, object] = {}
    for g in gaps:
        if not isinstance(g, dict) or not isinstance(g.get("path"), str):
            continue  # the ledger loop already reports a malformed row
        gp: str = g["path"]
        if "repos" not in g:
            if gp in fleet:
                errors.append(f"divergences.json: gap '{gp}' has more than one fleet-wide row")
            fleet.setdefault(gp, g.get("disposition"))
            continue
        errors.extend(repos_errors(f"gap '{gp}'", g["repos"], repo_names))
        if is_str_list(g["repos"]):
            errors.extend(
                f"divergences.json: gap '{gp}' repo '{rn}' is not cataloged, so no audit reads its copy"
                for rn in g["repos"]
                if rn in repo_names and rn not in cataloged
            )
        if g.get("disposition") != "accepted":
            errors.append(
                f"divergences.json: gap '{gp}' is scoped by repos, so its disposition must be 'accepted', a keep decision for those repos alone"
            )
    return errors, fleet


def hub_tracked_paths(root: pathlib.Path) -> set[str] | None:
    """Every regular file git tracks at `root`, the files the audit reads, or None where git cannot list them.

    A shallow clone still lists its one commit's tree, which is all this needs.
    A scratch tree outside git is None rather than a raise, so the gate reports it.
    """
    try:
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-s", "-z"],
            capture_output=True,
            check=True,
            timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    paths = set()
    for entry in listed.split(b"\0"):
        meta, _, path = entry.partition(b"\t")
        if path and meta.split(b" ", 1)[0] in (b"100644", b"100755"):
            paths.add(path.decode("utf-8", "surrogateescape"))
    return paths


def tree_carrying(
    trees: Iterable[dict[str, Any]], path: str, end: str = "target"
) -> dict[str, Any] | None:
    """The declared tree whose `end` root and include patterns cover `path`, or None."""
    candidate = pathlib.PurePosixPath(path)
    for tree in trees:
        target_root = pathlib.PurePosixPath(tree[end])
        include: object = tree.get("include")
        if target_root not in candidate.parents or not is_str_list(include):
            continue
        relative = candidate.relative_to(target_root).as_posix()
        if any(
            pattern == "**/*"
            or fnmatch.fnmatchcase(relative, pattern)
            or pathlib.PurePosixPath(relative).match(pattern)
            for pattern in include
        ):
            return tree
    return None


def dropped_carry_errors(
    baseline_paths: AbstractSet[str],
    fleet_gaps: Mapping[str, object],
    tracked: AbstractSet[str],
    trees: Collection[dict[str, Any]],
    owned_roots: Collection[str],
    pins: AbstractSet[str] | None = None,
) -> list[str]:
    """Each baseline path is pinned, and each pinned path the manifest dropped and the audit cannot see is settled.

    The audit sees a tracked regular file outside every tree source and every repo-owned tree.
    A settled path has a fleet-wide `retire` or `accepted` gaps row.
    A retire row has the audit report the copies, and an accepted row records the decision to leave them.
    A file moved into a tree takes an accepted row, since the tree's own check governs its copies.
    A tracked path under a tree source takes one too, while an untracked one under it is offered `retire` as any other path is.

    The pins are every path the baseline has ever declared, a table since a shallow clone has no revision to compare.
    A pin is never removed, since a removed pin is a drop this check no longer sees.
    A drop the hub also deletes leaves no hub-only path to report a downstream copy by, so the row is owed.
    A tree's own files are not pinned, since a pruned tree reports a copy its source no longer holds.
    Dropping a whole `trees` declaration ends that pruning, and `dropped_tree_errors` covers its target.
    """
    pins = CARRIED_PATH_PINS if pins is None else pins
    errors = [
        f"files.json: baseline path '{p}' has no line in spec/validate.py CARRIED_PATH_PINS, so a later drop of it goes unseen"
        for p in sorted(baseline_paths - pins)
    ]
    settled = {p for p, kind in fleet_gaps.items() if kind in ("retire", "accepted")}
    seen = audit_visible_paths(tracked, trees, owned_roots)
    for p in sorted(pins - baseline_paths - settled - seen):
        remedy = (
            f"Change its '{fleet_gaps[p]}' gaps row"
            if p in fleet_gaps
            else "Add a fleet-wide spec/divergences.json 'gaps' row, one with no repos"
        )
        source_tree = tree_carrying(trees, p, "source")
        if tree_carrying(trees, p, "target"):
            choice = "Use 'accepted' to leave the copies, since a tree carries this path and 'retire' would tell carriers to delete a file the tree's check requires"
        elif source_tree and p in tracked:
            choice = f"Use 'accepted' to leave the copies, since the path lies under the tree source '{source_tree['source']}', which the hub keeps as that tree's canonical copy, and 'retire' would have the audit tell a repo holding it to delete it as a hub-hosted file without comparing the copy to past hub versions"
        else:
            choice = "Use 'retire' to delete the copies, or 'accepted' to leave them, as for a file moved into a tree"
        errors.append(
            f"files.json: '{p}' was a carried file, and the manifest dropped it while the audit sees no hub file there, so it reports no downstream copy. {remedy}. {choice}"
        )
    return errors


def dropped_tree_errors(
    tree_targets: Collection[str],
    fleet_gaps: Mapping[str, object],
    pins: AbstractSet[str] | None = None,
) -> list[str]:
    """Each declared tree target is pinned, and each pinned target the manifest dropped has an `accepted` row.

    A dropped declaration ends the pruning of its target.
    The fleet-wide row records the decision to leave the copies.
    `retire` is refused, since the audit compares a retired row to downstream file paths and a directory row deletes nothing.
    The pins are every target the manifest has ever declared, and a pin is never removed.
    """
    pins = CARRIED_TREE_PINS if pins is None else pins
    errors = [
        f"files.json: tree target '{t}' has no line in spec/validate.py CARRIED_TREE_PINS, so a later drop of it goes unseen"
        for t in sorted(set(tree_targets) - pins)
    ]
    for t in sorted(pins - set(tree_targets)):
        kind = fleet_gaps.get(t)
        if t not in fleet_gaps:
            errors.append(
                f"files.json: tree target '{t}' was declared and the manifest dropped it, so its downstream copies are now unreported. Add a fleet-wide spec/divergences.json 'gaps' row, one with no repos, with disposition 'accepted' to record the decision to leave them"
            )
        elif kind == "retire":
            errors.append(
                f"divergences.json: gap '{t}' is retired, but 'retire' is refused for a tree target, since the audit compares retired rows to downstream file paths only and a directory row would delete nothing. Use 'accepted'"
            )
        elif kind != "accepted":
            errors.append(
                f"divergences.json: gap '{t}' is a dropped tree target, so its row must be 'accepted', not '{kind}'"
            )
    return errors


def under_owned_root(path: str, owned_roots: Iterable[str]) -> bool:
    """Whether `path` lies below a repo-owned tree's source root."""
    parents = pathlib.PurePosixPath(path).parents
    return any(pathlib.PurePosixPath(r) in parents for r in owned_roots)


def audit_visible_paths(
    tracked: Iterable[str], trees: Collection[dict[str, Any]], owned_roots: Collection[str]
) -> set[str]:
    """The tracked paths the audit reads, those outside every tree source and every repo-owned tree."""
    return {
        p
        for p in tracked
        if tree_carrying(trees, p, "source") is None and not under_owned_root(p, owned_roots)
    }


def retired_path_errors(
    gaps: Iterable[object],
    fleet_gaps: Mapping[str, object],
    baseline_paths: AbstractSet[str],
    tracked: AbstractSet[str],
    trees: Collection[dict[str, Any]],
    owned_roots: Collection[str],
) -> list[str]:
    """The `gaps` rows whose disposition the audit would misread or never act on.

    A fleet-wide `retire` row has carriers delete the path, so a path a tree carries needs `accepted`.
    So does a path the hub tracks under a tree's source, since the audit would then report a copy as hub-hosted without the history comparison.
    An untracked path there takes that comparison, so `retire` stays valid for it.
    A repo-owned path is the repositories' own, so no deletion is owed and the row is dropped.
    A scoped row keeps a copy the audit reports, a path some fleet-wide `retire` row or the hub itself hosts.
    """
    errors = []
    for p, kind in sorted(fleet_gaps.items()):
        if kind != "retire":
            continue
        source_tree = tree_carrying(trees, p, "source")
        if tree_carrying(trees, p, "target"):
            errors.append(
                f"divergences.json: gap '{p}' is retired, but a tree carries the path, so retiring it would tell carriers to delete a file the tree's check requires. Use 'accepted'"
            )
        elif source_tree and p in tracked:
            errors.append(
                f"divergences.json: gap '{p}' is retired, but the path lies under the tree source '{source_tree['source']}', which the hub keeps as that tree's canonical copy, so the audit would tell a repo holding it to delete it as a hub-hosted file without comparing the copy to past hub versions. Use 'accepted'"
            )
        elif under_owned_root(p, owned_roots):
            errors.append(
                f"divergences.json: gap '{p}' is retired, but the path is the repositories' own, so no deletion is owed. Drop the row"
            )
    retired = {p for p, kind in fleet_gaps.items() if kind == "retire"}
    hosted = audit_visible_paths(tracked, trees, owned_roots) - baseline_paths
    for g in gaps:
        if not (isinstance(g, dict) and isinstance(g.get("path"), str) and "repos" in g):
            continue
        if g["path"] not in retired | hosted:
            errors.append(
                f"divergences.json: gap '{g['path']}' is scoped by repos, but no fleet-wide retire row or hub file makes the audit report it, so the row does nothing"
            )
    return errors


def short_name_errors(
    repo_list: Iterable[object], pins: Mapping[str, str] | None = None
) -> list[str]:
    """Each registry entry's shortName has the owner-token shape, is free of collisions, and matches its pin."""
    pins = SHORT_NAME_PINS if pins is None else pins
    named = [r for r in repo_list if isinstance(r, dict) and isinstance(r.get("name"), str)]
    lowered_names = {r["name"].lower() for r in named}
    errors = []
    first_holder: dict[str, str] = {}
    for repo in named:
        name: str = repo["name"]
        if "shortName" not in repo:
            errors.append(f"{name}: missing 'shortName'")
            continue
        short: object = repo["shortName"]
        if not isinstance(short, str) or SHORT_NAME_RE.search(short) is None:
            errors.append(f"{name}: shortName {short!r} must be {SHORT_NAME_SHAPE}")
            continue
        if short in RESERVED_SHORT_NAMES:
            errors.append(f"{name}: shortName '{short}' is a reserved token")
        if short in first_holder:
            errors.append(f"{name}: shortName '{short}' is already held by {first_holder[short]}")
        first_holder.setdefault(short, name)
        if short in lowered_names and short != name.lower():
            errors.append(f"{name}: shortName '{short}' is another entry's repository name")
        if name not in pins:
            errors.append(
                f"{name}: shortName '{short}' has no line in spec/validate.py SHORT_NAME_PINS, so nothing holds it permanent"
            )
        elif pins[name] != short:
            errors.append(
                f"{name}: shortName '{short}' differs from its pinned '{pins[name]}'. Once a host secret uses one, changing it renames files on every host, so it is a migration needing the maintainer rather than an edit"
            )
    return errors


def json_leaves(value: object, prefix: str = "") -> Iterator[tuple[str, object]]:
    """Each `(dotted path, value)` leaf of a parsed JSON object, an array or scalar being a leaf."""
    if not isinstance(value, dict):
        yield prefix, value
        return
    for key, child in value.items():
        yield from json_leaves(child, f"{prefix}.{key}" if prefix else key)


def fleet_owned_differences(
    item: dict[str, Any], canon_text: str | None, down_text: str
) -> list[str] | None:
    """The leaves where a unit's copy differs from its JSON canonical, or None where the two cannot be compared.

    That is a leaf outside `repoOwnedKeys` held differently or lacked, an owned array lacking an entry,
    or a leaf added inside a canonical object.
    That last can switch a fleet check off.
    A top-level key the copy adds, and a scalar value at an owned scalar key, are the repository's own.
    An owned scalar key the copy lacks, or holds as an array, an object, or null, is reported.
    The repository then states no value of its own.
    A leaf the canonical drops from an object it keeps reads as an added leaf.
    """
    owned: list[str] | None = item.get("repoOwnedKeys")
    if not owned or canon_text is None:
        return None
    try:
        canon = dict(json_leaves(json.loads(canon_text)))
        held = dict(json_leaves(json.loads(down_text.lstrip("\ufeff"))))
    except ValueError:
        return None

    def key(value: object) -> str:
        return json.dumps(value, sort_keys=True)

    def above(k: str) -> set[str]:
        parts = k.split(".")
        return {".".join(parts[:i]) for i in range(1, len(parts))}

    differences = []
    for k, v in canon.items():
        mine = held.get(k)
        if k in owned:
            have = {key(e) for e in mine} if isinstance(mine, list) else set()
            if isinstance(v, list):
                trails = any(key(e) not in have for e in v)
            else:
                trails = not isinstance(mine, (str, int, float, bool))
        else:
            trails = k not in held or key(mine) != key(v)
        if trails:
            differences.append(k)
    objects: set[str] = set().union(*map(above, canon))
    differences.extend(
        k for k in held if k not in canon and above(k) & objects and not above(k) & canon.keys()
    )
    return differences


def repo_owned_errors(path: str, fid: object, ref: object, owned: object) -> list[str]:
    """What is wrong with a files.json unit's repoOwnedKeys, which only a JSON intent reference can carry."""
    if not (is_str_list(owned) and owned and all(owned)):
        return [f"files.json: {path} repoOwnedKeys must be a non-empty array of dotted key paths"]
    if fid != "intent" or not isinstance(ref, str) or not canonical_file_in_root(ref):
        return [f"files.json: {path} repoOwnedKeys needs fidelity 'intent' and a reference file"]
    try:
        leaves = dict(json_leaves(load(ref)))
    except ValueError:
        return [f"files.json: {path} repoOwnedKeys needs a reference that parses as JSON"]
    return [
        f"files.json: {path} repoOwnedKeys entry '{key}' is not a leaf of {ref}"
        for key in owned
        if key not in leaves
    ]


def main(argv: Iterable[str] = ()) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None).parse_args(
        list(argv)
    )
    utf8_console()
    errors = []
    # Each may hold any JSON value, since an array reads below as lacking the required keys.
    repos: Any = load("registry/repos.json")
    types: Any = load("spec/project-types.json")
    secrets: Any = load("spec/secrets.json")

    for key, obj, fname in [
        ("repos", repos, "repos.json"),
        ("types", types, "project-types.json"),
        ("baseline", secrets, "secrets.json"),
        ("mechanisms", secrets, "secrets.json"),
        ("targetMechanisms", secrets, "secrets.json"),
    ]:
        if key not in obj:
            errors.append(f"{fname}: missing required key '{key}'")
    if errors:
        print("Spec validation FAILED:")
        for err in errors:
            print(f"  - {err}")
        return 1

    known_types: set[Any] = set(types["types"])
    target_mech: Any = secrets["targetMechanisms"]
    mechanisms: Any = secrets["mechanisms"]

    # CI runs no JSON-schema validation, so shape-check secrets.json here to fail with a clear message rather than crash the cross-reference loops below.
    def check_secret_set(label: str, entry: object, need_kind: bool) -> None:
        if not isinstance(entry, dict):
            errors.append(f"secrets.json: {label} is not an object")
            return
        for field in ("requires", "forbids"):
            val: object = entry.get(field)
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                errors.append(f"secrets.json: {label} '{field}' must be an array of strings")
        if need_kind:
            if entry.get("kind") not in ("oidc", "static-secret"):
                errors.append(f"secrets.json: {label} has a missing or invalid kind")
            elif entry.get("kind") == "oidc" and not entry.get("forbids"):
                errors.append(f"secrets.json: oidc {label} forbids no static credential")

    check_secret_set("baseline", secrets.get("baseline"), need_kind=False)

    # The README model is indexed directly by spec/audit.py, so a key that is absent or the wrong type crashes the audit mid-run rather than reporting.
    # The schema marks each one required, but CI runs no JSON-schema validation, so the guard that actually runs is this one.
    # Checked as a set rather than one key at a time.
    # This is because guarding only the keys a review happened to name is how the other four came to be unguarded.
    readme_model: object = load("spec/readme-sections.json")
    if not isinstance(readme_model, dict):
        errors.append("readme-sections.json: top level is not an object")
    else:
        for key, want in (
            ("sections", list),
            ("shieldClasses", list),
            ("linkGroups", list),
            ("linkNaming", list),
            ("canonicalLinks", list),
            ("distribution", dict),
        ):
            value: object = readme_model.get(key)
            if not isinstance(value, want) or not value:
                errors.append(
                    f"readme-sections.json: '{key}' must be a non-empty {'array' if want is list else 'object'}, and spec/audit.py indexes it directly"
                )
        # The distribution prefixes are what tell a repo's own URLs from a third party's.
        # Their absence fails open rather than loud.
        # In that case link_kind would classify every own URL as external, canonical naming would quietly stop being enforced, and the audit would still report green.
        prefixes: object = (
            readme_model.get("distribution", {}).get("urlPrefixes")
            if isinstance(readme_model.get("distribution"), dict)
            else None
        )
        if not is_str_list(prefixes) or not prefixes:
            errors.append(
                "readme-sections.json: 'distribution.urlPrefixes' must be a non-empty array of strings, or the link audit stops distinguishing this repo's URLs from a third party's and silently passes"
            )
        else:
            # Every prefix, not merely one of them.
            # A broad entry added beside a valid one would pass an any() guard.
            # It would also make link_kind read a third party's URL as this repo's own.
            # That is the failure the guard exists to stop.
            loose = [p for p in prefixes if "{slug}" not in p and "{owner}" not in p]
            if loose:
                errors.append(
                    f"readme-sections.json: 'distribution.urlPrefixes' entry {loose[0]!r} carries neither {{slug}} nor {{owner}}, so it is not repo-scoped and would match another owner's URLs"
                )
        # A canonicalLinks entry naming a destination it cannot match is a name nothing enforces, and audit.py raises on it mid-run rather than reporting.
        for c in (
            readme_model.get("canonicalLinks", [])
            if isinstance(readme_model.get("canonicalLinks"), list)
            else []
        ):
            if isinstance(c, dict) and "repoPath" not in c and "match" not in c:
                errors.append(
                    f"readme-sections.json: canonicalLinks entry '{c.get('name')}' carries neither 'repoPath' nor 'match', so it can match no URL"
                )

    # CI runs no JSON-schema validation, so shape-check the shared tool catalog here.
    # A duplicate name is the failure worth catching.
    # The audit keys on it, so the second entry silently shadows the first.
    # Half the fleet is then measured against a description nobody can see.
    # The top level is read defensively rather than assumed: a malformed file (a bare array, say) would raise
    # AttributeError off .get and crash the run, which is the opposite of what shape-checking here is for.
    catalog: object = load("spec/third-party-tools.json")
    if not isinstance(catalog, dict):
        # One diagnostic, naming the outermost thing that is wrong.
        # Reporting the missing 'tools' as well would describe a consequence of this as if it were a second defect.
        errors.append("third-party-tools.json: top level is not an object")
    elif not isinstance(catalog.get("tools"), list) or not catalog["tools"]:
        errors.append("third-party-tools.json: 'tools' must be a non-empty array")
    else:
        tools: list[object] = catalog["tools"]
        seen = set()
        for t in tools:
            name: Any = t.get("name") if isinstance(t, dict) else None
            if not isinstance(t, dict) or not all(
                isinstance(t.get(f), str) and t.get(f) for f in ("name", "link", "description")
            ):
                errors.append(
                    f"third-party-tools.json: entry {name or t!r} needs a non-empty name, link and description"
                )
                continue
            if name.lower() in seen:
                errors.append(
                    f"third-party-tools.json: duplicate tool name '{name}' - the audit keys on it, so the second entry would shadow the first"
                )
            seen.add(name.lower())
            desc: str = t["description"]
            if not is_sentence(desc):
                errors.append(
                    f"third-party-tools.json: '{name}' description {desc!r} is not a sentence - open with a capital and close with a full stop"
                )
        names: list[str] = [
            t["name"] for t in tools if isinstance(t, dict) and isinstance(t.get("name"), str)
        ]
        if names != sorted(names, key=str.lower):
            errors.append(
                "third-party-tools.json: 'tools' is not sorted by name, which is how a reader finds an entry to copy"
            )
    # Shape-checked here rather than left to the gate, because a malformed entry is a silently skipped tool.
    # A floor nobody can compare against reports nothing, which reads exactly like a host that passed.
    host_tools: object = load("spec/host-tools.json")
    if not isinstance(host_tools, dict):
        errors.append("host-tools.json: top level is not an object")
    elif not isinstance(host_tools.get("tools"), list) or not host_tools["tools"]:
        errors.append("host-tools.json: 'tools' must be a non-empty array")
    else:
        ht_seen = set()
        host_gate = scripts_module("host_gate")
        for t in host_tools["tools"]:
            name = t.get("name") if isinstance(t, dict) else None
            if not isinstance(t, dict) or not isinstance(name, str) or not name:
                errors.append(f"host-tools.json: entry {t!r} needs a non-empty name")
                continue
            # Case-insensitive, matching the gate, which folds case so a repository writing 'GH' overrides 'gh' rather than adding a second entry.
            if name.lower() in ht_seen:
                errors.append(
                    f"host-tools.json: duplicate tool name '{name}' - the gate keys on it without regard to case, so the second entry would shadow the first"
                )
            ht_seen.add(name.lower())
            if not isinstance(t.get("why"), str) or not t.get("why"):
                errors.append(
                    f"host-tools.json: '{name}' needs a non-empty why, which is what keeps a floor from becoming folklore"
                )
            # Type-checked rather than read for truthiness, since the string "false" is true and would fail every host on a tool nobody requires.
            # CI runs no JSON-schema validation, so this file is the only thing that reads the declaration before the gate trusts it.
            if "required" in t:
                problem: str | None
                for problem in host_gate.field_problems({"required": t["required"]}):
                    errors.append(f"host-tools.json: '{name}' {problem}")
            # Compiled rather than only type-checked, since scripts/host_gate.py names this file as what covers the hub declaration.
            # An uncompilable pattern would otherwise ship and surface at gate runtime, which is the reader that cannot fix it.
            if not isinstance(t.get("pattern"), str) or not t.get("pattern"):
                errors.append(
                    f"host-tools.json: '{name}' needs a non-empty pattern to read a version with"
                )
            else:
                problem = host_gate.pattern_problem(t["pattern"])
                if problem:
                    errors.append(f"host-tools.json: '{name}' {problem}")
            probes: object = t.get("probes")
            # The emptiness of each argument is read as well as its type, so this says what it claims and agrees with the gate's own check.
            # An empty argument passes a type test and produces a probe that cannot execute.
            if host_gate.field_problems({"probes": probes}):
                errors.append(
                    f"host-tools.json: '{name}' needs 'probes' as a non-empty array of non-empty string arrays"
                )
            # Presence is read as presence, since a sentinel default cannot tell a missing key from one holding that same value.
            # A declared "minimum": false would otherwise be reported as undeclared, sending the reader to add a field that is already there.
            floor: object
            if "minimum" not in t:
                errors.append(
                    f"host-tools.json: '{name}' must declare 'minimum', using null where no floor has been measured"
                )
                floor = None
            else:
                floor = t["minimum"]
            if floor is not None:
                if not isinstance(floor, str) or host_gate.parse_version(floor) is None:
                    errors.append(
                        f"host-tools.json: '{name}' minimum {floor!r} must be dot-separated integers or null"
                    )
                elif not isinstance(t.get("source"), dict) or not t["source"]:
                    errors.append(
                        f"host-tools.json: '{name}' declares a floor and no 'source', so a host below it is told to upgrade and not where from"
                    )
                else:
                    # The keys are read by platform, so a misspelled one drops the remedy on that platform while the object stays non-empty.
                    # Requiring the object and not its contents is the shape of guard this repo keeps finding: present, and asserting nothing.
                    stray_names: str | None = host_gate.stray_platforms(t["source"])
                    if stray_names:
                        errors.append(f"host-tools.json: '{name}' source {stray_names}")
                    for plat, where in t["source"].items():
                        if not isinstance(where, str) or not where:
                            errors.append(
                                f"host-tools.json: '{name}' source.{plat} must be a non-empty string"
                            )
                    # The remedy is held to the same shape as the source it sits beside, and required on the same trigger.
                    # A floor whose failure prints no runnable command leaves the operator to rediscover the installer, which is the gap the field closes.
                    if not isinstance(t.get("remedy"), dict) or not t["remedy"]:
                        errors.append(
                            f"host-tools.json: '{name}' declares a floor and no 'remedy', so a below-floor failure names no command that fixes it"
                        )
                    else:
                        stray_names = host_gate.stray_platforms(t["remedy"])
                        if stray_names:
                            errors.append(f"host-tools.json: '{name}' remedy {stray_names}")
                        for plat, command in t["remedy"].items():
                            if not isinstance(command, str) or not command:
                                errors.append(
                                    f"host-tools.json: '{name}' remedy.{plat} must be a non-empty string"
                                )
        ht_names: list[str] = [
            t["name"]
            for t in host_tools["tools"]
            if isinstance(t, dict) and isinstance(t.get("name"), str)
        ]
        if ht_names != sorted(ht_names, key=str.lower):
            errors.append(
                "host-tools.json: 'tools' is not sorted by name, which is how a reader finds an entry"
            )
    if not isinstance(mechanisms, dict):
        errors.append("secrets.json: 'mechanisms' is not an object")
    else:
        for mname, m in mechanisms.items():
            check_secret_set(f"mechanism '{mname}'", m, need_kind=True)
    if not isinstance(target_mech, dict):
        errors.append("secrets.json: 'targetMechanisms' is not an object")
    else:
        for t, v in target_mech.items():
            if not (v is None or isinstance(v, str)):
                errors.append(
                    f"secrets.json: targetMechanisms['{t}'] must be a mechanism name or null"
                )
    feature_mech: object = secrets.get("featureMechanisms", {})
    if not isinstance(feature_mech, dict):
        errors.append("secrets.json: 'featureMechanisms' is not an object")
    else:
        for f, v in feature_mech.items():
            if not (v is None or isinstance(v, str)):
                errors.append(
                    f"secrets.json: featureMechanisms['{f}'] must be a mechanism name or null"
                )
    type_mech: object = secrets.get("typeMechanisms", {})
    if not isinstance(type_mech, dict):
        errors.append("secrets.json: 'typeMechanisms' is not an object")
    else:
        for t, v in type_mech.items():
            if not (v is None or isinstance(v, str)):
                errors.append(
                    f"secrets.json: typeMechanisms['{t}'] must be a mechanism name or null"
                )
    if errors:
        print("Spec validation FAILED:")
        for err in errors:
            print(f"  - {err}")
        return 1

    reg_defaults: Any = repos.get("defaults", {})
    # Checked here because registry/repos.schema.json holds this key to the same grammar the per-repo field uses.
    # An advisory schema stricter than the gate is the direction an earlier attempt was reverted for.
    errors.extend(ground_truth_branch_errors_for_repo(reg_defaults, "defaults"))

    # Both the defaults object and a repo entry are marked `additionalProperties: false` in registry/repos.schema.json, and no gate runs that schema.
    # So a misspelled key passes CI today.
    # It fails silently rather than loudly.
    # A repo declaring `groundTruthBanch` validates clean, and the audit reads main without ever saying that the declaration it was given went unread.
    # The key set is read out of the schema rather than restated here, so the rule has one statement.
    # A second list in this file would drift from the first in the direction nobody checks.
    # That is because a key added to the schema alone would be reported as unknown on the entry that legitimately declares it.
    # The two objects the registry's own consumers index are the ones checked.
    # A nested object is left to the schema, and to the per-field checks that already read it.
    # A schema this file cannot read is reported rather than skipped.
    # This is because skipping would leave the unknown-key check silently absent, which reads exactly like a registry with no unknown keys.
    # The load is inside the guard because that is where the file is actually unreadable.
    # The ways it can be are not one shape.
    # An absent or unopenable file raises OSError.
    # Bytes that are not valid UTF-8 or not valid JSON each raise a ValueError, JSONDecodeError and UnicodeDecodeError both being one.
    # ValueError is named rather than its two subclasses, so a third way of being undecodable does not escape by not having been enumerated.
    repo_keys: set[str] | None
    defaults_keys: set[str] | None
    try:
        schema: Any = load("registry/repos.schema.json")
        repo_keys = set(schema["$defs"]["repo"]["properties"])
        defaults_keys = set(schema["properties"]["defaults"]["properties"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        errors.append(
            f"repos.schema.json: cannot read the declared property names for 'defaults' and a repo entry, so no unknown key could be checked ({exc})"
        )
        repo_keys, defaults_keys = None, None
    if defaults_keys is not None:
        stray = sorted(set(reg_defaults) - defaults_keys)
        if stray:
            errors.append(
                f"defaults: unknown key(s) {', '.join(stray)} - registry/repos.schema.json declares none of them, so nothing reads the value"
            )

    seen_identities: set[str] = set()
    seen_names: dict[str, str] = {}
    for i, repo in enumerate(repos["repos"]):
        if not isinstance(repo, dict):
            errors.append(f"repo #{i} is not an object")
            continue
        name = repo.get("name", f"#{i}")
        # This name only labels every error message below.
        # The membership check (spec/audit.py's membership_findings()) keys by owner/repo instead, parsed from url the same way this loop does.
        # A duplicate is still an error, though, since repo-config/configure.sh and spec/audit.py's own per-repo entry lookup both key off it.
        if not isinstance(repo.get("name"), str) or not repo["name"].strip():
            errors.append(f"repo #{i}: missing or empty 'name'")
            continue
        if name != name.strip():
            # Both configure.sh and audit.py key their per-repo lookup off an exact match on name.
            # A padded value would therefore make the entry unresolvable there, not merely cosmetic here.
            errors.append(f"repo #{i}: name '{name}' carries leading/trailing whitespace")
            continue
        # Casefolded rather than exact, because spec/audit.py narrows to a named repo on the same casefold.
        # Two entries differing only in case would otherwise pass here and then both answer one --repo, with nothing reporting the collision.
        # The entry already declared is named rather than qualified as case-differing, since the two shapes read the same way and only one of them is.
        if name.casefold() in seen_names:
            first = seen_names[name.casefold()]
            errors.append(
                f"{name}: duplicate registry entry for name '{name}', already declared as '{first}'"
            )
        seen_names.setdefault(name.casefold(), name)
        if not isinstance(repo.get("url"), str) or not repo["url"]:
            errors.append(f"{name}: missing or empty 'url'")
            continue
        # Matched on the raw value rather than on `.strip()`, because spec/audit.py's repo_slug() builds its request path from what the registry declares.
        # A value accepted here after trimming would be the string checked here and a different string requested there.
        # A blank url reaches this error rather than the one above for the same reason the environment name does.
        # It is a non-empty string of the wrong shape.
        # A url that is a well-formed URI but not this exact shape (http://, a path suffix) would otherwise pass here.
        # It would only surface later as a false DEFECT, since membership_findings() can never resolve it to an identity.
        slug = github_identity(repo["url"])
        if slug is None:
            errors.append(f"{name}: url is not a github.com/<owner>/<repo> URL")
            continue
        identity = slug.lower()
        if identity in seen_identities:
            errors.append(f"{name}: duplicate registry entry for '{identity}'")
        seen_identities.add(identity)
        # The key and the identity must name the same repository.
        # This is because repo-config/configure.sh derives its lookup key from the repo argument, `name="${repo##*/}"`, rather than from the registry.
        # An entry whose name differs by more than letter case resolves to nothing there and the run continues.
        # The workflow-model lookup falls back to release, so a repo declared operational is checked against the release ruleset payload.
        # The environment and description assertions are skipped while the run still reports no drift.
        # Each skipped assertion prints a note naming the repo it found no entry for, so a reader is told something.
        # What they are told reads as a repo declaring no environment and no description rather than as a registry that disagrees with itself.
        # The model case is silent outright, since jq resolves the fallback and exits 0 with a value.
        # A name differing only by letter case is caught there already, by spec/resolve_description.py's near-miss guard, which raises and exits the script before any assertion runs.
        # It is refused here as well because that guard runs at apply time on one repo, where this runs over the whole registry in CI.
        # It is also refused here because the guard is a consumer rather than the rule.
        # Compared against github_identity()'s segment rather than against the raw url, so this reads the same string spec/audit.py addresses, with an optional trailing `.git` already stripped.
        # Agreement is also the whole of the name's own grammar, and deliberately so.
        # GITHUB_URL_RE holds the repo segment to the letters, digits, `.`, `_` and `-` GitHub itself allows.
        # So a name that equals one carries no invisible character and needs no pattern of its own to say so.
        # A separate grammar was the other candidate and was rejected.
        # It would be a second statement of the same shape, free to drift from the first.
        # The agreement rule cannot disagree with the url it is read from.
        url_name = slug.split("/", 1)[1]
        if name != url_name:
            errors.append(
                f"{name}: name and url disagree, the url naming repo '{url_name}' - repo-config/configure.sh keys the registry on the url's segment, so this entry resolves to nothing there"
            )

        # Checked per entry for the reason given at the defaults check above, and on every status.
        # This is because a backlog or archived entry is read by the fleet membership check and by whatever promotes it later.
        if repo_keys is not None:
            stray = sorted(set(repo) - repo_keys)
            if stray:
                errors.append(
                    f"{name}: unknown key(s) {', '.join(stray)} - registry/repos.schema.json declares none of them, so nothing reads the value"
                )

        # These fields are facts about the repo itself, not about its audit scope.
        # The schema's operational-needs-lineEndings rule (registry/repos.schema.json) binds regardless of status.
        # Checked here, before the status branch, so every status shares one check rather than each non-cataloged branch needing its own copy.
        model: object = repo.get("workflowModel")
        if model is not None and model not in WORKFLOW_MODELS:
            errors.append(
                f"{name}: workflowModel '{model}' invalid (expected {' or '.join(WORKFLOW_MODELS)})"
            )
        errors.extend(ground_truth_branch_errors_for_repo(repo, name))
        eol: object = repo.get("lineEndings")
        if eol is not None and eol not in ("lf", "crlf"):
            errors.append(f"{name}: lineEndings '{eol}' invalid (expected lf or crlf)")
        # An operational repo's endings follow the consuming app's platform, so they must be declared.
        # A release repo omits the field and takes the fleet LF default.
        if model == "operational" and eol is None:
            errors.append(f"{name}: operational repo must declare lineEndings (lf or crlf)")
        errors.extend(in_place_consumer_errors_for_repo(repo, name, model))
        # Read by spec/audit.py as `bool(entry.get("hasDevelop"))` and compared against the live branch.
        # So the coercion decides the answer wherever the declared value is not already a boolean.
        # The string "no" reads as True and an empty list reads as False.
        # The DRIFT line prints the raw value either way, so the report would name a value that is not what was compared.
        # Presence is the test rather than truthiness, since a declared `false` is the answer for a repo that has no develop branch.
        # It must not be read as an undeclared field.
        if "hasDevelop" in repo and not isinstance(repo["hasDevelop"], bool):
            errors.append(
                f"{name}: hasDevelop {repo['hasDevelop']!r} must be true or false, and spec/audit.py coerces whatever is declared"
            )
        # Read by repo-config/configure.sh, which refuses a value outside the enum before any write.
        # Presence is the test, so a declared null is reported rather than read as the collaborators default.
        if "publicInteraction" in repo and repo["publicInteraction"] not in PUBLIC_INTERACTIONS:
            errors.append(
                f"{name}: publicInteraction {repo['publicInteraction']!r} invalid (expected {' or '.join(PUBLIC_INTERACTIONS)})"
            )
        if "pullRequestCheck" in repo and not isinstance(repo["pullRequestCheck"], bool):
            errors.append(
                f"{name}: pullRequestCheck {repo['pullRequestCheck']!r} must be true or false, and scripts/agent_policy.py reads anything but false as true"
            )
        # Compared exactly against the names GitHub stores, by spec/audit.py's secret audit and by this file's own requires/forbids cross-check below.
        # A padded element is therefore reported missing from the actions store on every run.
        # The unpadded name it was meant to be goes unrequired meanwhile.
        # A non-string element reaches a set membership test that answers False for every name there is.
        # A positive grammar rather than a padding test, per the grammars at the top of this file.
        # SECRET_NAME_PATTERN there is the one statement of what it admits.
        # Presence is the test rather than `is not None`, since a declared null is a value of the wrong type and not an undeclared field.
        # The key is read by spec/audit.py as `entry.get("requiredSecrets", [])`, which returns the null rather than the default, so a null reaches set() there and raises.
        secrets_decl: object = repo.get("requiredSecrets")
        if "requiredSecrets" in repo:
            errors.extend(name_list_errors(secrets_decl, f"{name}: requiredSecrets", "secret"))
        # Each note is sliced and run through a regex by spec/audit.py to resolve the check ids it names.
        # So a non-string element raises there mid-run rather than reporting.
        # An audit that raises reports nothing at all, where the malformed note it choked on would have been one line.
        # Presence rather than `is not None`, for the reason requiredSecrets gives above: `entry.get("driftNotes", [])` returns a declared null, which is then iterated.
        notes_decl: object = repo.get("driftNotes")
        if "driftNotes" in repo:
            if not isinstance(notes_decl, list):
                errors.append(f"{name}: driftNotes must be an array of notes")
            else:
                for note in notes_decl:
                    if not isinstance(note, str) or not note.strip():
                        errors.append(
                            f"{name}: driftNotes entry {note!r} must be a non-empty string"
                        )
        # Optional, since a repo whose callers pass no python-directories input declares nothing.
        errors.extend(python_directories_errors_for_repo(repo, name))
        # Optional per GOVERNANCE.md "Repository Details".
        # A repo that has not adopted the field yet is unaffected, since spec/audit_markdown.py's description_findings() falls back to the README tagline for it.
        errors.extend(description_errors_for_repo(repo, name))
        # Optional, and read by repo-config/configure.sh's check mode rather than by any check here.
        # CI runs no JSON-schema validation, so the schema's own required-fields and branches-iff-custom rules are enforced here or nowhere.
        # A malformed entry would otherwise reach configure.sh.
        # There, a missing branchPolicy asserts against the literal "null" jq prints and reports drift on a repo that has none.
        errors.extend(environment_errors_for_repo(repo, name))
        # Optional, and rendered into the repository's agent policy files by repo-config/configure.sh apply.
        # The renderer's own refusal is reported here so a malformed override fails CI rather than an apply.
        errors.extend(
            agent_policy_errors_for_repo(
                repo, name, model if model in WORKFLOW_MODELS else "release"
            )
        )

        status: object = repo.get("status")
        if status is None:
            errors.append(f"{name}: missing 'status'")
            continue
        if status == "backlog":
            if not repo.get("classificationPending"):
                errors.append(f"{name}: backlog repo without classificationPending")
            continue
        if status == "archived":
            # GitHub's own archived flag is the fact.
            # The entry only needs to exist, so spec/audit.py's fleet membership check has something to match it against.
            continue
        if status == "excluded":
            reason: object = repo.get("exclusionReason")
            if not isinstance(reason, str) or not reason.strip():
                errors.append(f"{name}: excluded repo without a non-empty exclusionReason")
            continue
        if status != "cataloged":
            errors.append(f"{name}: unknown status '{status}'")
            continue

        declared: object = repo.get("types")
        # CI runs no JSON-schema validation, so the shape is checked here before anything iterates it.
        repo_types = (
            [t for t in declared if isinstance(t, str)] if isinstance(declared, list) else []
        )
        if declared is not None and (
            not isinstance(declared, list) or len(repo_types) != len(declared)
        ):
            errors.append(f"{name}: types must be a list of type-name strings, got {declared!r}")
        elif not repo_types:
            errors.append(f"{name}: cataloged repo has no types (add types or mark it backlog)")
        for t in repo_types:
            if t not in known_types:
                errors.append(f"{name}: type '{t}' not defined in project-types.json")
        errors.extend(profile_errors(name, repo.get("profiles", {}), repo_types, types["types"]))

        if model is None:
            errors.append(
                f"{name}: cataloged repo must declare workflowModel ({' or '.join(WORKFLOW_MODELS)})"
            )
        # The releaseTrigger field is a scope selector, per spec/scope-model.md, with no fleet default, since none of the publishing models is a safe guess.
        # So a cataloged repo must declare it, or a releaseTrigger-scoped file such as the publisher would fail open there, never matching.
        trigger: object = repo.get("releaseTrigger")
        if trigger not in RELEASE_TRIGGERS:
            errors.append(
                f"{name}: releaseTrigger '{trigger}' invalid or missing (expected one of {', '.join(RELEASE_TRIGGERS)})"
            )

        # The consumerModel field is a scope selector, per spec/scope-model.md, so a cataloged repo must declare it.
        # Otherwise a push-scoped or pull-scoped section would fail open on that repo, never matching.
        cm: object = repo.get("consumerModel")
        if cm not in CONSUMER_MODELS:
            errors.append(
                f"{name}: consumerModel '{cm}' invalid or missing (expected {' or '.join(CONSUMER_MODELS)})"
            )

        # Required on a cataloged repo, which is the set spec/audit.py audits, because there an absent field is not read as undeclared.
        # It is coerced to False and compared against the live branch.
        # So omitting it asserts that the repo has no develop branch rather than declining to say.
        # The type check above holds wherever the field is declared, and this is the one status that must declare it.
        if "hasDevelop" not in repo:
            errors.append(
                f"{name}: cataloged repo must declare hasDevelop, since spec/audit.py reads an absent field as false and audits the branch against it"
            )

        # Built from the well-formed elements alone rather than from the declared value, since the check above appends an error and does not stop the loop.
        # Every error is printed after the loop.
        # So anything that raises here costs the operator the message naming the defect and hands over a traceback instead.
        # The elements are filtered rather than the container type tested, because a list is not the only shape that reaches this.
        # An unhashable element, a nested list being one, satisfies a container test and raises on the way into the set.
        # A non-string element has already been reported by name above, so dropping it here loses no finding.
        # Dropping it also lets the cross-check below run on the part of the declaration that is readable.
        required = (
            {s for s in secrets_decl if isinstance(s, str)}
            if isinstance(secrets_decl, list)
            else set()
        )
        publish_decl: object = repo.get("publish", [])
        if not isinstance(publish_decl, list):
            errors.append(f"{name}: publish must be an array of publish entries")
            publish_decl = []
        for pub in publish_decl:
            if not isinstance(pub, dict) or "target" not in pub or "mechanism" not in pub:
                errors.append(f"{name}: publish entry missing 'target'/'mechanism'")
                continue
            target: object
            mech: object
            target, mech = pub["target"], pub["mechanism"]
            if target not in target_mech:
                errors.append(f"{name}: publish target '{target}' unknown")
                continue
            mech_key: str | None = target_mech[target]
            if mech_key is None:
                continue
            if mech_key not in mechanisms:
                errors.append(f"{name}: target '{target}' maps to undefined mechanism '{mech_key}'")
                continue
            spec_mech: dict[str, Any] = mechanisms[mech_key]
            # A docker or static-secret target must carry its required secrets.
            for req in spec_mech.get("requires", []):
                if req not in required:
                    errors.append(f"{name}: {target} requires secret '{req}' (missing)")
            # An oidc mechanism must not carry a forbidden static key.
            for bad in spec_mech.get("forbids", []):
                if bad in required:
                    errors.append(f"{name}: {target} forbids secret '{bad}' (present)")
            for bad in forbidden_environment_names(repo, spec_mech.get("forbids", [])):
                errors.append(
                    f"{name}: {target} forbids secret '{bad}' (declared in an environment)"
                )
            # The repo's mechanism label, oidc or static-secret, must match the target mechanism's kind.
            # An OIDC mechanism may still require a non-secret stored value, NUGET_USERNAME for a NuGet login being one.
            # So an empty requires list is not the signal.
            # The match is on the explicit kind instead.
            kind: str | None = spec_mech.get("kind")
            if kind and mech != kind:
                errors.append(f"{name}: {target} labeled '{mech}' but its mechanism is '{kind}'")

    # Every files.json appliesTo selector must resolve to a known token, and no project type may collide with a reserved selector.
    # This is because a flat token set is only unambiguous while the namespaces stay disjoint.
    # An unknown token fails open, never matching, so a required file or section would silently apply nowhere.
    reserved = (
        set(WORKFLOW_MODELS)
        | set(RELEASE_TRIGGERS)
        | set(CONSUMER_MODELS)
        | set(PUBLIC_INTERACTIONS)
    )
    clash = known_types & reserved
    if clash:
        errors.append(
            f"files.json: project type(s) collide with a reserved scope selector: {', '.join(sorted(clash))}"
        )
    universe = known_types | reserved

    def check_selector(where: str, applies_to: object) -> None:
        if isinstance(applies_to, list) and not applies_to:
            errors.append(
                f'files.json: {where} appliesTo is an empty list (use "*" for all repos, or list selectors) - it would apply nowhere'
            )
            return
        tokens: list[object] = (
            []
            if applies_to == "*"
            else (applies_to if isinstance(applies_to, list) else [applies_to])
        )
        for tok in tokens:
            # CI runs no JSON-schema validation, so guard the type here.
            # An unhashable token, a nested object being one, would otherwise crash on reaching the set-membership test below.
            if not isinstance(tok, str):
                errors.append(f"files.json: {where} appliesTo has a non-string token {tok!r}")
            elif tok not in universe:
                errors.append(f"files.json: {where} appliesTo '{tok}' is not a known selector")

    # CI runs no JSON-schema validation, so shape-check files.json here rather than crash on a malformed entry.
    # The shapes that reach this are a non-object baseline item, a non-array sections, and a section that is neither string nor object.
    files: dict[str, Any] = load("spec/files.json")
    baseline: object = files.get("baseline", [])
    if not isinstance(baseline, list):
        errors.append("files.json: 'baseline' must be an array")
        baseline = []

    if "trees" not in files:
        errors.append("files.json: missing required 'trees' array")
    trees: object = files.get("trees", [])
    if not isinstance(trees, list):
        errors.append("files.json: 'trees' must be an array")
        trees = []
    validated_trees: list[dict[str, Any]] = []
    for tree in trees:
        if not isinstance(tree, dict):
            errors.append(f"files.json: tree declaration {tree!r} is not an object")
            continue
        source: object = tree.get("source")
        target = tree.get("target")
        if not isinstance(source, str) or not source:
            errors.append(f"files.json: tree declaration has an invalid source: {tree!r}")
            continue
        if not isinstance(target, str) or not target:
            errors.append(f"files.json: tree declaration has an invalid target: {tree!r}")
            continue
        for field, value in (("source", source), ("target", target)):
            if reduces_to_repo_root(value) or escapes_repo_root(value):
                errors.append(
                    f"files.json: tree {source} {field} '{value}' must be a path below the repository root"
                )
                continue
            link = symlinked_component(ROOT, value)
            if link is not None:
                errors.append(
                    f"files.json: tree {source} {field} '{value}' has a symlinked component {link}, which scripts/carry.py refuses"
                )
        if tree.get("fidelity") != "verbatim-tree":
            errors.append(f"files.json: tree {source} fidelity must be 'verbatim-tree'")
        if "appliesTo" not in tree:
            errors.append(f"files.json: tree {source} is missing required appliesTo")
        else:
            check_selector(f"tree {source}", tree["appliesTo"])
        include: object = tree.get("include")
        if not is_str_list(include) or not include:
            errors.append(f"files.json: tree {source} include must be a non-empty array of strings")
        if not isinstance(tree.get("prune"), bool):
            errors.append(f"files.json: tree {source} prune must be a boolean")
        if "allowHubTarget" in tree and not isinstance(tree["allowHubTarget"], bool):
            errors.append(f"files.json: tree {source} allowHubTarget must be a boolean")
        if not (ROOT / source).is_dir():
            errors.append(
                f"files.json: tree canonical source {source} is missing or not a directory"
            )
        validated_trees.append(tree)

    for index, left in enumerate(validated_trees):
        left_target = pathlib.PurePosixPath(left["target"])
        for right in validated_trees[index + 1 :]:
            right_target = pathlib.PurePosixPath(right["target"])
            overlaps = (
                left_target == right_target
                or left_target in right_target.parents
                or right_target in left_target.parents
            )
            if overlaps:
                errors.append(
                    f"files.json: tree targets {left_target} and {right_target} have overlapping ownership"
                )

    owned_trees: object = files.get("repoOwnedTrees", [])
    if not isinstance(owned_trees, list):
        errors.append("files.json: 'repoOwnedTrees' must be an array")
        owned_trees = []
    for owned in owned_trees:
        if not isinstance(owned, dict):
            errors.append(f"files.json: repo-owned tree {owned!r} is not an object")
            continue
        source = owned.get("source")
        if not isinstance(source, str) or not source:
            errors.append(f"files.json: repo-owned tree has an invalid source: {owned!r}")
            continue
        reason = owned.get("reason")
        if not isinstance(reason, str) or not reason:
            errors.append(f"files.json: repo-owned tree {source} reason must be a non-empty string")
        if (
            reduces_to_repo_root(source)
            or escapes_repo_root(source)
            or pathlib.PurePosixPath(source).as_posix() != source
        ):
            errors.append(
                f"files.json: repo-owned tree {source} source must be a normalized path below the repository root"
            )
            continue
        if (link := symlinked_component(ROOT, source)) is not None:
            errors.append(
                f"files.json: repo-owned tree {source} has a symlinked component {link}, below which git tracks no file"
            )
        elif not (ROOT / source).is_dir():
            errors.append(f"files.json: repo-owned tree {source} is missing or not a directory")
        owned_path = pathlib.PurePosixPath(source)
        for tree in validated_trees:
            tree_source = pathlib.PurePosixPath(tree["source"])
            if (
                owned_path == tree_source
                or owned_path in tree_source.parents
                or tree_source in owned_path.parents
            ):
                errors.append(
                    f"files.json: repo-owned tree {source} and tree source {tree_source} have overlapping ownership"
                )
        for item in baseline:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                continue
            item_path = pathlib.PurePosixPath(item["path"])
            if item_path == owned_path or owned_path in item_path.parents:
                errors.append(
                    f"files.json: repo-owned tree {source} and baseline path {item_path} have overlapping ownership"
                )

    copilot_path = ROOT / ".github/copilot-instructions.md"
    try:
        copilot_instructions = copilot_path.read_text(encoding="utf-8")
    except OSError as exc:
        errors.append(f"files.json: cannot read {copilot_path.relative_to(ROOT)}: {exc}")
        copilot_instructions = ""
    named_skills: set[str] = set(
        re.findall(r"\.github/skills/[A-Za-z0-9_-]+/SKILL\.md", copilot_instructions)
    )
    path: object
    for path in sorted(named_skills):
        if not (ROOT / path).is_file():
            errors.append(f"files.json: Copilot instructions reference missing skill path {path}")
        if tree_carrying(validated_trees, path) is None:
            errors.append(
                f"files.json: Copilot instructions reference skill path {path} outside every carried tree include"
            )
    for item in baseline:
        if not isinstance(item, dict):
            errors.append(f"files.json: baseline entry {item!r} is not an object")
            continue
        path = item.get("path")
        if not isinstance(path, str):
            errors.append(f"files.json: baseline entry has a missing or non-string path: {item!r}")
            continue
        check_selector(path, item.get("appliesTo", "*"))

        # The fidelity field governs how faithfully the unit is checked, per spec/fidelity-model.md.
        # CI runs no schema validation, so shape-check the fidelity fields here.
        # A malformed contract or an outside-root reference would otherwise slip through and crash a later check.
        fid: object = item.get("fidelity", "presence")
        if fid not in FIDELITIES:
            errors.append(
                f"files.json: {path} fidelity '{fid}' invalid (expected one of {', '.join(FIDELITIES)})"
            )
        has_contract = "contract" in item
        if has_contract and fid != "interface":
            errors.append(
                f"files.json: {path} has a contract but fidelity is '{fid}' (contract is only for fidelity 'interface')"
            )
        if fid == "interface" and not has_contract:
            errors.append(f"files.json: {path} fidelity 'interface' requires a contract")
        if has_contract:
            contract: object = item["contract"]
            if not isinstance(contract, dict):
                errors.append(f"files.json: {path} contract must be an object")
            else:
                unknown = set(contract) - CONTRACT_KEYS
                if unknown:
                    errors.append(
                        f"files.json: {path} contract has unknown key(s): {', '.join(sorted(unknown))}"
                    )
                # The engine trusts these value types (CI runs no schema validation), so verify them here.
                for k in ("requiredJobKeys", "requireTokens", "requireEventTypes", "verbatimJobs"):
                    if k in contract and not is_str_list(contract[k]):
                        errors.append(
                            f"files.json: {path} contract.{k} must be an array of strings"
                        )
                for k in ("requiredCheckName", "artifactNameToken"):
                    if k in contract and not isinstance(contract[k], str):
                        errors.append(f"files.json: {path} contract.{k} must be a string")
                for k in ("requireTokensInJob", "forbidTokensInJob"):
                    v = contract.get(k)
                    if k in contract and not (
                        isinstance(v, dict)
                        and all(isinstance(j, str) and is_str_list(t) for j, t in v.items())
                    ):
                        errors.append(
                            f"files.json: {path} contract.{k} must be an object of job name to array of strings"
                        )
        ref: object = item.get("reference")
        if ref is not None and not isinstance(ref, str):
            errors.append(f"files.json: {path} reference must be a string")
            ref = None
        elif isinstance(ref, str):
            if escapes_repo_root(ref):
                errors.append(f"files.json: {path} reference '{ref}' must be a repo-relative path")
            elif not canonical_file_in_root(ref):
                # The audit engine reads this file for a presence, intent, or verbatim unit, ahead of any intentRef.
                # So it needs the same existing-file check intentRef gets below.
                errors.append(
                    f"files.json: {path} reference '{ref}' is not a file in this checkout"
                )
        if "repoOwnedKeys" in item:
            errors.extend(repo_owned_errors(path, fid, ref, item["repoOwnedKeys"]))
        if fid == "verbatim":
            src = hub_copy(item, path)
            if isinstance(src, str) and not (ROOT / src).exists():
                errors.append(
                    f"files.json: {path} fidelity 'verbatim' but its canonical source {src} is missing"
                )

        # The audit engine's intent_ref() trusts this is a string once validated, the same way it trusts reference above.
        intent_ref: object = item.get("intentRef")
        if intent_ref is not None and not isinstance(intent_ref, str):
            errors.append(f"files.json: {path} intentRef must be a string")
        elif isinstance(intent_ref, str):
            # The audit engine strips a trailing #anchor before ever joining this with ROOT, so validate the same part it will actually read.
            intent_path = intent_ref.split("#", 1)[0]
            if escapes_repo_root(intent_path):
                errors.append(
                    f"files.json: {path} intentRef '{intent_ref}' must be a repo-relative path"
                )
            elif not canonical_file_in_root(intent_path):
                # A directory such as "." exists but is not a file.
                # The staleness check would then read the whole repo's most recent commit as this one file's, false-flagging every intent unit as stale.
                errors.append(
                    f"files.json: {path} intentRef '{intent_ref}' canonical {intent_path} is not a file in this checkout"
                )

        sections: object = item.get("sections", [])
        if not isinstance(sections, list):
            errors.append(f"files.json: {path} sections must be an array")
            continue
        for elt in sections:
            if isinstance(elt, dict):
                if not isinstance(elt.get("name"), str) or not elt.get("name"):
                    errors.append(
                        f"files.json: {path} section object missing a non-empty string 'name': {elt!r}"
                    )
                check_selector(
                    f"{path} section '{elt.get('name', '?')}'", elt.get("appliesTo", "*")
                )
                # A section may carry its own fidelity, defaulting to intent, or verbatim for a universal rule block checked byte-for-byte.
                # Verbatim is meaningful only on a Markdown file, where the heading delimits the region.
                # The hub's own file is the canonical, so no reference is needed.
                sfid: object = elt.get("fidelity", "intent")
                if sfid not in ("intent", "verbatim"):
                    errors.append(
                        f"files.json: {path} section '{elt.get('name', '?')}' fidelity '{sfid}' invalid (expected intent or verbatim)"
                    )
                elif sfid == "verbatim" and not path.endswith(".md"):
                    errors.append(
                        f"files.json: {path} section '{elt.get('name', '?')}' is verbatim but {path} is not Markdown (heading regions apply to .md only)"
                    )
            elif not isinstance(elt, str):
                errors.append(
                    f"files.json: {path} section entry {elt!r} must be a string or object"
                )

        # Every declared section must resolve to a real `## <heading>` in the hub's own copy of the file, per spec/section-model.md "Enforcement".
        # Without this, a renamed or mistyped section name declares a region that does not exist.
        # The downstream verbatim byte-match in audit.py then has nothing to compare.
        # The section silently stops being checked anywhere, which is the quiet-narrowing failure Verification Discipline forbids.
        # This is Markdown only, and only where the hub ships the file.
        if path.endswith(".md") and (ROOT / path).exists():
            hub_text = (ROOT / path).read_text(encoding="utf-8", errors="replace")
            headings: set[str] = {
                h.text for h in fidelity_text_module().headings(hub_text) if h.level == 2
            }
            for elt in sections:
                name = elt.get("name") if isinstance(elt, dict) else elt
                # Exact, not section_key(), on purpose: the declared name is the verbatim "path > section" disposition label, so it must stay byte-equal to the heading.
                if isinstance(name, str) and name and name not in headings:
                    errors.append(
                        f"files.json: {path} declares section '{name}' but no '## {name}' heading exists in {path}"
                    )

    errors.extend(carried_link_errors(ROOT, baseline))
    errors.extend(placeholder_errors(ROOT, baseline))
    errors.extend(version_literal_errors(ROOT))
    errors.extend(model_tier_errors(ROOT))

    # Validate the divergence ledger in spec/divergences.json when present, so a mistyped repo name or disposition fails CI rather than silently dropping a burn-down row.
    dispositions = ("re-vendor", "track", "accepted", "upstream-candidate", "investigate", "retire")
    fleet_gaps: dict[str, object] = {}
    div_gaps: list[object] = []
    if (ROOT / "spec/divergences.json").exists():
        div: object = load("spec/divergences.json")
        repo_names: set[object] = {r.get("name") for r in repos["repos"] if isinstance(r, dict)}
        manifest_paths: set[object] = {i.get("path") for i in baseline if isinstance(i, dict)}
        # A verbatim section is an addressable unit too, labeled "path > section" to match fidelity_honesty's SECTION_SEP, so a section-scoped divergence can carry its own disposition.
        # Only well-formed section entries produce a label, since a malformed one is already reported by the files.json checks above.
        for i in baseline:
            if (
                not isinstance(i, dict)
                or not isinstance(i.get("path"), str)
                or not isinstance(i.get("sections"), list)
            ):
                continue
            for elt in i["sections"]:
                if (
                    isinstance(elt, dict)
                    and elt.get("fidelity") == "verbatim"
                    and isinstance(elt.get("name"), str)
                    and elt["name"]
                ):
                    manifest_paths.add(f"{i['path']} > {elt['name']}")
        # Guard the root type: a non-object root (a list from a bad edit) would crash the .get() calls below.
        if not isinstance(div, dict):
            errors.append("divergences.json: root must be an object")
            div = {}
        div_dispositions: object = div.get("dispositions", [])
        if not isinstance(div_dispositions, list):
            errors.append("divergences.json: 'dispositions' must be an array")
            div_dispositions = []
        declared_gaps: object = div.get("gaps", [])
        if not isinstance(declared_gaps, list):
            errors.append("divergences.json: 'gaps' must be an array")
            declared_gaps = []
        div_gaps = declared_gaps
        for d in div_dispositions:
            if not isinstance(d, dict):
                errors.append(f"divergences.json: disposition {d!r} is not an object")
                continue
            p: object = d.get("path")
            # The isinstance guard comes first, since a non-string path is unhashable and would crash the membership test.
            if not isinstance(p, str):
                errors.append(f"divergences.json: disposition path {p!r} must be a string")
            elif p not in manifest_paths:
                errors.append(f"divergences.json: disposition path '{p}' is not a manifest unit")
            if d.get("disposition") not in dispositions:
                errors.append(
                    f"divergences.json: '{p}' disposition '{d.get('disposition')}' invalid (expected one of {', '.join(dispositions)})"
                )
            errors.extend(repos_errors(f"'{p}'", d.get("repos"), repo_names))
            if not isinstance(d.get("reason"), str) or not d.get("reason"):
                errors.append(f"divergences.json: '{p}' reason must be a non-empty string")
            if not (d.get("tracking") is None or isinstance(d.get("tracking"), str)):
                errors.append(f"divergences.json: '{p}' tracking must be a string or null")
            errors.extend(investigate_tracking_errors(f"'{p}'", d))
        for g in div_gaps:
            if not isinstance(g, dict):
                errors.append(f"divergences.json: gap {g!r} is not an object")
                continue
            gp: object = g.get("path")
            # The isinstance guard comes first, since a non-string path is unhashable and would crash the membership test.
            if not isinstance(gp, str):
                errors.append(f"divergences.json: gap path {gp!r} must be a string")
            elif gp in manifest_paths:
                errors.append(
                    f"divergences.json: gap '{gp}' is already a manifest unit (not a gap)"
                )
            if g.get("disposition") not in dispositions:
                errors.append(
                    f"divergences.json: gap '{gp}' disposition '{g.get('disposition')}' invalid (expected one of {', '.join(dispositions)})"
                )
            if not isinstance(g.get("reason"), str) or not g.get("reason"):
                errors.append(f"divergences.json: gap '{gp}' reason must be a non-empty string")
            if not (g.get("tracking") is None or isinstance(g.get("tracking"), str)):
                errors.append(f"divergences.json: gap '{gp}' tracking must be a string or null")
            errors.extend(investigate_tracking_errors(f"gap '{gp}'", g))
        cataloged_names: set[object] = {
            r.get("name")
            for r in repos["repos"]
            if isinstance(r, dict) and r.get("status") == "cataloged"
        }
        scope_errors, fleet_gaps = gap_scope_errors(div_gaps, repo_names, cataloged_names)
        errors.extend(scope_errors)

    tracked = hub_tracked_paths(ROOT)
    if tracked is None:
        errors.append(
            "files.json: could not list the hub's tracked files with git ls-files, so no dropped carry was checked"
        )
    else:
        baseline_paths: set[str] = {
            i["path"] for i in baseline if isinstance(i, dict) and isinstance(i.get("path"), str)
        }
        owned_roots: list[str] = [
            o["source"]
            for o in owned_trees
            if isinstance(o, dict) and isinstance(o.get("source"), str)
        ]
        errors.extend(
            dropped_carry_errors(baseline_paths, fleet_gaps, tracked, validated_trees, owned_roots)
        )
        errors.extend(
            retired_path_errors(
                div_gaps, fleet_gaps, baseline_paths, tracked, validated_trees, owned_roots
            )
        )

    errors.extend(dropped_tree_errors([t["target"] for t in validated_trees], fleet_gaps))

    errors.extend(check_registry_errors(load("spec/checks.json"), types, repos))

    errors += secret_scope_errors(secrets, repos)
    errors += short_name_errors(repos["repos"])
    if errors:
        print("Spec validation FAILED:")
        for err in errors:
            print(f"  - {err}")
        return 1
    cataloged = sum(
        1 for r in repos["repos"] if isinstance(r, dict) and r.get("status") == "cataloged"
    )
    backlog = sum(1 for r in repos["repos"] if isinstance(r, dict) and r.get("status") == "backlog")
    archived = sum(
        1 for r in repos["repos"] if isinstance(r, dict) and r.get("status") == "archived"
    )
    excluded = sum(
        1 for r in repos["repos"] if isinstance(r, dict) and r.get("status") == "excluded"
    )
    print(
        f"Spec validation OK: {cataloged} cataloged repos classify cleanly. "
        f"{backlog} backlog repos await classification. "
        f"{archived} archived, {excluded} excluded repos carry a valid entry."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
