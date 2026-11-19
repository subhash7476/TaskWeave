"""The providers this release knows about, keyed by id.

Configuration validates against this catalog (which providers may be enabled, which settings
each reads), and the registry creates adapters for the enabled ones. Adding a provider means
adding its adapter class here; nothing else in the server lists provider ids.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from .. import runner
from .base import Provider, ProviderSpec
from .claude import ClaudeProvider
from .codex import CodexProvider

_BUILTIN: dict[str, type] = {}


def register(cls: type) -> type:
    spec: ProviderSpec = cls.spec
    if spec.id in _BUILTIN:
        raise ValueError(f"provider {spec.id!r} is already in the catalog")
    if not spec.id.isascii() or not spec.id.isalnum() or not spec.id.islower() or not spec.id[0].isalpha():
        raise ValueError(f"provider id {spec.id!r} must be lowercase letters and digits")
    _BUILTIN[spec.id] = cls
    return cls


@contextmanager
def registered(cls: type) -> Iterator[type]:
    """Temporarily add a provider (tests)."""
    register(cls)
    try:
        yield cls
    finally:
        _BUILTIN.pop(cls.spec.id, None)


def ids() -> tuple[str, ...]:
    return tuple(sorted(_BUILTIN))


def has(provider_id: object) -> bool:
    return isinstance(provider_id, str) and provider_id in _BUILTIN


def spec(provider_id: str) -> ProviderSpec:
    return _BUILTIN[provider_id].spec


def create(provider_id: str) -> Provider:
    return _BUILTIN[provider_id]()


def display_name(provider_id: object) -> str:
    """The provider's name for people; an unknown id is shown as it is."""
    if has(provider_id):
        return spec(provider_id).display_name
    return str(provider_id) if provider_id else "Claude Code"  # old jobs without provider: Claude


def cli_label(name: str) -> str:
    """A provider's name as its CLI: "Claude Code" gives "Claude Code CLI", "Codex CLI" stays as it is."""
    return name if name.endswith("CLI") else f"{name} CLI"


def cli_name(provider_id: object) -> str:
    """The provider's CLI for people, from its id."""
    return cli_label(display_name(provider_id))


def child_env(provider_id: str, pass_env: tuple[str, ...] = (),
              base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment for one provider's CLI: its own variables, never another provider's."""
    own = spec(provider_id)
    foreign = tuple(p for other in ids() if other != provider_id for p in spec(other).env_keep_prefixes
                    if not p.startswith(own.env_keep_prefixes))
    return runner.child_env(
        os.environ if base is None else base, pass_env,
        keep_prefixes=own.env_keep_prefixes, keep_names=own.env_keep_names, foreign_prefixes=foreign,
    )


register(ClaudeProvider)
register(CodexProvider)  # offers no mode until verified (providers/codex.py, docs/providers/codex.md)
