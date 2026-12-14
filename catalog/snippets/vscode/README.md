# VS Code Workspace Catalog

The shared `.code-workspace` set for the fleet: the standard extensions every repo recommends, the language-specific additions, and the settings that go with them. Each piece is a copyable JSON fragment in this directory. `base.jsonc` carries the standard set, and `dotnet.jsonc`, `python.jsonc`, and `docker.jsonc` carry the per-type additions. A repo's `<Repo>.code-workspace` composes `base.jsonc` plus the fragments for the languages and targets it ships.

## Standard Extensions (every repo)

- **`davidanson.vscode-markdownlint`** - Markdown lint, sharing `.markdownlint-cli2.jsonc`.
- **`streetsidesoftware.code-spell-checker`** - cSpell, sharing `cspell.json`.
- **`editorconfig.editorconfig`** - applies `.editorconfig`.
- **`yzhang.markdown-all-in-one`** - Markdown editing and the auto-generated Table of Contents.
- **`fanaticpythoner.better-todo-tree`** - surfaces TODO/FIXME markers.

The standard set holds only extensions that work without a separately installed tool. A repo can recommend any further extension it finds useful by adding it to its own workspace.

## Language and Target Additions

- **.NET / C#** (`dotnet.jsonc`): `ms-dotnettools.csdevkit` and `csharpier.csharpier-vscode`. Format-on-save for `[csharp]` runs via CSharpier.
- **Python** (`python.jsonc`): `ms-python.python`, `ms-python.vscode-pylance`, `charliermarsh.ruff`, and `ms-python.mypy-type-checker`. Format-on-save and import organization for `[python]` run via Ruff.
- **Docker** (`docker.jsonc`): `ms-azuretools.vscode-docker`.

## Settings

- **Table of Contents**: `"markdown.extension.toc.levels": "2..3"`. The Markdown All in One extension includes H2 and H3 headings and updates the TOC on save.
- **Format on save** per language: C# via `csharpier.csharpier-vscode`, Python via `charliermarsh.ruff` with import organization.
- **Python import organization** uses the scoped `"source.organizeImports.ruff": "explicit"` key, never the plain `source.organizeImports`. The scoped key runs Ruff alone on save, so no other installed extension, such as an isort extension, also rewrites imports. Where a workspace still carries the plain key, remove it by hand when adding the scoped one. The audit reports a leftover plain key in a repo the Python fragment applies to.
- **cSpell and markdownlint** read the repo's `cspell.json` and `.markdownlint-cli2.jsonc` (linter parity).
- Trim trailing whitespace except in Markdown and plaintext, and sign off commits (`git.alwaysSignOff`).

## Composing a Workspace

A repo's `<Repo>.code-workspace` is a single-folder workspace (`"folders": [{ "path": "." }]`). It merges `base.jsonc` with the per-type fragments for the languages and targets it ships. The merged `extensions.recommendations` is the standard set plus each type's additions, and the merged `settings` are the shared editor defaults plus each type's formatter block. This repo's own `ProjectTemplate.code-workspace` carries `base.jsonc` plus `python.jsonc`'s extensions and formatter block, for its Python scripts tree.

A workspace file directly under `.devcontainer/`, such as `.devcontainer/devcontainer.code-workspace`, composes the same fragments as the root workspace. Any workspace VS Code opens needs the base settings, so Table of Contents generation and commit sign-off behave the same inside a container. The audit holds it to the fragments like the root workspace.

A devcontainer's `customizations.vscode.extensions` lists the standard set, its container's language additions, and the Docker extension where the repo ships a Docker target. A container under `.devcontainer/dotnet/` or `.devcontainer/python/` takes that language's additions alone. Any other container takes the additions of each language the repo ships. A devcontainer carries none of these settings, so the audit compares only its extension list.

`scripts/carry.py` creates a repo's `<Repo>.code-workspace` once from these fragments, using the same fragment table and selectors the audit checks against. It does so only where the repo has no root `*.code-workspace` file. An existing workspace is never merged into or replaced, and the audit then holds it to the fragments.
