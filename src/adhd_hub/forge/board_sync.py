from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

import httpx

from adhd_hub.forge.config import ForgeConfig, ForgeProvider
from adhd_hub.models import Thread, ThreadStatus

log = logging.getLogger(__name__)

# Hub-owned status block inside forge issue bodies (GitHub + Gitea markdown).
STATUS_START = "<!-- adhd-hub:status:start -->"
STATUS_END = "<!-- adhd-hub:status:end -->"

# Cloud mailbox: title prefix is enough when agents cannot apply labels.
# Optional whitespace after ``]`` so ``[ADHD] foo`` and ``[ADHD]foo`` both match.
_INBOX_TITLE_PREFIX = re.compile(r"^\[adhd\]\s*", re.IGNORECASE)

# List open issues (no ``labels=`` query) then filter locally. Avoids GitHub
# Search indexing delay and the old label-first query that dropped title-only
# issues. GitHub: 100/page. Gitea: ``limit`` (API max 50). Cap 10 pages.
_INBOX_LIST_PER_PAGE = 100
_INBOX_GITEA_PER_PAGE = 50
_INBOX_LIST_MAX_PAGES = 10


class BoardForgeSync:
    """Mirror threads to GitHub/Gitea Issues (+ optional Projects attachment)."""

    def __init__(
        self,
        config: ForgeConfig,
        meta_get,
        meta_set,
        *,
        progress_reader=None,
        wiki_config: ForgeConfig | None = None,
        write_allowed: Callable[[str, int, Thread | None], bool] | None = None,
    ) -> None:
        self.config = config
        self._meta_get = meta_get
        self._meta_set = meta_set
        self._write_allowed = write_allowed or (lambda _thread_id, _number, _thread: True)
        # Optional legacy hook (slug → markdown). No longer embedded into issues;
        # thread state is mirrored instead. Kept for call-site compatibility.
        self._progress_reader = progress_reader
        # Shared Hub memory repo for PROGRESS.md links (not the issue/code repo).
        self._wiki_config = wiki_config or config

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.config.token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if self.config.provider == ForgeProvider.github:
            headers["Accept"] = "application/vnd.github+json"
            headers["X-GitHub-Api-Version"] = "2022-11-28"
        return headers

    def _issues_url(self) -> str:
        return (
            f"{self.config.api_root()}/repos/{self.config.owner}/{self.config.repo}/issues"
        )

    def _issue_url(self, number: int) -> str:
        return f"{self._issues_url()}/{number}"

    def _meta_key(self, thread_id: str) -> str:
        return f"forge_issue:{thread_id}"

    def sync_thread(self, thread: Thread) -> dict[str, Any]:
        if not (self.config.enabled() and self.config.board_enabled):
            return {"skipped": True, "reason": "board_sync_disabled"}

        from adhd_hub.work_identity import (
            WorkAuthority,
            WorkSource,
            thread_has_external_identity,
        )

        if thread_has_external_identity(thread) or (
            thread.work_source in (WorkSource.github, WorkSource.gitea)
        ):
            authority = WorkAuthority.external
        else:
            authority = WorkAuthority.hub

        existing = None
        if thread.external_issue_number is not None:
            existing = str(thread.external_issue_number)
        if existing is None:
            existing = self._meta_get(self._meta_key(thread.id))

        if authority == WorkAuthority.external:
            if not self.config.publish_hub_status_block:
                return {"skipped": True, "reason": "repo_primary_no_hub_mirror"}
            if not existing:
                return {"skipped": True, "reason": "repo_primary_no_hub_mirror"}
            if not self._write_allowed(thread.id, int(existing), thread):
                return {"skipped": True, "reason": "source_authority_changed"}
            with httpx.Client(timeout=30.0) as client:
                return self._patch_status_block_only(client, int(existing), thread)

        # Hub authority — preserve-existing mirrors only when board_mirror_local.
        if not self.config.board_mirror_local:
            return {"skipped": True, "reason": "board_mirror_local_disabled"}
        if not existing:
            return {"skipped": True, "reason": "board_mirror_preserve_only"}
        if not self._write_allowed(thread.id, int(existing), thread):
            return {"skipped": True, "reason": "source_authority_changed"}
        with httpx.Client(timeout=30.0) as client:
            return self._update_issue(client, int(existing), thread)

    def _pinned_issue_url(self, thread: Thread, number: int) -> str:
        """Issue URL for pinned external identity; never substitutes config owner/repo."""
        from adhd_hub.work_identity import thread_has_external_identity

        if thread_has_external_identity(thread):
            owner = (thread.external_owner or "").strip()
            repo = (thread.external_repo or "").strip()
            if owner and repo:
                return (
                    f"{self.config.api_root()}/repos/{owner}/{repo}/issues/{number}"
                )
        return self._issue_url(number)

    def _patch_status_block_only(
        self, client: httpx.Client, number: int, thread: Thread
    ) -> dict[str, Any]:
        """External + publish_hub_status_block: body merge only (no state/title/labels)."""
        url = self._pinned_issue_url(thread, number)
        current_body = ""
        get = client.get(url, headers=self._headers())
        if get.status_code < 400:
            current_body = get.json().get("body") or ""
        payload = {"body": self.merge_issue_body(current_body, thread)}
        if not self._write_allowed(thread.id, number, thread):
            return {"skipped": True, "reason": "source_authority_changed"}
        resp = client.patch(url, headers=self._headers(), json=payload)
        if resp.status_code >= 400:
            log.warning(
                "status-block-only patch failed: %s %s", resp.status_code, resp.text[:300]
            )
            resp.raise_for_status()
        data = resp.json() if resp.content else {}
        return {
            "updated": True,
            "status_block_only": True,
            "number": number,
            "url": data.get("html_url") or data.get("url"),
        }

    def _project_label(self, thread: Thread) -> str | None:
        if not thread.project_slug:
            return None
        from adhd_hub.store import slugify

        return f"project:{slugify(thread.project_slug)}"

    def _labels_for_thread(self, thread: Thread) -> list[str]:
        labels = list(self.config.issue_labels or [])
        pl = self._project_label(thread)
        if pl and pl not in labels:
            labels.append(pl)
        return labels

    def _create_issue(self, client: httpx.Client, thread: Thread) -> dict[str, Any]:
        labels = self._labels_for_thread(thread)
        self._ensure_labels(client, labels)
        body = {
            "title": f"[ADHD] {thread.summary[:200]}",
            "body": self._issue_body(thread),
            "labels": labels,
        }
        resp = client.post(self._issues_url(), headers=self._headers(), json=body)
        if resp.status_code >= 400 and labels:
            log.warning(
                "create issue with labels failed (%s); retrying without labels",
                resp.status_code,
            )
            body = {
                "title": f"[ADHD] {thread.summary[:200]}",
                "body": self._issue_body(thread),
            }
            resp = client.post(self._issues_url(), headers=self._headers(), json=body)
        if resp.status_code >= 400:
            log.warning("create issue failed: %s %s", resp.status_code, resp.text[:300])
            resp.raise_for_status()
        data = resp.json()
        number = int(data["number"])
        self._meta_set(self._meta_key(thread.id), str(number))
        if thread.status in (ThreadStatus.done, ThreadStatus.dismissed):
            self._set_issue_state(client, number, closed=True)
        self._maybe_add_to_project(client, data)
        return {
            "created": True,
            "number": number,
            "url": data.get("html_url") or data.get("url"),
        }

    def _labels_url(self) -> str:
        return (
            f"{self.config.api_root()}/repos/{self.config.owner}/{self.config.repo}/labels"
        )

    def _ensure_labels(self, client: httpx.Client, labels: list[str] | None = None) -> None:
        for name in labels if labels is not None else self.config.issue_labels:
            get = client.get(
                f"{self._labels_url()}/{name}",
                headers=self._headers(),
            )
            if get.status_code == 200:
                continue
            create = client.post(
                self._labels_url(),
                headers=self._headers(),
                json={
                    "name": name,
                    "color": "0f766e",
                    "description": "ADHD Progress Hub",
                },
            )
            if create.status_code >= 400 and create.status_code not in (409, 422):
                log.warning(
                    "ensure label %s failed: %s %s",
                    name,
                    create.status_code,
                    create.text[:200],
                )

    def _update_issue(
        self, client: httpx.Client, number: int, thread: Thread
    ) -> dict[str, Any]:
        labels = self._labels_for_thread(thread)
        self._ensure_labels(client, labels)
        current_body = ""
        get = client.get(self._issue_url(number), headers=self._headers())
        if get.status_code < 400:
            current_body = get.json().get("body") or ""
        hub_owns = self.is_wholly_hub_owned_body(current_body)
        payload: dict[str, Any] = {
            "body": self.merge_issue_body(current_body, thread),
            "state": "closed"
            if thread.status in (ThreadStatus.done, ThreadStatus.dismissed)
            else "open",
            "labels": labels,
        }
        # Only Hub-owned mirrors may rewrite the issue title.
        if hub_owns or not current_body.strip():
            payload["title"] = f"[ADHD] {thread.summary[:200]}"
        if not self._write_allowed(thread.id, number, thread):
            return {"skipped": True, "reason": "source_authority_changed"}
        resp = client.patch(self._issue_url(number), headers=self._headers(), json=payload)
        if resp.status_code >= 400:
            if not self._write_allowed(thread.id, number, thread):
                return {"skipped": True, "reason": "source_authority_changed"}
            # Retry without labels if forge rejects
            payload.pop("labels", None)
            resp = client.patch(
                self._issue_url(number), headers=self._headers(), json=payload
            )
        if resp.status_code >= 400:
            log.warning("update issue failed: %s %s", resp.status_code, resp.text[:300])
            resp.raise_for_status()
        data = resp.json()
        return {
            "updated": True,
            "number": number,
            "url": data.get("html_url") or data.get("url"),
            "hub_owned_body": hub_owns or not current_body.strip(),
        }

    def _set_issue_state(self, client: httpx.Client, number: int, *, closed: bool) -> None:
        resp = client.patch(
            self._issue_url(number),
            headers=self._headers(),
            json={"state": "closed" if closed else "open"},
        )
        if resp.status_code >= 400:
            log.warning("set issue state failed: %s", resp.text[:200])

    @staticmethod
    def is_wholly_hub_owned_body(body: str | None) -> bool:
        """True when the issue body is entirely Hub-generated (safe to replace)."""
        text = (body or "").strip()
        if not text:
            return True
        if STATUS_START in text and STATUS_END in text:
            before, rest = text.split(STATUS_START, 1)
            _mid, after = rest.split(STATUS_END, 1)
            return not before.strip() and not after.strip()
        # Legacy Hub-created bodies (pre-status markers).
        return text.startswith(("**ADHD Hub thread**", "### ADHD Hub"))

    @classmethod
    def upsert_status_block(cls, existing: str | None, block: str) -> str:
        """Replace or insert the Hub-managed status block; preserve other content."""
        text = existing or ""
        block = block.strip()
        if STATUS_START in text and STATUS_END in text:
            before, remainder = text.split(STATUS_START, 1)
            _old, after = remainder.split(STATUS_END, 1)
            return f"{before}{block}{after}"
        if cls.is_wholly_hub_owned_body(text):
            return block + "\n"
        # External / inbox-authored: keep user text; Hub status at the top.
        user = text.strip()
        if not user:
            return block + "\n"
        return f"{block}\n\n{user}\n"

    def render_status_block(self, thread: Thread) -> str:
        """Thread-scoped Hub status (not project-wide PROGRESS.md)."""
        lines = [
            STATUS_START,
            "### ADHD Hub",
            "",
            f"**Title:** {thread.summary.strip() or '(untitled)'}",
            "",
        ]
        if thread.goal:
            lines.extend(["**Goal**", "", thread.goal.strip(), ""])
        if thread.focus:
            lines.extend(["**Focus**", "", thread.focus.strip(), ""])
        next_steps = list(thread.next_steps or [])[:3]
        if next_steps:
            lines.append("**Next**")
            lines.append("")
            for i, step in enumerate(next_steps, start=1):
                lines.append(f"{i}. {step}")
            lines.append("")
        if thread.blocked_reason and thread.blocked_reason.strip():
            lines.extend(["**Blocked**", "", thread.blocked_reason.strip(), ""])
        if thread.resume_step and thread.resume_step.strip():
            lines.extend(["**Resume**", "", thread.resume_step.strip(), ""])
        lines.extend(
            [
                f"- status: `{thread.status.value}`",
                f"- Hub thread: `{thread.id}`",
                f"- Project: `{thread.project_slug or '-'}`",
                f"- Updated: `{thread.updated_at.isoformat()}`",
            ]
        )
        if thread.source_tool or thread.origin:
            lines.append(f"- source: `{thread.source_tool or thread.origin}`")
        if thread.project_slug:
            prog_url = self._wiki_config.file_web_url(
                f"projects/{thread.project_slug}/PROGRESS.md"
            )
            if prog_url:
                lines.append(f"- Project progress (optional): [{prog_url}]({prog_url})")
        lines.extend(["", STATUS_END])
        return "\n".join(lines)

    def _issue_body(self, thread: Thread) -> str:
        """Full body for Hub-created issues (wholly Hub-owned)."""
        return self.render_status_block(thread).rstrip() + "\n"

    def merge_issue_body(self, existing: str | None, thread: Thread) -> str:
        block = self.render_status_block(thread)
        if self.is_wholly_hub_owned_body(existing):
            return block.rstrip() + "\n"
        return self.upsert_status_block(existing, block)

    def _maybe_add_to_project(self, client: httpx.Client, issue: dict[str, Any]) -> None:
        try:
            if self.config.provider == ForgeProvider.github and self.config.project_number:
                self._github_add_project_v2(client, issue)
            elif self.config.provider == ForgeProvider.gitea and self.config.project_id:
                self._gitea_add_project(client, issue)
        except Exception:
            log.exception("project attach failed (issue still synced)")

    def _github_add_project_v2(self, client: httpx.Client, issue: dict[str, Any]) -> None:
        node_id = issue.get("node_id")
        if not node_id:
            return
        q = """
        query($login:String!, $number:Int!) {
          user(login:$login) { projectV2(number:$number) { id } }
          organization(login:$login) { projectV2(number:$number) { id } }
        }
        """
        resp = client.post(
            "https://api.github.com/graphql",
            headers=self._headers(),
            json={
                "query": q,
                "variables": {
                    "login": self.config.owner,
                    "number": self.config.project_number,
                },
            },
        )
        resp.raise_for_status()
        data = resp.json().get("data") or {}
        project = (data.get("user") or {}).get("projectV2") or (
            (data.get("organization") or {}).get("projectV2")
        )
        if not project:
            log.warning(
                "GitHub project #%s not found for %s",
                self.config.project_number,
                self.config.owner,
            )
            return
        mutation = """
        mutation($project:ID!, $content:ID!) {
          addProjectV2ItemById(input:{projectId:$project, contentId:$content}) {
            item { id }
          }
        }
        """
        m = client.post(
            "https://api.github.com/graphql",
            headers=self._headers(),
            json={
                "query": mutation,
                "variables": {"project": project["id"], "content": node_id},
            },
        )
        if m.status_code >= 400:
            log.warning("addProjectV2ItemById failed: %s", m.text[:300])

    def _gitea_add_project(self, client: httpx.Client, issue: dict[str, Any]) -> None:
        number = issue.get("number")
        pid = self.config.project_id
        if not number or not pid:
            return
        urls = [
            f"{self.config.api_root()}/repos/{self.config.owner}/{self.config.repo}/issues/{number}/projects/{pid}",
            f"{self.config.api_root()}/projects/{pid}/issues",
        ]
        for url in urls:
            resp = client.post(
                url,
                headers=self._headers(),
                json={
                    "index": number,
                    "owner": self.config.owner,
                    "repo": self.config.repo,
                },
            )
            if resp.status_code < 400:
                return
        log.warning("Gitea project attach failed for issue %s", number)

    # --- Cloud-agent inbox: forge issues → Hub threads ---

    def _hub_label(self) -> str:
        labels = self.config.issue_labels or ["adhd-hub"]
        return labels[0]

    def _synced_label(self) -> str:
        return (self.config.board_inbox_synced_label or "adhd-hub-synced").strip()

    def _allowed_authors(self) -> set[str]:
        return {
            name.casefold()
            for name in (self.config.board_inbox_authors or [])
            if isinstance(name, str) and name.strip()
        }

    @staticmethod
    def _issue_author_login(raw: dict[str, Any]) -> str | None:
        user = raw.get("user")
        if not isinstance(user, dict):
            return None
        for key in ("login", "username", "name"):
            value = user.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def title_matches_inbox_prefix(title: str | None) -> bool:
        """True when the issue title starts with ``[ADHD]`` (case-insensitive)."""
        if not isinstance(title, str):
            return False
        return bool(_INBOX_TITLE_PREFIX.match(title))

    @staticmethod
    def _issue_label_names(raw: dict[str, Any]) -> set[str]:
        names: set[str] = set()
        for lab in raw.get("labels") or []:
            name = lab.get("name") if isinstance(lab, dict) else str(lab)
            if isinstance(name, str) and name:
                names.add(name)
        return names

    def _matches_inbox_selector(
        self, raw: dict[str, Any], *, hub_label: str, names: set[str]
    ) -> bool:
        """Hub label OR ``[ADHD]`` title prefix (label is optional)."""
        if hub_label and hub_label in names:
            return True
        title = raw.get("title")
        return self.title_matches_inbox_prefix(title if isinstance(title, str) else None)

    def list_inbox_issues(self, *, state: str = "open", limit: int = 50) -> list[dict[str, Any]]:
        """List open forge issues for the cloud mailbox.

        An issue matches when the author is allowlisted **and** either:

        - it has the configured hub label (``adhd-hub`` by default), or
        - its title starts with ``[ADHD]`` (case-insensitive; optional
          whitespace after ``]``).

        Listing strategy: ``GET /repos/{owner}/{repo}/issues?state=open`` with
        pagination, then filter locally. GitHub uses ``per_page=100`` (max 10
        pages). Gitea uses ``limit=50`` and ``type=issues`` (Gitea's page-size
        max). We do **not** pass GitHub's ``labels=`` query (that hid
        title-only issues) and we do **not** use Search/GraphQL (Search is
        eventually consistent; GraphQL needs extra scope).

        Fail closed: empty ``board_inbox_authors`` yields no candidates.
        """
        if not (self.config.enabled() and self.config.board_enabled):
            return []
        allowed = self._allowed_authors()
        if not allowed:
            log.info("forge inbox: skipping list — board_inbox_authors is empty (fail closed)")
            return []
        hub_label = self._hub_label()
        out: list[dict[str, Any]] = []
        with httpx.Client(timeout=30.0) as client:
            for page in range(1, _INBOX_LIST_MAX_PAGES + 1):
                params: dict[str, Any] = {"state": state, "page": page}
                if self.config.provider == ForgeProvider.gitea:
                    page_size = _INBOX_GITEA_PER_PAGE
                    params["limit"] = page_size
                    params["type"] = "issues"
                else:
                    page_size = _INBOX_LIST_PER_PAGE
                    params["per_page"] = page_size
                resp = client.get(self._issues_url(), headers=self._headers(), params=params)
                if resp.status_code >= 400:
                    log.warning(
                        "list inbox issues failed: %s %s", resp.status_code, resp.text[:300]
                    )
                    resp.raise_for_status()
                items = resp.json()
                if not isinstance(items, list) or not items:
                    break
                for raw in items:
                    if not isinstance(raw, dict):
                        continue
                    # GitHub PRs include a dict; Gitea issues serialize pull_request: null.
                    if raw.get("pull_request") is not None:
                        continue
                    author = self._issue_author_login(raw)
                    if not author or author.casefold() not in allowed:
                        continue
                    names = self._issue_label_names(raw)
                    if not self._matches_inbox_selector(raw, hub_label=hub_label, names=names):
                        continue
                    out.append(raw)
                    if len(out) >= limit:
                        return out
                if len(items) < page_size:
                    break
        return out

    def get_issue(self, number: int) -> dict[str, Any]:
        """Fetch one linked issue, including closed issues, for manual refresh."""
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(self._issue_url(number), headers=self._headers())
            if resp.status_code >= 400:
                resp.raise_for_status()
            data = resp.json()
        if not isinstance(data, dict) or data.get("pull_request") is not None:
            raise ValueError("source_issue_invalid")
        return data

    def _issue_api_base(
        self,
        number: int,
        *,
        owner: str | None = None,
        repo: str | None = None,
    ) -> str:
        own = (owner or self.config.owner or "").strip()
        rep = (repo or self.config.repo or "").strip()
        return f"{self.config.api_root()}/repos/{own}/{rep}/issues/{number}"

    @staticmethod
    def _comment_author(raw: dict[str, Any]) -> str:
        user = raw.get("user") or raw.get("author") or {}
        if isinstance(user, dict):
            return str(user.get("login") or user.get("username") or user.get("name") or "").strip()
        return str(user or "").strip()

    @staticmethod
    def _last_page_from_link(link_header: str | None) -> int | None:
        if not link_header:
            return None
        for part in link_header.split(","):
            lowered = part.casefold()
            if 'rel="last"' not in lowered and "rel='last'" not in lowered:
                continue
            match = re.search(r"[?&]page=(\d+)", part)
            if match:
                return int(match.group(1))
        return None

    def list_issue_comments(
        self,
        number: int,
        *,
        owner: str | None = None,
        repo: str | None = None,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        """List issue comments newest-first (GitHub + Gitea Issues REST)."""
        if not self.config.enabled() or not self.config.token:
            return []
        url = f"{self._issue_api_base(number, owner=owner, repo=repo)}/comments"
        page_size = min(100, max(1, limit))
        max_pages = 5

        def _normalize(raw: dict[str, Any]) -> dict[str, Any] | None:
            remote_id = raw.get("id")
            if remote_id is None:
                return None
            return {
                "remote_id": str(remote_id),
                "kind": "comment",
                "author": self._comment_author(raw),
                "body": str(raw.get("body") or ""),
                "created_at": str(raw.get("created_at") or raw.get("created") or ""),
                "html_url": str(raw.get("html_url") or raw.get("url") or ""),
            }

        out: list[dict[str, Any]] = []
        with httpx.Client(timeout=20.0) as client:
            first = client.get(
                url,
                headers=self._headers(),
                params={"per_page": page_size, "page": 1, "limit": page_size},
            )
            if first.status_code >= 400:
                log.warning(
                    "list issue comments failed: %s %s",
                    first.status_code,
                    first.text[:200],
                )
                first.raise_for_status()
            first_items = first.json()
            if not isinstance(first_items, list):
                return []
            last_page = self._last_page_from_link(first.headers.get("Link")) or 1
            if len(first_items) < page_size:
                last_page = 1
            # Walk from the end so busy issues still surface recent comments.
            start_page = max(1, last_page - max_pages + 1)
            pages = list(range(start_page, last_page + 1))
            for page in pages:
                if page == 1:
                    items = first_items
                else:
                    resp = client.get(
                        url,
                        headers=self._headers(),
                        params={"per_page": page_size, "page": page, "limit": page_size},
                    )
                    if resp.status_code >= 400:
                        log.warning(
                            "list issue comments failed: %s %s",
                            resp.status_code,
                            resp.text[:200],
                        )
                        resp.raise_for_status()
                    items = resp.json()
                    if not isinstance(items, list):
                        break
                for raw in items:
                    if isinstance(raw, dict):
                        row = _normalize(raw)
                        if row:
                            out.append(row)
        out.sort(key=lambda row: row.get("created_at") or "", reverse=True)
        return out[:limit]

    def list_issue_timeline(
        self,
        number: int,
        *,
        owner: str | None = None,
        repo: str | None = None,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        """Light issue timeline/events slice when the forge exposes it cheaply."""
        if not self.config.enabled() or not self.config.token:
            return []
        base = self._issue_api_base(number, owner=owner, repo=repo)
        # GitHub timeline; Gitea often 404s — fail soft.
        url = f"{base}/timeline"
        headers = dict(self._headers())
        if self.config.provider == ForgeProvider.github:
            headers["Accept"] = "application/vnd.github+json"
        interesting = {
            "labeled",
            "unlabeled",
            "closed",
            "reopened",
            "cross-referenced",
            "referenced",
            "renamed",
            "assigned",
            "unassigned",
        }
        out: list[dict[str, Any]] = []
        page_size = min(30, max(limit, 10))
        try:
            with httpx.Client(timeout=15.0) as client:
                first = client.get(
                    url,
                    headers=headers,
                    params={"per_page": page_size, "page": 1},
                )
                if first.status_code == 404:
                    return []
                if first.status_code >= 400:
                    log.warning(
                        "list issue timeline failed: %s %s",
                        first.status_code,
                        first.text[:200],
                    )
                    return []
                first_items = first.json()
                if not isinstance(first_items, list):
                    return []
                last_page = self._last_page_from_link(first.headers.get("Link")) or 1
                if len(first_items) < page_size:
                    last_page = 1
                start_page = max(1, last_page - 2)
                for page in range(start_page, last_page + 1):
                    if page == 1:
                        items = first_items
                    else:
                        resp = client.get(
                            url,
                            headers=headers,
                            params={"per_page": page_size, "page": page},
                        )
                        if resp.status_code >= 400:
                            break
                        items = resp.json()
                        if not isinstance(items, list):
                            break
                    for raw in items:
                        if not isinstance(raw, dict):
                            continue
                        event = str(raw.get("event") or raw.get("type") or "").strip().casefold()
                        if event not in interesting:
                            continue
                        remote_id = (
                            raw.get("id")
                            or raw.get("node_id")
                            or f"{event}-{raw.get('created_at')}"
                        )
                        label = ""
                        if isinstance(raw.get("label"), dict):
                            label = str(raw["label"].get("name") or "")
                        out.append(
                            {
                                "remote_id": str(remote_id),
                                "kind": "timeline",
                                "author": self._comment_author(raw),
                                "body": label or event.replace("-", " "),
                                "event": event,
                                "created_at": str(raw.get("created_at") or ""),
                                "html_url": str(raw.get("html_url") or raw.get("url") or ""),
                            }
                        )
        except httpx.HTTPError as exc:
            log.warning("list issue timeline transport failed: %s", exc)
            return []
        out.sort(key=lambda row: row.get("created_at") or "", reverse=True)
        return out[:limit]

    def mark_issue_imported(
        self,
        number: int,
        *,
        thread_id: str,
        thread: Thread | None = None,
        close_remote: bool = False,
        stamp_synced_label: bool = False,
    ) -> dict[str, Any]:
        """Optionally close/stamp imported issues — never delete. Default: no close."""
        if not self._write_allowed(thread_id, number, thread):
            return {"skipped": True, "reason": "source_authority_changed"}
        synced = self._synced_label()
        with httpx.Client(timeout=30.0) as client:
            payload: dict[str, Any] = {}
            if close_remote:
                payload["state"] = "closed"
                payload["state_reason"] = "completed"
            if stamp_synced_label and synced:
                self._ensure_labels(client, [synced])
                labels = list(self.config.issue_labels or [])
                if synced not in labels:
                    labels.append(synced)
                get = client.get(self._issue_url(number), headers=self._headers())
                if get.status_code < 400:
                    current = {
                        (lab.get("name") if isinstance(lab, dict) else str(lab))
                        for lab in (get.json().get("labels") or [])
                    }
                    labels = sorted({*current, *labels})
                    payload["labels"] = labels
            if not payload:
                return {"updated": False, "number": number, "closed": False}
            if not self._write_allowed(thread_id, number, thread):
                return {"skipped": True, "reason": "source_authority_changed"}
            resp = client.patch(
                self._issue_url(number), headers=self._headers(), json=payload
            )
            if resp.status_code >= 400:
                log.warning(
                    "mark imported failed: %s %s", resp.status_code, resp.text[:300]
                )
                resp.raise_for_status()
            data = resp.json() if resp.content else {}
            return {
                "updated": True,
                "number": number,
                "closed": bool(close_remote),
                "url": data.get("html_url") or data.get("url"),
            }
