from __future__ import annotations

import re
import time
from urllib.parse import quote

import httpx

from adhd_hub.backlog.scanner import (
    ForgeReader,
    ScanReadError,
    _retry_delay,
    more_pages,
    repository_for,
)
from adhd_hub.forge.config import ForgeProvider
from adhd_hub.forge.repo_sync import _headers

_STRONG_ETAG = re.compile(r'"[\x21\x23-\x7e]{1,256}"')
_LABEL_PAGE_SIZE = 50
_LABEL_PAGES = 20


class RemoteWriteError(Exception):
    """A redacted rejection or a write whose outcome must be read back."""

    def __init__(
        self,
        code: str,
        status_code: int | None = None,
        *,
        ambiguous: bool = False,
        retry_after: int | None = None,
    ):
        super().__init__(code)
        self.code = code
        self.status_code = status_code
        self.ambiguous = ambiguous
        self.retry_after = retry_after


def _label_segment(name: str) -> str:
    if (
        not isinstance(name, str)
        or not name
        or name != name.strip()
        or not name.isprintable()
        or "\\" in name
        or any(part in {".", ".."} for part in name.split("/"))
    ):
        raise RemoteWriteError("invalid_label")
    return quote(name, safe="")


def _valid_id(value) -> bool:
    return type(value) is int and 0 < value < 2**63


def _read_failure(exc: ScanReadError) -> RemoteWriteError:
    status = int(exc.code.removeprefix("http_")) if re.fullmatch(r"http_\d{3}", exc.code) else None
    return RemoteWriteError(exc.code, status, retry_after=exc.retry_after)


def _label_id(row: dict) -> int:
    label_id = row.get("id")
    if not _valid_id(label_id):
        raise RemoteWriteError("invalid_payload")
    # Gitea exclusive labels can implicitly remove a label in the same scope.
    if row.get("exclusive") is True:
        raise RemoteWriteError("label_exclusive")
    return label_id


class RemoteForge:
    """Send approved mutations to the validated repository. The caller verifies their effects."""

    def __init__(self, reader: ForgeReader):
        try:
            self.repository = repository_for(reader.cfg)
        except ValueError:
            raise RemoteWriteError("forge_target_unresolved") from None
        self.reader = reader
        self.repository_url = f"{reader.cfg.api_root()}/repos/{reader.cfg.owner}/{reader.cfg.repo}"
        self.github = reader.cfg.provider == ForgeProvider.github

    def _get(self, url: str, expected, params: dict | None = None):
        try:
            response = self.reader.get(url, params)
            return response, self.reader.json(response, expected)
        except ScanReadError as exc:
            raise _read_failure(exc) from None
        except RecursionError:
            raise RemoteWriteError("invalid_payload") from None

    def _issue_url(self, number: int) -> str:
        if not _valid_id(number):
            raise RemoteWriteError("invalid_issue_number")
        return f"{self.repository_url}/issues/{number}"

    def check_write_scope(self) -> None:
        response, repository = self._get(self.repository_url, dict)
        full_name = repository.get("full_name")
        expected = f"{self.repository.owner}/{self.repository.repo}"
        if not isinstance(full_name, str) or full_name.casefold() != expected:
            raise RemoteWriteError("repository_mismatch")
        if repository.get("archived") is True or repository.get("disabled") is True:
            raise RemoteWriteError("write_scope_denied")

        # Fine-grained tokens and some Gitea versions omit these fields.
        scopes = {
            scope.strip().casefold()
            for scope in response.headers.get("X-OAuth-Scopes", "").split(",")
            if scope.strip()
        }
        if self.github:
            private = repository.get("private") is True or repository.get("visibility") in (
                "internal",
                "private",
            )
            if scopes and "repo" not in scopes and ("public_repo" not in scopes or private):
                raise RemoteWriteError("write_scope_denied")
            permissions = repository.get("permissions")
            if (
                isinstance(permissions, dict)
                and all(permissions.get(name) is False for name in ("admin", "push", "triage"))
                and permissions.get("maintain") is not True
            ):
                raise RemoteWriteError("write_scope_denied")
        elif scopes and scopes.isdisjoint(
            {"all", "issue", "repository", "write:issue", "write:repository"}
        ):
            raise RemoteWriteError("write_scope_denied")

    def lookup_label(self, name: str) -> int:
        segment = _label_segment(name)
        url = f"{self.repository_url}/labels"
        if self.github:
            try:
                _, label = self._get(f"{url}/{segment}", dict)
            except RemoteWriteError as exc:
                if exc.status_code == 404:
                    raise RemoteWriteError("label_not_found", 404) from None
                raise
            returned = label.get("name")
            if not isinstance(returned, str) or returned.casefold() != name.casefold():
                raise RemoteWriteError("invalid_payload")
            return _label_id(label)

        for page in range(1, _LABEL_PAGES + 1):
            response, labels = self._get(url, list, {"limit": _LABEL_PAGE_SIZE, "page": page})
            for label in labels:
                if not isinstance(label, dict):
                    raise RemoteWriteError("invalid_payload")
                if label.get("name") == name:
                    return _label_id(label)
            if not more_pages(response, len(labels), _LABEL_PAGE_SIZE):
                raise RemoteWriteError("label_not_found", 404)
        raise RemoteWriteError("label_lookup_incomplete")

    def _write(
        self, method: str, url: str, *, payload: dict | None = None, etag: str | None = None
    ) -> None:
        headers = _headers(self.reader.cfg)
        if self.github and isinstance(etag, str) and _STRONG_ETAG.fullmatch(etag):
            # Providers can ignore conditional writes. The caller still reads back the result.
            headers["If-Match"] = etag
        try:
            self.reader.check()
        except ScanReadError as exc:
            raise _read_failure(exc) from None
        try:
            response = self.reader.client.request(
                method,
                url,
                headers=headers,
                json=payload,
                auth=None,
                follow_redirects=False,
                timeout=min(10.0, max(0.001, self.reader.deadline - time.monotonic())),
            )
        except httpx.TimeoutException:
            raise RemoteWriteError("timeout", ambiguous=True) from None
        except httpx.HTTPError:
            raise RemoteWriteError("transport_error", ambiguous=True) from None

        status = response.status_code
        if status in {200, 201, 204}:
            return
        delay = _retry_delay(response)
        if status == 429 or (
            status == 403
            and (
                delay is not None
                or response.headers.get("X-RateLimit-Remaining") == "0"
                or "rate limit" in response.text[:1000].casefold()
            )
        ):
            raise RemoteWriteError("rate_limited", status, retry_after=delay)
        raise RemoteWriteError(
            f"http_{status}",
            status,
            ambiguous=status < 400 or status == 408 or status >= 500,
            retry_after=delay,
        )

    def add_label(self, number: int, name: str, label_id: int, *, etag: str | None = None) -> None:
        _label_segment(name)
        if not _valid_id(label_id):
            raise RemoteWriteError("invalid_label")
        self._write(
            "POST",
            f"{self._issue_url(number)}/labels",
            payload={"labels": [name if self.github else label_id]},
        )

    def remove_label(
        self, number: int, name: str, label_id: int, *, etag: str | None = None
    ) -> None:
        segment = _label_segment(name)
        if not _valid_id(label_id):
            raise RemoteWriteError("invalid_label")
        self._write(
            "DELETE", f"{self._issue_url(number)}/labels/{segment if self.github else label_id}"
        )

    def comment(self, number: int, body: str, *, etag: str | None = None) -> None:
        if not isinstance(body, str) or not body.strip():
            raise RemoteWriteError("invalid_comment")
        try:
            body.encode("utf-8")
        except UnicodeEncodeError:
            raise RemoteWriteError("invalid_comment") from None
        self._write("POST", f"{self._issue_url(number)}/comments", payload={"body": body})

    def set_state(self, number: int, state: str, *, etag: str | None = None) -> None:
        if state not in ("open", "closed"):
            raise RemoteWriteError("invalid_state")
        payload = {"state": state}
        if self.github and state == "closed":
            payload["state_reason"] = "not_planned"
        # The issue ETag belongs to this endpoint, while labels and comments are subresources.
        self._write("PATCH", self._issue_url(number), payload=payload, etag=etag)
