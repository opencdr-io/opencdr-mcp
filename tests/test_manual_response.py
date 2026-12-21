"""Real MCP confirmation and ocdr IAM clients, synthetic transport only."""

import asyncio
import io
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from botocore.credentials import Credentials
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import ElicitResult
from opencdr_deploy import core_api, fleet_api

from opencdr_mcp import manual_response as responses
from opencdr_mcp import server
from opencdr_mcp.fleet import FleetError

SCOPE = {
    "version": 1,
    "workspace_id": "a" * 64,
    "account_id": "111111111111",
    "agent_id": "test-agent",
    "region": "us-east-1",
    "stage": "dev",
}
DEPLOYMENT = {"account_id": SCOPE["account_id"], "home_region": "us-east-1", "stage": "dev"}
REGISTRATION = {
    **{k: SCOPE[k] for k in ("agent_id", "account_id", "region", "stage")},
    "enabled": True,
    "rev": 3,
    "auth_mode": "iam",
    "allow_writes": False,
    "api_url": "https://core123456.execute-api.us-east-1.amazonaws.com/dev",
}
MANAGER = {
    "url": "https://test123456.execute-api.us-east-1.amazonaws.com/dev",
    "region": "us-east-1",
    "stage": "dev",
    "security_account_id": "222222222222",
    "aws_profile": "reader",
    "access": "observer",
}
CORE = {
    "url": REGISTRATION["api_url"],
    "deployment": DEPLOYMENT,
    "aws_profile": "reader",
    "auth_mode": "iam",
    "access": "observer",
}


@pytest.fixture(params=["core", "fleet"])
def connection(monkeypatch, request, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in tuple(os.environ):
        if key.startswith("OPENCDR_"):
            monkeypatch.delenv(key)
    fleet = request.param == "fleet"
    config = {"mode": "fleet", "fleet": dict(MANAGER)} if fleet else dict(CORE)
    monkeypatch.setattr(responses.client, "_load_config", lambda: config)
    monkeypatch.setenv("OPENCDR_MCP_PROFILE", "responder")
    monkeypatch.setenv("OPENCDR_RESPONSE_PROFILE", "requester")
    monkeypatch.setenv("OPENCDR_RESPONSE_WORKSPACE_ID", SCOPE["workspace_id"])
    if not fleet:
        monkeypatch.setenv("OPENCDR_RESPONSE_AGENT_ID", SCOPE["agent_id"])
    system = SimpleNamespace(
        requests=[],
        rows={},
        config=config,
        agent=SCOPE["agent_id"] if fleet else None,
        fault=None,
        record=dict(REGISTRATION),
    )

    def session(profile_name, region_name):
        assert region_name == "us-east-1"
        assert profile_name in {"reader", "requester", "peer"}
        client = Mock()
        client.get_credentials.return_value = Credentials(profile_name, "synthetic")
        return client

    monkeypatch.setattr(core_api, "open_session", session)
    monkeypatch.setattr(fleet_api, "aws_session", lambda c: session(c["aws_profile"], c["region"]))

    def dispatch(request):
        url = urlsplit(request.full_url)
        assert url.hostname == urlsplit(MANAGER["url"] if fleet else CORE["url"]).hostname
        signed = request.get_header("Authorization")
        assert signed.startswith("AWS4-HMAC-SHA256 ")
        if request.get_method() == "GET":
            assert "Credential=reader/" in signed
            if not fleet:
                assert url.path == "/dev/management/observer/status"
                return {
                    "product": "OpenCDR Core",
                    "deployment": DEPLOYMENT,
                    "management_contract_version": "2.0.0",
                    "capabilities": {"iam_management": True},
                }
            if url.path == "/dev/management/observer/v1/status":
                return {
                    "product": "OpenCDR Fleet Manager",
                    "fleet_contract_version": "1.0.0",
                    "deployment": {**DEPLOYMENT, "account_id": MANAGER["security_account_id"]},
                }
            assert url.path == "/dev/management/observer/v1/agents/test-agent"
            return {"agent": system.record}

        assert request.get_method() == "POST"
        prefix = "/dev/management/responder/v1/"
        if fleet:
            prefix += "agents/test-agent/"
        path, action = url.path.rsplit("/", 1)
        assert path == prefix + "manual-requests"
        profile = os.environ["OPENCDR_RESPONSE_PROFILE"]
        assert f"Credential={profile}/" in signed
        body = json.loads(request.data)
        rid = body["request_id"]
        assert {k: body[k] for k in SCOPE} == SCOPE
        assert (
            set(body)
            == set(SCOPE)
            | {"request_id"}
            | {
                "prepare": {"detection_id", "choice", "operation", "original_request_id"},
                "status": set(),
                "approve": {"review_digest"},
                "execute": {"review_digest"},
            }[action]
        )
        system.requests.append(action)
        if action == "prepare":
            assert profile == "requester"
            system.rows[rid] = {
                **body,
                "state": "awaiting_approval",
                "require_peer": True,
                "verified": False,
                "reversible": False,
                "expires_at": int(time.time()) + 180,
                "user_name": "example-user",
                "key_suffix": "AB12",
                "review_digest": rid[::-1],
            }
        row = system.rows[rid]
        if action == "approve":
            assert profile == "peer" and row["state"] == "awaiting_approval"
            row["state"] = "ready"
        if action == "execute":
            assert profile == "requester" and row["state"] == "ready"
            row.update(state="succeeded", verified=True, reversible=row["operation"] == "execute")
            if row["original_request_id"]:
                system.rows[row["original_request_id"]]["reversible"] = False
        if system.fault == action:
            raise TimeoutError("synthetic-private-error")
        return row

    def send(request, **kwargs):
        data = io.BytesIO(json.dumps(dispatch(request)).encode())
        data.code = 200
        return data

    monkeypatch.setattr(core_api, "open_request", send)
    monkeypatch.setattr(fleet_api, "open_request", send)
    return system


def prepare(c):
    review = server.opencdr_response_prepare("event-1", "created-key", c.agent)
    return review["request_id"], review["review_digest"]


def test_review_execute_and_verified_rollback_via_mcp(connection, monkeypatch):
    c = connection
    session = FastMCP("response-test")
    for fn in (server.opencdr_response_approve, server.opencdr_response_execute):
        session.tool()(fn)
    prompts = []

    async def confirm(context, params):
        prompts.append(params.message)
        assert params.requestedSchema["required"] == ["confirm"]
        return ElicitResult(action="accept", content={"confirm": True})

    async def run():
        async with create_connected_server_and_client_session(
            session, elicitation_callback=confirm
        ) as host:
            for tool in (await host.list_tools()).tools:
                assert set(tool.inputSchema["properties"]) == {
                    "request_id",
                    "review_digest",
                    "agent_id",
                }
            rid, digest = prepare(c)
            first = rid
            for operation in ("execute", "rollback"):
                if operation == "rollback":
                    review = server.opencdr_response_rollback_prepare(first, c.agent)
                    rid, digest = review["request_id"], review["review_digest"]
                    assert first == review["original_request_id"] != rid
                fields = {"request_id": rid, "review_digest": digest, "agent_id": c.agent}
                monkeypatch.setenv("OPENCDR_RESPONSE_PROFILE", "peer")
                approval = await host.call_tool("opencdr_response_approve", fields)
                assert not approval.isError and approval.structuredContent["state"] == "ready"
                assert not approval.structuredContent["verified"]
                monkeypatch.setenv("OPENCDR_RESPONSE_PROFILE", "requester")
                result = await host.call_tool("opencdr_response_execute", fields)
                assert not result.isError and result.structuredContent["verified"] is True
                assert result.structuredContent["operation"] == operation
            with pytest.raises(FleetError, match="reversible"):
                server.opencdr_response_rollback_prepare(first, c.agent)

    asyncio.run(run())
    assert len(prompts) == 4
    assert all("111111111111" in p and "AB12" in p and "example-user" in p for p in prompts)
    assert "Disable" in prompts[1] and "Re-enable" in prompts[3]
    assert c.requests.count("execute") == 2


class Host:
    def __init__(self, action="accept", confirm=True):
        self.action, self.confirm = action, confirm
        self.shown = 0

    async def elicit(self, **kwargs):
        self.shown += 1
        return SimpleNamespace(action=self.action, data=SimpleNamespace(confirm=self.confirm))


@pytest.mark.parametrize("answer", [None, Host("decline"), Host("cancel"), Host(confirm=False)])
def test_no_confirmation_no_command(connection, answer):
    c = connection
    rid, digest = prepare(c)
    with pytest.raises(FleetError, match="No command sent"):
        asyncio.run(server.opencdr_response_approve(answer, rid, digest, c.agent))
    assert c.requests == ["prepare", "status"]


@pytest.mark.parametrize(
    "changes",
    [
        {"verified": True},
        {"reversible": True},
        {"version": True},
        {"account_id": "999999999999"},
        {"request_id": "4" * 64},
        {"review_digest": "x" * 64},
        {"choice": "arbitrary"},
        {"expires_at": 1},
        {"user_name": "extra\\ntext"},
        {"unexpected": "private"},
        {"state": "ready"},
        {"original_request_id": "1" * 64},
        {"require_peer": False},
    ],
)
def test_stale_mismatched_or_malformed_review_cannot_prompt(connection, changes):
    c = connection
    rid, digest = prepare(c)
    c.rows[rid].update(changes)
    host = Host()
    with pytest.raises(FleetError) as error:
        asyncio.run(server.opencdr_response_approve(host, rid, digest, c.agent))
    assert "private" not in str(error.value)
    assert host.shown == 0 and "approve" not in c.requests


def test_lost_receipt_only_checks_status(connection):
    c = connection
    rid, digest = prepare(c)
    c.rows[rid].update(state="ready")
    c.fault = "execute"
    with pytest.raises(FleetError, match=rid) as error:
        asyncio.run(server.opencdr_response_execute(Host(), rid, digest, c.agent))
    assert "synthetic-private-error" not in str(error.value)
    assert server.opencdr_response_status(rid, c.agent)["verified"] is True
    with pytest.raises(FleetError, match="changed"):
        asyncio.run(server.opencdr_response_execute(Host(), rid, digest, c.agent))
    assert c.requests.count("execute") == 1


def test_default_observer_legacy_delegation_and_wrong_target_fail_closed(connection, monkeypatch):
    c = connection
    for var, value in [
        ("OPENCDR_RESPONSE_PROFILE", "reader"),
        ("OPENCDR_RESPONSE_PROFILE", ""),
        ("OPENCDR_RESPONSE_WORKSPACE_ID", ""),
        ("OPENCDR_MCP_PROFILE", "operator"),
    ]:
        with monkeypatch.context() as m:
            m.setenv(var, value)
            with pytest.raises(FleetError):
                prepare(c)
    with pytest.raises(FleetError):
        server.opencdr_response_prepare("event-1", "actor-key", None if c.agent else "*")
    if c.agent:
        c.record["enabled"] = False
    else:
        c.config["auth_mode"] = "legacy-api-key"
    with pytest.raises(FleetError):
        prepare(c)
    if c.agent:
        c.record["enabled"] = True
    else:
        c.config["auth_mode"] = "iam"
    c.config.get("fleet", c.config)["identity"] = {"actor": "untrusted"}
    with pytest.raises(FleetError):
        prepare(c)
    assert c.requests == []


@pytest.mark.parametrize("name", ["manual-requests", "manual-responses", "manual%252drequests"])
def test_generic_tools_cannot_reach_response_routes(name):
    path = f"/v1/agents/test-agent/{name}/execute"
    with pytest.raises(FleetError, match="dedicated"):
        server.opencdr_fleet_request("POST", path, {})
    with pytest.raises(FleetError, match="dedicated"):
        server.opencdr_fleet_invoke(["test-agent"], "POST", path, {})


@pytest.mark.parametrize("action", ["approve", "execute"])
def test_lost_ack_and_stale_read_cannot_resubmit(connection, action):
    c = connection
    rid, digest = prepare(c)
    row = c.rows[rid]
    row["state"] = "ready" if action == "execute" else "awaiting_approval"
    stale = dict(row)
    # Losing the command before the next read must also fence a different client.
    command = getattr(server, "opencdr_response_" + action)
    c.fault = action
    if action == "approve":
        os.environ["OPENCDR_RESPONSE_PROFILE"] = "peer"
    with pytest.raises(FleetError, match=rid):
        asyncio.run(command(Host(), rid, digest, c.agent))
    c.rows[rid] = stale
    status = server.opencdr_response_status(rid, c.agent)
    assert "Do not repeat" in status["local_warning"]
    second = Host()
    with pytest.raises(FleetError, match="reserved"):
        asyncio.run(command(second, rid, digest, c.agent))
    assert second.shown == 0 and c.requests.count(action) == 1


def test_claim_collision_and_private_storage(connection):
    c = connection
    rid, _ = prepare(c)
    marker = responses._marker("execute", c.rows[rid])
    responses._claim(marker)
    assert marker.read_bytes() == b"" and rid not in marker.name
    with pytest.raises(FleetError, match="reserved"):
        responses._claim(marker)
    if os.name == "posix":
        marker.parent.chmod(0o755)
        with pytest.raises(FleetError, match="private"):
            responses._claim(responses._marker("approve", c.rows[rid]))
