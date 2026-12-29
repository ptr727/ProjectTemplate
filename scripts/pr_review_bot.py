"""The review policy's bot entries read off a pull request payload, and the type a reader sees.

This is a library module and has no command line, and nothing here makes a call. `gql` attaches the
parsed policy to each payload it reads, under `pr_review_payload.POLICY_KEY`. A reader may not
import `pr_review_policy`, which reads files and runs `gh`. So `Bot` states what a reader may use of
its `BotPolicy`, read-only, and a type check fails on any other name. `gql` binds the policy it
attaches to `Bots`, so the same check fails where the two part.
"""

from __future__ import annotations

from typing import Protocol

from pr_review_payload import POLICY_KEY, Node, default_branch


class Bot(Protocol):
    """One bot's settings, each member as `pr_review_policy.BotPolicy` documents it."""

    @property
    def trigger(self) -> str: ...
    @property
    def when(self) -> str: ...
    @property
    def gate(self) -> bool: ...
    @property
    def command(self) -> str: ...
    def covers(self, base: str, default: str) -> bool: ...
    def requests(self) -> bool: ...
    def capped(self) -> bool: ...
    def rounds_left(self, done: int, cut: bool = False) -> bool: ...
    def never_waited_on(self) -> bool: ...
    def waits_for_checks(self) -> bool: ...


class Bots(Protocol):
    """The parsed policy a payload carries."""

    def bot(self, name: str) -> Bot: ...


def bot_entry(pr: Node | None, name: str) -> Bot | None:
    """The policy's settings for bot `name` off `pr`, None where no policy rides the payload."""
    policy: Bots | None = (pr or {}).get(POLICY_KEY)
    return policy.bot(name) if policy is not None else None


def covering_bot(pr: Node, name: str) -> Bot | None:
    """The policy's settings for bot `name` where they cover this pull request's base, else None."""
    bot = bot_entry(pr, name)
    covers = bot is not None and bot.covers(pr.get("baseRefName") or "", default_branch(pr))
    return bot if covers else None
