# Husky snippet

`pre-commit` is the reference git pre-commit hook (installed under `.husky/` by Husky). It
runs **language formatting/lint and the fleet's shared doc gates**. For .NET it runs CSharpier and
`dotnet format` style via `dotnet husky run`. For a Python repo it runs `ruff format --check` /
`ruff check` / the repo's type checker (native tooling, no Docker, the same checks the
`../pre-commit/.pre-commit-config.yaml` snippet runs). It also runs the diff-scoped
prose/comment-style gate over the paths the commit stages, and the whole-tree line-ending check. Copy `../hub_fetch_run.py`
into the repo root for the doc gates to run. A repo with a root ruff config excludes that copy in the config, and the hook's ruff calls skip it with `--extend-exclude ./hub_fetch_run.py --force-exclude`.
`../pre-commit/README.md` explains both. The root is where every downstream repo keeps the helper, whichever hook it wires. The script fetches those two checks fresh from
`ptr727/ProjectTemplate`'s `main` branch and runs them, rather than vendoring or pinning a copy.
A pin that nothing keeps current goes stale by construction. CI (this repo's own, and the hub's) is
the backstop for a change that lands broken on `main` before it does real damage locally. The prose gate adds one
`api.github.com` commit lookup to its fetch, with a `git ls-remote` against `github.com`
where that fails. An allow-list permitting only
`raw.githubusercontent.com` gets an unresolved-commit fallback. These are network calls
alongside the Docker pulls the Lint tasks below already do. A transient fetch failure is retried first, as
`../pre-commit/README.md` states. A fetch failure fails the commit
rather than silently skipping the gate.
The unresolved-commit fallback reads the prose gate and its data from `main` twice.
When the two reads differ, it refuses to run a mixed pair, and a re-run is the remedy.

The prose gate reads the repository's `.github/prose-gate-excludes` itself, as it does in CI.
So a commit touching an excluded path passes here as it passes there, with no `--exclude` in the hook.
The hook runs the gate on `main`, while CI runs the copy its workflow pins.
So a rule added on `main` can fail a commit that CI at the pin accepts.
That gap is intended, since the hook reads the fleet's current rules and moving the pin closes it.

This snippet is for a repo that already keeps a .NET tool manifest declaring Husky.Net.
That is because the hook sources `.husky/_/husky.sh`, a file `dotnet husky install` generates after
`dotnet tool restore` restores that manifest. This snippet ships no manifest, so a host .NET
toolchain alone is not enough and a repo without one uses `../pre-commit/` instead. Neither snippet is scoped to a language by
what it runs, and the two shared doc gates are what every repo owes either way.

Full linting (workflow YAML, Markdown, spelling, EditorConfig) is **not** run in the hook. It
runs in CI as pinned action wrappers, and on demand via the VS Code **Lint** tasks in
`catalog/snippets/configs/vscode-tasks.json` (Docker at pinned digests). That file also carries the
prose gate in whole-repo mode, for on-demand full-tree validation beyond the diff-scoped
commit-time run. Its `Lint: EOL` task runs the same whole-tree EOL check the hook runs.
Keeping the Docker-dependent doc linters out of the hook is what keeps it fast. Docker is the
dependency it stays free of, though the hook still needs network for the
`hub_fetch_run.py` calls above. A fully offline clone therefore fails the commit loudly on the
fetch rather than silently skipping the doc gates.

A copied `.husky/pre-commit` is an extensionless shebang script, and a CRLF shebang breaks
execution. The fleet's paired LF defaults, `[*]` in `.editorconfig` and `* text=auto eol=lf` in
`.gitattributes`, already give it LF, so it takes no per-file pin. Only a repository whose two
defaults are CRLF pins it to LF in both files.

Both language blocks run unconditionally, with no tool-presence guard.
A repo that keeps a
block declares that tool required, so a missing one fails the commit loudly rather than
skipping the check silently. Drop the `dotnet husky run` block in a repo with no .NET project,
and the Python block in a repo with no Python. Do not leave either in place to no-op.
A tree whose type checker config names no target platform runs that check once per platform it runs on, per `python-codestyle`.
For example, pyright runs once per `--pythonplatform` value.
