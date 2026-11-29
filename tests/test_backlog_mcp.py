from adhd_hub.mcp_app import build_mcp

pytest_plugins = ["test_backlog_migration"]

NAMES = {
    "scan_backlog",
    "get_backlog_scan",
    "draft_backlog_plan",
    "get_backlog_plan",
    "update_backlog_plan_item",
    "preview_backlog_plan",
    "request_backlog_plan_apply",
    "get_backlog_operation",
    "backlog_history",
    "preview_backlog_recovery",
    "thread_sources",
    "get_backlog_policy",
    "backlog_health",
}


async def test_enabled_backlog_catalog_is_agent_safe(sandbox):
    api, _, _ = sandbox
    server = build_mcp(api.hub)
    tools = {tool.name: tool for tool in await server.list_tools()}
    assert {name for name in tools if "backlog" in name or name == "thread_sources"} == NAMES
    for name in NAMES:
        tool = tools[name]
        assert not tool.annotations.destructive_hint
        assert "schema_version" in tool.output_schema["properties"]
        assert "error" in tool.output_schema["properties"]
        assert all(
            field["description"] for field in tool.input_schema.get("properties", {}).values()
        )
    edit = tools["update_backlog_plan_item"].input_schema["properties"]
    assert "protection_override" not in edit
    assert "accept_ai" not in edit
    assert tools["preview_backlog_recovery"].annotations.read_only_hint
    assert tools["preview_backlog_recovery"].annotations.open_world_hint
    assert not tools["scan_backlog"].annotations.read_only_hint
    assert "items" in tools["get_backlog_scan"].output_schema["properties"]
    assert "policy" in tools["get_backlog_policy"].output_schema["properties"]
    assert "backlog_health" in tools["session_digest"].output_schema["properties"]


async def test_agent_can_prepare_and_inspect_but_cannot_approve(sandbox):
    from test_backlog_migration import _approve, _ok, _wait

    api, forge, _ = sandbox
    server = build_mcp(api.hub)

    async def call(name, **arguments):
        result = await server.call_tool(name, arguments)
        assert not result.is_error, result
        return result.structured_content

    assert (await call("scan_backlog", project_slug="elsewhere"))[
        "error"
    ] == "forge_target_unresolved"
    scan = await call("scan_backlog", project_slug="demo")
    scan_id = scan["scan_id"]
    assert api.hub.wait_forge_job(scan["job_id"], timeout=5)["status"] == "done"
    scanned = await call("get_backlog_scan", scan_id=scan_id)
    assert (await call("get_backlog_scan", scan_id=scan_id, cursor="")) == scanned
    [recommendation] = scanned["items"]
    number = recommendation["issue"]["identity"]["number"]
    assert scanned["scan"]["status"] == "completed"
    assert "relationship" in recommendation["deterministic"]
    assert (await call("get_backlog_scan", scan_id=scan_id, cursor="garbage"))[
        "error"
    ] == "invalid_cursor"
    assert (await call("backlog_history", project_slug="demo"))["operations"] == []
    assert (await call("get_backlog_policy", project_slug="demo"))["policy"]["version"] == 1
    assert (await call("backlog_health", project_slug="demo"))["items"][0]["scan_id"] == scan_id

    draft = (await call("draft_backlog_plan", scan_id=scan_id))["plan"]
    plan_id = draft["plan_id"]
    updated = (
        await call(
            "update_backlog_plan_item",
            plan_id=plan_id,
            issue_number=number,
            expected_version=draft["version"],
            disposition="migrate",
            proposed_fields={"title": "Reviewed checkpoint"},
        )
    )["plan"]
    assert updated["version"] == draft["version"] + 1
    assert (await call("get_backlog_plan", plan_id=plan_id))["plan"] == updated
    preview = (await call("preview_backlog_plan", plan_id=plan_id))["preview"]
    asked = await call("request_backlog_plan_apply", plan_id=plan_id)
    assert asked["approval_hash"] == preview["approval_hash"]
    assert asked == await call("request_backlog_plan_apply", plan_id=plan_id)
    assert (await call("backlog_history"))["operations"] == []
    assert "error" in await call("preview_backlog_recovery", plan_id=plan_id, issue_number=number)

    [action] = _ok(api.agent.get("/api/pending-actions"))
    assert action["id"] == asked["action_id"]
    attempted = api.agent.post(
        f"/api/pending-actions/{action['id']}/approve",
        json={"confirm_backlog_plan": True, "approval_hash": asked["approval_hash"]},
    )
    assert attempted.status_code == 403
    operation = _wait(api, _ok(_approve(api, action)))
    assert operation["status"] == "completed"
    assert operation["project_slug"] == "demo"
    observed = (await call("get_backlog_operation", operation_id=operation["id"]))["operation"]
    assert observed == operation
    history = await call("backlog_history", plan_id=plan_id)
    assert history == _ok(api.agent.get("/api/backlog/history", params={"project_slug": "demo"}))
    assert history["operations"][0]["id"] == operation["id"]
    assert (await call("backlog_history", project_slug="elsewhere"))["operations"] == []

    thread_id = preview["items"][0]["thread_id"]
    [source] = (await call("thread_sources", thread_id=thread_id))["links"]
    assert source["issue_number"] == number
    undo = await call("preview_backlog_recovery", plan_id=plan_id, issue_number=number)
    assert undo["preview"]["items"][0]["preview"]["action"] == "dismiss"
    assert _ok(api.agent.get("/api/pending-actions")) == []
    assert all(method == "GET" for method, _, _ in forge.calls)
