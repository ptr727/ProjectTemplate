#!/usr/bin/env python3
"""Install the fleet's Skills for the current user account. Cross-platform, idempotent.

Two independent things happen, since Claude Code, opencode, and Codex CLI discover skills
differently (see AGENTS.md "Fleet Bootstrap" for why):

  - Codex and opencode read .agents/skills/<name>/SKILL.md directly, project-local, walking up
    from the working directory. They also check a global $HOME/.agents/skills/, which this
    installer materializes so every repo on this machine benefits, not only this checkout.
  - Claude Code never scans .agents/skills/, only .claude/skills/ or a plugin's own skills/. This
    installer registers this repo's marketplace (built at .claude-plugin/fleet-skills/, see
    build_dist.py) and installs its plugin via the `claude` CLI. So Claude Code loads the same
    content the other two tools read directly.

Both wrappers (skills_install.sh, skills_install.ps1) call this, so every OS runs one tested code path.

The two channels hold different things. The Codex and opencode copy is a snapshot, so it keeps the
revision it was taken from. The Claude Code marketplace is a directory source that loads the hub
checkout in place. So it serves whatever that checkout holds at read time and holds no revision.

Every run records a stamp at ~/.agents/skills-install-stamp.json naming the machine, what was
installed, and the hub commit it came from. `--report` answers each channel by name, without
changing anything. For the snapshot, it says which commit the copy was taken from and whether that
is the intended revision. The intended revision is the promoted `main` unless `--intended` names another. For the live
channel, it says which branch and commit the registered checkout is serving now. The exit code is
the snapshot's verdict alone, since the live channel following its checkout is the design.

Usage: python3 scripts/skills_install.py            (installs)
       python3 scripts/skills_install.py --snapshot-only   (refreshes the Codex/opencode copy alone)
       python3 scripts/skills_install.py --report   (read-only: what does each channel hold?)
       python3 scripts/skills_install.py --report --intended '<rev>'   (judge the snapshot against <rev>)
       AGENTS_HOME=/x python3 scripts/skills_install.py   (override the global skills target, for testing)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import build_dist
from run_deadline import run_with_deadline

if TYPE_CHECKING:
    from typing import Any

# A stalled child would hang a read-only report indefinitely, so every git and claude child the report runs gets a deadline.
SUBPROCESS_TIMEOUT = 60
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SKILLS_SRC = ROOT / ".agents" / "skills"
CLAUDE_PLUGIN_DIR = ROOT / ".claude-plugin"
MARKETPLACE_NAME = "projecttemplate-fleet"
PLUGIN_NAME = "fleet-skills"
STAMP_VERSION = 1
# The markers the bootstrap writes into the tree it keeps, which is where the marketplace points on a bootstrapped host.
BOOTSTRAP_OWNED_MARKER = ".bootstrap-owned"
BOOTSTRAP_COMMIT_MARKER = ".bootstrap-commit"
# What in_wsl and windows_drives read.
PROC_VERSION = Path("/proc/version")
MOUNT_TABLE = Path("/proc/self/mountinfo")
# The mount table lines of a Windows drive, in the two patterns host-setup/linux/install-agents.sh explains.
NAMED_DRIVE = re.compile(
    r"^[^ ]+ [^ ]+ [^ ]+ / ([^ ]+) .* - (drvfs [A-Za-z]:([\\/]|\\134)? "
    r"|9p [^ ]+ ([^ ]*,)?aname=drvfs;path=[A-Za-z]:([\\/]|\\134)?([;, ]|$))"
)
UNNAMED_DRIVE = re.compile(r"^[^ ]+ [^ ]+ [^ ]+ /[0-9A-Fa-f-]* ([^ ]*/[a-z]) .* - virtiofs ")


def agents_home() -> Path:
    """Where Codex/opencode look for globally-installed skills, overridable for testing."""
    override = os.environ.get("AGENTS_HOME")
    # .expanduser(): AGENTS_HOME=~/tmp is a real thing a caller would type.
    # A bare Path() treats "~" as a literal directory name, not the shell-expanded home it looks like.
    return Path(override).expanduser() if override else Path.home() / ".agents"


def report_run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a report child under SUBPROCESS_TIMEOUT, its stdout decoded and its stderr discarded.

    No caller reads stderr, so a stalled child's descendant holds no stderr pipe either.
    """
    return run_with_deadline(
        argv, timeout=SUBPROCESS_TIMEOUT, encoding="utf-8", stderr=subprocess.DEVNULL
    )


def git_in(root: Path, *args: str) -> str | None:
    """Run git against `root`, returning stripped stdout, or None on a failure.

    Output that does not decode raises instead, since None could read as a clean tree.
    """
    try:
        r = report_run(["git", "-C", str(root), *args])
    except UnicodeDecodeError:
        raise
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def is_bootstrap_tree(root: Path) -> bool:
    """Whether `root` is a tree the bootstrap extracted, which carries the marker it writes."""
    try:
        return (root / BOOTSTRAP_OWNED_MARKER).is_file()
    except (OSError, ValueError):
        return False


def bootstrap_tree_commit(root: Path) -> str | None:
    """The commit the bootstrap resolved for the tree at `root`, or None where it wrote none."""
    try:
        return (root / BOOTSTRAP_COMMIT_MARKER).read_text(encoding="utf-8").strip() or None
    except (OSError, UnicodeDecodeError):
        return None


def source_ref() -> dict[str, Any]:
    """The hub commit this installer is running from, and whether the tree is dirty."""

    def git(*args: str) -> str | None:
        return git_in(ROOT, *args)

    # A tree the bootstrap extracted is asked nothing of git, which would answer for whatever repository encloses it, as live_channel reads the same tree.
    sha = None if is_bootstrap_tree(ROOT) else git("rev-parse", "HEAD")
    if not sha:
        # A bootstrap runs this from a fetched tarball tree, which has no .git to answer for it.
        # The loader resolved its ref to a commit before downloading and hands that in, keeping the stamp checkable instead of permanently stale.
        # A tarball of a resolved commit is clean by construction, which is what dirty=False records.
        handed = os.environ.get("SKILLS_SOURCE_COMMIT") or bootstrap_tree_commit(ROOT)
        if handed:
            return {"vcs": "archive", "commit": handed, "dirty": False}
        # A bootstrap tree whose loader could not resolve its ref is still an archive, and calling it "none" would send intended_commit to git.
        if is_bootstrap_tree(ROOT):
            return {"vcs": "archive", "commit": None, "dirty": False}
        return {"vcs": "none"}
    ref: dict[str, Any] = {"vcs": "git", "commit": sha}
    # Watches both paths this installer actually reads.
    # .agents/skills/ is copied for Codex/opencode.
    # .claude-plugin/ is the marketplace.json and generated plugin Claude Code reads.
    # Scoping dirty to only the first missed a modified marketplace.json or generated content.
    # Repo-relative pathspecs, not str(Path).
    # With `git -C <repo>`, an absolute path can fail to match anything.
    # That silently and permanently reports dirty=False.
    watched = [SKILLS_SRC, CLAUDE_PLUGIN_DIR]
    status = git(
        "status",
        "--porcelain",
        "--untracked-files=all",
        "--",
        *(p.relative_to(ROOT).as_posix() for p in watched),
    )
    ref["dirty"] = bool(status)
    return ref


INSTALLED_MARKER = ".installed-by-projecttemplate-fleet"


def skill_source_dirs() -> list[Path]:
    """Every .agents/skills/<name>/ directory that actually carries a SKILL.md.

    Matches build_dist.skill_names()'s own definition of a skill. So a stray non-skill directory
    under .agents/skills/ (a cache folder, a scratch dir) is never treated as one here either.
    """
    if not SKILLS_SRC.is_dir():
        return []
    return [p for p in SKILLS_SRC.iterdir() if (p / "SKILL.md").is_file()]


def materialize_global_skills(target: Path) -> None:
    """Overlay .agents/skills/ into `target`, one skill directory at a time.

    Only this fleet's own skill names are touched under `target`. `~/.agents/skills/` is a shared
    convention, not this fleet's own directory, so a machine can have skills installed there from
    other sources. Replacing the whole directory would delete those as a side effect of
    installing this fleet's skills. A plain copy rather than a symlink per skill. A symlink to a
    checkout that later moves or is deleted leaves every repo on the machine silently unable to
    resolve that skill. A copy just goes stale (caught by --report) instead of missing
    outright.

    Raises ValueError (via build_dist.reject_symlinks) if a skill directory contains a symlink.
    That is because shutil.copytree() follows one by default and would silently pull in content from
    outside the tracked source tree.

    Each installed skill carries an INSTALLED_MARKER file. So a later run can tell "a fleet skill
    that got retired" apart from "someone else's skill that happens to share this directory."
    Only a directory carrying the marker is ever removed for no longer being in the current
    source set. A directory without one is never touched, retired-looking name or not.
    """
    if target.is_symlink() or target.is_file():
        target.unlink()
    target.mkdir(parents=True, exist_ok=True)
    skill_dirs = skill_source_dirs()
    current_names = {p.name for p in skill_dirs}

    for existing in target.iterdir():
        # A plain is_dir() check follows a symlink.
        # Calling shutil.rmtree() on one refuses with an uncaught OSError instead of deleting through it.
        # Confirmed locally rather than assumed.
        # Skipping a symlink here avoids that crash on a stray one under the shared target.
        if (
            not existing.is_symlink()
            and existing.is_dir()
            and existing.name not in current_names
            and (existing / INSTALLED_MARKER).is_file()
        ):
            shutil.rmtree(existing)

    for skill_dir in skill_dirs:
        build_dist.reject_symlinks(skill_dir)
        dest = target / skill_dir.name
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
        elif dest.is_dir():
            shutil.rmtree(dest)
        shutil.copytree(skill_dir, dest)
        (dest / INSTALLED_MARKER).write_text("", encoding="utf-8")


def in_wsl() -> bool:
    """Whether this is Linux under WSL, decided as host-setup/linux/install-agents.sh decides it."""
    if os.name != "posix":
        return False
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        return b"microsoft" in PROC_VERSION.read_bytes().lower()
    except OSError:
        return False


def windows_drives() -> list[str]:
    """Where the Windows drives are mounted under WSL, empty where the mount table cannot be read."""
    try:
        table = os.fsdecode(MOUNT_TABLE.read_bytes())
    except OSError:
        return []
    drives = []
    for line in table.split("\n"):
        found = NAMED_DRIVE.match(line) or UNNAMED_DRIVE.match(line)
        if found:
            # The kernel writes a space or a backslash in a path as a backslash and three octal digits.
            drives.append(
                re.sub(r"\\([0-7]{3})", lambda octal: chr(int(octal.group(1), 8)), found.group(1))
            )
    return drives


def is_windows_path(path: str, drives: list[str]) -> bool:
    """Whether `path` is on a Windows drive, one of `drives` or a letter under `/mnt`.

    The letter always counts, so an unreadable mount table hides no drive in the default place.
    """
    return re.match(r"/mnt/[a-z](/|\Z)", path) is not None or any(
        path == drive or path.startswith(f"{drive}/") for drive in drives
    )


def find_claude() -> str | None:
    """The `claude` on `PATH`, or None. Under WSL the Windows folders on `PATH` are passed over."""
    if not in_wsl():
        return shutil.which("claude")
    entries = os.environ.get("PATH", os.defpath).split(os.pathsep)
    drives = windows_drives()
    linux = os.pathsep.join(entry for entry in entries if not is_windows_path(entry, drives))
    return shutil.which("claude", path=linux)


def claude_available() -> bool:
    return find_claude() is not None


def claude_missing() -> str:
    """What to say where `find_claude` finds none."""
    if in_wsl():
        return "no Linux `claude` found on PATH, and a Windows copy is not counted"
    return "`claude` not found on PATH"


def claude_argv(*args: str) -> list[str]:
    """The argv running `claude <args>`, naming the path `find_claude` found.

    `CreateProcess` searches for a bare name with `.exe` alone, so it misses the `claude.cmd` an
    npm install puts on `PATH`, which `which` finds through `PATHEXT`.

    Under WSL, raises FileNotFoundError where none is found, since running the bare name would
    search the whole `PATH` and reach a Windows copy.
    """
    found = find_claude()
    if found is None and in_wsl():
        raise FileNotFoundError(claude_missing())
    return [found or "claude", *args]


def claude_json(*args: str) -> list[object] | None:
    """The JSON list `claude <args>` prints, or None where it cannot be run or read as one."""
    try:
        listing = report_run(claude_argv(*args))
        entries: object = json.loads(listing.stdout) if listing.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return entries if isinstance(entries, list) else None


def marketplace_entry() -> dict[str, Any] | None:
    """This marketplace's entry in the CLI's listing, {} when it is not registered, None when there is no listing."""
    entries = claude_json("plugin", "marketplace", "list", "--json")
    if entries is None:
        return None
    return next(
        (e for e in entries if isinstance(e, dict) and e.get("name") == MARKETPLACE_NAME), {}
    )


def plugin_state() -> dict[str, bool | None]:
    """Whether the fleet plugin is installed and enabled at user scope, each None where unreadable.

    A registered marketplace serves nothing until its plugin is installed. A plugin the user
    later disabled or uninstalled leaves the marketplace registered. So the listing alone proves neither.
    The installer installs at user scope, so a project or local install of the same id says nothing here.
    """
    entries = claude_json("plugin", "list", "--json")
    if entries is None:
        return {"installed": None, "enabled": None}
    plugin_id = f"{PLUGIN_NAME}@{MARKETPLACE_NAME}"
    entry = next(
        (
            e
            for e in entries
            if isinstance(e, dict) and e.get("id") == plugin_id and e.get("scope") == "user"
        ),
        None,
    )
    if entry is None:
        return {"installed": False, "enabled": False}
    return {"installed": True, "enabled": entry.get("enabled") is True}


def entry_location(entry: dict[str, Any]) -> str | None:
    """The directory a listing entry names, or None where it names none."""
    location: object = entry.get("installLocation") or entry.get("path")
    return location if isinstance(location, str) and location else None


def same_directory(a: str | Path, b: str | Path) -> bool:
    """Whether two paths name one directory, however each is spelled, False where either cannot be resolved."""
    try:
        return os.path.normcase(Path(a).resolve()) == os.path.normcase(Path(b).resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def directory_gone(location: str | Path) -> bool:
    """Whether nothing is at `location` to serve, judged by stat so an unreadable path is never gone."""
    try:
        return not stat.S_ISDIR(os.stat(location).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        return False


def existing_registration() -> tuple[str, bool] | None:
    """This marketplace's current registration, as (where it is, whether an add may move it).

    `claude plugin marketplace add` re-points an existing registration at the new directory
    without failing. So running it from a worktree would leave Claude Code loading a tree that is
    about to be removed. Only a directory registration whose directory is gone may be moved, since
    it serves nothing. A directory that cannot be read is kept, as a present one is. Returns None
    where nothing is registered, and raises LookupError where the CLI gives no listing.
    """
    entry = marketplace_entry()
    if entry is None:
        raise LookupError("`claude plugin marketplace list --json` gave no listing")
    if not entry:
        return None
    if entry.get("source") != "directory":
        return f"a {entry.get('source') or 'non-directory'} source", False
    location = entry_location(entry)
    if location is None:
        return "a directory source naming no directory", False
    return location, directory_gone(location) or same_directory(location, ROOT)


def register_claude_marketplace() -> bool:
    """Add this repo's marketplace and install its plugin via the `claude` CLI.

    Shells out to `claude plugin marketplace add`/`install` rather than writing
    ~/.claude/plugins/known_marketplaces.json directly. That file's shape is the CLI's own
    internal state, not a documented contract. So writing it by hand risks silently drifting from
    whatever the CLI actually expects on the next release.

    An existing registration the add would move is left in place, with a warning naming the command
    that moves it. The exception is a registration whose directory is gone, where the move is made
    and announced.
    """
    try:
        existing = existing_registration()
    except LookupError as exc:
        print(
            f"{exc}, so whether registering here would move an existing registration is unknown. "
            "Not registering.",
            file=sys.stderr,
        )
        return False
    if existing:
        location, movable = existing
        if not movable:
            print(
                f"Claude Code marketplace '{MARKETPLACE_NAME}' is registered from {location}, "
                "left in place. To load it from this checkout instead, run: "
                f'claude plugin marketplace add "{ROOT}"',
                file=sys.stderr,
            )
            return install_claude_plugin()
        if same_directory(location, ROOT):
            return install_claude_plugin()
        print(
            f"Claude Code marketplace '{MARKETPLACE_NAME}' was registered from {location}, "
            f"which is no longer a directory. Registering it from {ROOT}.",
            file=sys.stderr,
        )

    marketplace_add = subprocess.run(
        claude_argv("plugin", "marketplace", "add", str(ROOT)),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if marketplace_add.returncode != 0:
        print(marketplace_add.stdout, marketplace_add.stderr, file=sys.stderr)
        return False
    return install_claude_plugin()


def install_claude_plugin() -> bool:
    """Install this marketplace's plugin at user scope, from wherever the marketplace is registered.

    A plugin the listing already shows installed is left as it is. A re-run reads that from
    `claude plugin list` rather than from the wording of a failed install. Where the listing
    cannot be read, the install runs and its exit status alone decides.
    """
    if plugin_state()["installed"]:
        return True
    install = subprocess.run(
        claude_argv("plugin", "install", f"{PLUGIN_NAME}@{MARKETPLACE_NAME}", "--scope", "user"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if install.returncode != 0:
        print(install.stdout, install.stderr, file=sys.stderr)
        return False
    return True


def build_stamp(claude_registered: bool | None) -> dict[str, object]:
    return {
        "stampVersion": STAMP_VERSION,
        "hostname": socket.gethostname(),
        "source": source_ref(),
        "claudeRegistered": claude_registered,
    }


def intended_commit(rev: str | None = None) -> tuple[str | None, str | None]:
    """The commit the snapshot is meant to hold, and the ref that named it.

    Step 7 of merge-and-release installs from the promoted `main`, so that is the default.
    The default is the remote-tracking ref first, as last fetched, since that step fetches it just before
    installing, then a local `main`. Nothing here fetches, so a caller whose `origin/main` may
    have moved fetches first. A fetched tarball has no git to ask, and the commit its loader
    resolved and handed in is the revision it was fetched to install.
    """
    if not rev:
        source = source_ref()
        if source.get("vcs") == "archive":
            label = (
                "SKILLS_SOURCE_COMMIT"
                if os.environ.get("SKILLS_SOURCE_COMMIT")
                else BOOTSTRAP_COMMIT_MARKER
            )
            commit: str | None = source["commit"]
            return commit, label
    candidates = [rev] if rev else ["refs/remotes/origin/main", "refs/heads/main"]
    for ref in candidates:
        sha = git_in(
            ROOT, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"
        )
        if sha:
            return sha, ref
    return None, None


def live_channel() -> dict[str, Any]:
    """What the Claude Code channel serves now, with whether its plugin is installed and enabled.

    A registered marketplace carries a `plugin` field, since the channel serves nothing otherwise.
    """
    live = marketplace_channel()
    if live.get("registered") is True:
        live["plugin"] = plugin_state()
    return live


def marketplace_channel() -> dict[str, Any]:
    """What the registered marketplace serves now, read from the checkout the marketplace names.

    The checkout running this report is not necessarily the one registered. A worktree or a fresh
    clone is the ordinary case. So the registered path is read back from the CLI.
    """
    if not claude_available():
        return {"registered": None, "reason": claude_missing()}
    entry = marketplace_entry()
    if entry is None:
        return {
            "registered": None,
            "reason": "`claude plugin marketplace list --json` gave no listing",
        }
    if not entry:
        return {"registered": False}
    location = entry_location(entry)
    if location is None:
        return {"registered": True, "reason": "the listing names no location"}
    root = Path(location)
    if directory_gone(root):
        return {
            "registered": True,
            "checkout": str(root),
            "reason": "the registered checkout is not a directory, so this channel serves nothing",
        }
    # A tree the bootstrap keeps is a tarball rather than a checkout, so git has nothing to say about it.
    # Asking anyway would answer for whatever repository encloses it, a home directory kept in git being the ordinary case.
    if is_bootstrap_tree(root):
        return {
            "registered": True,
            "checkout": str(root),
            "vcs": "archive",
            "branch": None,
            "commit": bootstrap_tree_commit(root),
            "dirty": None,
        }
    # Only the generated plugin tree is what this channel loads, so only it decides dirty here.
    # An ignored or untracked file there is loaded the same as a tracked one, so both count.
    status = git_in(
        root,
        "status",
        "--porcelain",
        "--untracked-files=all",
        "--ignored",
        "--",
        CLAUDE_PLUGIN_DIR.relative_to(ROOT).as_posix(),
    )
    return {
        "registered": True,
        "checkout": str(root),
        # None on a detached HEAD, and also where git could not answer, which commit being None too tells apart.
        "branch": git_in(root, "symbolic-ref", "--quiet", "--short", "HEAD"),
        "commit": git_in(root, "rev-parse", "HEAD"),
        "dirty": None if status is None else bool(status),
    }


def no_snapshot(reason: str, intended_rev: str | None = None) -> int:
    """Report a copy that cannot be read, still answering the live channel, which needs no stamp.

    The snapshot carries the same keys as a judged one, null where the stamp would have said, so a
    parser reads one shape. The intended revision resolves here too, since it needs no stamp either.
    """
    intended, intended_ref = intended_commit(intended_rev)
    snapshot = {
        "installedFrom": None,
        "installedDirty": None,
        "intended": intended,
        "intendedRef": intended_ref if intended else intended_rev,
        "current": False,
        "reason": reason,
    }
    print(json.dumps({"stamp": None, "snapshot": snapshot, "live": live_channel()}, indent=2))
    return 1


def report(stamp_path: Path, intended_rev: str | None = None) -> int:
    if not stamp_path.is_file():
        return no_snapshot("Not installed on this machine (no stamp found).", intended_rev)
    try:
        stamp: object = json.loads(stamp_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return no_snapshot(
            f"Stamp at {stamp_path} is unreadable ({exc}). Re-run the installer.", intended_rev
        )
    # A non-dict JSON value (an array, a bare string) is a shape this reader does not know.
    # So is an unrecognized stampVersion, not merely a plain missing/dirty install.
    if not isinstance(stamp, dict) or stamp.get("stampVersion") != STAMP_VERSION:
        return no_snapshot(
            f"Stamp at {stamp_path} is not a recognized shape (stampVersion {STAMP_VERSION} expected). "
            "Re-run the installer.",
            intended_rev,
        )
    # A dict-shaped stamp can still carry a non-dict "source" (a stray string, a number).
    # Calling .get("commit") on that would crash instead of reading as not current like every other unrecognized-shape case here does.
    stamp_source: object = stamp.get("source")
    stamp_commit: object = stamp_source.get("commit") if isinstance(stamp_source, dict) else None
    stamp_dirty: object = stamp_source.get("dirty") if isinstance(stamp_source, dict) else None
    intended, intended_ref = intended_commit(intended_rev)
    # A copy installed from a dirty checkout holds bytes no commit reproduces, so it is never current.
    # Wrapped in bool() so a missing commit on either side reads as False rather than as a falsy None.
    current = bool(intended and stamp_commit == intended and not stamp_dirty)
    snapshot: dict[str, object] = {
        "installedFrom": stamp_commit,
        "installedDirty": stamp_dirty,
        "intended": intended,
        "intendedRef": intended_ref if intended else intended_rev,
        "current": current,
    }
    if not intended:
        # Re-installing cannot supply a revision to judge against, so this is not the stale case.
        snapshot["reason"] = "no intended revision resolves here, so the copy cannot be judged"
    elif stamp_dirty:
        snapshot["reason"] = "the stamp records a dirty checkout"
    elif not current:
        snapshot["reason"] = "the stamp does not record the intended revision"
    print(json.dumps({"stamp": stamp, "snapshot": snapshot, "live": live_channel()}, indent=2))
    return 0 if current else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report", action="store_true", help="read-only: what does each channel hold?"
    )
    parser.add_argument(
        "--intended",
        metavar="REV",
        help="with --report: the revision the snapshot should hold (default: the promoted main)",
    )
    parser.add_argument(
        "--snapshot-only",
        action="store_true",
        help="refresh only the Codex/opencode copy, leaving the Claude Code registration untouched",
    )
    args = parser.parse_args()
    intended: str | None = args.intended
    if intended and not args.report:
        parser.error("--intended only applies with --report")
    if args.snapshot_only and args.report:
        parser.error("--snapshot-only installs, and --report changes nothing")
    if intended and is_bootstrap_tree(ROOT):
        parser.error(
            "--intended needs a git checkout, and this is a bootstrap tree, which is judged against the commit its loader resolved"
        )

    home = agents_home()
    stamp_path = home / "skills-install-stamp.json"

    if args.report:
        return report(stamp_path, intended)

    try:
        materialize_global_skills(home / "skills")
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1

    if args.snapshot_only:
        home.mkdir(parents=True, exist_ok=True)
        stamp_path.write_text(json.dumps(build_stamp(None), indent=2) + "\n", encoding="utf-8")
        print(f"Skills materialized to {home / 'skills'}.")
        print("Claude Code marketplace left untouched (--snapshot-only).")
        return 0

    claude_present = claude_available()
    claude_registered = register_claude_marketplace() if claude_present else False
    if not claude_present:
        print(
            f"{claude_missing()}, skipping Claude Code marketplace registration "
            "(Codex/opencode global skills were still installed).",
            file=sys.stderr,
        )

    home.mkdir(parents=True, exist_ok=True)
    stamp_path.write_text(
        json.dumps(build_stamp(claude_registered), indent=2) + "\n", encoding="utf-8"
    )
    # Two independent operations get separate lines, not one combined sentence.
    print(f"Skills materialized to {home / 'skills'}.")
    print(f"Claude Code marketplace registered: {claude_registered}.")

    # `claude` missing is a partial-but-expected install (a Codex/opencode-only machine).
    # `claude` present but registration failing is a real failure.
    # The stamp still records it either way, but only the exit code lets automation notice.
    if claude_present and not claude_registered:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
