"""Per-job provider, model, effort, cost cap, permission mode and folder choices.

A mixin of ``JobManager`` (``jobs.py``): the methods use the manager's state and lock exactly as
they did when they lived in that class, and nothing else creates this class."""

from __future__ import annotations

import dataclasses
import difflib
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config as cfg
from . import folder_groups, folder_refs, pathing, permissions, settings
from .config import EFFORTS
from .job_common import (
    JobError,
    log,
)

GROUP_RESCAN_SECONDS = 2.0  # how often status polls and the queue look at the folder groups again
NAMES_IN_MESSAGES = 20  # folder names an error or warning lists before "and N more"; groups can hold hundreds
PROBE_RETRY_SECONDS = 60.0  # how long a CLI probe answer with missing flags is used before asking again


def name_list(names, limit: int = NAMES_IN_MESSAGES) -> str:
    """Folder names for a message, at most ``limit`` of them, then how many more there are."""
    names = list(dict.fromkeys(names))
    shown = ", ".join(names[:limit])
    return shown if len(names) <= limit else f"{shown} and {len(names) - limit} more (see folders_available)"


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
        """Run slow CLI probes once per provider, and again later only if the answer was not a clean one.

        Called before the manager lock is taken (submit/recovery). The separate
        probe lock prevents duplicate concurrent ``--help``/``--version`` calls
        without serializing job state changes behind them.

        Only a clean answer (no flag missing) is kept for the life of the process. A probe that timed
        out reports every flag as missing, exactly like a CLI that is too old, so an answer with missing
        flags is kept for PROBE_RETRY_SECONDS and then asked again: one slow start, or a CLI upgraded
        while the server runs, must not fail every later job until a restart.
        """
        with self._probe_lock:
            if self._probe_is_current(provider.id):
                return
            missing = provider.preflight(self.config)
            version = provider.version(self.config)
            self._provider_capabilities[provider.id] = missing
            self._provider_versions[provider.id] = version
            self._provider_probed_at[provider.id] = time.monotonic()

    def _probe_is_current(self, provider_id: str) -> bool:
        """Whether the stored probe answer may still be used (call under _probe_lock)."""
        if provider_id not in self._provider_capabilities:
            return False
        if not self._provider_capabilities[provider_id]:
            return True
        probed_at = self._provider_probed_at.get(provider_id)
        return probed_at is not None and time.monotonic() - probed_at < PROBE_RETRY_SECONDS

    def _provider_preflight(self, provider) -> list[str]:
        self._probe_provider(provider)  # a no-op while the stored answer is current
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

    def _reported_mode(self, meta: dict[str, Any]) -> str | None:
        """The mode that status, result and the job list show.

        It is the recorded one. A job from before modes were recorded has only the old ``mode`` key;
        it is launched with the mode that key maps to (``_job_mode``), so that is what is shown,
        never ``None`` for a job that could edit files."""
        recorded = meta.get("permission_mode")
        if recorded is not None or "mode" not in meta:
            return recorded
        return self._job_mode(meta)

    # ------------------------------------------------------------------ the live folder registry

    def _settings_stamp(self) -> tuple[int, int] | None:
        """The settings file's modification time and size, or None (no profile, or the file is gone)."""
        path = self.config.settings_path
        if path is None or not self.config.profile:
            return None
        try:
            stat = path.stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def _refresh_folders(self) -> None:
        """Re-read the folder settings from the server's profile when the file has changed since the last
        read, so a working folder added or changed in the control center applies to the next job without a
        restart. A broken edit keeps the last good values (and is logged and reported in Health); the
        permission cap, workspace and jobs folder stay as the server started, so nothing here can widen a
        job beyond them. Does nothing for a server started without a profile."""
        self._rescan_groups()
        if self.config.settings_path is None or not self.config.profile:
            return
        with self._folder_lock:
            stamp = self._settings_stamp()
            if stamp == self._folder_stamp:
                return
            self._folder_stamp = stamp
            values, problem = settings.reload_folders(self.config)
            if problem:
                if problem != self._folder_problem:
                    log.warning("keeping the last good folder settings: %s", problem)
                self._folder_problem = problem
            elif values is not None:
                self._folder_problem = None
                self.config = dataclasses.replace(self.config, **values)

    def _rescan_groups(self, force: bool = False) -> None:
        """List the folder groups again, so a subfolder added or removed since the last look counts for the
        next job without a settings change. At most every GROUP_RESCAN_SECONDS unless ``force`` (submit)."""
        if not self.config.folder_groups:
            return
        now = time.monotonic()
        with self._folder_lock:
            if not force and now - getattr(self, "_groups_scanned", float("-inf")) < GROUP_RESCAN_SECONDS:
                return
            self._groups_scanned = now
            config = self.config
            named = tuple(f for f in config.folders if f.group is None)
            found, notes = folder_groups.expand(config.folder_groups, named, config.jobs_dir)
            if named + found != config.folders or notes != config.folder_notes:
                self.config = dataclasses.replace(config, folders=named + found, folder_notes=notes)

    def _settings_report(self) -> dict[str, Any]:
        """For the heartbeat: which settings file this server reads, when that file was last changed as the
        server sees it, and why its folder settings were last refused. Health compares this with the file
        the control center edits, which catches a server reading another copy of it (a tunnel client started
        from a packaged Windows app sees a private copy of %LOCALAPPDATA%). Empty without a profile."""
        path = self.config.settings_path
        if path is None or not self.config.profile:
            return {}
        stamp = self._settings_stamp()
        modified = datetime.fromtimestamp(stamp[0] / 1e9, timezone.utc).isoformat() if stamp else None
        return {"settings_file": str(path), "profile": self.config.profile, "settings_modified": modified,
                "folder_problem": self._folder_problem}

    def _canonical_folder(self, name: object) -> object:
        """A folder name or alias, in any case, as the folder's configured name; anything else unchanged."""
        if not isinstance(name, str):
            return name
        return self._folder_names().get(name.casefold(), name)

    def _unknown_folder_hint(self, prompt: object) -> str | None:
        """A suggestion for an unknown ``folder`` argument: the working folder that holds the absolute paths
        in the prompt (folder_refs.path_route), when exactly one does. A client often passes the last part
        of a path (``vendor-proposals`` for ``C:\\Demo\\vendor-proposals``) that lies inside a working
        folder (``Demo``). Text only: the prompt is read as text, no path is opened, and a path is still
        never accepted as the folder argument."""
        if not isinstance(prompt, str):
            return None
        route = folder_refs.path_route(prompt, folders=self._folder_roots())
        if route.folder is None:
            return None
        if self.config.folder_routing == "prompt":
            return (f"The prompt names a path in working folder {route.folder!r}: omit folder and the path "
                    f"chooses it, or pass folder={route.folder!r}.")
        return f"The prompt names a path in working folder {route.folder!r}: pass folder={route.folder!r}."

    def _named_folder(self, name: object, mode: str) -> cfg.NamedFolder | None:
        """The working folder a job asked for, or None for the workspace. The name (or an alias) must be
        one the operator listed and the mode must not exceed that folder's own highest mode; a prompt can
        never supply a path."""
        name = self._canonical_folder(name)
        if name is None or name == cfg.WORKSPACE_FOLDER:
            return None
        found = next((f for f in self.config.folders if isinstance(name, str) and f.name == name), None)
        if found is None:
            known = name_list([cfg.WORKSPACE_FOLDER, *(f.name for f in self.config.folders)])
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

    def _folder_max_mode(self, name: object) -> str | None:
        """A working folder's own highest mode; None for the workspace or a name that is not a folder."""
        found = next((f for f in self.config.folders if f.name == name), None)
        return found.max_mode if found else None

    def _folder_names(self) -> dict[str, str]:
        """Every folder name and alias a job may use (the workspace included), keyed by its case-folded
        form, each mapped to the folder's configured name."""
        names = {n.casefold(): n for n in (cfg.WORKSPACE_FOLDER, *(f.name for f in self.config.folders))}
        for folder, detail in self.config.folder_details.items():
            if folder.casefold() in names:
                names.update({alias.casefold(): folder for alias in detail.aliases})
        return names

    def _folder_roots(self) -> list[tuple[str, str]]:
        """Every folder by name, once for each way its path may be written (long and 8.3 short forms)."""
        folders = ((cfg.WORKSPACE_FOLDER, self.config.workspace), *((f.name, f.path) for f in self.config.folders))
        return [(name, form) for name, path in folders for form in pathing.path_forms(path)]

    def _choose_folder(
        self, folder: object, thread_id: str | None, prompt: object = ""
    ) -> tuple[object, str, list[str]]:
        """The folder a job runs in, why, and warnings about folder tags: ``(name, folder_source, warnings)``.

        The first rule that applies wins (docs/architecture/folder-routing-plan.md):

        1. the ``folder`` argument (``argument``);
        2. a ``#name`` tag in the prompt that names a folder (``prompt_tag``);
        3. a follow-up turn stays in its thread's folder (``thread``);
        4. the full path of a folder in the prompt (``prompt_path``);
        5. the operator's default (``default``).

        Rules 2 and 4 apply only with folder routing ``prompt`` (the default); with ``explicit`` a tag
        that names another folder only adds a warning. Only the operator's folders can ever be chosen,
        so the prompt selects among them and never widens access. Ambiguity is refused, never guessed:
        two different tags or paths in two unrelated folders raise folder_ambiguous, and a tag that
        disagrees with the argument raises folder_conflict. A follow-up whose argument or tag names
        another folder than its thread raises thread_folder_mismatch: a thread's turns share one
        folder, so carried context and the review history never mix folders. ``thread_id`` must
        already be a valid ID; an unknown or expired thread raises thread_not_found or thread_expired.
        """
        thread_folder = None
        if thread_id is not None:
            with self._lock:
                thread_folder = self._thread_folder(thread_id)
        folder = self._canonical_folder(folder)  # an alias or another case names the same folder
        text = prompt if isinstance(prompt, str) else ""
        names = self._folder_names()
        tagged: list[str] = []  # folders the prompt tags, by their configured name
        unknown: list[str] = []  # name-shaped tags that are no folder
        for tag in folder_refs.tags(text):
            name = names.get(tag.casefold())
            if name is None:
                unknown.append(tag)
            elif name not in tagged:
                tagged.append(name)
        routing = self.config.folder_routing

        if routing == "prompt" and len(tagged) > 1:
            raise JobError(
                f"The prompt tags more than one folder ({', '.join('#' + n for n in tagged)}). A job runs in "
                "one folder: keep one tag, or pass folder=<name>.",
                code="folder_ambiguous",
            )
        tag = tagged[0] if routing == "prompt" and tagged else None
        if folder is not None:
            if tag is not None and isinstance(folder, str) and folder.casefold() != tag.casefold():
                raise JobError(
                    f"folder={folder!r} disagrees with #{tag} in the prompt. Use one of them, or make them "
                    "name the same folder.",
                    code="folder_conflict",
                )
            if thread_folder is not None and isinstance(folder, str) and folder != thread_folder:
                raise JobError(
                    f"This thread runs in folder {thread_folder!r}, so a follow-up cannot use {folder!r}. "
                    f"Omit folder to continue in {thread_folder!r}, or omit thread_id to start a new thread "
                    f"in {folder!r}.",
                    code="thread_folder_mismatch",
                )
            chosen, source = folder, "argument"
        elif tag is not None:
            if thread_folder is not None and tag != thread_folder:
                raise JobError(
                    f"This thread runs in folder {thread_folder!r}, so a follow-up cannot use #{tag}. Remove "
                    f"the tag to continue in {thread_folder!r}, or omit thread_id to start a new thread in "
                    f"{tag!r}.",
                    code="thread_folder_mismatch",
                )
            chosen, source = tag, "prompt_tag"
        elif thread_folder is not None:
            chosen, source = thread_folder, "thread"
        else:
            route = folder_refs.path_route(text, folders=self._folder_roots()) if routing == "prompt" else None
            if route is not None and route.folder is not None:
                chosen, source = route.folder, "prompt_path"
            elif route is not None and len(route.named) > 1:
                raise JobError(
                    f"The prompt names paths in more than one working folder ({', '.join(route.named)}). A job "
                    "runs in one folder: put #name in the prompt or pass folder=<name>.",
                    code="folder_ambiguous",
                )
            else:
                chosen, source = self.config.default_folder, "default"
        return chosen, source, self._tag_warnings(chosen, source, tagged, unknown, names)

    def _tag_warnings(
        self, chosen: object, source: str, tagged: list[str], unknown: list[str], names: dict[str, str]
    ) -> list[str]:
        """Warnings about tags that did not pick the folder: with explicit routing, a tag naming another
        folder; on a job left in the default folder, an unknown tag that looks like a folder name (a typo
        such as #nifyt). Other hashtags (#42, #todo) are ordinary text and stay quiet."""
        known = name_list(names.values())
        if self.config.folder_routing != "prompt":
            return [
                f"The prompt has #{name}, but this server takes the folder only from the folder argument, so "
                f"the job runs in {chosen!r}. Pass folder={name!r} to run in {name!r}."
                for name in tagged if name != chosen
            ]
        if source != "default":
            return []
        out = []
        for tag in unknown:
            close = difflib.get_close_matches(tag.casefold(), list(names), n=1, cutoff=0.75)
            if close and not tag.isdigit():
                out.append(
                    f"The prompt has #{tag}, which is not a working folder here, so the job runs in the default "
                    f"folder {chosen!r}. Did you mean #{names[close[0]]}? Folders: {known}."
                )
        return out

    def _job_root(self, meta: dict[str, Any]) -> str | None:
        """The folder a job runs in, as normalised path text for overlap checks, or None for a folder
        this server no longer has (such a job fails when it launches)."""
        name = self._job_folder(meta)
        if name == cfg.WORKSPACE_FOLDER:
            path = self.config.workspace
        else:
            found = next((f for f in self.config.folders if f.name == name), None)
            if found is None:
                return None
            path = found.path
        return os.path.normcase(os.path.normpath(str(path)))

    @staticmethod
    def _overlap(a: str, b: str) -> bool:
        """Whether two normalised folders are the same or one holds the other."""
        return a == b or a.startswith(b.rstrip(os.sep) + os.sep) or b.startswith(a.rstrip(os.sep) + os.sep)

    def _writes(self, meta: dict[str, Any]) -> bool:
        try:
            return self._job_mode(meta) != permissions.READ_ONLY
        except permissions.ModeError:
            return False  # an unknown mode fails at launch and never runs

    def _writer_in_the_way(self, job_id: str) -> str | None:
        """Another running or starting job that can write in this queued job's folder, when this job can
        write too (call under the lock). At most one writing job uses a folder at a time, a folder nested
        in another counting as the same; read_only jobs never wait for a folder and never hold one."""
        meta = self._jobs[job_id]
        if not self._writes(meta):
            return None
        root = self._job_root(meta)
        if root is None:
            return None
        for other_id in sorted({*self._running_ids(), *self._starting} - {job_id}):
            other = self._jobs.get(other_id)
            if other is None or not self._writes(other):
                continue
            other_root = self._job_root(other)
            if other_root is not None and self._overlap(root, other_root):
                return other_id
        return None

    def _queued_reason(self, job_id: str) -> str | None:
        """Why a queued job has not started, in a sentence for check_task (call under the lock)."""
        blocker = self._writer_in_the_way(job_id)
        if blocker is not None:
            mine, theirs = self._job_folder(self._jobs[job_id]), self._job_folder(self._jobs[blocker])
            where = f"folder {mine!r}" if mine == theirs else f"folder {theirs!r}, which overlaps folder {mine!r}"
            return (f"Job {blocker} can write in {where}, and only one job that writes may use a folder at a "
                    "time. This job starts when that job finishes.")
        if self._capacity_used() >= self.config.max_concurrent:
            n = self.config.max_concurrent
            if n == 1:
                return "One job runs at a time here and one is running. This job starts when it finishes."
            return f"All {n} job slots are in use. This job starts when one is free."
        return None

    def folders_available(self) -> list[dict[str, Any]]:
        """Each folder a job may run in, by name, with the highest mode a job may use there (the folder's
        own limit and the server's cap), plus its aliases and description when the operator gave them. A
        path only when the operator turned on show_folder_paths."""
        self._refresh_folders()
        config = self.config
        cap = config.max_permission_mode
        out = []
        for name, path, mode in ((cfg.WORKSPACE_FOLDER, config.workspace, cap),
                                 *((f.name, f.path, min(f.max_mode, cap, key=permissions.mode_rank))
                                   for f in config.folders)):
            entry: dict[str, Any] = {"name": name, "max_permission_mode": mode}
            detail = config.folder_details.get(name)
            if detail and detail.aliases:
                entry["aliases"] = list(detail.aliases)
            if detail and detail.description:
                entry["description"] = detail.description
            if config.show_folder_paths:
                entry["path"] = str(path)
            out.append(entry)
        return out

    def _folder_warnings(
        self, prompt: str, named: cfg.NamedFolder | None, data_dirs: tuple[Path, ...]
    ) -> list[str]:
        """Warnings for absolute paths in the prompt that this job cannot reach (folder_refs.py).
        The prompt is only read as text; no path in it is ever opened."""
        folder = named.name if named else cfg.WORKSPACE_FOLDER
        workdir = named.path if named else self.config.workspace
        refs = folder_refs.unreachable_paths(
            prompt,
            reachable=[form for path in (workdir, *data_dirs) for form in pathing.path_forms(path)],
            folders=self._folder_roots(),
        )
        return folder_refs.warning_texts(refs, folder, self.config.folder_routing)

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

    @staticmethod
    def _client_cost_cap(value: Any) -> float | None:
        """A client's ``max_cost_usd`` as a number, or None when it asked for none. An invalid
        value is refused rather than ignored: ignoring it would run the job with a weaker cap than
        the client asked for."""
        if value is None:
            return None
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value <= 0):
            raise JobError(
                "max_cost_usd must be a number of US dollars greater than 0, or omitted.",
                code="invalid_cost_cap",
            )
        return float(value)

    def _cost_cap(
        self, policy: dict[str, Any], spec, provider_id: str, requested: float | None = None,
    ) -> tuple[float | None, str | None]:
        """The cost cap to pass to the CLI and who set it (``operator``, ``client`` or None).

        A client's cap (``requested``, already validated) may only lower the operator's cap: one
        above it is refused, and one on a provider that cannot enforce a cap is refused even when
        the operator allows uncapped jobs, because running uncapped is not what the client asked
        for. With no operator cap, a client cap applies on a provider that enforces caps. An
        operator cap the CLI cannot enforce is refused (fail closed) unless the operator accepted
        uncapped jobs for this provider."""
        cap = policy["max_cost_usd"]
        if requested is not None:
            if not spec.enforces_cost_cap:
                raise JobError(
                    f"{spec.display_name} cannot enforce a cost cap, so max_cost_usd cannot be applied. "
                    "Omit max_cost_usd or choose a provider that enforces cost caps.",
                    code="cost_cap_not_enforceable",
                )
            if cap is not None and requested > cap:
                raise JobError(
                    f"max_cost_usd ${requested:g} is above this server's cap of ${cap:g} per job. "
                    "A client may only lower the cap.",
                    code="cost_cap_above_limit",
                )
            return requested, "client"
        if cap is None:
            return None, None
        if spec.enforces_cost_cap:
            return cap, "operator"
        if self.config.settings_for(provider_id).allow_uncapped:
            return None, None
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
