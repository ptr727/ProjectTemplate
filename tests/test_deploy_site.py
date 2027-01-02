#!/usr/bin/env python3
"""Prove the site deploy keeps its key in a folder of its own and leaves none behind.

The install and removal steps run as the workflow holds them, on a constructed value that is no key.
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
import unittest
from pathlib import Path

import no_live_gh  # noqa: F401
from host_capability import bash_or_skip
from workflow_steps import job_texts, run_step_script, step_script, yaml_step, yaml_value

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/deploy-site-task.yml"
INSTALL = "Install deploy key step"
PRUNE = "Run deploy hook prune step"
REMOVE = "Remove deploy key step"
VERIFY = "Run deploy hook verify step"

KEY = "constructed line one\nconstructed line two"
KNOWN_HOSTS = "host.example.com ssh-ed25519 constructed"
OWN_KNOWN_HOSTS = "other.example.com ssh-ed25519 the runner user's own\n"


class DeployKeyCase(unittest.TestCase):
    """Runs the steps against a runner folder and a home folder of the test's own."""

    def setUp(self) -> None:
        bash_or_skip()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.runner_temp = self.root / "runner-temp"
        self.runner_temp.mkdir()
        self.home = self.root / "home"
        (self.home / ".ssh").mkdir(parents=True)
        (self.home / ".ssh" / "known_hosts").write_text(OWN_KNOWN_HOSTS, encoding="utf-8")
        self.env = {"RUNNER_TEMP": self.runner_temp.as_posix(), "HOME": self.home.as_posix()}
        self.base = {k: v for k, v in os.environ.items() if not k.startswith("DEPLOY_SSH_")}

    def run_step(self, script: str, **env: str) -> tuple[int, str, str]:
        code, _, stderr, output = run_step_script(script, self.root, self.env | env, base=self.base)
        return code, stderr, output

    def install(self, prefix: str = "") -> str:
        code, stderr, output = self.run_step(
            prefix + step_script(WORKFLOW, INSTALL),
            DEPLOY_SSH_PRIVATE_KEY=KEY,
            DEPLOY_SSH_KNOWN_HOSTS=KNOWN_HOSTS,
        )
        self.assertEqual(code, 0, stderr)
        return output

    def remove(self) -> None:
        code, stderr, _ = self.run_step(step_script(WORKFLOW, REMOVE))
        self.assertEqual(code, 0, stderr)
        self.assertEqual(list(self.runner_temp.iterdir()), [])

    def assert_home_untouched(self) -> None:
        files = {
            path.relative_to(self.home).as_posix(): path.read_text(encoding="utf-8")
            for path in self.home.rglob("*")
            if path.is_file()
        }
        self.assertEqual(files, {".ssh/known_hosts": OWN_KNOWN_HOSTS})

    def test_removal_leaves_no_key(self) -> None:
        self.install()
        folder = self.runner_temp / "deploy-ssh"
        self.assertEqual((folder / "deploy").read_text(encoding="utf-8"), KEY + "\n")
        self.assertEqual((folder / "known_hosts").read_text(encoding="utf-8"), KNOWN_HOSTS + "\n")
        self.assert_home_untouched()
        self.remove()
        self.assert_home_untouched()

    def test_transport_names_the_installed_files_and_pins_every_option(self) -> None:
        folder = f"{self.runner_temp.as_posix()}/deploy-ssh"
        self.assertEqual(
            self.install(),
            f"transport=ssh -i {folder}/deploy -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes"
            f" -o UserKnownHostsFile={folder}/known_hosts -o BatchMode=yes\n",
        )

    def test_removal_succeeds_where_the_install_never_ran(self) -> None:
        self.remove()

    def test_removal_clears_an_install_that_failed_part_way(self) -> None:
        # An unset known-hosts value stops the step under `set -u`, once the key is on disk.
        code, _, _ = self.run_step(step_script(WORKFLOW, INSTALL), DEPLOY_SSH_PRIVATE_KEY=KEY)
        self.assertNotEqual(code, 0)
        self.assertTrue((self.runner_temp / "deploy-ssh" / "deploy").is_file())
        self.remove()

    def test_install_refuses_a_folder_already_there(self) -> None:
        folder = self.runner_temp / "deploy-ssh"
        folder.mkdir()
        code, _, _ = self.run_step(
            step_script(WORKFLOW, INSTALL),
            DEPLOY_SSH_PRIVATE_KEY=KEY,
            DEPLOY_SSH_KNOWN_HOSTS=KNOWN_HOSTS,
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(list(folder.iterdir()), [])

    @unittest.skipIf(os.name == "nt", "Windows has no POSIX file modes")
    def test_no_path_is_ever_at_a_wider_mode(self) -> None:
        # The DEBUG trap lists the modes before each command, so a create followed by a chmod shows both.
        log = self.root / "modes"
        self.install(
            "umask 000\n"
            f'trap \'find "$RUNNER_TEMP" -mindepth 1 -exec ls -ld {{}} + >> "{log}"\' DEBUG\n'
        )
        seen = {
            (Path(line.split()[-1]).name, line.split()[0][:10])
            for line in log.read_text(encoding="utf-8").splitlines()
        }
        self.assertEqual(
            seen,
            {
                ("deploy-ssh", stat.filemode(stat.S_IFDIR | 0o700)),
                ("deploy", stat.filemode(stat.S_IFREG | 0o600)),
                ("known_hosts", stat.filemode(stat.S_IFREG | 0o600)),
            },
        )


class DeployStepOrderCase(unittest.TestCase):
    """Reads which steps can reach the key, and when it goes."""

    def setUp(self) -> None:
        self.job = job_texts(WORKFLOW.read_text(encoding="utf-8"))["deploy"]

    def test_the_key_goes_between_prune_and_verify_on_every_outcome(self) -> None:
        names: list[str] = re.findall(r"(?m)^ {6}- name: (.+)$", self.job)
        prune = names.index(PRUNE)
        self.assertEqual(names[prune : prune + 3], [PRUNE, REMOVE, VERIFY])
        self.assertEqual(yaml_value(yaml_step(self.job, REMOVE), "if"), "always()")

    def test_only_the_transfers_and_the_prune_hook_receive_the_transport(self) -> None:
        self.assertEqual(yaml_value(yaml_step(self.job, INSTALL), "id"), "deploy-key")
        names: list[str] = re.findall(r"(?m)^ {6}- name: (.+)$", self.job)
        received = {
            name: value
            for name in names
            if (value := yaml_value(yaml_step(self.job, name), "env", "SSH_TRANSPORT")) is not None
        }
        output = "${{ steps.deploy-key.outputs.transport }}"
        self.assertEqual(
            received,
            {"Upload release step": output, "Flip current step": output, PRUNE: output},
        )
        # A workflow-level or job-level env would reach every step, the verify hook included.
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIsNone(yaml_value(workflow, "env"))
        self.assertIsNone(yaml_value(workflow, "jobs", "deploy", "env"))


if __name__ == "__main__":
    unittest.main()
