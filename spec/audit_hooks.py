"""The carried hook helper, judged for spec/audit.py against its catalog snippet.

A repo keeps the helper at its root, and its absence is parity.hooks's to judge, so only a tracked copy is read.
A copy under the former name is filenaming.scripts's to report, so this reads only the current name.
spec/audit.py passes in its verbatim comparison and history reads, since importing it here would be circular.
"""

HELPER = "hub_fetch_run.py"
FORMER = "hub-fetch-run.py"
SNIPPET = "catalog/snippets/hub_fetch_run.py"
FORMER_SNIPPET = "catalog/snippets/hub-fetch-run.py"


def helper_findings(run, check_verbatim, matches_hub_history, stale, modified):
    """A root copy is check_verbatim's, except that a modified copy matching a revision of the snippet's former path is stale.

    The snippet's history starts at its rename, which changed its text, so a pre-rename copy renamed by hand matches none of it.
    """
    if run.tree is None or HELPER not in run.tree:
        return []
    text = run.read_text(HELPER)
    if text is None:
        return [run.unread("verbatim", HELPER, f"compare it with {SNIPPET}")]
    verdict = check_verbatim(HELPER, text, SNIPPET)
    if verdict == modified(HELPER) and matches_hub_history(text, FORMER_SNIPPET):
        return stale(HELPER)
    return verdict
