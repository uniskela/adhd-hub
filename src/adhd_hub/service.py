from __future__ import annotations

import logging
import random
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from adhd_hub.ai_config import (
    AiConfig,
    ai_from_settings,
    load_ai_config,
)
from adhd_hub.ai_config import (
    save_ai_config as persist_ai_config,
)
from adhd_hub.clock_off import ClockOffState, clock_off_state
from adhd_hub.config import Settings
from adhd_hub.events import (
    FORGE_RECONCILE_FAILED,
    FORGE_RECONCILE_SUCCEEDED,
    THREAD_COMPLETED,
    THREAD_CREATED,
    THREAD_MERGED,
    THREAD_PAUSED,
    THREAD_PROGRESS_UPDATED,
    THREAD_TRIAGE_CONFIRMED,
    THREAD_TRIAGE_SNOOZED,
    EventBus,
    publish_activity_event,
)
from adhd_hub.forge import ForgeFacade, WikiForgeSync
from adhd_hub.forge.config import ForgeConfig
from adhd_hub.forge.jobs import ForgeJob, ForgeJobQueue
from adhd_hub.models import (
    EnergyLevel,
    OverlapResult,
    ProgressUpsert,
    Project,
    ProjectUpsert,
    Reminder,
    ReminderCreate,
    ReminderKind,
    SessionDigest,
    Thread,
    ThreadStatus,
    ThreadUpsert,
)
from adhd_hub.notes_compaction import (
    NOTES_VISIBLE_ITEMS,
    coalesce_notes_feed,
    default_open_thread_notes,
    group_summary_label,
    is_boilerplate_progress_snippet,
    is_milestone_note,
    milestone_field_chips,
    scrub_progress_content,
    should_skip_duplicate_note,
    structural_core,
)
from adhd_hub.openclaw import stale_cutoff
from adhd_hub.openclaw_config import OpenClawConfig
from adhd_hub.openclaw_facade import OpenClawFacade
from adhd_hub.overlap import check_overlap
from adhd_hub.prefs import HubPrefs, load_prefs, save_prefs
from adhd_hub.search import (
    clamp_limit,
    normalize_query,
    rank_hits,
    search_projects,
    search_threads,
    search_wiki_bodies,
)
from adhd_hub.store import Store, item_id, slugify, workspace_basename
from adhd_hub.thread_state import (
    compact_thread_dict,
    milestone_text,
    normalize_optional_text,
    pick_safe_matches,
    state_fingerprint,
)
from adhd_hub.wiki import Wiki
from adhd_hub.work_identity import (
    WorkSource,
    authority_for,
    resolve_work_source,
)

log = logging.getLogger(__name__)


def _history_summary(event) -> str:
    """Short human label for sync-health compact history."""
    labels = {
        THREAD_CREATED: "Thread started",
        THREAD_PROGRESS_UPDATED: "Progress updated",
        THREAD_COMPLETED: "Thread completed",
        THREAD_PAUSED: "Thread paused",
        THREAD_MERGED: "Duplicate thread merged",
        THREAD_TRIAGE_CONFIRMED: "Still relevant confirmed",
        THREAD_TRIAGE_SNOOZED: "Triage snoozed",
        FORGE_RECONCILE_SUCCEEDED: "Forge sync succeeded",
        FORGE_RECONCILE_FAILED: "Forge sync failed",
    }
    base = labels.get(event.event_type, event.event_type)
    meta = event.metadata or {}
    if event.event_type == FORGE_RECONCILE_FAILED and meta.get("error"):
        return f"{base}: {meta['error']}"
    if event.project_slug:
        return f"{base} · {event.project_slug}"
    return base


def _snapshot_text_file(path: Path) -> tuple[bool, str | None]:
    """Capture whether a text file existed and its contents (for rollback)."""
    if path.is_file():
        return True, path.read_text(encoding="utf-8")
    return False, None


def _restore_text_file(path: Path, snapshot: tuple[bool, str | None]) -> None:
    """Best-effort restore of a text file from `_snapshot_text_file`."""
    existed, text = snapshot
    try:
        if existed and text is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        elif path.is_file() and not existed:
            path.unlink()
    except OSError as exc:
        log.warning("failed to restore %s after undo staging error: %s", path, exc)


class ProjectRewriteInProgress(Exception):
    """Raised when a project scan-line rewrite batch is already running."""


class HubService:
    def __init__(self, settings: Settings) -> None:
        settings.ensure_dirs()
        self.settings = settings
        self.store = Store(settings.db_path)
        self._prefs = load_prefs(settings.data_dir, default_timezone=settings.timezone)
        self.wiki = Wiki(settings.wiki_dir, timezone=self._prefs.timezone)
        self._forge = ForgeFacade(self)
        self._openclaw_ops = OpenClawFacade(self)
        self._apply_ai_config(
            load_ai_config(
                settings.data_dir,
                env_defaults=ai_from_settings(settings),
                auth_token=settings.auth_token,
            )
        )
        self._forge_jobs = ForgeJobQueue(self._run_forge_job)
        self.backlog = None
        if settings.backlog_enabled:
            from adhd_hub.backlog.service import BacklogService

            self.backlog = BacklogService(self)
        self.event_bus = EventBus()
        self._rewrite_project_lock = threading.Lock()
        self._rewrite_project_in_flight: set[str] = set()
        self._notes_summary_lock = threading.Lock()
        self._notes_summary_in_flight: set[str] = set()
        self._notes_summary_cv = threading.Condition(self._notes_summary_lock)
        self.store.migrate_work_identity(self._confident_forge_target)
        self.store.migrate_forge_source_metadata()
        self.migrate_forge_connection_profiles()

    def publish_hub_event(
        self,
        event_type: str,
        *,
        project_slug: str | None = None,
        work_id: str | None = None,
        thread_id: str | None = None,
        actor: str | None = None,
        source: str | None = None,
        idempotency_key: str | None = None,
        metadata: dict | None = None,
    ):
        """Shared publish-after-commit boundary for Hub activity events (B3)."""
        return publish_activity_event(
            self.store,
            event_type=event_type,
            project_slug=project_slug,
            work_id=work_id,
            thread_id=thread_id,
            actor=actor,
            source=source,
            idempotency_key=idempotency_key,
            metadata=metadata,
            bus=self.event_bus,
        )

    def _publish_thread_lifecycle(
        self,
        thread: Thread,
        *,
        event_type: str,
        source: str | None = None,
        actor: str | None = None,
        metadata: dict | None = None,
        fingerprint: str | None = None,
    ) -> None:
        fp = fingerprint or state_fingerprint(thread)
        if fingerprint is None and event_type == THREAD_COMPLETED:
            # state_fingerprint is content-only; identical reopen→complete
            # cycles must still emit distinct completion events for insights.
            stamp = thread.updated_at.isoformat() if thread.updated_at else ""
            fp = f"{fp}:{stamp}"
        key = f"{event_type}:{thread.id}:{fp}"
        meta = {"status": thread.status.value, "fingerprint": fp}
        if metadata:
            meta.update(metadata)
        self.publish_hub_event(
            event_type,
            project_slug=thread.project_slug,
            thread_id=thread.id,
            work_id=thread.id,
            actor=actor or source,
            source=source or "system",
            idempotency_key=key,
            metadata=meta,
        )

    def _record_forge_reconcile_outcome(
        self,
        *,
        ok: bool,
        project_slug: str | None,
        result: dict | None = None,
        error: str | None = None,
        source: str = "forge",
    ) -> None:
        from adhd_hub.events import sanitize_event_metadata, utcnow_iso

        stamp = utcnow_iso()
        reconcile = list((result or {}).get("reconcile") or [])
        applied = sum(1 for row in reconcile if row.get("applied"))
        failed = sum(1 for row in reconcile if row.get("error"))
        meta = sanitize_event_metadata(
            {
                "ok": ok,
                "reconcile_count": len(reconcile),
                "applied_count": applied,
                "failed_count": failed,
                "scope": project_slug or "_hub",
                "error": str(error)[:240] if error else None,
                "reason": str(result.get("reason"))[:120]
                if result and result.get("reason")
                else None,
            }
        )
        # Stable-enough key for a single sync wave: time bucket + scope + outcome.
        # Re-runs after real changes get a new stamp; retries of the same failure
        # within the same second still collapse via idempotency.
        key = f"forge.reconcile:{'ok' if ok else 'fail'}:{project_slug or '_hub'}:{stamp[:19]}"
        event_type = FORGE_RECONCILE_SUCCEEDED if ok else FORGE_RECONCILE_FAILED
        self.publish_hub_event(
            event_type,
            project_slug=project_slug,
            source=source,
            actor=source,
            idempotency_key=key,
            metadata=meta,
        )
        payload = {
            "at": stamp,
            "project_slug": project_slug,
            "error": meta.get("error"),
        }
        if ok:
            self.store.set_meta("forge_reconcile_last_success", payload)
        else:
            self.store.set_meta("forge_reconcile_last_failure", payload)

    def sync_health(self) -> dict:
        """Calm sync / connection diagnostics for the dashboard (B3.3)."""
        import json

        def _meta_obj(key: str) -> dict | None:
            raw = self.store.get_meta(key)
            if not raw:
                return None
            try:
                value = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                return {"raw": str(raw)[:200]}
            return value if isinstance(value, dict) else {"raw": str(value)[:200]}

        cfg = self.forge_config()
        conflicted = [
            t
            for t in self.store.list_threads(limit=500)
            if (t.source_sync_state or "") == "conflicted"
        ]
        recent = self.store.list_recent_activity_events(limit=12)
        history = []
        for event in recent:
            history.append(
                {
                    "id": event.id,
                    "type": event.event_type,
                    "created_at": event.created_at,
                    "project_slug": event.project_slug,
                    "thread_id": event.thread_id,
                    "summary": _history_summary(event),
                }
            )
        return {
            "forge": {
                "configured": bool(cfg.enabled() and cfg.token and cfg.owner and cfg.repo),
                "provider": cfg.provider.value if cfg.provider else "none",
                "last_success": _meta_obj("forge_reconcile_last_success"),
                "last_failure": _meta_obj("forge_reconcile_last_failure"),
            },
            "conflicts": {
                "count": len(conflicted),
                "threads": [
                    {
                        "id": t.id,
                        "summary": t.summary,
                        "project_slug": t.project_slug,
                    }
                    for t in conflicted[:8]
                ],
            },
            "jobs": self.list_forge_jobs(limit=8),
            "recent_changes": history,
            "live_ui": {
                "transport": "sse",
                "note": "Client reports connection state; refetch remains truth.",
            },
        }

    def migrate_forge_connection_profiles(self) -> dict:
        """Ensure default profile exists; one-shot bind projects with matching forge evidence."""
        from adhd_hub.forge.config import (
            _PROFILES_MIGRATED_META,
            DEFAULT_CONNECTION_PROFILE_ID,
            host_from_repo_url,
            profile_canonical_host,
            profile_matches_identity_host,
        )
        from adhd_hub.work_identity import WorkSource, normalize_host, thread_has_external_identity

        cfg = self.forge_config()
        default = cfg.default_profile()
        default_id = cfg.default_connection_profile_id or (
            default.id if default else DEFAULT_CONNECTION_PROFILE_ID
        )
        already = self.store.get_meta(_PROFILES_MIGRATED_META) == "1"
        bound = 0
        if already or default is None or default.provider.value == "none":
            if not already and default is not None:
                self.store.set_meta(_PROFILES_MIGRATED_META, "1")
            return {
                "default_profile_id": default_id if default else None,
                "bound": bound,
                "skipped": already,
            }

        def repo_host_matches(repo_url: str | None) -> bool | None:
            """True/False when host known; None when unknown."""
            host = host_from_repo_url(repo_url)
            if not host:
                return None
            try:
                if default.provider.value == "github":
                    return (
                        normalize_host(WorkSource.github, host)
                        == profile_canonical_host(default)
                    )
                return normalize_host(WorkSource.gitea, host) == profile_canonical_host(
                    default
                )
            except ValueError:
                return False

        for proj in self.store.list_projects(limit=2000):
            if proj.forge_connection_profile_id:
                continue
            linked = [
                t
                for t in self.store.list_externally_linked_threads(limit=500)
                if t.project_slug == proj.slug and thread_has_external_identity(t)
            ]
            matching_pins = 0
            conflicting_pins = 0
            for thread in linked:
                try:
                    from adhd_hub.work_identity import normalize_external_identity

                    identity = normalize_external_identity(
                        thread.external_provider or WorkSource.github,
                        thread.external_host,
                        thread.external_owner or "",
                        thread.external_repo or "",
                        int(thread.external_issue_number or 0),
                    )
                except ValueError:
                    conflicting_pins += 1
                    continue
                if profile_matches_identity_host(default, identity):
                    matching_pins += 1
                else:
                    conflicting_pins += 1

            if conflicting_pins and not matching_pins:
                continue

            forge_fields = any(
                [
                    (proj.forge_owner or "").strip(),
                    (proj.forge_repo or "").strip(),
                    (proj.forge_project_id or "").strip(),
                    proj.forge_wiki_path is not None and str(proj.forge_wiki_path).strip() != "",
                ]
            )
            url_match = repo_host_matches(proj.repo_url)
            evidence = False
            if forge_fields:
                if url_match is False:
                    continue
                evidence = True
            if url_match is True:
                evidence = True
            if matching_pins:
                evidence = True
            if not evidence:
                continue
            self.store.set_project_forge_connection_profile(proj.slug, default_id)
            bound += 1

        self.store.set_meta(_PROFILES_MIGRATED_META, "1")
        return {"default_profile_id": default_id, "bound": bound, "skipped": False}

    def suggest_forge_connection_profile_id(
        self,
        *,
        repo_url: str | None,
        current_profile_id: str | None,
    ) -> str | None:
        """Suggest a profile from repo URL only when current selection is empty."""
        from adhd_hub.forge.config import host_from_repo_url, profile_canonical_host
        from adhd_hub.work_identity import GITHUB_CANONICAL_HOST, WorkSource, normalize_host

        if current_profile_id:
            return None
        host = host_from_repo_url(repo_url)
        if not host:
            return None
        host_l = host.casefold()
        cfg = self.forge_config()
        matches: list[str] = []
        for profile in cfg.connection_profiles:
            if profile.provider.value == "none":
                continue
            if profile.provider.value == "github":
                if host_l in (GITHUB_CANONICAL_HOST, "www.github.com"):
                    matches.append(profile.id)
                continue
            ph = profile_canonical_host(profile)
            try:
                want = normalize_host(WorkSource.gitea, host)
            except ValueError:
                continue
            if ph and ph == want:
                matches.append(profile.id)
        if len(matches) == 1:
            return matches[0]
        return None

    def delete_forge_connection_profile(self, profile_id: str) -> dict:
        from adhd_hub.forge.config import ForgeProvider

        pid = (profile_id or "").strip()
        if not pid:
            raise ValueError("profile_id required")
        cfg = self.forge_config()
        if not cfg.profile_by_id(pid):
            raise KeyError(pid)
        in_use = self.store.count_projects_with_forge_connection_profile(pid)
        if in_use:
            raise ValueError(f"in_use:{in_use}")
        profiles = [p for p in cfg.connection_profiles if p.id != pid]
        updates: dict = {"connection_profiles": profiles}
        if cfg.default_connection_profile_id == pid:
            updates["default_connection_profile_id"] = profiles[0].id if profiles else None
        if not profiles:
            # Clear mirrored top-level credentials so ensure_connection_profiles
            # does not synthesize a replacement default from leftovers.
            updates.update(
                {
                    "provider": ForgeProvider.none,
                    "token": "",
                    "owner": "",
                    "repo": "",
                    "default_connection_profile_id": None,
                }
            )
        saved = self.save_forge_config(cfg.model_copy(update=updates))
        return {"deleted": pid, "default_connection_profile_id": saved.default_connection_profile_id}

    def test_forge_connection_profile(
        self, profile_id: str, draft: dict | None = None
    ) -> dict:
        """Probe a profile endpoint; never echo the token.

        Optional ``draft`` lets the UI test unsaved card fields before Save issue sync.
        Draft values overlay a saved profile when both exist (so token edits work).
        """
        import httpx

        from adhd_hub.forge.config import (
            ForgeConnectionProfile,
            ForgeProvider,
            config_from_profile,
            normalize_owner_repo,
            profile_canonical_host,
        )
        from adhd_hub.forge.repo_sync import _headers

        cfg = self.forge_config()
        saved = cfg.profile_by_id(profile_id)
        profile: ForgeConnectionProfile | None = saved
        if isinstance(draft, dict) and draft:
            base = saved.model_dump() if saved else {"id": profile_id, "name": "draft"}
            overlay = {k: v for k, v in draft.items() if v is not None}
            token = overlay.get("token")
            if isinstance(token, str) and (not token.strip() or token.startswith("***")):
                overlay.pop("token", None)
            base.update(overlay)
            base["id"] = profile_id or str(base.get("id") or "draft")
            no, nr = normalize_owner_repo(base.get("owner"), base.get("repo"))
            base["owner"] = no
            base["repo"] = nr
            try:
                if "provider" in base and not isinstance(base["provider"], ForgeProvider):
                    base["provider"] = ForgeProvider(str(base["provider"] or "none"))
                profile = ForgeConnectionProfile.model_validate(base)
            except (ValueError, TypeError):
                return {"ok": False, "error": "invalid_draft_profile"}
        if profile is None:
            return {
                "ok": False,
                "error": "profile_not_found",
                "hint": "Fill provider and token on the card, or Save issue sync first.",
            }
        if profile.provider.value == "none" or not (profile.token or "").strip():
            return {
                "ok": False,
                "error": "credentials_missing",
                "hint": "Choose a provider and paste a token, then Test again.",
            }
        operational = config_from_profile(cfg, profile)
        url = f"{operational.api_root()}/user"
        try:
            with httpx.Client(timeout=12.0) as client:
                resp = client.get(url, headers=_headers(operational))
            if resp.status_code >= 400:
                return {
                    "ok": False,
                    "error": f"http_{resp.status_code}",
                    "provider": profile.provider.value,
                    "host": profile_canonical_host(profile),
                }
            login = None
            try:
                body = resp.json()
                if isinstance(body, dict):
                    login = body.get("login") or body.get("username")
            except (ValueError, TypeError):
                login = None
            return {
                "ok": True,
                "provider": profile.provider.value,
                "host": profile_canonical_host(profile),
                "login": login,
            }
        except (httpx.HTTPError, OSError, ValueError) as exc:
            return {
                "ok": False,
                "error": str(exc),
                "provider": profile.provider.value,
                "host": profile_canonical_host(profile),
            }

    def _apply_openclaw_config(self, config: OpenClawConfig) -> None:
        self._openclaw_ops._apply_openclaw_config(config)

    def openclaw_config(self) -> OpenClawConfig:
        return self._openclaw_ops.openclaw_config()

    def save_openclaw_config(self, config: OpenClawConfig) -> OpenClawConfig:
        return self._openclaw_ops.save_openclaw_config(config)

    def ai_config(self) -> AiConfig:
        return self._ai_config

    def save_ai_config(self, config: AiConfig) -> AiConfig:
        persist_ai_config(
            self.settings.data_dir,
            config,
            auth_token=self.settings.auth_token,
        )
        self._apply_ai_config(config)
        return config

    def _apply_ai_config(self, config: AiConfig) -> None:
        self._ai_config = config
        self.settings.ai_enabled = config.enabled
        self.settings.ai_base_url = config.base_url or None
        self.settings.ai_api_key = config.api_key or None
        self.settings.ai_model = config.model
        self.settings.ai_timeout_seconds = config.timeout_seconds

    def openclaw_pair_status(self) -> dict:
        return self._openclaw_ops.openclaw_pair_status()

    def start_openclaw_pair(self, *, hub_origin: str) -> dict:
        return self._openclaw_ops.start_openclaw_pair(hub_origin=hub_origin)

    def submit_openclaw_pair(self, payload: dict) -> dict:
        return self._openclaw_ops.submit_openclaw_pair(payload)

    def approve_openclaw_pair(self) -> dict:
        return self._openclaw_ops.approve_openclaw_pair()

    def cancel_openclaw_pair(self) -> dict:
        return self._openclaw_ops.cancel_openclaw_pair()

    def set_stale_schedule_callback(self, callback: Callable[[str], None]) -> None:
        self._openclaw_ops.set_stale_schedule_callback(callback)

    async def test_openclaw_connection(self) -> dict[str, str | bool]:
        return await self._openclaw_ops.test_openclaw_connection()

    def prefs(self) -> HubPrefs:
        return self._prefs

    def save_prefs(self, prefs: HubPrefs) -> HubPrefs:
        save_prefs(self.settings.data_dir, prefs)
        self._prefs = prefs
        self.wiki.set_timezone(prefs.timezone)
        return prefs

    def clock_off_state(self, *, now: datetime | None = None) -> ClockOffState:
        prefs = self.prefs()
        return clock_off_state(
            prefs.clock_off,
            timezone=prefs.timezone,
            override_until=prefs.clock_off_override_until,
            now=now,
        )

    def set_clock_off_override(self, minutes: int | None) -> None:
        if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 1440):
            raise ValueError("Clock-Off override minutes must be an integer from 1 to 1440")
        from adhd_hub.timeutil import to_iso_utc

        current = self.prefs().model_dump()
        if minutes is not None and not current["clock_off"]["enabled"]:
            raise ValueError("Enable Clock-Off before setting a temporary override")
        current["clock_off_override_until"] = (
            to_iso_utc(datetime.now(UTC) + timedelta(minutes=minutes))
            if minutes is not None else None
        )
        self.save_prefs(HubPrefs.model_validate(current))

    def forge_config(self, project_slug: str | None = None) -> ForgeConfig:
        return self._forge.forge_config(project_slug)

    def wiki_forge_config(self) -> ForgeConfig:
        return self._forge.wiki_forge_config()

    def save_forge_config(self, config: ForgeConfig) -> ForgeConfig:
        return self._forge.save_forge_config(config)

    def _confident_forge_target(self, project_slug: str | None) -> dict[str, str] | None:
        """Offline forge identity for migration — no guessing from partial overrides."""
        return self._forge.confident_forge_target(project_slug)

    def resolve_project(
        self,
        *,
        workspace_path: str | None = None,
        project_slug: str | None = None,
        create_if_missing: bool = False,
        title: str | None = None,
    ) -> Project | None:
        if project_slug:
            proj = self.store.get_project(project_slug)
            if proj:
                if workspace_path:
                    return self.store.ensure_project_for_slug(
                        proj.slug, title=proj.title, workspace_path=workspace_path
                    )
                return proj
            if create_if_missing:
                return self.store.ensure_project_for_slug(
                    slugify(project_slug),
                    title=title or project_slug,
                    workspace_path=workspace_path,
                )
        if workspace_path:
            found = self.store.resolve_project_by_workspace(workspace_path)
            if found:
                return found
            if create_if_missing:
                base = workspace_basename(workspace_path) or "untitled"
                return self.store.ensure_project_for_slug(
                    slugify(base),
                    title=title or base.replace("-", " ").title(),
                    workspace_path=workspace_path,
                )
        return None

    def upsert_project(self, payload: ProjectUpsert) -> Project:
        from adhd_hub.forge.config import normalize_owner_repo

        owner, repo = normalize_owner_repo(payload.forge_owner, payload.forge_repo)
        if owner != (payload.forge_owner or "") or repo != (payload.forge_repo or ""):
            payload = payload.model_copy(
                update={
                    "forge_owner": owner or None,
                    "forge_repo": repo or None,
                }
            )
        if "parent_slug" in payload.model_fields_set:
            self._validate_project_parent(
                slugify_hint=payload.slug or payload.title,
                parent_slug=payload.parent_slug,
            )
        return self.store.upsert_project(payload)

    def move_project(self, slug: str, payload) -> dict:
        """DnD reparent/reorder: set parent and sibling position; reject cycles."""
        from adhd_hub.models import ProjectMove
        from adhd_hub.store import slugify as _slugify

        if not isinstance(payload, ProjectMove):
            payload = ProjectMove.model_validate(payload)
        safe = _slugify(slug)
        if not safe:
            raise KeyError(safe)
        proj = self.store.get_project(safe)
        if not proj:
            raise KeyError(safe)
        parent_key = _slugify(payload.parent_slug) if payload.parent_slug else None
        before_key = _slugify(payload.before_slug) if payload.before_slug else None
        self._validate_project_parent(slugify_hint=safe, parent_slug=parent_key)
        moved = self.store.move_project(
            safe, parent_slug=parent_key, before_slug=before_key
        )
        return moved.model_dump(mode="json")

    def _validate_project_parent(
        self, *, slugify_hint: str | None, parent_slug: str | None
    ) -> None:
        """Reject missing parents, self-nest, and ancestor/descendant cycles."""
        from adhd_hub.store import slugify as _slugify

        if not parent_slug:
            return
        parent_key = _slugify(parent_slug)
        self_slug = _slugify(slugify_hint or "")
        if not parent_key:
            raise ValueError("parent_not_found")
        if self_slug and parent_key == self_slug:
            raise ValueError("cannot_nest_under_self")
        parent = self.store.get_project(parent_key)
        if not parent:
            raise ValueError("parent_not_found")
        # Walk ancestors of the chosen parent; must never hit self (cycle).
        seen: set[str] = {self_slug} if self_slug else set()
        cursor: str | None = parent_key
        while cursor:
            if cursor in seen:
                raise ValueError("cycle_detected")
            seen.add(cursor)
            node = self.store.get_project(cursor)
            if not node:
                raise ValueError("parent_not_found")
            cursor = node.parent_slug

    def project_thread_scope(self, project_slug: str | None) -> list[str] | None:
        """Slugs whose threads belong in My work when ``project_slug`` is selected.

        Parents expand to themselves plus all nested descendants (unlimited depth).
        Leaves and unregistered slugs stay a single-slug scope. ``None`` means no
        project filter (all threads).
        """
        from adhd_hub.store import slugify as _slugify

        if not project_slug:
            return None
        safe = _slugify(project_slug)
        if not safe:
            return None
        return self.store.project_scope_slugs(safe)

    @staticmethod
    def _empty_thread_counts() -> dict[str, int]:
        return {"open": 0, "blocked": 0, "done": 0, "dismissed": 0}

    def _aggregate_project_counts(
        self,
        projects: list[dict],
        raw_counts: dict[str, dict[str, int]],
        last_touch: dict[str, str] | None = None,
    ) -> None:
        """Roll open/blocked/done/dismissed up the parent_slug tree for rail badges.

        Each project's ``counts`` becomes the sum of its own threads plus all nested
        descendants so organising parents are not stuck at 0 when children have work.
        Leaf projects are unchanged (self only). Mutates ``projects`` in place.
        Uses the same scope walk as My work filtering (includes archived descendants).

        Hierarchy is loaded once per listing. When ``last_touch`` is provided, each
        project's ``last_touch_at`` becomes the latest touch across that same scope.
        """
        children = self.store.project_children_map()
        for p in projects:
            slug = p.get("slug")
            if not slug:
                continue
            scope = self.store.project_scope_slugs(str(slug), children=children)
            total = dict(self._empty_thread_counts())
            for scope_slug in scope:
                part = raw_counts.get(scope_slug) or self._empty_thread_counts()
                for key in total:
                    total[key] = int(total.get(key, 0)) + int(part.get(key, 0))
            p["counts"] = total
            if last_touch is not None:
                touch_candidates = [
                    last_touch[s] for s in scope if last_touch.get(s)
                ]
                if touch_candidates:
                    p["last_touch_at"] = max(touch_candidates)

    def get_project_detail(self, slug: str) -> dict | None:
        from adhd_hub.store import slugify as _slugify

        safe = _slugify(slug)
        proj = self.store.get_project(safe)
        scope = self.project_thread_scope(safe) or [safe]
        raw_counts = self.store.thread_counts_by_project()
        # Detail header matches rail: aggregated counts across the scope.
        counts = dict(self._empty_thread_counts())
        for scope_slug in scope:
            part = raw_counts.get(scope_slug) or self._empty_thread_counts()
            for key in counts:
                counts[key] = int(counts.get(key, 0)) + int(part.get(key, 0))
        threads = [
            self.thread_public_dict(t)
            for t in self.store.list_threads(project_slugs=scope, limit=100)
        ]
        wiki_cfg = self.wiki_forge_config()
        progress_rel = f"projects/{safe}/PROGRESS.md"
        forge_folder = wiki_cfg.file_web_url(progress_rel)
        data = (
            proj.model_dump(mode="json")
            if proj
            else {
                "slug": safe,
                "title": safe.replace("-", " ").title(),
                "unregistered": True,
            }
        )
        data["counts"] = counts
        data["scope_slugs"] = scope
        data["archived"] = bool(proj.archived_at) if proj else False
        if proj:
            touches = self.store.project_last_touch_by_slug()
            touch_candidates = [
                touches[s] for s in scope if touches.get(s)
            ]
            if touch_candidates:
                data["last_touch_at"] = max(touch_candidates)
            else:
                data["last_touch_at"] = (
                    proj.updated_at.isoformat() if proj.updated_at else None
                )
            data.setdefault("tags", list(proj.tags or []))
        else:
            data["tags"] = []
            data["last_touch_at"] = self.store.project_last_touch_by_slug().get(safe)
        data["threads"] = threads
        # Rank among this project's open threads (same Next-up rules as overview).
        open_models = self.store.list_threads(
            status=ThreadStatus.open, project_slugs=scope, limit=200
        )
        pick = self.pick_next_up(threads=open_models)
        data["next_up"] = self.thread_public_dict(pick) if pick else None
        data["progress"] = self.wiki.read_progress(safe)
        data["progress_path"] = progress_rel
        data["forge"] = {
            "folder_url": forge_folder,
            "wiki_path": wiki_cfg.wiki_path,
            "owner": wiki_cfg.owner,
            "repo": wiki_cfg.repo,
            "enabled": wiki_cfg.enabled(),
        }
        return data

    def rename_project(self, old_slug: str, new_slug: str, *, title: str | None = None) -> dict:
        from adhd_hub.store import slugify as _slugify

        old = _slugify(old_slug)
        new = _slugify(new_slug)
        if not self.store.get_project(old):
            raise KeyError("not_found")
        if old != new and self.store.get_project(new):
            raise ValueError("conflict")
        # Local wiki first (staged); then DB; then forge
        wiki_result = self.wiki.rename_project(old, new)
        try:
            proj = self.store.rename_project(old, new, title=title)
        except Exception:
            # Attempt wiki rollback
            if wiki_result.get("renamed"):
                try:
                    self.wiki.rename_project(new, old)
                except Exception:
                    log.exception("wiki rollback after rename DB failure")
            raise
        self.wiki.rebuild_index(self.store.list_threads(status=ThreadStatus.open, limit=500))
        forge_out: dict = {
            "uploaded": [],
            "unchanged_files": [],
            "deleted": [],
            "errors": [],
        }
        cfg = self.wiki_forge_config()
        if cfg.enabled() and cfg.wiki_enabled:
            try:
                content = self.wiki.read_progress(proj.slug) or ""
                old_rel = f"projects/{old}/PROGRESS.md"
                new_rel = f"projects/{new}/PROGRESS.md"
                if content and old != new:
                    move = WikiForgeSync(cfg).move_file(old_rel, new_rel, content)
                    forge_out["uploaded"].extend(move.get("uploaded") or [])
                    forge_out["unchanged_files"].extend(
                        move.get("unchanged_files") or []
                    )
                    if move.get("deleted", {}).get("deleted"):
                        forge_out["deleted"].append(old_rel)
                wiki_sync = WikiForgeSync(cfg).push_wiki_tree(self.settings.wiki_dir)
                forge_out["uploaded"].extend(wiki_sync.get("uploaded") or [])
                forge_out["unchanged_files"].extend(
                    wiki_sync.get("unchanged_files") or []
                )
                forge_out["errors"].extend(wiki_sync.get("errors") or [])
            except Exception as exc:  # noqa: BLE001
                forge_out["errors"].append(str(exc))
        # Resync open threads so labels/bodies pick up new slug
        for thread in self.store.list_threads(
            status=ThreadStatus.open, project_slug=proj.slug, limit=100
        ):
            try:
                self._forge_after_thread(thread)
            except Exception as exc:  # noqa: BLE001
                forge_out["errors"].append(f"thread {thread.id}: {exc}")
        self._refresh_forge_section(proj.slug)
        forge_out["unchanged"] = not (
            forge_out["uploaded"] or forge_out["deleted"] or forge_out["errors"]
        )
        return {"project": proj.model_dump(mode="json"), "wiki": wiki_result, "forge": forge_out}

    def delete_project(
        self,
        slug: str,
        *,
        delete_progress: bool = False,
        delete_remote: bool = False,
    ) -> dict:
        from adhd_hub.store import slugify as _slugify

        safe = _slugify(slug)
        if not self.store.get_project(safe):
            raise KeyError("not_found")
        forge_out: dict = {"deleted": [], "errors": []}
        cfg = self.wiki_forge_config()
        if delete_remote and cfg.enabled() and cfg.wiki_enabled:
            try:
                rel = f"projects/{safe}/PROGRESS.md"
                result = WikiForgeSync(cfg).delete_file(rel)
                if result.get("deleted"):
                    forge_out["deleted"].append(rel)
            except Exception as exc:  # noqa: BLE001
                forge_out["errors"].append(str(exc))
        wiki_result = (
            self.wiki.delete_project(safe)
            if delete_progress
            else {"deleted": False, "skipped": True}
        )
        store_result = self.store.delete_project(safe)
        self.wiki.rebuild_index(self.store.list_threads(status=ThreadStatus.open, limit=500))
        if cfg.enabled() and cfg.wiki_enabled:
            try:
                WikiForgeSync(cfg).push_wiki_tree(self.settings.wiki_dir)
            except Exception as exc:  # noqa: BLE001
                forge_out["errors"].append(str(exc))
        return {
            "store": store_result,
            "wiki": wiki_result,
            "forge": forge_out,
            "delete_progress": delete_progress,
            "delete_remote": delete_remote,
        }

    def sample_data_status(self) -> dict:
        from adhd_hub import sample_data as sample_pack

        return sample_pack.sample_data_status(self)

    def load_sample_data(self) -> dict:
        """Insert generic sample pack alongside existing work. No-op if pack owned."""
        from adhd_hub import sample_data as sample_pack

        return sample_pack.load_sample_data(self)

    def remove_sample_data(self) -> dict:
        """Remove only meta-tracked sample-pack projects/threads."""
        from adhd_hub import sample_data as sample_pack

        return sample_pack.remove_sample_data(self)

    def maybe_seed_demo_on_boot(self) -> dict | None:
        """If ADHD_HUB_SEED_DEMO is set, load sample pack once (no-op when present)."""
        if not self.settings.seed_demo:
            return None
        return self.load_sample_data()

    def request_delete_project(
        self,
        slug: str,
        *,
        delete_progress: bool = False,
        delete_remote: bool = False,
        reason: str | None = None,
        source_tool: str | None = None,
    ) -> dict:
        from adhd_hub.models import PendingActionKind
        from adhd_hub.store import slugify as _slugify

        safe = _slugify(slug)
        if not self.store.get_project(safe):
            raise KeyError("not_found")
        action = self.store.create_pending_action(
            kind=PendingActionKind.delete_project,
            payload={
                "slug": safe,
                "delete_progress": delete_progress,
                "delete_remote": delete_remote,
            },
            reason=reason,
            source_tool=source_tool,
        )
        return {
            "pending": True,
            "action": action.model_dump(mode="json"),
            "message": (
                f"Delete of `{safe}` needs confirmation in /ui (Pending actions). Not deleted yet."
            ),
        }

    def request_rename_project(
        self,
        slug: str,
        new_slug: str,
        *,
        title: str | None = None,
        reason: str | None = None,
        source_tool: str | None = None,
    ) -> dict:
        from adhd_hub.models import PendingActionKind
        from adhd_hub.store import slugify as _slugify

        old = _slugify(slug)
        new = _slugify(new_slug)
        if not self.store.get_project(old):
            raise KeyError("not_found")
        if old != new and self.store.get_project(new):
            raise ValueError("conflict")
        action = self.store.create_pending_action(
            kind=PendingActionKind.rename_project,
            payload={"slug": old, "new_slug": new, "title": title},
            reason=reason,
            source_tool=source_tool,
        )
        return {
            "pending": True,
            "action": action.model_dump(mode="json"),
            "message": (f"Rename `{old}` → `{new}` needs confirmation in /ui. Not renamed yet."),
        }

    def list_pending_actions(self) -> list[dict]:
        return [a.model_dump(mode="json") for a in self.store.list_pending_actions()]

    def approve_pending_action(self, action_id: str, *, confirm_merge: bool = False) -> dict:
        from adhd_hub.models import PendingActionKind, PendingActionStatus

        action = self.store.get_pending_action(action_id)
        if not action:
            raise KeyError("not_found")
        if action.status != PendingActionStatus.pending:
            return {
                "already_resolved": True,
                "action": action.model_dump(mode="json"),
            }
        if action.kind == PendingActionKind.merge_threads:
            if confirm_merge is not True:
                raise ValueError("merge_confirmation_required: a human must review both threads")
            result = self.store.approve_thread_merge(action_id)
            event_ids = result.pop("_event_ids", [])
            if result.get("approved"):
                target = self.store.get_thread(result["result"]["target_thread_id"])
                # SQLite is authoritative; a failed local projection must not undo the merge.
                try:
                    self._sync_project_progress(target.project_slug, thread=target)
                    self.wiki.rebuild_index(
                        self.store.list_threads(status=ThreadStatus.open, limit=500)
                    )
                except OSError:
                    result["projection_warning"] = (
                        "Local wiki refresh failed; retry project refresh."
                    )
                for event_id in event_ids:
                    event = self.store.get_activity_event(event_id)
                    if event:
                        self.event_bus.publish(event)
            return result
        result: dict
        if action.kind == PendingActionKind.delete_project:
            result = self.delete_project(
                action.payload["slug"],
                delete_progress=bool(action.payload.get("delete_progress")),
                delete_remote=bool(action.payload.get("delete_remote")),
            )
        elif action.kind == PendingActionKind.rename_project:
            result = self.rename_project(
                action.payload["slug"],
                action.payload["new_slug"],
                title=action.payload.get("title"),
            )
        else:
            raise ValueError(f"unsupported_kind:{action.kind}")
        resolved = self.store.resolve_pending_action(action_id, PendingActionStatus.approved)
        return {
            "approved": True,
            "action": resolved.model_dump(mode="json") if resolved else None,
            "result": result,
        }

    def reject_pending_action(self, action_id: str) -> dict:
        from adhd_hub.models import PendingActionStatus

        action = self.store.get_pending_action(action_id)
        if not action:
            raise KeyError("not_found")
        if action.status != PendingActionStatus.pending:
            return {
                "already_resolved": True,
                "action": action.model_dump(mode="json"),
            }
        resolved = self.store.resolve_pending_action(action_id, PendingActionStatus.rejected)
        if resolved and resolved.status != PendingActionStatus.rejected:
            return {"already_resolved": True, "action": resolved.model_dump(mode="json")}
        return {
            "rejected": True,
            "action": resolved.model_dump(mode="json") if resolved else None,
        }

    def _refresh_forge_section(self, slug: str) -> None:
        self._forge._refresh_forge_section(slug)

    def list_projects(self, limit: int = 200, *, include_archived: bool = False) -> list[dict]:
        counts = self.store.thread_counts_by_project()
        last_touch = self.store.project_last_touch_by_slug()
        out = []
        for p in self.store.list_projects(limit=limit, include_archived=include_archived):
            data = p.model_dump(mode="json")
            c = counts.get(p.slug, {"open": 0, "blocked": 0, "done": 0, "dismissed": 0})
            data["counts"] = c
            data["archived"] = bool(p.archived_at)
            data["last_touch_at"] = last_touch.get(p.slug) or (
                p.updated_at.isoformat() if p.updated_at else None
            )
            out.append(data)
        # Include unclassified bucket if threads exist without registry row
        for slug, c in counts.items():
            if slug == "unclassified" or self.store.get_project(slug):
                continue
            if not any(x["slug"] == slug for x in out):
                out.append(
                    {
                        "slug": slug,
                        "title": slug.replace("-", " ").title(),
                        "description": None,
                        "repo_url": None,
                        "workspace_paths": [],
                        "tags": [],
                        "parent_slug": None,
                        "sort_order": 0,
                        "default_energy": "unknown",
                        "forge_owner": None,
                        "forge_repo": None,
                        "forge_wiki_path": None,
                        "forge_project_id": None,
                        "archived_at": None,
                        "archived": False,
                        "counts": c,
                        "last_touch_at": last_touch.get(slug),
                        "unregistered": True,
                    }
                )
        # Rail badges: parent open counts + latest touch include nested descendants.
        self._aggregate_project_counts(out, counts, last_touch)
        return out

    def suggest_project_organisation(self, *, limit: int = 50) -> dict:
        from adhd_hub.organiser import suggest_tags_for_project

        suggestions = []
        for project in self.store.list_projects(limit=limit, include_archived=False):
            threads = self.store.list_threads(
                status=ThreadStatus.open, project_slug=project.slug, limit=20
            )
            item = suggest_tags_for_project(project, threads)
            if item["suggested_tags"]:
                suggestions.append(item)
        return {"suggestions": suggestions, "auto_applied": False}

    def apply_project_organisation(self, payload) -> dict:
        from adhd_hub.models import MAX_PROJECT_TAGS, OrganiseApplyRequest, ProjectUpsert

        if not isinstance(payload, OrganiseApplyRequest):
            payload = OrganiseApplyRequest.model_validate(payload)
        applied = []
        skipped = []
        for item in payload.items:
            proj = self.store.get_project(item.slug)
            if not proj:
                skipped.append({"slug": item.slug, "reason": "not_found"})
                continue
            if proj.archived_at:
                skipped.append({"slug": item.slug, "reason": "archived"})
                continue
            # Merge confirmed tags with existing; never invent beyond the confirmed list.
            merged = list(dict.fromkeys([*(proj.tags or []), *item.tags]))
            if len(merged) > MAX_PROJECT_TAGS:
                skipped.append({"slug": item.slug, "reason": "tag_limit"})
                continue
            updated = self.upsert_project(
                ProjectUpsert(
                    slug=proj.slug,
                    title=proj.title,
                    description=proj.description,
                    tags=merged,
                    parent_slug=proj.parent_slug,
                    default_energy=proj.default_energy,
                    default_work_source=proj.default_work_source,
                    workspace_paths=list(proj.workspace_paths or []),
                    repo_url=proj.repo_url,
                    forge_owner=proj.forge_owner,
                    forge_repo=proj.forge_repo,
                    forge_wiki_path=proj.forge_wiki_path,
                    forge_project_id=proj.forge_project_id,
                    forge_connection_profile_id=proj.forge_connection_profile_id,
                )
            )
            applied.append({"slug": updated.slug, "tags": list(updated.tags or [])})
        return {"applied": applied, "skipped": skipped, "auto_applied": False}

    def archive_project(self, slug: str) -> dict:
        if slugify(slug) == "unclassified":
            raise ValueError("Inbox cannot be archived")
        proj = self.store.set_project_archived(slug, archived=True)
        data = proj.model_dump(mode="json")
        data["archived"] = True
        return data

    def restore_project(self, slug: str) -> dict:
        proj = self.store.set_project_archived(slug, archived=False)
        data = proj.model_dump(mode="json")
        data["archived"] = False
        return data

    def _resolve_slug_for_write(
        self,
        *,
        project_slug: str | None,
        workspace_path: str | None,
        summary_or_title: str | None = None,
    ) -> str:
        proj = self.resolve_project(
            workspace_path=workspace_path,
            project_slug=project_slug,
            create_if_missing=True,
            title=summary_or_title,
        )
        if proj:
            return proj.slug
        if project_slug:
            return slugify(project_slug)
        if workspace_path:
            return slugify(workspace_basename(workspace_path) or "untitled")
        return slugify(summary_or_title or "untitled")

    @staticmethod
    def _safe_notes_http_url(value: object) -> str | None:
        """Allowlist http(s) URLs for Notes HTML hrefs (innerHTML injection path)."""
        from urllib.parse import urlsplit

        if not isinstance(value, str):
            return None
        cleaned = value.strip()
        parsed = urlsplit(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return None
        if parsed.username or parsed.password:
            return None
        return cleaned

    @staticmethod
    def _notes_time_html(
        value: object,
        *,
        class_name: str = "",
        prefix: str = "",
    ) -> str:
        """Machine-readable <time datetime>; UI reformats text via formatWhen / currentTz."""
        from html import escape

        from adhd_hub.timeutil import to_iso_utc

        if value is None:
            return ""
        raw = to_iso_utc(value)  # type: ignore[arg-type]
        if not raw:
            if hasattr(value, "isoformat"):
                raw = value.isoformat()
            else:
                raw = str(value).strip()
        if not raw:
            return ""
        esc = escape(raw)
        cls = f' class="{escape(class_name)}"' if class_name else ""
        time_el = f'<time{cls} datetime="{esc}">{esc}</time>'
        if prefix:
            return f"<span>{escape(prefix)} {time_el}</span>"
        return time_el

    def thread_notes_context_html(self, thread: Thread) -> str:
        """ADHD-friendly Notes & context reader: overview, continuity, notes, siblings, wiki, forge activity."""
        from html import escape

        from adhd_hub.markdown import render_markdown

        parts: list[str] = []
        slug = thread.project_slug
        project = self.store.get_project(slug) if slug else None
        unfinished = self._unfinished_threads(slug) if slug else []
        pub = self.thread_public_dict(thread)

        # 1. Project overview (always visible)
        title = escape((project.title if project else None) or slug or "Project")
        slug_label = escape(slug or "—")
        active_n = len(unfinished)
        forge_link = ""
        issue_url = pub.get("forge_issue_url")
        issue_num = pub.get("forge_issue_number")
        safe_issue = self._safe_notes_http_url(issue_url)
        if safe_issue and issue_num is not None:
            forge_link = (
                f'<a class="notes-overview-link" href="{escape(safe_issue)}" '
                f'target="_blank" rel="noopener noreferrer">Issue #{escape(str(issue_num))}</a>'
            )
        else:
            safe_repo = self._safe_notes_http_url(project.repo_url if project else None)
            if safe_repo:
                forge_link = (
                    f'<a class="notes-overview-link" href="{escape(safe_repo)}" '
                    f'target="_blank" rel="noopener noreferrer">Repository</a>'
                )
        updated_html = self._notes_time_html(thread.updated_at, prefix="Updated")
        parts.append(
            '<section class="notes-overview" aria-label="Project overview">'
            f'<p class="notes-overview-title">{title}</p>'
            '<p class="notes-overview-meta">'
            f'<span class="notes-overview-slug"><code>{slug_label}</code></span>'
            f'<span>{active_n} active</span>'
            f"{updated_html}"
            f"{forge_link}"
            "</p></section>"
        )

        # 2. Where you left off, Goal, Focus, Next steps (always visible)
        parts.append(self._notes_continuity_card_html(thread))

        # 2b. Persisted AI summary card (replaceable; never rewrites notes)
        summary_html = self._notes_summary_card_html(thread.id)
        if summary_html:
            parts.append(summary_html)

        # 3. Thread notes — coalesce BEFORE open/closed; `open` only toggles <details>.
        notes: list[dict[str, str]] = []
        if slug:
            notes = self.store.list_progress_notes(slug, limit=40, thread_id=thread.id)
        feed_items = coalesce_notes_feed(notes)
        visible = feed_items[:NOTES_VISIBLE_ITEMS]
        older = feed_items[NOTES_VISIBLE_ITEMS:]
        note_parts = [self._notes_feed_item_html(item) for item in visible]
        if older:
            older_html = "".join(self._notes_feed_item_html(item) for item in older)
            older_count = sum(
                int(item.get("count") or 1) if item.get("kind") == "group" else 1
                for item in older
            )
            note_parts.append(
                '<details class="notes-show-older">'
                f"<summary>Show older ({older_count})</summary>"
                f'<div class="notes-show-older-body">{older_html}</div>'
                "</details>"
            )
        # Open/closed never skips coalescing; coalesce groups stay closed by default.
        open_notes = " open" if notes and default_open_thread_notes(notes) else ""
        notes_inner = (
            "".join(note_parts)
            if note_parts
            else '<p class="notes-empty-hint">No thread-scoped notes yet.</p>'
        )
        parts.append(
            f'<details class="notes-section-details notes-thread-notes"{open_notes}>'
            "<summary>Notes and history</summary>"
            f'<div class="notes-section-body">{notes_inner}</div>'
            "</details>"
        )

        # 4. Other active threads (closed by default)
        for sibling in unfinished:
            if sibling.id == thread.id:
                continue
            summary = escape(sibling.summary or "Untitled")
            status = escape(sibling.status.value)
            sid = escape(sibling.id)
            parts.append(
                f'<details class="notes-section-details notes-sibling-thread" data-thread-id="{sid}">'
                '<summary class="notes-sibling-summary">'
                f'<span class="notes-sibling-title">{summary}</span>'
                '<span class="notes-sibling-actions">'
                f'<span class="notes-status-chip">{status}</span>'
                f'<button type="button" class="notes-choose-btn" data-choose="{sid}">'
                "Choose this step</button>"
                "</span></summary>"
                f'<div class="notes-section-body">'
                f"{self._notes_continuity_card_html(sibling, compact=True)}"
                "</div></details>"
            )

        # 5. Full PROGRESS.md (closed by default; secondary)
        if slug:
            wiki = self.wiki.read_progress(slug) or ""
            if wiki.strip():
                wiki_html = render_markdown(wiki)
                parts.append(
                    '<details class="notes-section-details notes-wiki-details">'
                    "<summary>Full PROGRESS.md</summary>"
                    f'<div class="notes-section-body markdown-body">{wiki_html}</div>'
                    "</details>"
                )

        # 6. Forge activity (open when comments exist; fail soft)
        parts.append(self._notes_forge_activity_html(thread, pub))

        return "".join(parts)

    def _notes_change_chips_html(self, chips: list[str]) -> str:
        from html import escape

        if not chips:
            return ""
        inner = "".join(
            f'<span class="notes-change-chip">{escape(chip)}</span>' for chip in chips
        )
        return f'<div class="notes-change-chips" aria-label="Changed fields">{inner}</div>'

    def _notes_entry_html(self, note: dict, *, milestone: bool | None = None) -> str:
        from html import escape

        from adhd_hub.markdown import render_markdown

        content = note.get("content") or ""
        is_ms = is_milestone_note(content) if milestone is None else milestone
        stamp = self._notes_time_html(
            note.get("created_at"), class_name="notes-entry-meta"
        )
        chips = milestone_field_chips(content) if is_ms else []
        chips_html = self._notes_change_chips_html(chips)
        cls = "notes-entry notes-entry-milestone" if is_ms else "notes-entry notes-entry-human"
        if is_ms:
            # Always muted one-line summary — never full ritual markdown as body.
            # (Chip-less "Thread upserted from …" used to render as a flat human-looking wall.)
            core = structural_core(content) or content.strip()
            if len(core) > 160:
                core = core[:157] + "…"
            body = (
                f'<p class="notes-milestone-summary">{escape(core)}</p>'
                if core
                else ""
            )
        else:
            body = f'<div class="markdown-body">{render_markdown(content)}</div>'
        return (
            f'<article class="{cls}">'
            f"{stamp}"
            f"{chips_html}"
            f"{body}"
            "</article>"
        )

    def _notes_feed_item_html(self, item: dict) -> str:
        from html import escape

        if item.get("kind") == "group":
            notes = item.get("notes") or []
            summary = escape(group_summary_label(item))
            chips_html = self._notes_change_chips_html(list(item.get("chips") or []))
            body = "".join(
                self._notes_entry_html(n, milestone=True) for n in notes
            )
            return (
                '<details class="notes-coalesce">'
                f"<summary><span class=\"notes-coalesce-label\">{summary}</span>"
                f"{chips_html}</summary>"
                f'<div class="notes-coalesce-body">{body}</div>'
                "</details>"
            )
        note = item.get("note") or {}
        return self._notes_entry_html(note, milestone=bool(item.get("milestone")))

    def _notes_continuity_card_html(
        self,
        thread: Thread,
        *,
        compact: bool = False,
    ) -> str:
        from html import escape

        from adhd_hub.markdown import render_markdown

        blocks: list[str] = []
        # The reader header already names the step and its status, so the card
        # leads with where you left off instead of repeating the title.

        def field(label: str, html: str, cls: str = "") -> str:
            extra = f" {cls}" if cls else ""
            return (
                f'<div class="notes-continuity-field{extra}">'
                f'<p class="notes-continuity-label">{escape(label)}</p>'
                f'<div class="notes-continuity-value">{html}</div>'
                f"</div>"
            )

        if thread.resume_step:
            # Allow light markdown in resume for emphasis; still sanitized.
            resume_html = render_markdown(thread.resume_step)
            blocks.append(field("Where you left off", resume_html, "notes-continuity-resume"))
        if thread.goal:
            blocks.append(field("Goal", f"<p>{escape(thread.goal)}</p>"))
        if thread.focus:
            blocks.append(field("Focus", f"<p>{escape(thread.focus)}</p>"))
        if thread.next_steps:
            items = "".join(f"<li>{escape(step)}</li>" for step in thread.next_steps[:3])
            blocks.append(field("Next steps", f"<ol>{items}</ol>"))
        if thread.blocked_reason:
            blocks.append(field("Blocked", f"<p>{escape(thread.blocked_reason)}</p>"))
        if not any(
            [
                thread.goal,
                thread.focus,
                thread.next_steps,
                thread.blocked_reason,
                thread.resume_step,
            ]
        ):
            if compact:
                blocks.append(
                    '<p class="notes-empty-hint">'
                    "No Goal / Focus / Next / Resume stored yet. "
                    "Older forge imports often only had a title — "
                    "Choose this step, then set Focus / Resume on Now "
                    "(or Refresh from source if the issue is linked)."
                    "</p>"
                )
            else:
                blocks.append(
                    '<p class="notes-empty-hint">'
                    "No Goal / Focus / Next / Resume on this thread yet. "
                    "Use Pause and leave a note on Now, or checkpoint from "
                    "your agent, to add them."
                    "</p>"
                )
        cls = "notes-continuity-card"
        if compact:
            cls += " notes-continuity-compact"
        return f'<section class="{cls}">{"".join(blocks)}</section>'

    def _notes_forge_activity_html(self, thread: Thread, pub: dict | None = None) -> str:
        from html import escape

        from adhd_hub.markdown import render_markdown

        pub = pub or self.thread_public_dict(thread)
        number = pub.get("forge_issue_number")
        if number is None:
            return (
                '<details class="notes-section-details notes-forge-activity">'
                "<summary>Forge activity</summary>"
                '<div class="notes-section-body">'
                '<p class="notes-empty-hint">No linked forge issue.</p>'
                "</div></details>"
            )

        activity = self._forge_activity_for_notes(thread, issue_number=int(number))
        comments = [row for row in activity.get("items", []) if row.get("kind") == "comment"]
        timeline = [row for row in activity.get("items", []) if row.get("kind") == "timeline"]
        open_attr = " open" if comments else ""
        body_parts: list[str] = []

        if activity.get("error"):
            body_parts.append(
                '<p class="notes-empty-hint">Activity unavailable — Hub sections above are still current.</p>'
            )
        if timeline:
            chips = []
            for ev in timeline[:8]:
                label = escape((ev.get("body") or ev.get("event") or "event").strip())
                time_html = self._notes_time_html(ev.get("created_at"))
                chips.append(
                    f'<li class="notes-activity-chip"><span>{label}</span>{time_html}</li>'
                )
            body_parts.append(
                '<ul class="notes-activity-timeline" aria-label="Issue timeline">'
                + "".join(chips)
                + "</ul>"
            )
        if comments:
            for row in comments:
                author = escape(row.get("author") or "comment")
                body = render_markdown(row.get("body") or "")
                time_html = self._notes_time_html(row.get("created_at"))
                body_parts.append(
                    '<article class="notes-activity-comment">'
                    f'<div class="markdown-body">{body}</div>'
                    f'<p class="notes-activity-meta"><span>{author}</span>{time_html}</p>'
                    "</article>"
                )
        elif not activity.get("error"):
            body_parts.append(
                '<p class="notes-empty-hint">No comments on the linked issue yet.</p>'
            )

        return (
            f'<details class="notes-section-details notes-forge-activity"{open_attr}>'
            "<summary>Forge activity</summary>"
            f'<div class="notes-section-body">{"".join(body_parts)}</div>'
            "</details>"
        )

    def _forge_activity_for_notes(
        self, thread: Thread, *, issue_number: int, ttl_seconds: int = 90
    ) -> dict:
        """Refresh-on-open forge comments/timeline with short TTL; never raises."""
        from datetime import datetime, timedelta

        cached = self.store.list_forge_activity(thread.id, limit=60)
        fetched_at = self.store.forge_activity_fetched_at(thread.id)
        fresh = False
        if fetched_at:
            try:
                stamp = datetime.fromisoformat(fetched_at)
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=UTC)
                fresh = datetime.now(UTC) - stamp < timedelta(seconds=ttl_seconds)
            except ValueError:
                fresh = False
        if fetched_at and fresh:
            return {"items": cached, "cached": True}

        try:
            cfg = self.forge_config(thread.project_slug)
            board = self._forge._board(cfg)
            owner = thread.external_owner
            repo = thread.external_repo
            comments = board.list_issue_comments(
                issue_number, owner=owner, repo=repo, limit=40
            )
            timeline = board.list_issue_timeline(
                issue_number, owner=owner, repo=repo, limit=12
            )
            items = [*comments, *timeline]
            self.store.replace_forge_activity(thread.id, items)
            return {"items": self.store.list_forge_activity(thread.id, limit=60), "cached": False}
        except Exception as exc:  # noqa: BLE001 — display-only path must fail soft
            log.warning("forge activity refresh failed for %s: %s", thread.id, exc)
            if cached:
                return {"items": cached, "cached": True, "error": str(exc)}
            return {"items": [], "error": str(exc)}

    def thread_public_dict(self, thread: Thread) -> dict:
        from adhd_hub.timeutil import latest_iso, normalize_public_timestamps

        data = normalize_public_timestamps(thread.model_dump(mode="json"))
        # My Work: Hub batch-import stamps are often identical across cards. When
        # Updated == Imported (same batch bump), prefer the forge issue wall-clock.
        hub = data.get("updated_at") or ""
        forge = data.get("external_updated_at") or ""
        imported = data.get("source_imported_at") or ""
        if forge and hub and imported and hub == imported:
            data["display_updated_at"] = forge
        else:
            data["display_updated_at"] = latest_iso(hub, forge) or hub
        data["display_source_at"] = forge or imported
        project = (
            self.store.get_project(thread.project_slug) if thread.project_slug else None
        )
        source = resolve_work_source(project, thread)
        data["work_source"] = source.value
        data["authority"] = authority_for(source).value
        number = thread.external_issue_number
        raw = self.store.get_meta(f"forge_issue:{thread.id}")
        if number is None and raw and str(raw).isdigit():
            number = int(raw)
        cfg = self.forge_config(thread.project_slug)
        if number is not None:
            data["forge_issue_number"] = number
            if (
                thread.external_provider
                and thread.external_host
                and thread.external_owner
                and thread.external_repo
            ):
                scheme_host = (
                    "https://github.com"
                    if thread.external_provider == WorkSource.github
                    else f"https://{thread.external_host}"
                )
                data["forge_issue_url"] = (
                    f"{scheme_host}/{thread.external_owner}/"
                    f"{thread.external_repo}/issues/{number}"
                )
            else:
                data["forge_issue_url"] = cfg.issue_web_url(number)
        scan_progress_snippet = None
        if thread.project_slug:
            # Prefer a usable scan/Progress candidate over the newest rows:
            # status audits / URL-only notes often sit on top of an older human line.
            # progress_snippet must use the same eligible note (copy-agent Progress / UI),
            # not notes[0] unconditionally.
            notes = self.store.list_progress_notes(
                thread.project_slug, limit=40, thread_id=thread.id
            )
            if notes:
                from adhd_hub.clarity import scrub_scan_text

                # Never feed status-history / milestone audits into scan_line or
                # progress_snippet. Also skip content that scrub_scan_text would
                # empty (e.g. URL-only).
                for note in notes:
                    content = (note.get("content") or "")[:800]
                    if (
                        content
                        and not is_boilerplate_progress_snippet(content)
                        and scrub_scan_text(content)
                    ):
                        scan_progress_snippet = content
                        break
                if scan_progress_snippet:
                    data["progress_snippet"] = scan_progress_snippet
            # No project-wide wiki/PROGRESS.md fallback: milestone rows mix other
            # threads and would leak into copy-agent Progress. Keep thread-scoped.
        from adhd_hub.ai_client import ai_configured, scan_line_input_hash
        from adhd_hub.clarity import SCAN_LINE_SOURCE_AI, attach_scan_line

        fp = scan_line_input_hash(thread)
        cached = self._read_scan_cache(thread.id) if ai_configured(self.settings) else None
        attach_scan_line(
            data,
            thread,
            progress_snippet=scan_progress_snippet,
            cached_line=(cached or {}).get("scan_line"),
            cached_source=(cached or {}).get("source"),
            cached_fingerprint=self._scan_cache_hash(cached),
            fingerprint=fp,
        )
        data["scan_line_input_hash"] = fp
        cached_hash = self._scan_cache_hash(cached)
        data["scan_line_cached_hash"] = cached_hash
        data["needs_triage"] = self._thread_needs_triage(thread)
        auto_review = bool(
            getattr(self, "_ai_config", None)
            and self._ai_config.is_active()
            and self._ai_config.auto_review_scan_lines
        )
        needs_ai = bool(
            auto_review
            and (
                not cached
                or cached_hash != fp
                or (cached or {}).get("source") != SCAN_LINE_SOURCE_AI
                or not (cached or {}).get("scan_line")
            )
        )
        data["scan_line_needs_ai"] = needs_ai
        from adhd_hub.thread_state import completion_readiness

        data["completion"] = completion_readiness(thread)
        from adhd_hub.return_cue import thread_return_cue

        # Advisory coaching only — never gates pause / save / completion.
        data["return_cue"] = thread_return_cue(thread)
        return data

    @staticmethod
    def _scan_cache_hash(cached: dict | None) -> str | None:
        if not cached:
            return None
        for key in ("input_hash", "scan_line_input_hash", "fingerprint"):
            value = cached.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    def _scan_cache_key(self, thread_id: str) -> str:
        return f"scan_line_cache:{thread_id}"

    def _read_scan_cache(self, thread_id: str) -> dict | None:
        import json

        raw = self.store.get_meta(self._scan_cache_key(thread_id))
        if not raw:
            return None
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def _write_scan_cache(
        self, thread_id: str, *, fingerprint: str, scan_line: str, source: str
    ) -> None:
        # ``fingerprint`` kept for older readers; ``input_hash`` is the canonical key.
        self.store.set_meta(
            self._scan_cache_key(thread_id),
            {
                "fingerprint": fingerprint,
                "input_hash": fingerprint,
                "scan_line": scan_line,
                "source": source,
            },
        )

    def refresh_scan_line_ai(
        self, thread: Thread, *, force: bool = False, require_auto_toggle: bool = False
    ) -> None:
        """Best-effort AI rewrite when configured; stores cache for later reads.

        Automatic save/progress callers pass ``require_auto_toggle=True`` so the
        opt-in Settings toggle gates provider calls. Direct callers (tests,
        ensure helpers) omit that and still hash-skip unless ``force=True``.
        """
        from adhd_hub.ai_client import ai_configured, generate_ai_scan_line, scan_line_input_hash
        from adhd_hub.clarity import SCAN_LINE_SOURCE_AI

        if not ai_configured(self.settings):
            return
        if require_auto_toggle and not self._ai_config.auto_review_scan_lines:
            return
        fp = scan_line_input_hash(thread)
        cached = self._read_scan_cache(thread.id)
        if (
            not force
            and cached
            and self._scan_cache_hash(cached) == fp
            and cached.get("source") == SCAN_LINE_SOURCE_AI
            and cached.get("scan_line")
        ):
            return
        raw = generate_ai_scan_line(self.settings, thread)
        result = self._coerce_ai_scan_result(raw)
        if result.text:
            self._write_scan_cache(
                thread.id,
                fingerprint=fp,
                scan_line=result.text,
                source=SCAN_LINE_SOURCE_AI,
            )

    @staticmethod
    def _coerce_ai_scan_result(raw: object):
        """Accept AiScanLineResult or legacy str/None from tests/monkeypatches."""
        from adhd_hub.ai_client import AiScanLineResult

        if isinstance(raw, AiScanLineResult):
            return raw
        if isinstance(raw, str) and raw.strip():
            return AiScanLineResult(text=raw)
        return AiScanLineResult(
            fail_hint="AI unavailable — showing the heuristic line."
        )

    def rewrite_scan_line(self, thread_id: str, *, force: bool = True) -> dict:
        """Manual or ensure AI rewrite for the UI. Falls back to heuristic on failure/off."""
        from adhd_hub.ai_client import ai_configured, generate_ai_scan_line, scan_line_input_hash
        from adhd_hub.clarity import SCAN_LINE_SOURCE_AI

        thread = self.store.get_thread(thread_id)
        if not thread:
            raise KeyError(thread_id)
        if not ai_configured(self.settings):
            pub = self.thread_public_dict(thread)
            return {
                "ok": True,
                "ai_attempted": False,
                "skipped": False,
                "message": "AI scan-lines are off — showing the heuristic line.",
                "thread": pub,
            }
        fp = scan_line_input_hash(thread)
        if not force:
            cached = self._read_scan_cache(thread.id)
            if (
                cached
                and self._scan_cache_hash(cached) == fp
                and cached.get("source") == SCAN_LINE_SOURCE_AI
                and cached.get("scan_line")
            ):
                pub = self.thread_public_dict(thread)
                return {
                    "ok": True,
                    "ai_attempted": False,
                    "skipped": True,
                    "message": "Scan line already matches current content.",
                    "thread": pub,
                }
            # Soft ensure respects the auto-review toggle (opportunistic UI).
            if not self._ai_config.auto_review_scan_lines:
                pub = self.thread_public_dict(thread)
                return {
                    "ok": True,
                    "ai_attempted": False,
                    "skipped": True,
                    "message": "Auto review scan lines is off.",
                    "thread": pub,
                }
        raw = generate_ai_scan_line(self.settings, thread)
        result = self._coerce_ai_scan_result(raw)
        if result.text:
            self._write_scan_cache(
                thread.id,
                fingerprint=fp,
                scan_line=result.text,
                source=SCAN_LINE_SOURCE_AI,
            )
            pub = self.thread_public_dict(thread)
            return {
                "ok": True,
                "ai_attempted": True,
                "skipped": False,
                "message": "AI scan line updated.",
                "thread": pub,
            }
        # Failure: drop stale AI cache so the heuristic line is visible.
        self.store.delete_meta(self._scan_cache_key(thread.id))
        pub = self.thread_public_dict(thread)
        return {
            "ok": True,
            "ai_attempted": True,
            "skipped": False,
            "message": result.fail_hint
            or "AI unavailable — showing the heuristic line.",
            "thread": pub,
        }

    def rewrite_project_scan_lines(
        self,
        project_slug: str,
        *,
        delay_seconds: float = 0.25,
        limit: int = 100,
    ) -> dict:
        """Rewrite scan lines for every open thread in a project.

        Reuses :meth:`rewrite_scan_line` (quality gates, heuristic fallback, prompt
        caps). When AI is off, explains and no-ops without calling the provider.
        Gentle delay between AI calls to ease rate limits. Concurrent rewrites for
        the same project — or overlapping parent/child scopes — raise
        :class:`ProjectRewriteInProgress`.

        Organising (parent) projects include open threads from nested descendants
        so rewrite-all matches the My work scope for that selection. ``limit`` is
        the page size when loading open threads; every scoped open thread is
        processed before completion.
        """
        import time

        from adhd_hub.ai_client import ai_configured
        from adhd_hub.clarity import SCAN_LINE_SOURCE_AI
        from adhd_hub.store import slugify as _slugify

        safe = _slugify(project_slug)
        if not safe:
            raise ValueError("invalid project slug")
        scope = self.project_thread_scope(safe) or [safe]
        with self._rewrite_project_lock:
            # Reserve the full scope so a parent rewrite blocks child rewrites
            # (and vice versa) that would otherwise process the same threads.
            if any(s in self._rewrite_project_in_flight for s in scope):
                raise ProjectRewriteInProgress(
                    "A rewrite is already running for this project."
                )
            for s in scope:
                self._rewrite_project_in_flight.add(s)
        try:
            page_size = max(1, int(limit))
            threads: list = []
            # Keyset by id so concurrent pause/touch (updated_at) cannot shift
            # OFFSET pages and skip open threads mid-collection.
            after_id: str | None = None
            while True:
                page = self.store.list_threads(
                    status=ThreadStatus.open,
                    project_slugs=scope,
                    limit=page_size,
                    order_by_id=True,
                    after_id=after_id,
                )
                if not page:
                    break
                threads.extend(page)
                if len(page) < page_size:
                    break
                after_id = page[-1].id
            total = len(threads)
            if not ai_configured(self.settings):
                return {
                    "ok": True,
                    "ai_attempted": False,
                    "project_slug": safe,
                    "total": total,
                    "completed": 0,
                    "ai_ok": 0,
                    "fallback": 0,
                    "failed": 0,
                    "message": (
                        "AI scan-lines are off — enable them in Settings → AI helpers "
                        "to rewrite with AI. Open threads still show heuristic lines."
                    ),
                    "threads": [self.thread_public_dict(t) for t in threads],
                    "errors": [],
                }
            if total == 0:
                return {
                    "ok": True,
                    "ai_attempted": True,
                    "project_slug": safe,
                    "total": 0,
                    "completed": 0,
                    "ai_ok": 0,
                    "fallback": 0,
                    "failed": 0,
                    "message": "No open threads in this project.",
                    "threads": [],
                    "errors": [],
                }

            pause = max(0.0, float(delay_seconds))
            updated: list[dict] = []
            errors: list[dict] = []
            ai_ok = 0
            fallback = 0
            for index, thread in enumerate(threads):
                if index > 0 and pause:
                    time.sleep(pause)
                try:
                    out = self.rewrite_scan_line(thread.id)
                except Exception as exc:  # noqa: BLE001 — surface partial failure calmly
                    errors.append({"thread_id": thread.id, "error": str(exc)[:200]})
                    updated.append(self.thread_public_dict(thread))
                    continue
                pub = out.get("thread") or self.thread_public_dict(thread)
                updated.append(pub)
                if pub.get("scan_line_source") == SCAN_LINE_SOURCE_AI:
                    ai_ok += 1
                else:
                    fallback += 1

            completed = ai_ok + fallback
            failed = len(errors)
            if failed and completed:
                message = (
                    f"Rewrote {ai_ok} with AI ({fallback} heuristic fallback); "
                    f"{failed} could not be updated."
                )
            elif failed and not completed:
                message = f"Could not rewrite scan lines ({failed} failed)."
            elif fallback and ai_ok:
                message = (
                    f"Rewrote {ai_ok} with AI; {fallback} used the heuristic line."
                )
            elif fallback and not ai_ok:
                message = (
                    f"AI unavailable for {fallback} "
                    f"{'thread' if fallback == 1 else 'threads'} — showing heuristic lines."
                )
            else:
                message = (
                    f"Rewrote {ai_ok} scan "
                    f"{'line' if ai_ok == 1 else 'lines'}."
                )

            return {
                "ok": failed == 0,
                "ai_attempted": True,
                "project_slug": safe,
                "total": total,
                "completed": completed,
                "ai_ok": ai_ok,
                "fallback": fallback,
                "failed": failed,
                "message": message,
                "threads": updated,
                "errors": errors,
            }
        finally:
            with self._rewrite_project_lock:
                for s in scope:
                    self._rewrite_project_in_flight.discard(s)

    def _notes_summary_cache_key(self, thread_id: str) -> str:
        from adhd_hub.notes_summary import notes_summary_cache_key

        return notes_summary_cache_key(thread_id)

    def _read_notes_summary(self, thread_id: str):
        import json

        from adhd_hub.notes_summary import parse_notes_summary_payload

        raw = self.store.get_meta(self._notes_summary_cache_key(thread_id))
        if not raw:
            return None
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            return None
        return parse_notes_summary_payload(data)

    def _write_notes_summary(self, thread_id: str, card) -> None:
        self.store.set_meta(
            self._notes_summary_cache_key(thread_id),
            card.to_store_dict(),
        )

    def _notes_summary_card_html(self, thread_id: str) -> str:
        from adhd_hub.notes_summary import notes_summary_card_html

        card = self._read_notes_summary(thread_id)
        if not card:
            return ""
        return notes_summary_card_html(card)

    def summarise_notes(self, thread_id: str, *, force: bool = True) -> dict:
        """AI Notes summarise for the reader. Never rewrites progress notes.

        ``force=True`` (manual Summarise) always calls the provider when AI is on.
        ``force=False`` (auto ensure) skips when a saved card's ``input_hash`` matches.

        Concurrent ensure/force calls for the same thread serialize on a per-thread
        in-flight guard so only one provider generation runs at a time; waiters
        recheck the saved hash (ensure) or proceed (force) after the holder finishes.
        """
        from adhd_hub.ai_client import (
            ai_configured,
            generate_notes_summary,
            notes_summary_input_hash,
        )
        from adhd_hub.notes_summary import NotesSummaryCard

        thread = self.store.get_thread(thread_id)
        if not thread:
            raise KeyError(thread_id)

        existing = self._read_notes_summary(thread.id)
        pub = self.thread_public_dict(thread)
        progress_html = self.thread_notes_context_html(thread)

        note_contents: list[str] = []
        slug = thread.project_slug
        if slug:
            notes = self.store.list_progress_notes(slug, limit=40, thread_id=thread.id)
            note_contents = [n.get("content") or "" for n in notes]
        current_hash = notes_summary_input_hash(thread, note_contents=note_contents)

        def _response(
            *,
            ai_attempted: bool,
            skipped: bool,
            settings_hint: bool,
            message: str,
            summary_card,
            html: str | None = None,
            fresh: bool | None = None,
        ) -> dict:
            card = summary_card
            notes_fresh = (
                fresh
                if fresh is not None
                else bool(
                    card and card.input_hash and card.input_hash == current_hash
                )
            )
            return {
                "ok": True,
                "ai_attempted": ai_attempted,
                "skipped": skipped,
                "settings_hint": settings_hint,
                "notes_summary_input_hash": current_hash,
                "notes_summary_fresh": notes_fresh,
                "message": message,
                "summary": card.to_store_dict() if card else None,
                "progress_html": html if html is not None else progress_html,
                "thread": pub,
            }

        if not ai_configured(self.settings):
            return _response(
                ai_attempted=False,
                skipped=False,
                settings_hint=True,
                message=(
                    "AI is off — enable it in Settings → AI helpers "
                    "to summarise notes."
                ),
                summary_card=existing,
                fresh=bool(
                    existing and existing.input_hash and existing.input_hash == current_hash
                ),
            )

        if not force:
            if not self._ai_config.auto_summarise_notes:
                return _response(
                    ai_attempted=False,
                    skipped=True,
                    settings_hint=False,
                    message="Auto summarise notes is off.",
                    summary_card=existing,
                    fresh=bool(
                        existing
                        and existing.input_hash
                        and existing.input_hash == current_hash
                    ),
                )
            if (
                existing
                and existing.has_content()
                and existing.input_hash
                and existing.input_hash == current_hash
            ):
                return _response(
                    ai_attempted=False,
                    skipped=True,
                    settings_hint=False,
                    message="Summary already matches current notes.",
                    summary_card=existing,
                    fresh=True,
                )

        # Serialize provider generation per thread; waiters recheck hash when ensure.
        with self._notes_summary_cv:
            while thread.id in self._notes_summary_in_flight:
                self._notes_summary_cv.wait()
            if not force:
                existing = self._read_notes_summary(thread.id)
                if (
                    existing
                    and existing.has_content()
                    and existing.input_hash
                    and existing.input_hash == current_hash
                ):
                    return _response(
                        ai_attempted=False,
                        skipped=True,
                        settings_hint=False,
                        message="Summary already matches current notes.",
                        summary_card=existing,
                        fresh=True,
                        html=self.thread_notes_context_html(thread),
                    )
            self._notes_summary_in_flight.add(thread.id)

        try:
            result = generate_notes_summary(
                self.settings, thread, note_contents=note_contents
            )
            if result.card is not None:
                card = NotesSummaryCard(
                    done=result.card.done,
                    plan_focus=result.card.plan_focus,
                    next_steps=list(result.card.next_steps),
                    blocked=result.card.blocked,
                    resume=result.card.resume,
                    source=result.card.source,
                    updated_at=result.card.updated_at,
                    input_hash=current_hash,
                )
                self._write_notes_summary(thread.id, card)
                return _response(
                    ai_attempted=True,
                    skipped=False,
                    settings_hint=False,
                    message="AI summary updated.",
                    summary_card=card,
                    fresh=True,
                    html=self.thread_notes_context_html(thread),
                )

            # Failure: keep any prior card; never invent content or rewrite notes.
            existing = self._read_notes_summary(thread.id)
            return _response(
                ai_attempted=True,
                skipped=False,
                settings_hint=False,
                message=result.fail_hint or "AI unavailable — notes unchanged.",
                summary_card=existing,
                fresh=bool(
                    existing and existing.input_hash and existing.input_hash == current_hash
                ),
            )
        finally:
            with self._notes_summary_cv:
                self._notes_summary_in_flight.discard(thread.id)
                self._notes_summary_cv.notify_all()

    def notes_summary_status(self, thread: Thread) -> dict:
        """Hash / freshness metadata for Notes open (no provider call)."""
        from adhd_hub.ai_client import notes_summary_input_hash

        note_contents: list[str] = []
        slug = thread.project_slug
        if slug:
            notes = self.store.list_progress_notes(slug, limit=40, thread_id=thread.id)
            note_contents = [n.get("content") or "" for n in notes]
        current_hash = notes_summary_input_hash(thread, note_contents=note_contents)
        existing = self._read_notes_summary(thread.id)
        fresh = bool(
            existing
            and existing.has_content()
            and existing.input_hash
            and existing.input_hash == current_hash
        )
        auto = bool(
            self._ai_config.is_active() and self._ai_config.auto_summarise_notes
        )
        return {
            "notes_summary_input_hash": current_hash,
            "notes_summary_cached_hash": existing.input_hash if existing else None,
            "notes_summary_fresh": fresh,
            "notes_summary_needs_ai": bool(auto and not fresh),
            # Never use key "summary" — GET /threads/{id} merges this onto the
            # thread dict and would clobber Thread.summary (string → object/null).
            "notes_summary": existing.to_store_dict() if existing else None,
        }

    def _enrich_compact_thread(self, thread: Thread) -> dict:
        data = compact_thread_dict(thread)
        project = (
            self.store.get_project(thread.project_slug) if thread.project_slug else None
        )
        source = resolve_work_source(project, thread)
        data["work_source"] = source.value
        data["authority"] = authority_for(source).value
        data["external_provider"] = (
            thread.external_provider.value if thread.external_provider else None
        )
        data["external_host"] = thread.external_host
        data["external_owner"] = thread.external_owner
        data["external_repo"] = thread.external_repo
        number = thread.external_issue_number
        if number is None:
            raw = self.store.get_meta(f"forge_issue:{thread.id}")
            if raw and str(raw).isdigit():
                number = int(raw)
        data["external_issue_number"] = number
        data["external_issue_state"] = (
            thread.external_issue_state.value if thread.external_issue_state else None
        )
        return data

    def _unfinished_threads(self, slug: str, *, limit: int = 50) -> list[Thread]:
        return [
            t
            for t in self.store.list_threads(status=None, project_slug=slug, limit=limit)
            if t.status in (ThreadStatus.open, ThreadStatus.blocked)
        ]

    def _milestone_rows(self, slug: str, *, limit: int = 20) -> list[dict[str, str]]:
        notes = self.store.list_progress_notes(slug, limit=limit)
        threads = {
            t.id: t
            for t in self.store.list_threads(status=None, project_slug=slug, limit=200)
        }
        rows: list[dict[str, str]] = []
        for note in notes:
            tid = note.get("thread_id") or ""
            title = threads[tid].summary if tid and tid in threads else (tid or "project")
            rows.append(
                {
                    "created_at": note["created_at"],
                    "content": note["content"],
                    "thread_id": tid,
                    "thread_title": title,
                }
            )
        return rows

    def _project_title(self, slug: str, fallback: str | None = None) -> str:
        proj = self.store.get_project(slug)
        if proj:
            return proj.title
        return fallback or slug

    def _sync_project_progress(
        self,
        slug: str,
        *,
        title: str | None = None,
        history_note: str | None = None,
        thread: Thread | None = None,
    ) -> str:
        """Rewrite PROGRESS.md from active thread state (+ optional history note)."""
        active = self._unfinished_threads(slug)
        milestones = self._milestone_rows(slug)
        heading = self._project_title(slug, title)
        if history_note and history_note.strip():
            path = self.wiki.upsert_progress(
                slug,
                history_note,
                title=heading,
                thread=thread,
                active_threads=active,
                milestones=milestones,
            )
        else:
            path = self.wiki.sync_progress(
                slug,
                title=heading,
                active_threads=active,
                milestones=milestones,
            )
        return str(path)

    def list_threads_public(
        self,
        *,
        status: ThreadStatus | None = ThreadStatus.open,
        energy: EnergyLevel | None = None,
        project_slug: str | None = None,
        limit: int = 100,
        stale: bool = False,
    ) -> list[dict]:
        scope = self.project_thread_scope(project_slug)
        if stale:
            threads = self.list_stale_threads()
            if scope is not None:
                allowed = set(scope)
                threads = [t for t in threads if t.project_slug in allowed]
        elif status is None:
            threads = self.store.list_threads(
                status=None, energy=energy, project_slugs=scope, limit=limit
            )
        else:
            threads = self.store.list_threads(
                status=status, energy=energy, project_slugs=scope, limit=limit
            )
        return [self.thread_public_dict(t) for t in threads]

    def activity_insights(self) -> dict:
        """Ledger-backed period totals for Progress (Slice A / #72)."""
        from adhd_hub.insights import INSIGHT_EVENT_TYPES, aggregate_insight_rows
        from adhd_hub.store import utcnow
        from adhd_hub.timeutil import resolve_zone

        timezone = self.prefs().timezone
        zone = resolve_zone(timezone)
        now = utcnow().astimezone(zone)
        # Cover the completion calendar as well as the shorter period totals.
        start = (now - timedelta(weeks=12)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        rows = self.store.list_insight_event_rows(
            since_iso=start.astimezone(UTC).isoformat(),
            event_types=sorted(INSIGHT_EVENT_TYPES),
        )
        return aggregate_insight_rows(
            rows,
            timezone=timezone,
            chart_days=14,
            as_of=now.date(),
        )

    def overview(self) -> dict:
        open_threads = self.list_open_threads(limit=500)
        stale = self.list_stale_threads()
        blocked = self.store.list_threads(status=ThreadStatus.blocked, limit=100)
        timezone = self.prefs().timezone
        stats = self.store.done_counts(timezone=timezone)
        insights = self.activity_insights()
        from adhd_hub.rewards import reward_summary
        return {
            "open": len(open_threads),
            "stale": len(stale),
            "done": stats["done_total"],
            "rewards": reward_summary(stats["done_total"]),
            "next_up": (
                self.thread_public_dict(pick)
                if (pick := self.pick_next_up(threads=open_threads))
                else None
            ),
            "blocked": len(blocked),
            "stale_days": self.settings.stale_days,
            "done_today": stats["done_today"],
            "done_week": stats["done_week"],
            "day_streak": stats["day_streak"],
            "added_vs_finished": insights["added_vs_finished"],
            "insights": insights,
            "projects": self.list_projects(),
            "timezone": self.prefs().timezone,
            "clock_off": self.clock_off_state().model_dump(mode="json"),
            "pending_actions": self.list_pending_actions(),
            "due_reminders": [
                r.model_dump(mode="json") for r in self.store.due_reminders()[:20]
            ],
            "reminders": [
                r.model_dump(mode="json")
                for r in self.store.list_reminders(include_handled=False)[:30]
            ],
            "triage_candidates": [
                self.thread_public_dict(t)
                for t in stale[: max(1, int(self.settings.digest_max_nudge))]
            ],
        }

    def agent_overview(self) -> dict:
        """Compact overview for MCP agents (no rewards chart payload)."""
        full = self.overview()
        next_up = full.get("next_up")
        return {
            "open": full["open"],
            "stale": full["stale"],
            "blocked": full["blocked"],
            "done_today": full["done_today"],
            "projects": len(full.get("projects") or []),
            "pending_actions": len(full.get("pending_actions") or []),
            "timezone": full.get("timezone"),
            "clock_off": full["clock_off"],
            "next_up": (
                {
                    "id": next_up.get("id"),
                    "summary": next_up.get("summary"),
                    "project_slug": next_up.get("project_slug"),
                    "resume_step": next_up.get("resume_step"),
                    "return_cue": next_up.get("return_cue"),
                    "paused_at": next_up.get("paused_at"),
                }
                if isinstance(next_up, dict)
                else None
            ),
            "due_reminders": [
                r.model_dump(mode="json") for r in self.store.due_reminders()[:10]
            ],
            "triage_candidates": [
                {
                    "id": t.get("id"),
                    "summary": t.get("summary"),
                    "project_slug": t.get("project_slug"),
                    "resume_step": t.get("resume_step"),
                    "return_cue": t.get("return_cue"),
                    "needs_triage": t.get("needs_triage"),
                }
                for t in (full.get("triage_candidates") or [])[:5]
                if isinstance(t, dict)
            ],
        }

    def register_workspace(
        self,
        workspace_path: str,
        *,
        title: str | None = None,
        create_open_thread: bool = True,
        summary: str | None = None,
        source_tool: str | None = "mcp",
    ) -> dict:
        """Register a folder as a project; optionally open a default thread."""
        from adhd_hub.store import workspace_basename

        path = str(workspace_path or "").strip()
        if not path:
            raise ValueError("workspace_path required")
        base = workspace_basename(path) or "project"
        display = (title or "").strip() or base.replace("-", " ").replace("_", " ").title()
        proj = self.resolve_project(
            workspace_path=path,
            create_if_missing=True,
            title=display,
        )
        if not proj:
            raise ValueError("could_not_register")
        thread = None
        created_thread = False
        if create_open_thread:
            existing = self._unfinished_threads(proj.slug, limit=20)
            if existing:
                # Never silently adopt an arbitrary open thread for the workspace.
                thread = None
            else:
                thread_summary = (summary or "").strip() or f"Continue {proj.title}"
                thread = self.upsert_thread(
                    ThreadUpsert(
                        summary=thread_summary[:500],
                        project_slug=proj.slug,
                        workspace_path=path,
                        source_tool=source_tool or "mcp",
                        origin="manual",
                    )
                )
                created_thread = True
        return {
            "project": proj.model_dump(mode="json"),
            "thread": self.thread_public_dict(thread) if thread else None,
            "created_thread": created_thread,
            "open_thread_count": len(self._unfinished_threads(proj.slug, limit=50)),
        }

    def openclaw_memory_digest(
        self,
        *,
        project_slug: str | None = None,
        note: str | None = None,
        threads: list[Thread] | None = None,
    ) -> tuple[str, str]:
        """Build a short OpenClaw memory digest (summaries only; no transcripts)."""
        return self._openclaw_ops.openclaw_memory_digest(
            project_slug=project_slug, note=note, threads=threads
        )

    def push_openclaw_memory_sync(
        self,
        *,
        project_slug: str | None = None,
        note: str | None = None,
        threads: list[Thread] | None = None,
    ) -> dict:
        return self._openclaw_ops.push_openclaw_memory_sync(
            project_slug=project_slug, note=note, threads=threads
        )

    async def push_openclaw_memory(
        self,
        *,
        project_slug: str | None = None,
        note: str | None = None,
        threads: list[Thread] | None = None,
    ) -> dict:
        return await self._openclaw_ops.push_openclaw_memory(
            project_slug=project_slug, note=note, threads=threads
        )

    def _forge_after_thread(self, thread: Thread) -> dict:
        return self._forge._forge_after_thread(thread)

    def sync_forge_now(self, project_slug: str | None = None) -> dict:
        try:
            result = self._forge.sync_forge_now(project_slug=project_slug)
        except Exception as exc:
            self._record_forge_reconcile_outcome(
                ok=False,
                project_slug=project_slug,
                error=str(exc),
            )
            raise
        if result.get("ok"):
            self._record_forge_reconcile_outcome(
                ok=True,
                project_slug=project_slug,
                result=result,
            )
        elif not result.get("skipped"):
            self._record_forge_reconcile_outcome(
                ok=False,
                project_slug=project_slug,
                result=result,
                error=str(result.get("error") or result.get("reason") or "reconcile_failed"),
            )
        return result

    def sync_forge_project(self, project_slug: str) -> dict:
        return self.sync_forge_now(project_slug=project_slug)

    def import_forge_inbox(self, *, limit: int = 50, close_imported: bool | None = None) -> dict:
        return self._forge.import_forge_inbox(limit=limit, close_imported=close_imported)

    def refresh_thread_from_source(
        self,
        thread_id: str,
        *,
        preview_only: bool = False,
        resolutions: dict[str, str] | None = None,
        manual_values: dict[str, object] | None = None,
    ) -> dict:
        return self._forge.refresh_thread_from_source(
            thread_id,
            preview_only=preview_only,
            resolutions=resolutions,
            manual_values=manual_values,
        )

    def ignore_thread_source(self, thread_id: str) -> Thread:
        """Stop flagging a source issue the user chose to set aside; Hub fields stay as they are."""
        thread = self.store.get_thread(thread_id)
        if not thread:
            raise KeyError("thread_not_found")
        if not thread.source_issue_url:
            raise ValueError("thread_has_no_forge_source")
        return self.store.set_forge_source_state(thread.id, "ignored")

    def _run_forge_job(self, job: ForgeJob) -> dict:
        kind = job.kind
        payload = job.payload or {}
        if kind == "sync":
            return self.sync_forge_now()
        if kind == "project_sync":
            slug = str(payload.get("project_slug") or "").strip()
            if not slug:
                raise ValueError("project_slug required")
            return self.sync_forge_project(slug)
        if kind == "import":
            slugs = payload.get("slugs")
            if slugs is not None and not isinstance(slugs, list):
                raise ValueError("slugs must be a list of strings")
            return self.import_from_forge(
                slugs=slugs,
                overwrite_local=bool(payload.get("overwrite_local")),
            )
        if kind == "inbox_import":
            limit = int(payload.get("limit") or 50)
            close = payload.get("close_imported")
            close_imported = None if close is None else bool(close)
            return self.import_forge_inbox(limit=limit, close_imported=close_imported)
        if self.backlog is not None:
            if kind == "backlog_scan":
                return self.backlog.run_scan(job)
            if kind == "backlog_ai":
                return self.backlog.run_ai(job)
            if kind == "backlog_operation":
                return self.backlog.migration.run(payload["operation_id"])
        raise ValueError(f"unknown forge job kind: {kind}")

    def enqueue_forge_job(
        self,
        kind: str,
        *,
        project_slug: str | None = None,
        payload: dict | None = None,
        label: str | None = None,
    ) -> dict:
        return self._forge_jobs.enqueue(
            kind, project_slug=project_slug, payload=payload, label=label
        )

    def cancel_backlog_job(self, job_id: str) -> bool:
        return self._forge_jobs.cancel_backlog_job(job_id)

    def get_forge_job(self, job_id: str) -> dict | None:
        return self._forge_jobs.get(job_id)

    def list_forge_jobs(self, limit: int = 20) -> list[dict]:
        return self._forge_jobs.list_jobs(limit=limit)

    def wait_forge_job(self, job_id: str, *, timeout: float | None = 600.0) -> dict:
        return self._forge_jobs.wait(job_id, timeout=timeout)

    def enqueue_forge_sync_and_wait(
        self, project_slug: str | None = None, *, timeout: float | None = 600.0
    ) -> dict:
        """Scheduler path: queue behind UI jobs, then return the sync result."""
        if project_slug:
            job = self.enqueue_forge_job(
                "project_sync", project_slug=project_slug
            )
        else:
            job = self.enqueue_forge_job("sync")
        done = self.wait_forge_job(job["job_id"], timeout=timeout)
        if done.get("status") == "failed":
            raise RuntimeError(done.get("error") or "forge job failed")
        result = done.get("result")
        return result if isinstance(result, dict) else {"ok": True, "job": done}

    @staticmethod
    def _title_from_progress(content: str | None, slug: str) -> str:
        if content:
            for line in content.splitlines():
                stripped = line.strip()
                if stripped.startswith("# "):
                    title = stripped[2:].strip()
                    if title:
                        return title[:120]
        return slug.replace("-", " ").replace("_", " ").title()

    def preview_forge_import(self) -> dict:
        """Compare remote forge projects/* with local registry + wiki."""
        return self._forge.preview_forge_import()

    def import_from_forge(
        self,
        *,
        slugs: list[str] | None = None,
        overwrite_local: bool = False,
    ) -> dict:
        """Register missing projects and pull PROGRESS.md from forge into local wiki."""
        cfg = self.forge_config()
        if not (cfg.enabled() and cfg.wiki_enabled):
            return {"skipped": True, "reason": "wiki_sync_disabled", "imported": []}
        sync = WikiForgeSync(cfg)
        preview = self.preview_forge_import()
        wanted = {s.strip() for s in (slugs or []) if s and s.strip()}
        imported: list[dict] = []
        skipped: list[dict] = []
        errors: list[str] = []
        for cand in preview.get("candidates") or []:
            slug = cand["slug"]
            if wanted and slug not in wanted:
                continue
            if not cand.get("has_remote_progress"):
                skipped.append({"slug": slug, "reason": "no_remote_progress"})
                continue
            if cand["status"] == "registered" and not overwrite_local:
                skipped.append({"slug": slug, "reason": "already_registered"})
                continue
            try:
                content = sync.read_file_text(f"projects/{slug}/PROGRESS.md")
                if content is None:
                    skipped.append({"slug": slug, "reason": "fetch_failed"})
                    continue
                title = self._title_from_progress(content, slug)
                existing = self.store.get_project(slug)
                if not existing:
                    self.upsert_project(
                        ProjectUpsert(
                            slug=slug,
                            title=title,
                            description="Imported from forge",
                        )
                    )
                should_write = overwrite_local or not cand.get("has_local_progress")
                if should_write:
                    self.wiki.write_progress_raw(slug, content)
                imported.append(
                    {
                        "slug": slug,
                        "title": title,
                        "wrote_progress": should_write,
                        "registered": existing is None,
                    }
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{slug}: {exc}")
        self.wiki.rebuild_index(self.store.list_threads(status=ThreadStatus.open, limit=500))
        # Pull INDEX.md when missing locally
        index_written = False
        local_index = self.settings.wiki_dir / "INDEX.md"
        if overwrite_local or not local_index.is_file():
            remote_index = sync.read_file_text("INDEX.md")
            if remote_index:
                local_index.write_text(remote_index, encoding="utf-8")
                index_written = True
        return {
            "skipped": False,
            "imported": imported,
            "skipped_items": skipped,
            "errors": errors,
            "index_written": index_written,
        }

    def export_backup(self, *, passphrase: str | None = None) -> bytes:
        from adhd_hub.backup import backlog_storage_guard, export_data_dir

        with backlog_storage_guard(self.settings.data_dir):
            return export_data_dir(self.settings.data_dir, passphrase=passphrase, consistent_database=True)

    def import_backup(
        self, archive: bytes, *, replace: bool = True, passphrase: str | None = None
    ) -> dict:
        from adhd_hub.backup import backlog_storage_guard, import_data_dir

        with backlog_storage_guard(self.settings.data_dir, restore=True):
            result = import_data_dir(
                self.settings.data_dir, archive, replace=replace, passphrase=passphrase
            )
            self.store = Store(self.settings.db_path)
            if self.backlog is not None and "hub.sqlite3" in result["restored"]:
                self.backlog.migration.journal.interrupt_expired(restored=True)
            self.wiki = Wiki(self.settings.wiki_dir, timezone=self.prefs().timezone)
        # Sessions are outside the backup zip — revoke so cookies cannot outlive a restore.
        try:
            from adhd_hub.sessions import BrowserSessions

            BrowserSessions(self.settings.data_dir / "browser_sessions.sqlite3").clear()
        except OSError:
            pass
        return result

    def record_indexer_run(self, *, upserted: int, candidates: int) -> None:
        from datetime import UTC, datetime

        self.store.set_meta(
            "indexer_last_run",
            {
                "at": datetime.now(UTC).isoformat(),
                "upserted": upserted,
                "candidates": candidates,
            },
        )

    def indexer_last_run(self) -> dict | None:
        raw = self.store.get_meta("indexer_last_run")
        if not raw:
            return None
        if isinstance(raw, dict):
            return raw
        try:
            import json

            data = json.loads(raw)
            return data if isinstance(data, dict) else {"raw": raw}
        except (TypeError, json.JSONDecodeError):
            return {"raw": str(raw)}

    def _reject_repo_owned_continuity_mutation(
        self,
        thread: Thread,
        *,
        title: str | None,
        project_slug: str | None = None,
    ) -> None:
        from adhd_hub.work_identity import (
            REPO_OWNED_CONTINUITY_MUTATION,
            RepoOwnedFieldMutationError,
            thread_has_external_identity,
        )

        # Repo owns title only when a pinned external identity exists.
        # Project default_work_source alone must not block Hub-local continuity.
        _ = project_slug  # kept for call-site compatibility
        if not thread_has_external_identity(thread):
            return
        if title is not None and title.strip() and title.strip() != thread.summary.strip():
            raise RepoOwnedFieldMutationError(REPO_OWNED_CONTINUITY_MUTATION)

    def upsert_thread(self, payload: ThreadUpsert) -> Thread:
        slug = self._resolve_slug_for_write(
            project_slug=payload.project_slug,
            workspace_path=payload.workspace_path,
            summary_or_title=payload.summary,
        )
        payload = payload.model_copy(update={"project_slug": slug})
        self.store.ensure_project_for_slug(
            slug, title=payload.summary[:80], workspace_path=payload.workspace_path
        )
        previous = self.store.get_thread(payload.id) if payload.id else None
        if previous is None and not payload.id:
            # Deterministic id may still update an existing row.
            guessed = item_id(
                payload.summary,
                payload.transcript_ref or payload.workspace_path or slug or "",
            )
            previous = self.store.get_thread(guessed)
        if previous is not None:
            self._reject_repo_owned_continuity_mutation(
                previous,
                title=payload.summary,
                project_slug=slug,
            )
        thread = self.store.upsert_thread(payload)
        note = milestone_text(thread=thread, previous=previous)
        if note:
            self.store.add_progress_note(slug, note, thread_id=thread.id)
            self._sync_project_progress(slug, title=thread.summary, history_note=note, thread=thread)
        else:
            self._sync_project_progress(slug, title=thread.summary, thread=thread)
        self.wiki.rebuild_index(self.store.list_threads(status=ThreadStatus.open, limit=500))
        self._forge_after_thread(thread)
        if previous is None or state_fingerprint(previous) != state_fingerprint(thread):
            self._publish_thread_lifecycle(
                thread,
                event_type=THREAD_CREATED if previous is None else THREAD_PROGRESS_UPDATED,
                source=payload.source_tool or "api",
                metadata={"created_thread": previous is None},
            )
        if thread.status == ThreadStatus.done and (
            previous is None or previous.status != ThreadStatus.done
        ):
            self._publish_thread_lifecycle(
                thread,
                event_type=THREAD_COMPLETED,
                source=payload.source_tool or "api",
            )
        try:
            self.refresh_scan_line_ai(thread, require_auto_toggle=True)
        except Exception as exc:  # noqa: BLE001 — never block mutations on AI
            log.debug("scan-line AI refresh skipped: %s", exc)
        return thread

    def list_open_threads(
        self,
        *,
        energy: EnergyLevel | None = None,
        project_slug: str | None = None,
        limit: int = 100,
    ) -> list[Thread]:
        scope = self.project_thread_scope(project_slug)
        return self.store.list_threads(
            status=ThreadStatus.open,
            energy=energy,
            project_slugs=scope,
            limit=limit,
        )

    def pick_next_up(
        self,
        *,
        threads: list[Thread] | None = None,
        energy: EnergyLevel | None = None,
        project_slug: str | None = None,
        focus_project_slug: str | None = None,
    ) -> Thread | None:
        """Calm cross-project Next-up pick (Wave 7). Soft ranking only."""
        from adhd_hub.next_up import is_stale_for_next_up, pick_next_up
        from adhd_hub.openclaw import stale_cutoff

        # Energy is a ranking preference only — never hard-filter the open pool.
        pool = threads
        if pool is None:
            pool = self.list_open_threads(project_slug=project_slug, limit=500)
        cutoff = stale_cutoff(self.settings.stale_days)
        stale_ids = {
            t.id for t in pool if is_stale_for_next_up(t, stale_cutoff=cutoff)
        }
        return pick_next_up(
            pool,
            stale_ids=stale_ids,
            prefer_energy=energy,
            focus_project_slug=focus_project_slug,
        )

    def list_stale_threads(self) -> list[Thread]:
        from datetime import datetime

        cutoff = stale_cutoff(self.settings.stale_days)
        remind_cut = stale_cutoff(self.settings.remind_cooldown_days)
        now = datetime.now(UTC)
        out: list[Thread] = []
        for t in self.list_open_threads(limit=500):
            if t.updated_at.replace(tzinfo=UTC) > cutoff:
                continue
            snooze = t.triage_snooze_until
            if snooze is not None and snooze.replace(tzinfo=UTC) > now:
                continue
            if t.last_reminded_at is not None and t.last_reminded_at.replace(tzinfo=UTC) > remind_cut:
                continue
            out.append(t)
        return out

    def _thread_needs_triage(self, thread: Thread) -> bool:
        """True when a soft “still relevant?” pass is appropriate."""
        from datetime import datetime

        if thread.status not in {ThreadStatus.open, ThreadStatus.blocked}:
            return False
        cutoff = stale_cutoff(self.settings.stale_days)
        if thread.updated_at.replace(tzinfo=UTC) > cutoff:
            return False
        snooze = thread.triage_snooze_until
        if snooze is not None and snooze.replace(tzinfo=UTC) > datetime.now(UTC):
            return False
        remind_cut = stale_cutoff(self.settings.remind_cooldown_days)
        recently_reminded = (
            thread.last_reminded_at is not None
            and thread.last_reminded_at.replace(tzinfo=UTC) > remind_cut
        )
        return not recently_reminded

    def confirm_thread_relevant(self, thread_id: str) -> Thread:
        """Human confirms a stale thread is still relevant (never auto-dismiss)."""
        thread = self.store.confirm_thread_relevant(thread_id)
        reminded = (
            thread.last_reminded_at.isoformat() if thread.last_reminded_at else ""
        )
        self._publish_thread_lifecycle(
            thread,
            event_type=THREAD_TRIAGE_CONFIRMED,
            source="api",
            # state_fingerprint omits last_reminded_at — include it so repeat
            # confirms after cooldown produce distinct activity events.
            fingerprint=f"{state_fingerprint(thread)}:{reminded}",
        )
        return thread

    def snooze_thread_triage(self, thread_id: str, *, days: int = 7) -> Thread:
        """Quiet triage prompts for a while; thread stays open."""
        thread = self.store.snooze_thread_triage(thread_id, days=days)
        snooze = (
            thread.triage_snooze_until.isoformat()
            if thread.triage_snooze_until
            else ""
        )
        self._publish_thread_lifecycle(
            thread,
            event_type=THREAD_TRIAGE_SNOOZED,
            source="api",
            metadata={"days": max(1, min(30, int(days)))},
            # state_fingerprint omits triage_snooze_until — include it so
            # repeat snoozes produce distinct activity events.
            fingerprint=f"{state_fingerprint(thread)}:{snooze}",
        )
        return thread

    def check_overlap(self, query: str, limit: int | None = None) -> OverlapResult:
        threads = self.list_open_threads(limit=500)
        return check_overlap(
            query,
            threads,
            limit=limit or self.settings.overlap_limit,
        )

    def search_work(
        self,
        query: str,
        *,
        limit: int | None = None,
        include_done: bool = False,
    ) -> dict:
        """Local-first search across threads, projects, and wiki progress snippets."""
        q = normalize_query(query)
        capped = clamp_limit(limit)
        if len(q) < 2:
            return {"query": q, "hits": []}

        # ponytail: full table scan + wiki read is fine at Hub scale; FTS if slow.
        threads = self.store.list_threads(status=None, limit=2000)
        projects = self.store.list_projects(limit=500, include_archived=False)
        wiki_bodies: list[tuple[str, str, object]] = []
        for project in projects:
            raw = self.wiki.read_progress(project.slug) or ""
            if raw:
                wiki_bodies.append((project.slug, raw, project.updated_at))

        hits = rank_hits(
            [
                *search_threads(q, threads, include_done=include_done),
                *search_projects(q, projects),
                *search_wiki_bodies(q, wiki_bodies),
            ],
            limit=capped,
        )
        return {"query": q, "hits": [h.as_dict() for h in hits]}

    def suggest_duplicate_threads(self, thread_id: str, *, limit: int = 5) -> dict:
        source = self.store.get_thread(thread_id)
        if not source:
            raise KeyError(thread_id)
        # ponytail: scan at most 500 project rows; paginate if review needs a full inventory.
        threads = self.store.list_threads(status=None, project_slug=source.project_slug, limit=500)
        candidates = [
            t
            for t in threads
            if t.id != thread_id
            and not t.merged_into
            and t.status in (ThreadStatus.open, ThreadStatus.blocked)
        ]
        overlap = check_overlap(source.goal or source.summary, candidates, limit=limit)
        for hit in overlap.hits:
            if not source.goal or not source.goal.strip():
                hit.outcome = "uncertain"
                hit.evidence = ["source_goal_required"]
            preview = self.store.thread_merge_preview(thread_id, hit.thread.id)
            hit.merge_allowed = preview["merge_allowed"]
            hit.merge_blocked_reason = preview["merge_blocked_reason"]
            hit.evidence.append(
                "same_project"
                if source.project_slug == hit.thread.project_slug
                else "different_projects"
            )
        return {
            "thread_id": thread_id,
            **overlap.model_dump(mode="json"),
            "alternatives": ["review_separately", "link_in_progress_note"],
        }

    def request_thread_merge(
        self, source_thread_id: str, target_thread_id: str, *, source_tool: str = "mcp"
    ) -> dict:
        from adhd_hub.models import PendingActionKind

        preview = self.store.thread_merge_preview(source_thread_id, target_thread_id)
        if not preview["merge_allowed"]:
            explanations = {
                "same_thread": "Choose two different threads.",
                "already_merged": "A selected thread is already retained under another target.",
                "unfinished_required": "Only unfinished threads can be merged.",
                "different_projects": "Merges require the same recorded project.",
                "goal_required": "Record a finishable goal on both threads before review.",
                "distinct_outcomes": "The recorded goals differ; similarity cannot establish one outcome.",
                "forge_authoritative": "A selected thread has forge authority or source provenance. "
                "Its source issue and history must remain separate.",
            }
            return {
                "pending": False,
                "merge_allowed": False,
                "reason": preview["merge_blocked_reason"],
                "message": explanations[preview["merge_blocked_reason"]]
                + " Review separately or link using a progress note.",
                "alternatives": ["review_separately", "link_in_progress_note"],
            }
        action = self.store.create_pending_action(
            kind=PendingActionKind.merge_threads,
            payload=preview,
            source_tool=source_tool,
            reason="Human confirmation required; target state kept and source history retained.",
        )
        return {
            "pending": True,
            "merge_allowed": True,
            "action": action.model_dump(mode="json"),
            "message": "Awaiting human approval via pending-actions. No thread changed.",
        }

    def thread_merge_history(self, thread_id: str, *, limit: int = 50) -> dict:
        if not self.store.get_thread(thread_id):
            raise KeyError(thread_id)
        items = []
        for tid in self.store.merged_thread_ids(thread_id):
            thread = self.store.get_thread(tid)
            items.append(
                {
                    "thread": thread.model_dump(mode="json"),
                    "notes": self.store.list_progress_notes(
                        thread.project_slug, limit=limit, thread_id=tid
                    ),
                    "events": [
                        e.public_dict()
                        for e in self.store.list_activity_events(thread_id=tid, limit=limit)
                    ],
                }
            )
        return {"thread_id": thread_id, "items": items, "limit_per_thread": limit}

    def upsert_progress(self, payload: ProgressUpsert) -> dict:
        if not payload.project_slug and not payload.workspace_path:
            raise ValueError("project_slug or workspace_path required")
        slug = self._resolve_slug_for_write(
            project_slug=payload.project_slug,
            workspace_path=payload.workspace_path,
            summary_or_title=payload.title,
        )
        self.store.ensure_project_for_slug(
            slug, title=payload.title, workspace_path=payload.workspace_path
        )
        content = scrub_progress_content(payload.content) or ""
        query_parts = [
            payload.title,
            payload.goal,
            payload.focus,
            content[:240] if content else None,
        ]

        unfinished = self._unfinished_threads(slug)
        thread: Thread | None = None
        created = False
        previous: Thread | None = None

        if payload.thread_id:
            thread = self.store.get_thread(payload.thread_id)
            if not thread:
                raise KeyError(f"thread not found: {payload.thread_id}")
            if thread.project_slug and thread.project_slug != slug:
                raise ValueError("thread_id belongs to a different project")
            previous = thread
        elif payload.force_new_thread:
            if not payload.create_thread_if_missing:
                raise ValueError("force_new_thread requires create_thread_if_missing=true")
            thread = None  # create below
        elif payload.create_thread_if_missing:
            matches = pick_safe_matches(unfinished, query_parts)
            if not unfinished:
                thread = None  # create below
            elif len(matches) == 1:
                thread = matches[0][0]
                previous = thread
            elif len(unfinished) == 1:
                only = unfinished[0]
                has_identity = bool(
                    (payload.title or "").strip() or (payload.goal or "").strip()
                )
                # Single open thread: reuse for freeform checkpoints; split only when
                # an explicit title/goal clearly names a different outcome.
                if not has_identity or matches:
                    thread = only
                    previous = thread
                else:
                    thread = None  # create below
            else:
                return {
                    "needs_thread_selection": True,
                    "project_slug": slug,
                    "thread_id": None,
                    "progress_path": None,
                    "candidates": [self._enrich_compact_thread(t) for t in unfinished],
                    "hint": (
                        "Multiple unfinished threads — pass thread_id for the matching "
                        "outcome, or force_new_thread=true to start a separate one."
                    ),
                    "forge": {},
                }
        # else: notes-only (no thread create/select)

        should_create = (
            thread is None
            and payload.create_thread_if_missing
            and (payload.force_new_thread or payload.thread_id is None)
            and (
                payload.force_new_thread
                or not unfinished
                or not pick_safe_matches(unfinished, query_parts)
            )
        )
        if should_create:
            title = payload.title or (
                normalize_optional_text(payload.goal, limit=80) or f"In progress: {slug}"
            )
            thread = self.store.upsert_thread(
                ThreadUpsert(
                    summary=title,
                    status=ThreadStatus.open,
                    source_tool=payload.source_tool,
                    workspace_path=payload.workspace_path,
                    project_slug=slug,
                    origin="progress",
                    goal=payload.goal,
                    focus=payload.focus,
                    next_steps=payload.next_steps,
                    blocked_reason=payload.blocked_reason,
                    resume_step=payload.resume_step,
                )
            )
            created = True
            previous = None

        if thread is not None and not created:
            self._reject_repo_owned_continuity_mutation(
                thread,
                title=payload.title,
                project_slug=slug,
            )
            summary = payload.title or thread.summary
            goal = payload.goal if payload.goal is not None else thread.goal
            focus = payload.focus if payload.focus is not None else thread.focus
            blocked = (
                payload.blocked_reason
                if payload.blocked_reason is not None
                else thread.blocked_reason
            )
            resume = (
                payload.resume_step if payload.resume_step is not None else thread.resume_step
            )
            next_steps = (
                payload.next_steps if payload.next_steps is not None else thread.next_steps
            )
            thread = self.store.upsert_thread(
                ThreadUpsert(
                    id=thread.id,
                    summary=summary,
                    status=thread.status,
                    energy=thread.energy,
                    source_tool=payload.source_tool or thread.source_tool,
                    workspace_path=payload.workspace_path or thread.workspace_path,
                    project_slug=slug,
                    origin=thread.origin,
                    goal=goal,
                    focus=focus,
                    next_steps=list(next_steps or []),
                    blocked_reason=blocked or "",
                    resume_step=resume or "",
                    chat_ref=thread.chat_ref,
                    transcript_ref=thread.transcript_ref,
                )
            )

        history_note: str | None = None
        if thread is not None:
            history_note = milestone_text(
                thread=thread,
                note=content or None,
                previous=previous,
            )
            if created and not history_note:
                history_note = f"Started: {thread.summary}"
            if history_note:
                recent = self.store.list_progress_notes(slug, limit=5, thread_id=thread.id)
                if should_skip_duplicate_note(history_note, recent):
                    history_note = None
                else:
                    self.store.add_progress_note(slug, history_note, thread_id=thread.id)
        elif content:
            recent = self.store.list_progress_notes(slug, limit=5)
            if not should_skip_duplicate_note(content, recent):
                self.store.add_progress_note(slug, content, thread_id=None)

        # Freeform content is preserved under History; Active/milestones come from SQLite.
        fold_history = content if content else None
        path = self._sync_project_progress(
            slug,
            title=payload.title or (thread.summary if thread else None),
            history_note=fold_history,
            thread=thread,
        )

        self.wiki.rebuild_index(self.store.list_threads(status=ThreadStatus.open, limit=500))
        forge: dict = {}
        if thread:
            forge = self._forge_after_thread(thread)
        else:
            try:
                forge["wiki"] = WikiForgeSync(self.wiki_forge_config()).push_wiki_tree(
                    self.settings.wiki_dir
                )
            except Exception as exc:  # noqa: BLE001
                forge["wiki"] = {"error": str(exc)}
        if thread:
            source = payload.source_tool or "api"
            if created:
                self._publish_thread_lifecycle(
                    thread,
                    event_type=THREAD_CREATED,
                    source=source,
                    metadata={"created_thread": True},
                )
            else:
                self._publish_thread_lifecycle(
                    thread,
                    event_type=THREAD_PROGRESS_UPDATED,
                    source=source,
                    metadata={"created_thread": False},
                )
            try:
                self.refresh_scan_line_ai(thread, require_auto_toggle=True)
            except Exception as exc:  # noqa: BLE001 — never block mutations on AI
                log.debug("scan-line AI refresh skipped: %s", exc)
        return {
            "project_slug": slug,
            "progress_path": path,
            "thread_id": thread.id if thread else None,
            "created_thread": created,
            "needs_thread_selection": False,
            "forge": forge,
            "thread": self._enrich_compact_thread(thread) if thread else None,
        }

    def mark_done(self, thread_id: str, note: str | None = None) -> Thread | None:
        current = self.store.get_thread(thread_id)
        if not current:
            return None
        from adhd_hub.work_identity import thread_has_external_identity

        # Remote-first close only when a pinned external identity exists.
        # Project default_work_source=github/gitea without a link stays Hub-local.
        if thread_has_external_identity(current):
            result = self._forge.close_external_thread(current)
            if not result.get("ok"):
                raise ValueError(result.get("error") or "remote_close_failed")
            # Remote + projection updated; now Hub done.
            thread, changed = self.store.transition_status(
                thread_id, ThreadStatus.done, note=note
            )
            if thread and changed:
                slug = thread.project_slug or slugify(thread.summary)
                history = note or "Marked done."
                if not note:
                    self.store.add_progress_note(slug, history, thread_id=thread.id)
                self._sync_project_progress(
                    slug, title=thread.summary, history_note=history, thread=thread
                )
                self.wiki.rebuild_index(
                    self.store.list_threads(status=ThreadStatus.open, limit=500)
                )
                self._publish_thread_lifecycle(
                    thread,
                    event_type=THREAD_COMPLETED,
                    source="api",
                    metadata={"previous_status": current.status.value},
                )
            return thread

        thread, changed = self.store.transition_status(thread_id, ThreadStatus.done, note=note)
        if thread and changed:
            slug = thread.project_slug or slugify(thread.summary)
            history = note or "Marked done."
            if not note:
                self.store.add_progress_note(slug, history, thread_id=thread.id)
            self._sync_project_progress(
                slug, title=thread.summary, history_note=history, thread=thread
            )
            self.wiki.rebuild_index(self.store.list_threads(status=ThreadStatus.open, limit=500))
            self._forge_after_thread(thread)
            self._publish_thread_lifecycle(
                thread,
                event_type=THREAD_COMPLETED,
                source="api",
                metadata={"previous_status": current.status.value},
            )
        return thread

    def undo_mark_done(self, thread_id: str, note: str | None = None) -> Thread | None:
        """Reopen a done thread and its linked remote issue when applicable.

        Stage wiki/progress projections before remote reopen and Hub status so a
        failed filesystem write or remote reopen leaves SQLite done (B2b: failed
        reopen → unchanged local projection; undo guard stays retryable). Remote
        is only contacted after projections stage successfully. If Hub
        ``transition_status`` fails after a successful remote reopen, restore
        both file snapshots and compensate with ``close_external_thread``.
        """
        current = self.store.get_thread(thread_id)
        if not current:
            return None
        if current.status != ThreadStatus.done:
            raise ValueError("Only done threads can be reopened with undo")
        from adhd_hub.work_identity import thread_has_external_identity

        history = note or "Undone — reopened."

        slug = current.project_slug or slugify(current.summary)
        progress_path = self.wiki.progress_path(slug)
        index_path = self.wiki.wiki_dir / "INDEX.md"
        progress_snap = _snapshot_text_file(progress_path)
        index_snap = _snapshot_text_file(index_path)

        staged = current.model_copy(update={"status": ThreadStatus.open})
        try:
            active = [t for t in self._unfinished_threads(slug) if t.id != staged.id]
            active.insert(0, staged)
            heading = self._project_title(slug, staged.summary)
            milestones = self._milestone_rows(slug)
            self.wiki.upsert_progress(
                slug,
                history,
                title=heading,
                thread=staged,
                active_threads=active,
                milestones=milestones,
            )
            open_threads = [
                t
                for t in self.store.list_threads(status=ThreadStatus.open, limit=500)
                if t.id != staged.id
            ]
            open_threads.insert(0, staged)
            self.wiki.rebuild_index(open_threads)
        except Exception:
            _restore_text_file(progress_path, progress_snap)
            _restore_text_file(index_path, index_snap)
            raise

        remote_reopened = False
        try:
            if thread_has_external_identity(current):
                result = self._forge.reopen_external_thread(current)
                if not result.get("ok"):
                    raise ValueError(result.get("error") or "remote_reopen_failed")
                remote_reopened = True

            thread, changed = self.store.transition_status(
                thread_id, ThreadStatus.open, note=history
            )
        except Exception:
            _restore_text_file(progress_path, progress_snap)
            _restore_text_file(index_path, index_snap)
            if remote_reopened:
                self._forge.close_external_thread(current)
            raise

        if thread and changed:
            if not thread_has_external_identity(current):
                self._forge_after_thread(thread)
            self._publish_thread_lifecycle(
                thread,
                event_type=THREAD_PROGRESS_UPDATED,
                source="api",
                metadata={"previous_status": current.status.value, "undo": "mark_done"},
            )
        elif not changed and (thread is None or thread.status != ThreadStatus.open):
            # Status did not move (already open / raced) — keep staged files only
            # when Hub is open; otherwise roll projections back and compensate
            # a remote reopen that would otherwise drift from Hub done.
            _restore_text_file(progress_path, progress_snap)
            _restore_text_file(index_path, index_snap)
            if remote_reopened:
                self._forge.close_external_thread(current)
        return thread

    def reopen_external_thread(self, thread_id: str) -> Thread:
        thread = self.store.get_thread(thread_id)
        if not thread:
            raise KeyError(f"thread not found: {thread_id}")
        result = self._forge.reopen_external_thread(thread)
        if not result.get("ok"):
            raise ValueError(result.get("error") or "remote_reopen_failed")
        updated, _ = self.store.transition_status(thread_id, ThreadStatus.open)
        assert updated is not None
        return updated

    def promote_thread_to_issue(self, thread_id: str) -> dict:
        return self._forge.promote_thread_to_issue(thread_id)

    def link_thread_to_issue(
        self,
        thread_id: str,
        *,
        owner: str,
        repo: str,
        number: int,
        host: str | None = None,
        provider: str | None = None,
    ) -> dict:
        return self._forge.link_thread_to_issue(
            thread_id,
            owner=owner,
            repo=repo,
            number=number,
            host=host,
            provider=provider,
        )

    def mark_dismissed(self, thread_id: str, note: str | None = None) -> Thread | None:
        thread, changed = self.store.transition_status(thread_id, ThreadStatus.dismissed, note=note)
        if thread and changed:
            slug = thread.project_slug or slugify(thread.summary)
            history = note or "Dismissed."
            if not note:
                self.store.add_progress_note(slug, history, thread_id=thread.id)
            self._sync_project_progress(
                slug, title=thread.summary, history_note=history, thread=thread
            )
            self.wiki.rebuild_index(self.store.list_threads(status=ThreadStatus.open, limit=500))
            self._forge_after_thread(thread)
        return thread

    def pause_thread(self, thread_id: str, next_step: str) -> Thread:
        thread = self.store.pause_thread(thread_id, next_step)
        slug = thread.project_slug or slugify(thread.summary)
        self._sync_project_progress(slug, title=thread.summary, thread=thread)
        self._publish_thread_lifecycle(
            thread,
            event_type=THREAD_PAUSED,
            source="api",
        )
        return thread

    def set_reminder(self, payload: ReminderCreate) -> Reminder:
        return self.store.create_reminder(payload)

    def snooze_reminder(self, reminder_id: str, *, minutes: int = 60) -> Reminder:
        return self.store.snooze_reminder(reminder_id, minutes=minutes)

    def dismiss_reminder(self, reminder_id: str) -> Reminder:
        return self.store.dismiss_reminder(reminder_id)

    def _anti_nag_filter(self, threads: list[Thread]) -> list[Thread]:
        from datetime import datetime

        remind_cut = stale_cutoff(self.settings.remind_cooldown_days)
        now = datetime.now(UTC)
        filtered = [
            t
            for t in threads
            if (
                t.last_reminded_at is None or t.last_reminded_at.replace(tzinfo=UTC) <= remind_cut
            )
            and (
                t.triage_snooze_until is None
                or t.triage_snooze_until.replace(tzinfo=UTC) <= now
            )
        ]
        return filtered[: self.settings.digest_max_nudge]

    def session_digest(
        self,
        *,
        workspace_path: str | None = None,
        query: str | None = None,
        energy: EnergyLevel | None = None,
    ) -> SessionDigest:
        from datetime import datetime

        project = self.resolve_project(workspace_path=workspace_path, create_if_missing=False)
        project_slug = project.slug if project else None
        open_threads = self.list_open_threads(energy=energy, project_slug=project_slug, limit=200)
        if not open_threads and project_slug:
            # Fall back to all opens if project has none
            open_threads = self.list_open_threads(energy=energy, limit=200)
        stale = [
            t
            for t in open_threads
            if t.updated_at.replace(tzinfo=UTC) <= stale_cutoff(self.settings.stale_days)
            and (
                t.triage_snooze_until is None
                or t.triage_snooze_until.replace(tzinfo=UTC) <= datetime.now(UTC)
            )
        ]
        from adhd_hub.next_up import rank_next_up

        ranked = open_threads
        if query or workspace_path:
            q = " ".join(filter(None, [query, workspace_path]))
            hits = check_overlap(q, open_threads, limit=self.settings.digest_limit).hits
            if hits:
                ranked = [h.thread for h in hits]
            else:
                ranked = rank_next_up(
                    open_threads,
                    stale_ids={t.id for t in stale},
                    prefer_energy=energy,
                    focus_project_slug=project_slug,
                    limit=self.settings.digest_limit,
                )
        else:
            ranked = rank_next_up(
                open_threads,
                stale_ids={t.id for t in stale},
                prefer_energy=energy,
                focus_project_slug=project_slug,
                limit=self.settings.digest_limit,
            )

        # Prefer stale for nudges, apply cooldown + max
        nudge_pool = [t for t in ranked if t in stale] or ranked
        nudged = self._anti_nag_filter(nudge_pool)
        self.store.touch_reminded([t.id for t in nudged])

        due = self.store.due_reminders()
        filtered: list[Reminder] = []
        for rem in due:
            if rem.kind == ReminderKind.random and random.random() > 0.15:
                continue
            filtered.append(rem)
            if rem.kind != ReminderKind.session:
                self.store.mark_reminder_fired(rem.id)

        if not self.wiki.index_snippet():
            self.wiki.rebuild_index(open_threads)

        last_verified = None
        if project_slug:
            raw = self.store.get_meta(f"guidance_verified:{project_slug}")
            if raw:
                try:
                    import json

                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        last_verified = parsed
                except (TypeError, json.JSONDecodeError):
                    last_verified = None

        from adhd_hub.backlog.health import digest_backlog_health
        from adhd_hub.guidance_health import guidance_digest_payload

        return SessionDigest(
            open_count=len(open_threads),
            stale_count=len(stale),
            items=nudged or ranked[: self.settings.digest_limit],
            due_reminders=filtered[:10],
            wiki_index_snippet=self.wiki.index_snippet(),
            guidance=guidance_digest_payload(last_verified=last_verified),
            clock_off=self.clock_off_state(),
            backlog_health=digest_backlog_health(self.backlog, project_slug)
            if self.backlog is not None and project else None,
        )

    def record_guidance_verification(
        self,
        *,
        project_slug: str | None = None,
        workspace_path: str | None = None,
        agent_guidance_version: int | None = None,
        session_skill_version: int | None = None,
        cursor_rule_version: int | None = None,
        source: str = "doctor",
    ) -> dict:
        """Record that a client with local FS access verified Hub guidance versions.

        Does not read the client's files — only stores what the client reports.
        """
        from adhd_hub.guidance_health import dump_verification_record

        slug = self._resolve_slug_for_write(
            project_slug=project_slug,
            workspace_path=workspace_path,
            summary_or_title=None,
        )
        payload = dump_verification_record(
            agent_guidance_version=agent_guidance_version,
            session_skill_version=session_skill_version,
            cursor_rule_version=cursor_rule_version,
            source=source,
        )
        self.store.set_meta(f"guidance_verified:{slug}", payload)
        return {"project_slug": slug, "recorded": True, "guidance": payload}

    def rebuild_wiki_index(self) -> str:
        path = self.wiki.rebuild_index(self.store.list_threads(status=ThreadStatus.open, limit=500))
        return str(path)

    async def run_stale_nudge(self) -> dict:
        return await self._openclaw_ops.run_stale_nudge()

    def health(self) -> dict:
        from adhd_hub import __version__
        from adhd_hub.data_dir import looks_like_hub_data

        overview = self.overview()
        data_dir = self.settings.data_dir
        try:
            data_dir_display = str(data_dir.resolve())
        except OSError:
            data_dir_display = str(data_dir)
        return {
            "status": "ok",
            "version": __version__,
            "open_threads": overview["open"],
            "stale_threads": overview["stale"],
            "done_threads": overview["done"],
            "projects": len(overview["projects"]),
            "wiki_projects": len(self.wiki.list_project_slugs()),
            "indexer_last_run": self.indexer_last_run(),
            # Container path only (usually /data) — helps verify the volume mount.
            "data_dir": data_dir_display,
            "data_dir_populated": looks_like_hub_data(data_dir),
            "ai_config_present": (data_dir / "ai.json").is_file(),
        }
