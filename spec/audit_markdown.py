"""The audit's Markdown reading and its README checks, read with markdown-it-py."""

import itertools
import json
import pathlib
import re
import urllib.error
import urllib.parse
import urllib.request

import fidelity_text
import markdown_it
import validate
from fidelity_text import extract_section, normalize, section_key, strip_sections

VSCODE_FRAGMENTS = pathlib.Path(__file__).resolve().parents[1] / "catalog" / "snippets" / "vscode"

WORKSPACE_FRAGMENTS = (
    ("base.jsonc", "*"),
    ("dotnet.jsonc", ["csharp"]),
    ("python.jsonc", ["python"]),
    ("docker.jsonc", ["docker"]),
)

CONTAINER_LANGUAGES = {"dotnet": "dotnet.jsonc", "python": "python.jsonc"}
DEVCONTAINER_PATH = re.compile(
    r"\.devcontainer(?:/(?:([^/]+)/)?devcontainer)?\.json|\.devcontainer/[^/]+\.code-workspace"
)

FRAGMENT_LEFTOVERS = {
    "python.jsonc": (("[python]", "editor.codeActionsOnSave", "source.organizeImports"),),
}


def toc_core():
    """The action-owned Table of Contents module, as `fidelity_text` loads it, so the audit holds one copy."""
    return fidelity_text.toc_core()


def toc_findings(text, levels):
    """`(line, message)` for each Table of Contents finding in one Markdown file.

    A missing Table of Contents is not one: `readme.sections` reports it for the root README.
    """
    return [(f.line, f.message) for f in toc_core().check_text(text, levels)]


def root_workspaces(run, gh):
    """The root `*.code-workspace` file names on the ground-truth branch, sorted, listed once per run."""
    if not hasattr(run, "workspace_names"):
        listing = gh(f"repos/{run.slug}/contents/?ref={run.ref}", ok404=True) or []
        run.workspace_names = sorted(
            it["name"]
            for it in listing
            if isinstance(it, dict)
            and it.get("type") == "file"
            and it.get("name", "").endswith(".code-workspace")
        )
    return run.workspace_names


def markdown_toc_findings(run, gh):
    """Each Markdown file's bare carriage returns, and its Table of Contents list and omit markers, outside a `trees[]` target the hub owns."""
    if run.tree is None:
        return []
    core = toc_core()
    levels = core.DEFAULT_LEVELS
    for name in root_workspaces(run, gh)[:1]:
        levels = core.levels_from_workspace(run.read_text(name))
    trees = run.spec["files"].get("trees", [])
    findings = []
    for path in sorted(p for p in run.tree if p.endswith(".md")):
        if validate.tree_carrying(trees, path) is not None:
            continue
        text = run.docs.get(path) or run.read_text(path)
        if text is None:
            findings.append(run.unread("markdown", path, "check its Table of Contents"))
            continue
        findings.extend(
            ("LETTER", f"markdown: {path}:{line}: {message}")
            for line, message in toc_findings(text, levels)
        )
    return findings


def fragment_requirements(fragment_text):
    """`(settings, recommendations)` a parsed workspace fragment asks for, each empty where it asks for none."""
    doc = toc_core().workspace_settings(fragment_text)
    if doc is None:
        raise ValueError("a workspace fragment does not parse as JSON with comments")
    return doc.get("settings", {}), doc.get("extensions", {}).get("recommendations", [])


def missing_settings(want, have, path=""):
    """Each key path of `want` that `have` lacks or holds a different value for, nested objects compared as subsets."""
    if not isinstance(want, dict):
        return (
            []
            if json.dumps(have, sort_keys=True) == json.dumps(want, sort_keys=True)
            else [(path, want)]
        )
    if not isinstance(have, dict):
        return [(path, want)]
    out = []
    for key, value in want.items():
        sub = f"{path}[{json.dumps(key)}]"
        if key in have:
            out.extend(missing_settings(value, have[key], sub))
        elif isinstance(value, dict) and value:
            out.extend(missing_settings(value, {}, sub))
        else:
            out.append((sub, value))
    return out


def checkout_fragment(rel_path):
    """The text of one hub file in this checkout, or None where it is absent.

    The tests and selftest read through it in place of the hub's main.
    """
    path = VSCODE_FRAGMENTS.parents[2] / rel_path
    return path.read_text(encoding="utf-8") if path.is_file() else None


def nested(doc, *keys):
    """The object at the nested key path `keys`, or an empty one where a step is absent or not an object."""
    for key in keys:
        doc = doc.get(key) if isinstance(doc, dict) else None
    return doc if isinstance(doc, dict) else {}


def lower_strings(value):
    """The lowercased strings of a JSON list, or an empty set for anything else."""
    return {v.lower() for v in value if isinstance(v, str)} if isinstance(value, list) else set()


def fragment_findings(names, settings, extensions, read_fragment, unreadable, ext_key):
    """What a parsed file lacks of each named fragment, as messages, its settings skipped where `settings` is None.

    A fragment the reader returns no text for, or whose text does not parse, is added to `unreadable` and skipped.
    Without that list it raises `ValueError` naming the fragment.
    """
    out = []
    for name in names:
        fragment = read_fragment(f"catalog/snippets/vscode/{name}")
        try:
            if fragment is None:
                raise ValueError("the hub returned no text")
            want_settings, want_ext = fragment_requirements(fragment)
        except ValueError as e:
            if unreadable is None:
                raise ValueError(f"the {name} workspace fragment is unreadable: {e}") from e
            if name not in unreadable:
                unreadable.append(name)
            continue
        if settings is not None:
            for path, value in missing_settings(want_settings, settings):
                out.append(f"settings{path} must be {json.dumps(value)} (from {name})")
            out.extend(
                f"settings{''.join(f'[{json.dumps(k)}]' for k in keys)} must be removed (from {name})"
                for keys in FRAGMENT_LEFTOVERS.get(name, ())
                if keys[-1] in nested(settings, *keys[:-1])
            )
        out.extend(
            f"{ext_key} must list {ext} (from {name})"
            for ext in want_ext
            if ext.lower() not in extensions
        )
    return out


def workspace_fragment_findings(
    text, sel, applies, read_fragment=checkout_fragment, unreadable=None
):
    """What a workspace file lacks of the base fragment and of each per-type fragment its selectors apply, as messages.

    A key path a fragment replaced is reported where the file still holds it. Unreadable fragments go as `fragment_findings` says.
    """
    doc = toc_core().workspace_settings(text)
    if doc is None:
        return ["the workspace file does not parse as JSON with comments"]
    return fragment_findings(
        [name for name, applies_to in WORKSPACE_FRAGMENTS if applies(applies_to, sel)],
        nested(doc, "settings"),
        lower_strings(nested(doc, "extensions").get("recommendations")),
        read_fragment,
        unreadable,
        "extensions.recommendations",
    )


def devcontainer_findings(
    path, text, sel, applies, read_fragment=checkout_fragment, unreadable=None
):
    """What a devcontainer file's extension list lacks of its fragments' recommendations, as messages.

    It takes the base fragment, and `docker.jsonc` where the selectors apply it. One under `.devcontainer/<language>/` takes
    that language's fragment alone, and any other each language fragment the selectors apply. Settings are not compared.
    """
    doc = toc_core().workspace_settings(text)
    if doc is None:
        return ["the devcontainer file does not parse as JSON with comments"]
    match = DEVCONTAINER_PATH.fullmatch(path)
    own = CONTAINER_LANGUAGES.get(match.group(1)) if match else None
    return fragment_findings(
        [
            name
            for name, applies_to in WORKSPACE_FRAGMENTS
            if name == own
            or (applies(applies_to, sel) and not (own and name in CONTAINER_LANGUAGES.values()))
        ],
        None,
        lower_strings(nested(doc, "customizations", "vscode").get("extensions")),
        read_fragment,
        unreadable,
        "customizations.vscode.extensions",
    )


MISSING_WORKSPACE = (
    "workspace: no root .code-workspace file, so the shared editor settings "
    "and extension recommendations have no home (GOVERNANCE.md Editor and Tasks)"
)


def root_workspace_in_tree(tree):
    """True if the read file tree holds a `*.code-workspace` file at the root.

    The contents listing can fail quietly, so a missing file is reported only where the tree agrees.
    """
    return any("/" not in path and path.endswith(".code-workspace") for path in tree)


def workspace_fragment_run_findings(run, gh, applies, read_fragment, devcontainer_paths=()):
    """Each root workspace file, and each `devcontainer_paths` file, carries what its fragments ask of it."""
    findings = []
    unreadable = []
    workspaces = root_workspaces(run, gh)
    if not workspaces and run.tree is not None and not root_workspace_in_tree(run.tree):
        findings.append(("LETTER", MISSING_WORKSPACE))
    for ws_name in [*workspaces, *devcontainer_paths]:
        ws_text = run.read_text(ws_name)
        if ws_text is None:
            findings.append(
                run.unread("markdown", ws_name, "check it against the workspace fragments")
            )
            continue
        if ws_name.endswith(".code-workspace"):
            whys = workspace_fragment_findings(ws_text, run.sel, applies, read_fragment, unreadable)
        else:
            whys = devcontainer_findings(
                ws_name, ws_text, run.sel, applies, read_fragment, unreadable
            )
        findings.extend(("LETTER", f"markdown: {ws_name}: {why}") for why in whys)
    findings.extend(
        (
            "DRIFT",
            f"markdown: the {name} workspace fragment is unreadable from the hub (spec error?)",
        )
        for name in unreadable
    )
    return findings


def workspace_check_findings(run, gh, applies, canonical_current_text):
    """The `workspace.fragments` check, over the root workspaces and each devcontainer file a readable tree holds."""
    paths = sorted(p for p in run.tree or () if DEVCONTAINER_PATH.fullmatch(p))
    return workspace_fragment_run_findings(run, gh, applies, canonical_current_text, paths)


def toc_selftest_cases():
    """Selftest cases for the Table of Contents checks, as `(label, got, want)` rows."""
    omit = "<!-- omit from toc -->"
    stale = f"# T {omit}\n\n## Table of Contents {omit}\n\n## A\n"
    base_text = (VSCODE_FRAGMENTS / "base.jsonc").read_text(encoding="utf-8")
    base_settings, base_recommendations = fragment_requirements(base_text)
    base = json.dumps(toc_core().workspace_settings(base_text))

    def only_base(applies_to, sel):
        return applies_to == "*"

    return [
        (
            "a stale Table of Contents",
            toc_findings(stale, toc_core().DEFAULT_LEVELS),
            [(3, "Stale TOC, run scripts/toc_lint.py --fix FILE, downstream via hub_fetch_run.py")],
        ),
        (
            "a workspace missing the base fragment",
            len(workspace_fragment_findings("{}", set(), only_base)),
            len(missing_settings(base_settings, {})) + len(base_recommendations),
        ),
        (
            "a workspace carrying the base fragment",
            workspace_fragment_findings(base, set(), only_base),
            [],
        ),
    ]


def docker_hub_description(slug):
    """The Docker Hub short description for a repo, or None if the image is absent (HTTP 404).

    A transient failure raises, so the caller reports it as unverified rather than passing.
    """
    owner, repo = slug.split("/", 1)
    url = f"https://hub.docker.com/v2/repositories/{owner.lower()}/{repo.lower()}/"
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return json.loads(r.read().decode("utf-8")).get("description")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def undeclared_h2_headings(text, declared):
    """Top-level `##` headings in `text` that `declared` does not name, folded and sorted."""
    h2s = {section_key(h) for level, h, _, _ in _atx_headings(text) if level == 2}
    return sorted(h2s - {section_key(d) for d in declared})


# CommonMark plus tables, with escapes kept as their own tokens so a line can be rebuilt from its source.
_MD = markdown_it.MarkdownIt("commonmark").enable("table").disable("text_join")


def _atx_headings(text):
    """`(level, text, first line, last line)` for each top-level `#` heading, read by the region reader itself.

    A setext heading is left out, and so is one inside a code block, a blockquote, or a list item.
    """
    return [(h.level, h.text, h.line, h.line + 1) for h in fidelity_text.headings(text)]


def references(text):
    """The reference definitions markdown-it reads from a document, keyed the way it resolves a link."""
    env = {}
    _MD.parse(text, env)
    return env.get("references", {})


def heading_texts(markdown):
    """Lowercased texts of the headings `_atx_headings` reads, for case-insensitive section-presence matching."""
    return {section_key(h) for _, h, _, _ in _atx_headings(markdown)}


_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def strip_md_links(text, references=None):
    """`text` with each Markdown link reduced to its label and each image to its alt text.

    `references` is the document's reference table, so `[text][ref]` is a link only where `ref` is defined.
    A text carrying neither comes back unchanged.
    """
    tokens = _MD.parseInline(text, {"references": dict(references or {})})[0].children or []
    if not any(tok.type in ("link_open", "image") for tok in tokens):
        return text
    out, pos = [], 0
    for tok in tokens:
        if tok.type in ("text", "html_inline", "image"):
            out.append(tok.content)
        elif tok.type == "code_inline":
            # The parser trims a code span's padding, so the span is taken from the source as written.
            fence = re.escape(tok.markup)
            span = re.compile(f"{fence} ?{re.escape(tok.content)} ?{fence}").search(text, pos)
            out.append(span.group(0) if span else tok.markup + tok.content + tok.markup)
            pos = span.end() if span else pos
        elif tok.type == "softbreak":
            out.append("\n")
        elif tok.type not in ("link_open", "link_close"):
            out.append(tok.markup)
    return "".join(out)


def title_and_intro(text):
    """The H1 title text and the intro region between it and the first H2, HTML comments stripped."""
    lines = _HTML_COMMENT.sub("", normalize(text)).split("\n")
    heads = _atx_headings("\n".join(lines))
    first = next((h for h in heads if h[0] == 1), None)
    if first is None:
        return None, ""
    end = next((h[2] for h in heads if h[0] == 2 and h[2] > first[2]), len(lines))
    return first[1].strip(), "\n".join(ln.rstrip() for ln in lines[first[3] : end]).strip("\n")


def tagline(intro):
    """The first line of a README/HISTORY intro region, the one canonical short description."""
    return intro.split("\n")[0]


# Text scans, since a parsed link keeps its target but not the reference name and position these checks read.
_MD_IMAGE_REF = re.compile(r"!\[[^\]]*\]\[([^\]]+)\]")

_MD_IMAGE_INLINE = re.compile(r"!\[[^\]]*\]\((\S+?)\)")

# A URI scheme needs more than one character so a `C:` drive letter is not read as one.
_URI_SCHEME = re.compile(r"[a-z][a-z0-9+.\-]+:", re.IGNORECASE)


def unfenced_text(text):
    """`text` normalized with every fenced code block's lines removed, since markup in a sample is shown rather than used."""
    base = normalize(text)
    fenced = fidelity_text.code_lines(base, fenced_only=True)
    return "\n".join(ln for i, ln in enumerate(base.split("\n")) if i not in fenced)


def definitions(text):
    """The reference definitions the document renders, as written and in order, read by the parser rather than by a line scan."""
    return fidelity_text.link_definitions(normalize(text))


def reference_table(text):
    """Each definition's destination keyed the way a reference finds it, so `![x][Docs]` resolves to `[docs]`."""
    return {fidelity_text.reference_key(d.label): d.url for d in definitions(text)}


def readme_region(text, heading):
    """extract_section against a comment-stripped, unfenced copy of the document, or None where the heading is absent."""
    return extract_section(_HTML_COMMENT.sub("", unfenced_text(text)), heading)


def shield_endpoints(region, defs):
    """The image URLs a Markdown region renders, from its `![alt][ref]` and `![alt](url)` uses.

    `defs` is the document's reference_table.
    """
    region = region or ""
    keys = (fidelity_text.reference_key(m.group(1)) for m in _MD_IMAGE_REF.finditer(region))
    urls = [defs[k] for k in keys if k in defs]
    return urls + [m.group(1) for m in _MD_IMAGE_INLINE.finditer(region)]


def shield_matches(url, shield):
    """True where a rendered URL is the shield the model describes, by endpoint plus its query discriminators."""
    return (
        shield["match"] in url
        and all(q in url for q in shield.get("requireQuery", []))
        and (shield.get("forbidQuery") is None or shield["forbidQuery"] not in url)
    )


def addressed_region(text, address):
    """The region a shield's `in` address names, as `Heading` or `Heading > Sub-heading`, or None if absent."""
    parts = [p.strip() for p in address.split(">")]
    body = readme_region(text, parts[0])
    if body is None or len(parts) == 1:
        return body
    lines = body.split("\n")
    h3s = [h for h in _atx_headings(body) if h[0] == 3]
    for i, (_, name, _, end) in enumerate(h3s):
        if section_key(name) == section_key(parts[1]):
            stop = h3s[i + 1][2] if i + 1 < len(h3s) else len(lines)
            return "\n".join(lines[end:stop])
    return None


def ordered_headings(markdown, level):
    """Texts of the headings `_atx_headings` reads at `level`, in document order, HTML comments stripped."""
    return [
        _HTML_COMMENT.sub("", h).strip() for lv, h, _, _ in _atx_headings(markdown) if lv == level
    ]


def readme_section_findings(text, model, sel, public):
    """README section presence and order against spec/readme-sections.json."""
    findings = []
    by_name = {section_key(s["name"]): s for s in model["sections"]}
    retired = {section_key(r): s for s in model["sections"] for r in s.get("retiredNames", [])}
    heads = ordered_headings(text, 2)
    lower = [section_key(h) for h in heads]
    present = set(lower)

    for h, hl in zip(heads, lower):
        if hl in retired:
            findings.append(
                (
                    "LETTER",
                    f"readme: section '{h}' uses a retired name - rename it to '{retired[hl]['name']}', which has no accepted aliases (spec/readme-structure.md)",
                )
            )

    for s in model["sections"]:
        req = s["required"]
        if req == "optional" or (req == "public" and not public):
            continue
        if {t.lower() for t in s.get("notApplicableTo", [])} & {t.lower() for t in sel}:
            continue
        if section_key(s["name"]) in present or any(
            section_key(r) in present for r in s.get("retiredNames", [])
        ):
            continue
        why = " (a public repo; optional while private)" if req == "public" else ""
        findings.append(
            (
                "LETTER",
                f"readme: no `## {s['name']}` section{why} - it is a required section (spec/readme-structure.md)",
            )
        )

    seq = [
        (by_name.get(hl) or retired.get(hl), h)
        for h, hl in zip(heads, lower)
        if hl in by_name or hl in retired
    ]
    for (prev, prev_h), (cur, cur_h) in itertools.pairwise(seq):
        if cur["ordinal"] < prev["ordinal"]:
            findings.append(
                (
                    "LETTER",
                    f"readme: section '{cur_h}' follows '{prev_h}' but is ordered before it - the declared sections keep their relative order (spec/readme-structure.md)",
                )
            )

    last = next((s for s in model["sections"] if s.get("last")), None)
    if last and section_key(last["name"]) in present and lower[-1] != section_key(last["name"]):
        findings.append(
            (
                "LETTER",
                f"readme: `## {last['name']}` is not the last section, '{heads[-1]}' follows it - it closes the file, immediately before the link definitions (spec/readme-structure.md)",
            )
        )

    for s in model["sections"]:
        if section_key(s["name"]) not in present or not s.get("subsections"):
            continue
        have = {section_key(h) for h in ordered_headings(readme_region(text, s["name"]) or "", 3)}
        for sub in s["subsections"]:
            if section_key(sub) not in have:
                findings.append(
                    (
                        "LETTER",
                        f"readme: `## {s['name']}` carries no `### {sub}` sub-section (spec/readme-structure.md)",
                    )
                )
    return findings


def distribution_prefixes(model, slug):
    """The URL prefixes that make a link this repo's own, from the model's single declaration of ownership."""
    owner = slug.split("/")[0]
    return tuple(
        p.replace("{slug}", slug).replace("{owner}", owner).lower()
        for p in model.get("distribution", {}).get("urlPrefixes", [])
    )


def link_kind(url, slug, is_rendered=False, prefixes=()):
    """Which linkGroups kind a reference definition points at, for the repo at `slug`."""
    if url.startswith("#"):
        return "anchor"
    if not url.startswith(("http://", "https://")) and not _URI_SCHEME.match(url):
        return "local"
    if prefixes and url.lower().startswith(tuple(prefixes)):
        return "distribution"
    return "shield" if is_rendered else "external"


def canonical_link_entry(url, model, slug):
    """The canonicalLinks entry `url` is a destination for, or None where the model fixes no name for it."""
    base = f"https://github.com/{slug}"
    bare = url.rstrip("/")
    for c in model.get("canonicalLinks", []):
        if "match" in c:
            if re.search(c["match"], url):
                return c
            continue
        if "repoPath" not in c:
            # Loud rather than skipped, since skipping would quietly stop enforcing this destination's name.
            raise KeyError(
                f"spec/readme-sections.json: canonicalLinks entry '{c.get('name')}' carries neither repoPath nor match"
            )
        want = (base + c["repoPath"]).rstrip("/")
        if (
            bare.lower().startswith(want.lower())
            if c.get("prefix")
            else bare.lower() == want.lower()
        ):
            return c
    return None


def canonical_name_findings(defs, model, slug, rendered=(), prefixes=()):
    """Reference names against canonicalLinks, resolved over the whole definition set rather than one at a time."""
    findings, hits = [], {}
    for ref, url in defs:
        if link_kind(url, slug, ref in rendered, prefixes) != "distribution":
            continue
        c = canonical_link_entry(url, model, slug)
        if c:
            hits.setdefault(c["name"], (c, []))[1].append((ref, url))
    for name, (c, group) in hits.items():
        if c.get("perTarget") and len(group) > 1:
            for ref, url in group:
                if not (ref.endswith(f"-{name}") and len(ref) > len(name) + 1):
                    findings.append(
                        (
                            "LETTER",
                            f"readme: the reference `[{ref}]` points at {url} - this repo publishes {len(group)} of these, so each is named `<target>-{name}` (spec/readme-structure.md)",
                        )
                    )
        else:
            for ref, url in group:
                if ref != name:
                    findings.append(
                        (
                            "LETTER",
                            f"readme: the reference `[{ref}]` points at {url} and is named `{name}` in every repo - a shared destination carries a shared name (spec/readme-structure.md)",
                        )
                    )
    return findings


def readme_link_findings(run, _readme):
    """Reference-definition naming and grouping, per the linkGroups, linkNaming and canonicalLinks model."""
    text, findings = _readme(run), []
    if text is None:
        return []
    model, slug = run.spec["readme"], run.slug
    suffixes = {n["kind"]: n["suffix"] for n in model["linkNaming"]}
    prefixes = distribution_prefixes(model, slug)
    groups = model["linkGroups"]
    declared = [g["name"] for g in groups]
    holds = {g["name"].lower(): g["holds"] for g in groups}

    base = normalize(text)
    fenced = fidelity_text.code_lines(base, fenced_only=True)
    starts = {d.line: d for d in fidelity_text.link_definitions(base)}
    seen_headers, current, in_group = [], None, {}
    for i, ln in enumerate(base.split("\n")):
        if i in fenced:
            continue
        s = ln.strip()
        h = re.fullmatch(r"<!--\s*(.*?)\s*-->", s)
        if h and "omit from toc" not in h.group(1):
            if not any(
                h.group(1).lower().startswith(d.lower()) for d in model.get("directiveComments", [])
            ):
                current = h.group(1)
            continue
        d = starts.get(i)
        if d:
            if current is not None and current not in in_group:
                seen_headers.append(current)
            in_group.setdefault(current, []).append((d.label, d.url))

    all_defs = [p for v in in_group.values() for p in v]
    # A reference the document renders as an image is a shield whatever host serves it, so resolve those first.
    unfenced = unfenced_text(text)
    images = {fidelity_text.reference_key(m.group(1)) for m in _MD_IMAGE_REF.finditer(unfenced)}
    rendered = {ref for ref, _ in all_defs if fidelity_text.reference_key(ref) in images}
    described = {"shield": "a badge", "anchor": "an in-page anchor", "local": "a path in this repo"}
    for ref, url in all_defs:
        kind = link_kind(url, slug, ref in rendered, prefixes)
        want = suffixes.get(kind, "")
        got = "-shield" if ref.endswith("-shield") else "-link" if ref.endswith("-link") else ""
        if got != want:
            shown = f"`{want}`" if want else "a bare name with no suffix"
            findings.append(
                (
                    "LETTER",
                    f"readme: the reference `[{ref}]` points at {described.get(kind, 'a URI')} and should end in {shown} (spec/readme-structure.md)",
                )
            )
    findings += canonical_name_findings(all_defs, model, slug, rendered, prefixes)

    unknown = [h for h in seen_headers if h not in declared]
    if unknown:
        findings.append(
            (
                "DRIFT",
                f"readme: link-group header(s) outside the declared set: {', '.join(sorted(set(unknown)))} - the groups are {', '.join(declared)} (spec/readme-structure.md)",
            )
        )
    ordered = [h for h in seen_headers if h in declared]
    if ordered != sorted(ordered, key=declared.index):
        findings.append(
            (
                "DRIFT",
                f"readme: the link groups run {', '.join(ordered)} rather than the declared order (spec/readme-structure.md)",
            )
        )
    if in_group.get(None):
        if not seen_headers:
            findings.append(
                (
                    "DRIFT",
                    f"readme: the {len(in_group[None])} reference definitions carry no group headers - they are grouped under {', '.join(declared)} (spec/readme-structure.md)",
                )
            )
        else:
            findings.append(
                (
                    "DRIFT",
                    f"readme: {len(in_group[None])} reference definition(s) sit above the first group header (spec/readme-structure.md)",
                )
            )
    for header, defs in in_group.items():
        if header is None or not defs:
            continue
        names = [r for r, _ in defs]
        if names != sorted(names):
            findings.append(
                (
                    "DRIFT",
                    f"readme: the `{header}` group is not sorted by reference name (spec/readme-structure.md)",
                )
            )
        want_kind = holds.get(header.lower())
        strays = (
            {link_kind(u, slug, r in rendered, prefixes) for r, u in defs} - {want_kind}
            if want_kind
            else set()
        )
        if strays:
            findings.append(
                (
                    "DRIFT",
                    f"readme: the `{header}` group holds {', '.join(sorted(strays))} reference(s) where it holds {want_kind} (spec/readme-structure.md)",
                )
            )
    return findings


_TOOL_ENTRY = re.compile(r"^- \[([^\]]+)\]\[([^\]]+)\]: (\S.*)$")

_TOOL_LINK = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\[([^\]]+)\][\[(]")


def third_party_tool_findings(text, catalog):
    """A repo's 3rd Party Tools entries against the fleet bullet form and the shared catalog in spec/third-party-tools.json."""
    body = readme_region(text, "3rd Party Tools")
    if body is None:
        return []  # the absent section is already one finding from readme_section_findings
    tokens = _MD.parse(body)
    if any(tok.type == "table_open" for tok in tokens):
        return [
            (
                "LETTER",
                "readme: 3rd Party Tools is a table where the fleet form is a bullet list, `- [Name][name-link]: Description.` - one shape everywhere lets a reader and a copy between repos skip translating (spec/readme-structure.md)",
            )
        ]
    declared = {t["name"].lower(): t for t in catalog["tools"]}
    defs = reference_table(text)
    findings = []
    listed = []
    lines = body.split("\n")
    items = [tok for tok in tokens if tok.type == "list_item_open"]
    for tok in items:
        ln = lines[tok.map[0]]
        own_end = min(
            [t.map[0] for t in items if tok.map[0] < t.map[0] < tok.map[1]] or [tok.map[1]]
        )
        one_line = sum(1 for x in lines[tok.map[0] : own_end] if x.strip()) == 1
        nested = any(t.map[0] < tok.map[0] < t.map[1] for t in items)
        m = _TOOL_ENTRY.match(ln.rstrip()) if not nested and one_line else None
        if m and not validate.is_sentence(m.group(3)):
            m = None
        if not m:
            why = (
                "is nested inside another item"
                if nested
                else "spans more than one line"
                if not one_line
                else "differs from the exact form, a hyphen and one space, the reference link, a colon and one space, then a description opening with a capital and closing with a full stop"
            )
            link = _TOOL_LINK.match(ln)
            if link and not nested:
                listed.append(link.group(1))
            findings.append(
                (
                    "LETTER",
                    f"readme: 3rd Party Tools entry `{ln.rstrip()}` {why}, where the fleet shape is one line `- [Name][name-link]: Description.` (spec/readme-structure.md)",
                )
            )
            continue
        name, ref, desc = m.group(1), m.group(2), m.group(3)
        listed.append(name)
        want = declared.get(name.lower())
        if want is None:
            continue
        url = defs.get(fidelity_text.reference_key(ref))
        if url is not None and url.rstrip("/") != want["link"].rstrip("/"):
            findings.append(
                (
                    "LETTER",
                    f"readme: 3rd Party Tools links {name} as {url} where the fleet links it as {want['link']} - a shared tool carries one link (spec/third-party-tools.json)",
                )
            )
        if desc != want["description"]:
            findings.append(
                (
                    "LETTER",
                    f"readme: 3rd Party Tools describes {name} as '{desc}' where the fleet describes it as '{want['description']}' - a shared tool carries one description (spec/third-party-tools.json)",
                )
            )
    if not listed and not findings:
        return [
            (
                "LETTER",
                "readme: 3rd Party Tools holds no entries - the section is a bullet list of tools, `- [Name][name-link]: Description.`, not prose about them (spec/readme-structure.md)",
            )
        ]
    # Ordering covers every tool listed, not only the cataloged ones, since a reader scans the whole list.
    if listed != sorted(listed, key=str.lower):
        first = next(
            f"{a} before {b}" for a, b in itertools.pairwise(listed) if a.lower() > b.lower()
        )
        findings.append(
            (
                "LETTER",
                f"readme: 3rd Party Tools is not alphabetized ({first}) - the list is scanned rather than read (spec/readme-structure.md)",
            )
        )
    return findings


def readme_shield_findings(text, model, entry, coverage_types):
    """Shield presence, by the additive classes in spec/readme-sections.json.

    `coverage_types` is the audit's coverage_types() for this repo, which the `coverage` trigger reads.
    """
    findings = []
    unfenced = unfenced_text(text)
    defs = reference_table(text)
    # A retired badge service is scanned across the whole document rather than per section, since a dead badge is wrong wherever it sits.
    rendered_urls = set(shield_endpoints(unfenced, defs))
    used_refs = {fidelity_text.reference_key(m.group(1)) for m in _MD_IMAGE_REF.finditer(unfenced)}
    for dep in model.get("deprecatedShields", []):
        defined_urls = set()
        for ref, url in sorted((d.label, d.url) for d in definitions(text)):
            if dep["match"] in url:
                defined_urls.add(url)
                if fidelity_text.reference_key(ref) in used_refs:
                    verb = f"renders {dep['label']}"
                elif url in rendered_urls:
                    verb = f"defines {dep['label']} and it is rendered elsewhere"
                else:
                    verb = f"defines {dep['label']} and nothing renders it"
                findings.append(
                    (
                        "LETTER",
                        f"readme: `[{ref}]` {verb}, which is retired - {dep['reason']} (spec/readme-structure.md)",
                    )
                )
        for url in sorted({u for u in rendered_urls if dep["match"] in u} - defined_urls):
            findings.append(
                (
                    "LETTER",
                    f"readme: an inline image renders {dep['label']}, which is retired - {dep['reason']} (spec/readme-structure.md)",
                )
            )
    targets = {(p.get("target") if isinstance(p, dict) else p) for p in entry.get("publish", [])}
    secrets = set(entry.get("requiredSecrets", []))
    want = []
    for cls in model["shieldClasses"]:
        t = cls["trigger"]
        if (
            t["kind"] == "always"
            or (t["kind"] == "publish" and t.get("target") in targets)
            or (t["kind"] == "secret" and t.get("name") in secrets)
            or (t["kind"] == "coverage" and coverage_types)
        ):
            want += [(cls["name"], sh) for sh in cls["shields"]]
    for name, sh in want:
        region = addressed_region(text, sh["in"])
        if region is None:
            continue
        if not any(shield_matches(u, sh) for u in shield_endpoints(region, defs)):
            queries = "".join(f" with `{q}`" for q in sh.get("requireQuery", []))
            if sh.get("forbidQuery") is not None:
                queries += f" without `{sh['forbidQuery']}`"
            findings.append(
                (
                    "LETTER",
                    f"readme: `{sh['in']}` carries no {sh['label']} shield ({sh['match']}{queries}), which the `{name}` shield class requires of this repo (spec/readme-structure.md)",
                )
            )
        if not sh.get("exclusive"):
            continue
        # Rendered elsewhere, which for the license shield is the whole point: it belongs at the bottom and nowhere else.
        outside = strip_sections(
            _HTML_COMMENT.sub("", unfenced_text(text)), [sh["in"].split(">")[0].strip()]
        )
        if any(shield_matches(u, sh) for u in shield_endpoints(outside, defs)):
            findings.append(
                (
                    "LETTER",
                    f"readme: the {sh['label']} shield is rendered outside `{sh['in']}` - it belongs there and nowhere else (spec/readme-structure.md)",
                )
            )
    return findings


def description_findings(run):
    """The README title/tagline, the GitHub About description, and the Docker Hub short description, checked as one mirror set."""
    doc_texts, entry, live, slug, findings = run.docs, run.entry, run.live, run.slug, []
    declared = None
    if "description" in entry:
        # Delegates to validate.py's own contract rather than a second copy of it.
        shape_errors = validate.description_errors(slug, entry["description"])
        if shape_errors:
            findings += [
                (
                    "DEFECT",
                    f"{msg}. Treated as undeclared here, since it fails spec/validate.py's contract.",
                )
                for msg in shape_errors
            ]
        else:
            declared = entry["description"]
    readme_want = None
    if "README.md" in doc_texts:
        title, intro = title_and_intro(doc_texts["README.md"])
        intro_line = tagline(intro)
        refs = references(doc_texts["README.md"])
        # The H1 is the repository name, and a hyphenated name may render its hyphens as spaces.
        repo_name = live.get("name") or slug.split("/")[-1]
        if not title:
            findings.append(
                (
                    "LETTER",
                    "readme: no `# ` H1 title - the README opens with `# <repo name>` then the tagline (spec/readme-structure.md)",
                )
            )
        elif title.replace("-", " ") != repo_name.replace("-", " "):
            findings.append(
                (
                    "LETTER",
                    f"readme: the H1 title '{title}' is not the repo name '{repo_name}' (a hyphenated name may render its hyphens as spaces) - the H1 is the repository name (spec/readme-structure.md)",
                )
            )
        if not intro_line:
            findings.append(
                (
                    "LETTER",
                    "readme: no tagline after the H1 - the README opens with the title then a one-line description, which doubles as the About description (spec/readme-structure.md)",
                )
            )
        else:
            if strip_md_links(intro_line, refs) != intro_line:
                findings.append(
                    (
                        "LETTER",
                        "readme: the tagline carries Markdown links - keep it link-free plain text, it doubles as the repo About description (spec/readme-structure.md)",
                    )
                )
            readme_want = strip_md_links(intro_line, refs).strip()
            if len(readme_want) > 100:
                findings.append(
                    (
                        "LETTER",
                        f"readme: the tagline is {len(readme_want)} characters, over the 100-char limit (Docker Hub's short-description cap, the tightest surface it feeds) - tighten it to one short sentence (spec/readme-structure.md)",
                    )
                )
    # The declared field wins once a repo has one, and every mirror is measured against it.
    want = declared or readme_want
    if want is None:
        return findings
    source = "registry/repos.json" if declared else "the README"
    if declared and readme_want is not None and readme_want != declared:
        findings.append(
            (
                "LETTER",
                f"readme: the tagline ('{readme_want}') does not match the declared description ('{declared}') - registry/repos.json's description is canonical once declared, so the README follows it (GOVERNANCE.md Repository Details)",
            )
        )
    desc = (live.get("description") or "").strip()
    if desc != want:
        findings.append(
            (
                "LETTER",
                f"description: the About description does not match the {'declared description' if declared else 'README tagline'} (description '{desc}' vs '{want}') - set it from {source}, or sharpen {source} first if the description carries real detail (GOVERNANCE.md Repository Details)",
            )
        )
    # Docker Hub short description mirrors the same canonical value, for a repo that publishes a docker image.
    if any(
        (pt.get("target") if isinstance(pt, dict) else pt) == "docker"
        for pt in entry.get("publish", [])
    ):
        try:
            dh = docker_hub_description(slug)
        except Exception as e:  # noqa: BLE001
            dh = None
            findings.append(
                (
                    "DRIFT",
                    f"description: could not read the Docker Hub short description to verify it mirrors {source} ({e}) - verify by hand",
                )
            )
        if dh is not None and dh.strip() != want:
            findings.append(
                (
                    "LETTER",
                    f"description: the Docker Hub short description ('{dh.strip()}') does not match '{want}' - set it from {source} (spec/readme-structure.md)",
                )
            )
    return findings
