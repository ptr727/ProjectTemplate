# Pre-commit snippet

`.pre-commit-config.yaml` is the reference config for the `pre-commit` framework
(pre-commit.com), for a repo that keeps no .NET tool manifest declaring Husky.Net.
It is also the reference config for any repo that prefers the framework to Husky.Net. The toolchain the repo
already keeps is the discriminator, not the repo's own languages. Husky.Net runs from a .NET tool manifest declaring it, and this
framework needs none.
In a repo with Python, it runs `ruff format --check` and `ruff check`. It also runs that repo's
declared type checker, `pyright` or `mypy`, matching whichever `python-codestyle` says its CI
runs.
A tree whose type checker config names no target platform runs that hook once per platform it runs on, per `python-codestyle`.
For example, pyright runs once per `--pythonplatform` value.
Each tool runs through uv by default, native tooling, never Docker, and needs no project dependency. CI's own
invocation for the lint-only profile needs none either (the `python-codestyle` Skill "Two profiles"). ruff runs as `uvx ruff@latest`. The type checker runs as `uv run --no-project --isolated --with "<checker>" "<checker>"`. That form reads `.python-version`, while `uvx` takes the host's default Python. A repo on the build
profile with a `uv.lock` may swap in `uv run "<tool>"` per entry to pin the project's own
version instead. A repo with a root ruff config excludes the root `hub_fetch_run.py` copy below in that config, with `extend-exclude = ["./hub_fetch_run.py"]` and `force-exclude = true`. A root ruff config is a root `pyproject.toml` with `[tool.ruff]`, a `ruff.toml`, or a `.ruff.toml`. Every ruff run then skips the copy, whether a bare command, the editor, or CI runs it. In a config, the `./` anchors the pattern to the config's own directory, wherever ruff runs from. Each ruff entry also passes `--extend-exclude ./hub_fetch_run.py --force-exclude`, the backstop for a repo with no root ruff config. A swapped entry keeps both flags. The hub's validator passes the same flags in CI. On the command line, the `./` anchors the pattern to the directory ruff runs from. Either way, a nested file of the same name is still linted. `--force-exclude` keeps the exclude in force for a path named explicitly, as a hook with `pass_filenames` on names each staged file. The hub keeps the helper clean under ruff's built-in defaults, as `ruff check --isolated` and `ruff format --isolated` run them. Where no root ruff config excludes it, the hook flags keep a repo's own ruff run off it. `.pre-commit-config.yaml` also runs the same two shared doc gates the Husky.Net snippet
carries: the diff-scoped prose/comment-style gate and the whole-tree line-ending check. Those two
are what every repo owes regardless of language. The prose gate's `--diff-commit` diffs against
`HEAD`, or against both parents on a merge commit, so no line either parent brought reads as
added. The gate itself chooses that base, so the hook's `entry` stays one command line on every
host. It sees the staged state under this runner rather than the working tree.
This is because `pre-commit` sets unstaged changes aside before it runs a hook.
So a partially staged file is judged on its staged edits alone here, where
the Husky.Net shape judges all of them. That set-aside covers tracked files only. So the gate
reads the paths `pre-commit` passes it rather than scanning `.`, which keeps an untracked file out
of the check. Those are the staged paths, or the conflicted ones while a merge is in progress.
`require_serial` keeps `pre-commit` from running the gate in parallel batches, each of which would
fetch it again. `--skip-generated` passes over a named path inside a generated tree, as a whole-tree
scan does. So the hook reads the gate's `generated_trees` rather than keeping a copy of it. The pull request gate reads every line the branch changes against its base. A repo with no Python drops the `ruff-format`,
`ruff-check` and `type-check` hooks and keeps the doc gates.
That is what a Docker, config, or docs repo wires.

Copy `../hub_fetch_run.py` alongside `.pre-commit-config.yaml` (repo root) for the doc gates
to run. The script fetches those two checks fresh from `ptr727/ProjectTemplate`'s `main` branch and
runs them, rather than vendoring or pinning a copy. A pin that no tool keeps current goes
stale by construction. CI (this repo's own, and the hub's) is the backstop for a change
that lands broken on `main` before it does real damage locally. The prose gate adds one
`api.github.com` commit lookup to its fetch, with a `git ls-remote` against `github.com`
where that fails. An allow-list permitting only
`raw.githubusercontent.com` gets an unresolved-commit fallback. These are network calls
alongside the Docker pulls the VS Code Lint tasks already do. A file fetch retries a timeout, a
failed name lookup, and an error answer such as 503. It also retries a connection reset or
refused, a request closed with no response, and a transfer cut off part way. A connection closed
during the TLS handshake is retried too. The files one gate fetches share one limit
of about a minute for that. A fetch failure fails the commit
rather than silently skipping the gate.
The unresolved-commit fallback reads the prose gate and its data from `main` twice.
When the two reads differ, it refuses to run a mixed pair, and a re-run is the remedy.

The prose gate reads the repository's `.github/prose-gate-excludes` itself, as it does in CI.
So a commit touching an excluded path passes here as it passes there, with no `--exclude` in the hook.
The hook runs the gate on `main`, while CI runs the copy its workflow pins.
So a rule added on `main` can fail a commit that CI at the pin accepts.
That gap is intended, since the hook reads the fleet's current rules and moving the pin closes it.

Install with `uv tool install pre-commit` once per host. Enable it once per clone with `python3 hub_fetch_run.py scripts/enable_hooks.py`, which runs `pre-commit install` in that clone.
`pre-commit` itself is never added as a project dependency.
The lint-only profile has no
project environment to add it to, and `uv tool install` gives a persistent command independent
of any project. The tool hooks run through uv by default, independently of the project. The doc-gate hooks run the hub tooling through `uv run --no-project`.
If `pre-commit install` reports the command not found right after installing it, `uv tool
install`'s own bin directory is not yet on `PATH`.
Run `uv tool update-shell` and restart or
re-source the shell, or add the directory `uv tool dir --bin` prints directly.
Full linting (workflow YAML, Markdown,
spelling, EditorConfig) stays out of the hook. It runs in CI as pinned action wrappers, and on
demand via the VS Code **Lint** tasks. A Python repo takes those from
`catalog/snippets/configs/vscode-tasks-python.json` (Docker at pinned digests).
A repo with no
Python takes the Lint group alone rather than that file's Python tasks. Either way they carry
the prose gate in whole-repo mode, for on-demand full-tree validation beyond the diff-scoped
commit-time run. Their `Lint: EOL` task runs the same whole-tree EOL check the hook runs.

No LF pin is needed for `.pre-commit-config.yaml` itself: it is plain YAML, not a shebang
script, so the fleet's `[*]` `.editorconfig`/`.gitattributes` default already covers it.
