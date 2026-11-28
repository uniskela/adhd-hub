from __future__ import annotations

import json

import httpx
import pytest
from test_backlog import config, response

from adhd_hub.backlog import remote_forge
from adhd_hub.backlog.scanner import ForgeReader


@pytest.fixture
def forge():
    clients = []

    def create(transport, provider="github"):
        cfg = config(provider)
        client = httpx.Client(transport=httpx.MockTransport(transport), follow_redirects=True)
        clients.append(client)
        return remote_forge.RemoteForge(ForgeReader(cfg, client, lambda: False))

    yield create
    for client in clients:
        client.close()


@pytest.mark.parametrize(
    ("provider", "host"), [("github", "api.github.com"), ("gitea", "git.test")]
)
def test_remote_forge_uses_provider_specific_minimal_payloads(forge, provider, host):
    requests = []
    label = "hub: migrated/now"

    def transport(req):
        assert req.url.host == host
        path = req.url.raw_path.decode().split("?")[0]
        payload = json.loads(req.content) if req.content else None
        requests.append((req.method, path, payload, req.headers.get("If-Match")))
        if req.method == "GET":
            value = {"id": 81, "name": label}
            return response(value if provider == "github" else [value])
        return httpx.Response(204 if req.method == "DELETE" else 200)

    adapter = forge(transport, provider)
    label_id = adapter.lookup_label(label)
    adapter.add_label(5, label, label_id, etag='"issue:v1"')
    adapter.comment(5, "Approved text\n<!-- marker -->", etag='"issue:v2"')
    adapter.set_state(5, "closed", etag='"issue:v3"')
    adapter.set_state(5, "open", etag='W/"weak"')
    adapter.remove_label(5, label, label_id, etag='"issue:v5"')

    assert label_id == 81
    github = provider == "github"
    repo = "/repos/Demo/Board" if github else "/api/v1/repos/Demo/Board"
    issue = f"{repo}/issues/5"
    assert requests == [
        (
            "GET",
            f"{repo}/labels/hub%3A%20migrated%2Fnow" if github else f"{repo}/labels",
            None,
            None,
        ),
        ("POST", f"{issue}/labels", {"labels": [label if github else 81]}, None),
        ("POST", f"{issue}/comments", {"body": "Approved text\n<!-- marker -->"}, None),
        (
            "PATCH",
            issue,
            {"state": "closed", **({"state_reason": "not_planned"} if github else {})},
            '"issue:v3"' if github else None,
        ),
        ("PATCH", issue, {"state": "open"}, None),
        ("DELETE", f"{issue}/labels/{'hub%3A%20migrated%2Fnow' if github else '81'}", None, None),
    ]


@pytest.mark.parametrize(
    ("status", "headers", "body", "code", "ambiguous", "delay"),
    [
        (302, {"Location": "https://foreign.invalid/private"}, "private", "http_302", True, None),
        (503, {"Retry-After": "15"}, "private", "http_503", True, 15),
        (408, {}, "private", "http_408", True, None),
        (429, {"Retry-After": "7"}, "private", "rate_limited", False, 7),
        (403, {}, "Secondary rate limit: private", "rate_limited", False, None),
        (403, {"X-RateLimit-Remaining": "0"}, "private", "rate_limited", False, None),
        (403, {}, "Permission denied: private", "http_403", False, None),
        (404, {}, "private", "http_404", False, None),
        (412, {}, "private", "http_412", False, None),
        (422, {}, "private", "http_422", False, None),
    ],
)
def test_write_classifies_rejection_and_uncertain_delivery_without_retry(
    forge, status, headers, body, code, ambiguous, delay
):
    calls = []

    def transport(req):
        calls.append(req)
        return httpx.Response(status, headers=headers, text=body)

    with pytest.raises(remote_forge.RemoteWriteError) as failure:
        forge(transport).comment(5, "Approved text")
    assert (failure.value.code, failure.value.status_code) == (code, status)
    assert failure.value.ambiguous is ambiguous
    assert failure.value.retry_after == delay
    assert "private" not in str(failure.value)
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("error", "code"), [(httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "transport_error")]
)
def test_write_transport_failure_is_redacted_and_not_retried(forge, error, code):
    calls = []

    def transport(req):
        calls.append(req)
        raise error("private transport detail", request=req)

    with pytest.raises(remote_forge.RemoteWriteError) as failure:
        forge(transport).set_state(5, "closed")
    assert failure.value.ambiguous
    assert failure.value.status_code is None
    assert failure.value.code == code
    assert str(failure.value) == code
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("provider", "scope", "permissions", "allowed"),
    [
        ("github", None, None, True),
        ("github", "", {"push": False}, True),
        ("github", "repo", {"push": True}, True),
        ("github", "read:org", None, False),
        ("github", "public_repo", None, False),
        ("github", None, {"admin": False, "push": False, "triage": False}, False),
        ("github", None, {"admin": False, "push": False, "triage": True}, True),
        ("gitea", "read:issue, read:repository", None, False),
        ("gitea", "write:issue, read:repository", None, True),
        ("gitea", None, None, True),
    ],
)
def test_scope_preflight_fails_only_on_explicit_denial(
    forge, provider, scope, permissions, allowed
):
    def transport(req):
        assert req.method == "GET"
        assert req.url.path.endswith("/repos/Demo/Board")
        headers = {"X-OAuth-Scopes": scope} if scope is not None else {}
        return response(
            {"full_name": "demo/board", "private": True, "permissions": permissions},
            headers=headers,
        )

    adapter = forge(transport, provider)
    if allowed:
        adapter.check_write_scope()
    else:
        with pytest.raises(remote_forge.RemoteWriteError, match="write_scope_denied"):
            adapter.check_write_scope()


def test_gitea_existing_label_lookup_paginates_on_configured_host(forge):
    def transport(req):
        assert req.method == "GET"
        assert req.url.host == "git.test"
        assert req.url.path.endswith("/repos/Demo/Board/labels")
        if req.url.params["page"] == "1":
            return response(
                [{"id": 1, "name": "other"}],
                headers={"Link": '<https://foreign.invalid/ignored>; rel="next"'},
            )
        return response([{"id": 2, "name": "ready"}])

    assert forge(transport, "gitea").lookup_label("ready") == 2


@pytest.mark.parametrize("name", ["..", "a/../b", "", "label\n"])
def test_invalid_label_cannot_reach_a_forge_endpoint(forge, name):
    def transport(_):
        pytest.fail("invalid label reached transport")

    with pytest.raises(remote_forge.RemoteWriteError, match="invalid_label"):
        forge(transport).add_label(5, name, 8)


def test_missing_label_is_never_created(forge):
    def transport(req):
        assert req.method == "GET"
        return httpx.Response(404)

    with pytest.raises(remote_forge.RemoteWriteError, match="label_not_found"):
        forge(transport).lookup_label("missing")


def test_gitea_exclusive_label_would_change_another_label(forge):
    def transport(req):
        assert req.method == "GET"
        return response([{"id": 8, "name": "stage/migrated", "exclusive": True}])

    with pytest.raises(remote_forge.RemoteWriteError, match="label_exclusive"):
        forge(transport, "gitea").lookup_label("stage/migrated")


@pytest.mark.parametrize("number", [False, "3/labels/5", 0, 2**63])
def test_issue_number_is_validated_before_transport(forge, number):
    def transport(_):
        pytest.fail("invalid issue number reached transport")

    with pytest.raises(remote_forge.RemoteWriteError, match="invalid_issue_number"):
        forge(transport).comment(number, "Approved text")
