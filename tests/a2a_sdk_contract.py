from hashlib import sha256

import pytest
from a2a.client.transports.jsonrpc import JsonRpcTransport
from a2a.types import a2a_pb2 as wire
from a2a.utils.errors import InvalidParamsError, TaskNotFoundError
from google.protobuf.json_format import ParseDict
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend.a2a_protocol import data_part
from backend.api import app
from backend.models import A2ATask, Incident, OutboxEntry
from backend.settings import get_settings

LAB = "http://127.0.0.1:8099"
TOKEN = "local-qualification-peer-00000000001"
OTHER = "local-qualification-peer-00000000002"


@pytest.fixture
def enable(monkeypatch, tmp_path):
    target = tmp_path / "targets.json"
    target.write_text('{"targets":[{"tenant_id":"t","target_id":"checkout",'
                      '"health_endpoints":{"backend":"http://127.0.0.1:8098/health"}}]}', encoding="utf-8")
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(target))
    settings = get_settings()
    monkeypatch.setattr(settings, "a2a_enabled", True)
    monkeypatch.setattr(settings, "a2a_url", LAB + "/a2a")
    monkeypatch.setattr(settings, "a2a_revision", "a" * 40)
    monkeypatch.setattr(settings, "a2a_peer_sha256", {
        "t": sha256(TOKEN.encode()).hexdigest(), "other": sha256(OTHER.encode()).hexdigest(),
    })


@pytest.mark.asyncio
async def test_agent_card_and_disabled_default(enable, monkeypatch):
    async with AsyncClient(transport=ASGITransport(app=app), base_url=LAB) as http:
        card = ParseDict((await http.get("/.well-known/agent-card.json")).json(), wire.AgentCard())
        assert card.supported_interfaces[0].protocol_version == "1.0"
        assert card.supported_interfaces[0].url == LAB + "/a2a"
        assert set(skill.id for skill in card.skills) == {"investigate-incident", "service-health", "forensic-evidence"}
        assert not card.capabilities.streaming and not card.capabilities.push_notifications
        assert (await http.post("/a2a", json={})).status_code == 401
        assert (await http.post("/a2a", headers={"Authorization": f"Bearer {TOKEN}", "X-Tenant-Id": "other"},
                                json={})).status_code == 403
        monkeypatch.setattr(get_settings(), "environment", "production")
        assert (await http.get("/.well-known/agent-card.json")).status_code == 404


@pytest.mark.asyncio
async def test_sdk_investigation_admission_idempotency_and_cancellation(enable, sessions_fixture, monkeypatch):
    monkeypatch.setattr("backend.a2a_protocol.get_session_maker", lambda: sessions_fixture)
    async with (
        AsyncClient(transport=ASGITransport(app=app), base_url=LAB,
                    headers={"Authorization": f"Bearer {TOKEN}", "A2A-Version": "1.0"}) as http,
        AsyncClient(transport=ASGITransport(app=app), base_url=LAB,
                    headers={"Authorization": f"Bearer {OTHER}", "A2A-Version": "1.0"}) as other_http,
    ):
        card = ParseDict((await http.get("/.well-known/agent-card.json")).json(), wire.AgentCard())
        client = JsonRpcTransport(http, card, LAB + "/a2a")
        unauthorized = JsonRpcTransport(other_http, card, LAB + "/a2a")

        def request(resource, options=None):
            return wire.SendMessageRequest(
                message=wire.Message(message_id="case", role=wire.ROLE_USER,
                                     parts=[data_part({"skill": "investigate-incident", "targetId": resource})]),
                configuration=options or wire.SendMessageConfiguration(return_immediately=True),
            )

        first = (await client.send_message(request("checkout"))).task
        assert first.status.state == wire.TASK_STATE_SUBMITTED
        assert (await client.send_message(request("checkout"))).task.id == first.id
        with pytest.raises(InvalidParamsError):
            await client.send_message(request("https://unknown.invalid"))
        with pytest.raises(TaskNotFoundError):
            await unauthorized.get_task(wire.GetTaskRequest(id=first.id))
        listing = await unauthorized.list_tasks(wire.ListTasksRequest())
        assert listing.total_size == 0
        assert (await client.get_task(wire.GetTaskRequest(id=first.id, history_length=0))).history == []
        assert (await client.list_tasks(wire.ListTasksRequest(page_size=1))).tasks[0].id == first.id
        result = await client.cancel_task(wire.CancelTaskRequest(id=first.id))
        assert result.status.state == wire.TASK_STATE_WORKING
        assert (await client.cancel_task(wire.CancelTaskRequest(id=first.id))).id == first.id

    async with sessions_fixture() as session:
        task = (await session.scalars(select(A2ATask))).one()
        incident = await session.get(Incident, task.incident_id)
        assert incident.status_projection == "CANCEL_REQUESTED"
        assert incident.created_by.startswith("a2a:")
        assert (await session.scalars(select(OutboxEntry.kind).order_by(OutboxEntry.id))).all() == [
            "START_WORKFLOW", "CANCEL_WORKFLOW",
        ]
