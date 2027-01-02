"""The message for a harness run that failed, so a crash of the shell reads apart from a script error."""

from __future__ import annotations

import signal
import subprocess


def failure_message(harness: str, shell: str, result: subprocess.CompletedProcess[str]) -> str:
    """Describe the non-zero `result` of `harness`, naming a signal death as a crash of `shell`.

    A negative status is a death by signal. Windows reports no negative status, so it keeps the plain form.
    """
    if result.returncode >= 0:
        return f"{harness} failed ({result.returncode}): {result.stderr}"
    try:
        name = signal.Signals(-result.returncode).name
    except ValueError:
        name = f"signal {-result.returncode}"
    return (
        f"{harness} failed: {shell} crashed, killed by {name} ({result.returncode}).\n"
        f"stdout before it died: {result.stdout}\n"
        f"stderr before it died: {result.stderr}"
    )


def unless_crashed(
    harness: str, shell: str, result: subprocess.CompletedProcess[str]
) -> subprocess.CompletedProcess[str]:
    """Return `result`, raising where a signal ended `shell`, so no case reads a crash as a refusal."""
    if result.returncode < 0:
        raise AssertionError(failure_message(harness, shell, result))
    return result


def communicate_unless_crashed(
    harness: str, shell: str, process: subprocess.Popen[str], line: str | None = None
) -> tuple[str, str]:
    """Wait for `process` to end, `line` written to its input first, and return its stdout and stderr.

    Raise where a signal ended `shell`, so call this only on a process the caller has not killed.
    """
    stdout, stderr = process.communicate(input=line, timeout=60)
    unless_crashed(
        harness,
        shell,
        subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr),
    )
    return stdout, stderr
