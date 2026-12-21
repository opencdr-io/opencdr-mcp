"""IAM operator reviews for a single evidence-bound access key.

The platform's service protocol is deliberately unreachable here. Core authenticates
requester and reviewer independently and owns the approval, execution and receipt.
"""

import asyncio
import hashlib
import os
import re
import secrets
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import Context
from opencdr_deploy.core_api import CoreAPI
from pydantic import BaseModel, ConfigDict, Field

from . import client, management
from .core import CoreTarget
from .fleet import FleetClient, FleetConnection, FleetError, agent_identifier

Choice = Literal["created-key", "actor-key"]
_HEX = r"[a-f0-9]{64}"
_DETECTION = r"[!-~]{1,512}"
_AGENT = r"[a-zA-Z0-9_.:-]{1,128}"
_CONFIG = (
    "Manual responses require a separate named response profile and workspace binding. "
    "Use an IAM connection without delegation and check the owner configuration."
)


class _Review(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    version: int
    workspace_id: str
    agent_id: str
    account_id: str
    region: str
    stage: str
    request_id: str
    operation: Literal["execute", "rollback"]
    detection_id: str = Field(pattern=f"^{_DETECTION}$")
    choice: Choice
    original_request_id: str | None
    user_name: str = Field(pattern=r"^[a-zA-Z0-9_+=,.@-]{1,64}$")
    key_suffix: str = Field(pattern=r"^[A-Z0-9]{4}$")
    review_digest: str = Field(pattern=f"^{_HEX}$")
    expires_at: int = Field(gt=0)
    require_peer: bool
    state: Literal[
        "awaiting_approval", "ready", "pending", "succeeded", "unknown", "failed", "expired"
    ]
    verified: bool
    reversible: bool


def _check(value: str, pattern: str, field: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise FleetError(f"Invalid {field}.")
    return value


def _receipt(payload: dict, expected: dict) -> dict[str, Any]:
    result = _Review.model_validate(payload).model_dump()
    original = result["original_request_id"]
    if result["operation"] == "rollback":
        _check(original, _HEX, "original request")
    if (
        any(result[key] != value for key, value in expected.items())
        or original == result["request_id"]
        or (result["operation"] == "execute" and original is not None)
        or result["verified"] != (result["state"] == "succeeded")
        or (result["reversible"] and (not result["verified"] or original is not None))
        or (result["state"] == "awaiting_approval" and not result["require_peer"])
    ):
        raise ValueError("Inconsistent response receipt.")
    return result


@dataclass(frozen=True)
class _Route:
    api: CoreAPI | FleetClient
    prefix: str
    scope: dict

    def send(self, action: str, request_id: str, *, review=None, **fields) -> dict[str, Any]:
        body = {**self.scope, "request_id": request_id, **fields}
        try:
            code, payload = self.api.request("POST", self.prefix + action, body)
            if code != 200:
                raise ValueError
            expected = dict(body)
            if review:
                expected.update(
                    {
                        k: v
                        for k, v in review.items()
                        if k not in {"state", "verified", "reversible"}
                    }
                )
            result = _receipt(payload, expected)
            if action == "prepare" and result["state"] not in ("awaiting_approval", "ready"):
                raise ValueError
            if action == "approve" and result["state"] != "ready":
                raise ValueError
            if action == "execute" and result["state"] not in (
                "pending",
                "unknown",
                "failed",
                "succeeded",
            ):
                raise ValueError
            return result
        except Exception:
            # Neither a transport error nor a malformed reply is permission to retry a write.
            if action == "status":
                raise FleetError(
                    "Could not verify the request. Check the request ID, connection and "
                    "response role. Do not repeat an unconfirmed action."
                ) from None
            raise FleetError(
                f"Could not confirm {action}. Check opencdr_response_status for request "
                f"{request_id} before taking further action. Do not repeat the command."
            ) from None


def _route(agent_id: str | None) -> _Route:
    if os.getenv("OPENCDR_MCP_PROFILE", "").strip().lower() not in {"responder", "administrator"}:
        raise FleetError("A responder or administrator MCP profile is required.")
    profile = os.getenv("OPENCDR_RESPONSE_PROFILE", "")
    workspace = os.getenv("OPENCDR_RESPONSE_WORKSPACE_ID", "")
    if not profile.strip() or profile.strip() != profile or not re.fullmatch(_HEX, workspace):
        raise FleetError(_CONFIG)
    try:
        config = client._load_config()
        if client.connection_mode(config) == "core":
            if (
                agent_id is not None
                or config.get("auth_mode") != "iam"
                or config.get("identity") is not None
            ):
                raise ValueError
            agent = _check(os.getenv("OPENCDR_RESPONSE_AGENT_ID", ""), _AGENT, "agent")
            core = CoreTarget(config)
            if core.connection.aws_profile == profile:
                raise ValueError
            core.verify()
            target = core.connection
            account = target.security_account_id
            api = CoreAPI(
                {
                    "url": target.url,
                    "deployment": core.identity,
                    "aws_profile": profile,
                    "access": "responder",
                }
            )
            prefix = "/v1"
        else:
            agent = agent_identifier(agent_id)
            saved = FleetConnection.from_config(config)
            if (
                saved.identity is not None
                or saved.aws_profile == profile
                or os.getenv("OPENCDR_RESPONSE_AGENT_ID")
            ):
                raise ValueError
            target = management.fleet_member(saved, agent)
            account = target.account
            api = FleetClient(
                FleetConnection(
                    saved.url,
                    profile,
                    saved.security_account_id,
                    saved.region,
                    saved.stage,
                    access="responder",
                )
            )
            prefix = f"/v1/agents/{agent}"
        scope = {
            "version": 1,
            "workspace_id": workspace,
            "agent_id": agent,
            "account_id": account,
            "region": target.region,
            "stage": target.stage,
        }
        return _Route(api, prefix + "/manual-requests/", scope)
    except Exception:
        raise FleetError(
            _CONFIG + " In Fleet, specify one enabled agent_id. For standalone Core, "
            "configure OPENCDR_RESPONSE_AGENT_ID and omit agent_id. Verify AWS sign-in."
        ) from None


def opencdr_response_prepare(
    detection_id: str,
    choice: Choice,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Save a short-lived review to disable one IAM access key. No key changes.

    Choose created-key for the new key, or actor-key for the caller. Core resolves
    the IAM user and key from live evidence. Share request_id and review_digest
    with a separate authorized peer if the state is awaiting_approval.
    """
    _check(detection_id, _DETECTION, "detection ID")
    if choice not in ("created-key", "actor-key"):
        raise FleetError("Select created-key or actor-key.")
    return _route(agent_id).send(
        "prepare",
        secrets.token_hex(32),
        operation="execute",
        detection_id=detection_id,
        choice=choice,
        original_request_id=None,
    )


def opencdr_response_status(request_id: str, agent_id: str | None = None) -> dict[str, Any]:
    """Read the original Core review or receipt. Only verified success confirms an AWS change.

    Use this after a missing reply. Never repeat an uncertain action.
    """
    _check(request_id, _HEX, "request ID")
    row = _route(agent_id).send("status", request_id)
    action = {"ready": "execute", "awaiting_approval": "approve"}.get(row["state"])
    if action and _marker(action, row).exists():
        row["local_warning"] = _ALREADY_SENT
    return row


def opencdr_response_rollback_prepare(
    original_request_id: str,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Start a new review to re-enable the exact key from a verified disable.

    Does not re-enable the key. Restoring a compromised key can restore attacker access.
    Use the new request ID for peer review and execution.
    """
    _check(original_request_id, _HEX, "original request ID")
    route = _route(agent_id)
    original = route.send("status", original_request_id)
    if not original["reversible"]:
        raise FleetError("Core has no verified reversible disable for this request.")
    return route.send(
        "prepare",
        secrets.token_hex(32),
        operation="rollback",
        detection_id=original["detection_id"],
        choice=original["choice"],
        original_request_id=original_request_id,
    )


def _marker(action: str, row: dict) -> Path:
    # The digest commits to the exact requester, target, scope and policy.
    token = hashlib.sha256(f"{action}/{row['request_id']}/{row['review_digest']}".encode())
    return Path.home() / ".config" / "opencdr" / "mcp-response-claims" / token.hexdigest()


def _claim(marker: Path) -> None:
    """One local submission per decision, including across restarts and lost replies."""
    try:
        directory = marker.parent
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or (
            os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077)
        ):
            raise PermissionError
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        if os.name == "posix":
            parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
    except FileExistsError:
        raise FleetError(_ALREADY_SENT) from None
    except OSError:
        raise FleetError("Could not reserve a private response record. No command sent.") from None


_ALREADY_SENT = (
    "This decision was already reserved locally. Check opencdr_response_status. "
    "Do not repeat the action, even if Core still shows the previous state."
)


class _Confirm(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    confirm: bool = Field(
        title="I reviewed this exact account, user and key and confirm the action"
    )


def _prompt(action: str, row: dict) -> str:
    approval = action == "approve"
    rollback = row["operation"] == "rollback"
    effect = "Re-enable" if rollback else "Disable"
    kind = "newly created" if row["choice"] == "created-key" else "caller's"
    impact = (
        "This can restore access to a compromised key."
        if rollback
        else "This can interrupt services that use this key."
    )
    original = row["original_request_id"]
    return "\n".join(
        (
            "Approve this request for the requester to run?"
            if approval
            else "Run this AWS action now?",
            f"{effect} the {kind} access key ending in {row['key_suffix']} for {row['user_name']}.",
            f"AWS {row['account_id']} · {row['region']} · {row['stage']} · {row['agent_id']}",
            impact,
            *([f"Original disable {original}"] if original else []),
            f"Request {row['request_id']}",
            f"Review {row['review_digest']}",
        )
    )


async def _decide(
    ctx: Context, action: str, request_id: str, digest: str, agent_id: str | None
) -> dict[str, Any]:
    _check(request_id, _HEX, "request ID")
    _check(digest, _HEX, "review digest")
    route = await asyncio.to_thread(_route, agent_id)
    row = await asyncio.to_thread(route.send, "status", request_id)
    required = "awaiting_approval" if action == "approve" else "ready"
    if (
        row["review_digest"] != digest
        or row["state"] != required
        or not time.time() < row["expires_at"] <= int(time.time()) + 300
    ):
        raise FleetError("This review is unavailable or has changed. Check response status.")
    marker = _marker(action, row)
    if marker.exists():
        raise FleetError(_ALREADY_SENT)
    try:
        answer = await ctx.elicit(message=_prompt(action, row), schema=_Confirm)
        confirmed = answer.action == "accept" and answer.data.confirm is True
    except Exception:
        raise FleetError(
            "Confirmation unavailable. No command sent. Use a client with form elicitation."
        ) from None
    if not confirmed or time.time() >= row["expires_at"]:
        raise FleetError("Confirmation declined or expired. No command sent.")
    await asyncio.to_thread(_claim, marker)
    return await asyncio.to_thread(route.send, action, request_id, review=row, review_digest=digest)


async def opencdr_response_approve(
    ctx: Context,
    request_id: str,
    review_digest: str,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Approve a reviewed manual action using the separate peer IAM role and confirmation form.

    Approval does not run the action. The requester must confirm execution separately.
    """
    return await _decide(ctx, "approve", request_id, review_digest, agent_id)


async def opencdr_response_execute(
    ctx: Context,
    request_id: str,
    review_digest: str,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Run one ready disable or rollback after interactive confirmation. Changes IAM access.

    Requires the original requester role. If uncertain, check status with the same ID.
    """
    return await _decide(ctx, "execute", request_id, review_digest, agent_id)
