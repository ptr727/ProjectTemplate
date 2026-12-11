"""The carried hook helper and each hook config's prose-gate call, judged for spec/audit.py against the catalog snippets.

A repo keeps the helper at its root, and its absence is parity.hooks's to judge, so only a tracked copy is read.
spec/audit.py passes in its verbatim comparison and history reads, since importing it here would be circular.
"""

import re

import audit_develop
import yaml

HELPER = "hub_fetch_run.py"
FORMER = "hub-fetch-run.py"
SNIPPET = "catalog/snippets/hub_fetch_run.py"
FORMER_SNIPPET = "catalog/snippets/hub-fetch-run.py"
HOOK_SNIPPETS = {
    ".husky/pre-commit": "catalog/snippets/husky/pre-commit",
    ".pre-commit-config.yaml": "catalog/snippets/pre-commit/.pre-commit-config.yaml",
}
PROSE_GATE_CALL = re.compile(r"prose_lint\.py(?=\s|$)")
SHELL_OPERATOR = re.compile(r"\d*[<>]|[|&;]")


def helper_findings(run, check_verbatim, matches_hub_history, stale_verbatim):
    """A former-name copy is stale, and a root copy is check_verbatim's, a revision under the snippet's former path counting as stale."""
    if run.tree is None:
        return []
    findings = []
    if FORMER in run.tree:
        remedy = f"re-vendor {SNIPPET} as {HELPER} and rename every call to it"
        if HELPER in run.tree:
            remedy = (
                f"delete it, since {HELPER} is tracked beside it, and move every call to {HELPER}"
            )
        findings.append(
            (
                "DRIFT",
                f"verbatim: {FORMER} is the hook helper's former name, so it is stale - {remedy}",
            )
        )
    if HELPER not in run.tree:
        return findings
    text = run.read_text(HELPER)
    if text is None:
        return findings + [run.unread("verbatim", HELPER, f"compare it with {SNIPPET}")]
    verdict = check_verbatim(HELPER, text, SNIPPET)
    if verdict and matches_hub_history(text, FORMER_SNIPPET):
        verdict = stale_verbatim(HELPER)
    return findings + verdict


def _through_terminator(tokens):
    """The tokens up to and including the first `--`, stopping short of a shell operator that ends the command first."""
    for i, token in enumerate(tokens):
        if token == "--":
            return tokens[: i + 1]
        if SHELL_OPERATOR.match(token):
            return tokens[:i]
    return tokens


def prose_gate_arguments(path, text):
    """The arguments each prose-gate call in a hook config passes after prose_lint.py, through its `--`.

    A `.pre-commit-config.yaml` call is a hook's entry followed by its args. A shell hook's call is
    the rest of its line once backslash continuations are joined, and a comment line is skipped.
    """
    calls = []
    if path.endswith(".yaml"):
        doc = yaml.safe_load(text)
        repos = (doc.get("repos") or []) if isinstance(doc, dict) else []
        hooks = [h for r in repos if isinstance(r, dict) for h in r.get("hooks") or []]
        for hook in hooks:
            entry = hook.get("entry") if isinstance(hook, dict) else None
            if isinstance(entry, str) and PROSE_GATE_CALL.search(entry):
                tokens = PROSE_GATE_CALL.split(entry, maxsplit=1)[1].split()
                calls.append(tokens + [str(a) for a in hook.get("args") or []])
    else:
        for line in re.sub(r"\\\r?\n", " ", text).splitlines():
            if not line.lstrip().startswith("#") and PROSE_GATE_CALL.search(line):
                calls.append(PROSE_GATE_CALL.split(line, maxsplit=1)[1].split())
    return [_through_terminator(tokens) for tokens in calls]


def prose_gate_findings(run, canonical_text, develop_text):
    """Each prose-gate call in a carried hook config passes the arguments its snippet's one call passes.

    A call passing the arguments of the snippet at the hub's develop tip instead is an advisory.
    """
    if run.tree is None:
        return []
    findings = []
    for path, snippet in HOOK_SNIPPETS.items():
        if path not in run.tree:
            continue
        canon = canonical_text(snippet)
        want = prose_gate_arguments(snippet, canon) if canon is not None else []
        if len(want) != 1:
            findings.append(
                (
                    "DRIFT",
                    f"hooks: {snippet} holds no single prose-gate call to read the expected arguments from (spec error?)",
                )
            )
            continue
        text = run.read_text(path)
        if text is None:
            findings.append(run.unread("hooks", path, "read its prose-gate arguments"))
            continue
        try:
            calls = prose_gate_arguments(path, text)
        except yaml.YAMLError as exc:
            findings.append(
                (
                    "DRIFT",
                    f"hooks: {path} does not parse as YAML, so its prose-gate arguments are undecided: {exc}",
                )
            )
            continue
        expected = " ".join(want[0])
        for got in calls:
            if got == want[0]:
                continue
            develop = develop_text(snippet)
            if develop is not None and got in prose_gate_arguments(snippet, develop):
                findings.append(
                    audit_develop.advisory(
                        path, "passes the hub develop snippet's prose-gate arguments"
                    )
                )
                continue
            findings.append(
                (
                    "DRIFT",
                    f"hooks: {path} passes the prose gate `{' '.join(got)}` rather than the `{expected}` of {snippet} - move the call to the snippet's form",
                )
            )
    return findings
