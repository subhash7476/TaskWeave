"""Per-job provider, model, effort, cost cap, permission mode and folder choices.

A mixin of ``JobManager`` (``jobs.py``): the methods use the manager's state and lock exactly as
they did when they lived in that class, and nothing else creates this class."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import config as cfg
from . import folder_refs, permissions, settings
from .config import EFFORTS
from .job_common import (
    JobError,
)


class PolicyMixin:
    def _job_provider(self, meta: dict[str, Any]) -> str:
        """Old jobs without provider metadata are Claude jobs.

        A non-empty provider is returned as-is even if unknown, so display never
        silently rewrites it to Claude. Recovery fails such jobs explicitly.
        """
        value = meta.get("provider")
        if value is None or value == "":
            return "claude"
        return value if isinstance(value, str) else "unknown"

    def _job_model(self, meta: dict[str, Any]) -> str | None:
        value = meta.get("model")
        return value if isinstance(value, str) and value else None

    def _provider_for(self, meta: dict[str, Any]):
        return self.providers.get(self._job_provider(meta))

    def _probe_provider(self, provider) -> None:
        """Run slow CLI probes at most once per provider.

        Called before the manager lock is taken (submit/recovery). The separate
        probe lock prevents duplicate concurrent ``--help``/``--version`` calls
        without serializing job state changes behind them.
        """
        with self._probe_lock:
            if provider.id not in self._provider_capabilities:
                missing = provider.preflight(self.config)
                version = provider.version(self.config)
                self._provider_capabilities[provider.id] = missing
                self._provider_versions[provider.id] = version

    def _provider_preflight(self, provider) -> list[str]:
        if provider.id not in self._provider_capabilities:
            self._probe_provider(provider)
        return self._provider_capabilities[provider.id]

    def _provider_version(self, provider) -> str | None:
        if provider.id not in self._provider_versions:
            self._probe_provider(provider)
        return self._provider_versions[provider.id]

    def _job_mode(self, meta: dict[str, Any]) -> str:
        """The mode recorded for a job. Missing (jobs from older versions) means read_only;
        an unrecognised value is an error, never a silent default to something broader."""
        if "permission_mode" in meta:
            return permissions.parse_mode(meta["permission_mode"])
        return permissions.READ_WRITE if meta.get("mode") == "read_write" else permissions.READ_ONLY

    def _named_folder(self, name: object, mode: str) -> cfg.NamedFolder | None:
        """The working folder a job asked for, or None for the workspace. The name must be one the
        operator listed and the mode must not exceed that folder's own highest mode; a prompt can
        never supply a path."""
        if name is None or name == cfg.WORKSPACE_FOLDER:
            return None
        found = next((f for f in self.config.folders if isinstance(name, str) and f.name == name), None)
        if found is None:
            known = ", ".join([cfg.WORKSPACE_FOLDER, *(f.name for f in self.config.folders)])
            raise JobError(f"Unknown folder. Choose one of: {known}.", code="unknown_folder")
        try:
            permissions.check_allowed(mode, found.max_mode)
        except permissions.ModeError:
            raise JobError(
                f"Folder {found.name!r} allows at most {found.max_mode!r}; permission_mode {mode!r} was asked.",
                code="permission_mode_rejected",
            ) from None
        return found

    @staticmethod
    def _job_folder(meta: dict[str, Any]) -> str:
        """The folder a job runs in. Jobs from before folders were always recorded ran in the workspace."""
        value = meta.get("folder")
        return value if isinstance(value, str) and value else cfg.WORKSPACE_FOLDER

    def _choose_folder(self, folder: object, thread_id: str | None) -> tuple[object, str]:
        """The folder a job runs in and why: ``(name, folder_source)``.

        The ``folder`` argument wins (``argument``); a follow-up turn without one stays in its
        thread's folder (``thread``); anything else gets the operator's default (``default``). A
        follow-up that names a different folder than its thread is refused: a thread's turns share
        one folder, so carried context and the review history never mix folders. Nothing is read
        from the prompt. ``thread_id`` must already be a valid ID; an unknown or expired thread
        raises thread_not_found or thread_expired.
        """
        thread_folder = None
        if thread_id is not None:
            with self._lock:
                thread_folder = self._thread_folder(thread_id)
        if folder is not None:
            if thread_folder is not None and isinstance(folder, str) and folder != thread_folder:
                raise JobError(
                    f"This thread runs in folder {thread_folder!r}, so a follow-up cannot use {folder!r}. "
                    f"Omit folder to continue in {thread_folder!r}, or omit thread_id to start a new thread "
                    f"in {folder!r}.",
                    code="thread_folder_mismatch",
                )
            return folder, "argument"
        if thread_folder is not None:
            return thread_folder, "thread"
        return self.config.default_folder, "default"

    def folders_available(self) -> list[dict[str, Any]]:
        """Each folder a job may run in, by name, with the highest mode a job may use there (the
        folder's own limit and the server's cap). Never a path."""
        cap = self.config.max_permission_mode
        return [
            {"name": cfg.WORKSPACE_FOLDER, "max_permission_mode": cap},
            *({"name": f.name, "max_permission_mode": min(f.max_mode, cap, key=permissions.mode_rank)}
              for f in self.config.folders),
        ]

    def _folder_warnings(
        self, prompt: str, named: cfg.NamedFolder | None, data_dirs: tuple[Path, ...]
    ) -> list[str]:
        """Warnings for absolute paths in the prompt that this job cannot reach (folder_refs.py).
        The prompt is only read as text; no path in it is ever opened."""
        folder = named.name if named else cfg.WORKSPACE_FOLDER
        workdir = named.path if named else self.config.workspace
        refs = folder_refs.unreachable_paths(
            prompt,
            reachable=(workdir, *data_dirs),
            folders=((cfg.WORKSPACE_FOLDER, self.config.workspace),
                     *((f.name, f.path) for f in self.config.folders)),
        )
        return folder_refs.warning_texts(refs, folder)

    def _data_dirs(self, mode: str, provider) -> tuple[Path, ...]:
        """The data folders a job gets: all of them for a read_only job on a provider that can
        keep them read-only, otherwise none. Taken from the settings at launch, like the
        workspace."""
        if mode != permissions.READ_ONLY or not provider.descriptor().capabilities.read_only_data_dirs:
            return ()
        return self.config.data_dirs

    def policy(self, provider_id: str = "claude") -> dict[str, Any]:
        """A provider's model policy for the next job: the settings profile as it is now, else
        the startup values."""
        reloaded = settings.reload_policy(self.config, provider_id=provider_id)
        if reloaded is not None:
            return reloaded
        try:
            return self.config.settings_for(provider_id).policy()
        except KeyError:
            raise JobError(
                f"Provider {provider_id!r} is not set up on this server.",
                code="unknown_provider",
            ) from None

    def _cost_cap(self, policy: dict[str, Any], spec, provider_id: str) -> float | None:
        """The cost cap to pass to the CLI. A cap the CLI cannot enforce is refused (fail closed)
        unless the operator accepted uncapped jobs for this provider."""
        cap = policy["max_cost_usd"]
        if cap is None or spec.enforces_cost_cap:
            return cap
        if self.config.settings_for(provider_id).allow_uncapped:
            return None
        raise JobError(
            f"A cost cap of ${cap:g} is set, but {spec.display_name} cannot enforce one. The server "
            "operator can remove the cap or allow uncapped jobs for this provider.",
            code="cost_cap_not_enforceable",
        )

    @staticmethod
    def _apply_policy(
        policy: dict[str, Any], model: str | None, effort: str | None, spec=None,
    ) -> tuple[str | None, str | None]:
        """The model and effort a job will use. Raises JobError for a choice outside the policy
        or one the provider's CLI does not have."""
        allowed_models = policy["models"]
        if model is None:
            # With an allow-list but no default, use the first allowed model rather than the
            # CLI default, which might not be on the list.
            model = policy["default_model"] or (allowed_models[0] if allowed_models else None)
        elif allowed_models and model not in allowed_models:
            raise JobError(
                f"Model {model!r} is not allowed here. Allowed: {', '.join(allowed_models)}.",
                code="model_not_allowed",
            )
        levels = EFFORTS if spec is None else spec.effort_levels
        if effort is None:
            default = policy["default_effort"]
            return model, default if default in levels else None
        if not isinstance(effort, str) or effort.strip().lower() not in EFFORTS:
            raise JobError(
                f"effort must be one of: {', '.join(EFFORTS)}.", code="invalid_effort"
            )
        effort = effort.strip().lower()
        if effort not in levels:
            name = spec.display_name if spec is not None else "This provider"
            raise JobError(
                f"{name} has no effort setting." if not levels
                else f"{name} supports effort levels {', '.join(levels)} only.",
                code="invalid_effort",
            )
        if policy["efforts"] and effort not in policy["efforts"]:
            raise JobError(
                f"Effort {effort!r} is not allowed here. Allowed: {', '.join(policy['efforts'])}.",
                code="invalid_effort",
            )
        return model, effort
