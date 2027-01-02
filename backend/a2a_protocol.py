"""A2A 1.0 binding delegates wire validation and errors to the official SDK."""
import asyncio
import re
from datetime import UTC
from functools import lru_cache, wraps
from uuid import UUID

from a2a.server.context import ServerCallContext
from a2a.server.request_handlers.request_handler import RequestHandler
from a2a.server.routes import create_jsonrpc_routes
from a2a.server.routes.common import ServerCallContextBuilder
from a2a.types import a2a_pb2 as wire
from a2a.utils.errors import (
    ContentTypeNotSupportedError,
    ExtendedAgentCardNotConfiguredError,
    InternalError,
    InvalidParamsError,
    PushNotificationNotSupportedError,
    TaskNotCancelableError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from a2a.utils.telemetry import disable_tracing
from google.protobuf.json_format import MessageToDict, ParseDict
from sqlalchemy import func, select, tuple_
from sqlalchemy.exc import SQLAlchemyError

from backend.a2a_tasks import (
    FORENSICS,
    HEALTH,
    INVESTIGATE,
    MISSING,
    STATE,
    UPDATED,
    admit_task,
    artifact_payload,
    scoped_tasks,
)
from backend.database import get_session_maker
from backend.models import A2ATask
from backend.services import (
    IdempotencyConflict,
    RateLimited,
    VersionConflict,
    request_cancellation,
)
from backend.settings import get_settings
from backend.telemetry import record_peer_revisions, trace_operation

JSON = "application/json"
IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
SOURCE = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
SKILLS = {
    INVESTIGATE: ("Investigate incident", "Run bounded, deterministic probes against a registered operational target. Supply targetId."),
    FORENSICS: ("Forensic evidence", "Retrieve same-tenant evidence provenance by evidenceId."),
    HEALTH: ("Service health", "Read the latest approved monitoring summary by sourceId."),
}
ACTIVE = {"SUBMITTED", "WORKING"}


def card_document(settings):
    card = wire.AgentCard(
        name="OpsBlaze", description="Read-only operational intelligence", version=settings.a2a_revision,
        supported_interfaces=[wire.AgentInterface(url=settings.a2a_url, protocol_binding="JSONRPC", protocol_version="1.0")],
        capabilities=wire.AgentCapabilities(),
        security_schemes={"PeerBearer": wire.SecurityScheme(
            http_auth_security_scheme=wire.HTTPAuthSecurityScheme(scheme="Bearer"))},
        security_requirements=[wire.SecurityRequirement(schemes={"PeerBearer": wire.StringList()})],
        default_input_modes=[JSON], default_output_modes=[JSON],
        skills=[wire.AgentSkill(id=key, name=name, description=description, tags=["read-only", "operations"])
                for key, (name, description) in SKILLS.items()],
    )
    answer = MessageToDict(card)
    answer.setdefault("capabilities", {})
    return answer


class PeerContext(ServerCallContextBuilder):
    def build(self, request):
        tenant, owner = request.state.a2a_peer
        return ServerCallContext(
            state={"peer": (tenant, owner), "headers": {"a2a-version": request.headers.get("a2a-version", "")}},
            tenant=tenant,
        )


def peer(params, context):
    tenant, owner = context.state["peer"]
    if params.tenant and params.tenant != tenant:
        raise TaskNotFoundError()
    return tenant, owner


def uuid(value):
    if len(value) != 36:
        raise InvalidParamsError("Expected a canonical UUID")
    try:
        result = UUID(value)
    except ValueError as exc:
        raise InvalidParamsError("Expected a canonical UUID") from exc
    if str(result) != value:
        raise InvalidParamsError("Expected a canonical UUID")
    return result


def intent(message):
    if (not IDENTIFIER.fullmatch(message.message_id) or message.role != wire.ROLE_USER
            or message.task_id or message.context_id or message.reference_task_ids
            or message.metadata or message.extensions or len(message.parts) != 1):
        raise InvalidParamsError("Expected a single standalone user message")
    part = message.parts[0]
    if not part.HasField("data") or part.media_type not in ("", JSON) or part.filename or part.metadata:
        raise ContentTypeNotSupportedError()
    payload = MessageToDict(part.data)
    if not isinstance(payload, dict):
        raise InvalidParamsError("Expected a structured JSON object")
    skill = payload.get("skill")
    key = {INVESTIGATE: "targetId", FORENSICS: "evidenceId", HEALTH: "sourceId"}.get(skill) if isinstance(skill, str) else None
    if key is None or set(payload) != {"skill", key} or not isinstance(payload[key], str):
        raise InvalidParamsError("Expected a supported skill and one resource identifier")
    resource = payload[key]
    if skill == FORENSICS:
        uuid(resource)
    elif skill == HEALTH and SOURCE.fullmatch(resource) is None:
        raise InvalidParamsError("Invalid source identifier")
    elif skill == INVESTIGATE and not 1 <= len(resource) <= 256:
        raise InvalidParamsError("Invalid target identifier")
    return skill, key, resource


def source_message(task):
    key = {INVESTIGATE: "targetId", FORENSICS: "evidenceId", HEALTH: "sourceId"}[task.skill]
    return wire.Message(message_id=task.message_id, role=wire.ROLE_USER, task_id=str(task.id), context_id=str(task.id),
                        parts=[data_part({"skill": task.skill, key: task.resource})])


def data_part(value):
    return ParseDict({"data": value, "mediaType": JSON}, wire.Part())


async def render(row, *, include_history=True, include_artifacts=True):
    task, incident, state, updated = row
    response = wire.Task(id=str(task.id), context_id=str(task.id),
                         status=wire.TaskStatus(state=wire.TaskState.Value(f"TASK_STATE_{state}")))
    response.status.timestamp.FromDatetime(updated.astimezone(UTC))
    if include_history:
        response.history.append(source_message(task))
    if include_artifacts and state == "COMPLETED":
        payload = await artifact_payload(task, incident)
        response.artifacts.append(wire.Artifact(artifact_id=str(task.id), name=task.skill, parts=[data_part(payload)]))
    return response


async def lookup(tenant, owner, task_id):
    async with get_session_maker()() as session:
        row = (await session.execute(scoped_tasks(tenant, owner).where(A2ATask.id == task_id))).one_or_none()
    if row is None:
        raise TaskNotFoundError()
    return row


def persistence_errors(method):
    @wraps(method)
    async def handle(*args, **kwargs):
        try:
            return await method(*args, **kwargs)
        except SQLAlchemyError:
            raise InternalError("A2A persistence unavailable") from None
    return handle


class OpsBlazeHandler(RequestHandler):
    @persistence_errors
    async def on_message_send(self, params, context):
        tenant, owner = peer(params, context)
        skill, _, resource = intent(params.message)
        options = params.configuration
        if options.HasField("task_push_notification_config"):
            raise PushNotificationNotSupportedError()
        if options.accepted_output_modes and not set(options.accepted_output_modes).intersection({JSON, "*/*", "application/*"}):
            raise ContentTypeNotSupportedError()
        settings = get_settings()
        try:
            async with get_session_maker()() as session:
                task_id = await admit_task(session, tenant, owner, params.message.message_id, skill, resource, settings)
        except IdempotencyConflict as exc:
            raise InvalidParamsError("messageId already identifies a different request") from exc
        except RateLimited as exc:
            raise InternalError("A2A admission capacity exceeded") from exc
        if task_id is MISSING:
            raise InvalidParamsError("Resource is not available")
        row = await lookup(tenant, owner, task_id)
        if not options.return_immediately and row.state in ACTIVE:
            end = asyncio.get_running_loop().time() + 15
            while row.state in ACTIVE and asyncio.get_running_loop().time() < end:
                await asyncio.sleep(0.15)
                row = await lookup(tenant, owner, task_id)
        return await render(row, include_history=not options.HasField("history_length") or options.history_length > 0)

    @persistence_errors
    async def on_get_task(self, params, context):
        tenant, owner = peer(params, context)
        return await render(await lookup(tenant, owner, uuid(params.id)),
                            include_history=not params.HasField("history_length") or params.history_length > 0)

    @persistence_errors
    async def on_list_tasks(self, params, context):
        tenant, owner = peer(params, context)
        query = scoped_tasks(tenant, owner)
        requested_size = params.page_size if params.HasField("page_size") else 25
        if not 1 <= requested_size <= 100:
            raise InvalidParamsError("pageSize must be between one and 100")
        page_size = min(requested_size, 10 if params.include_artifacts else 25)
        if params.context_id:
            query = query.where(A2ATask.id == uuid(params.context_id))
        if params.status:
            query = query.where(STATE == wire.TaskState.Name(params.status).removeprefix("TASK_STATE_"))
        if params.HasField("status_timestamp_after"):
            query = query.where(UPDATED >= params.status_timestamp_after.ToDatetime(UTC))
        async with get_session_maker()() as session:
            total = await session.scalar(select(func.count()).select_from(query.subquery()))
            if params.page_token:
                cursor = (await session.execute(query.where(A2ATask.id == uuid(params.page_token)))).one_or_none()
                if cursor is None:
                    raise InvalidParamsError("Invalid page token")
                query = query.where(tuple_(A2ATask.created_at, A2ATask.id) < (cursor[0].created_at, cursor[0].id))
            rows = (await session.execute(query.order_by(A2ATask.created_at.desc(), A2ATask.id.desc()).limit(page_size + 1))).all()
        tasks = [await render(row, include_history=not params.HasField("history_length") or params.history_length > 0,
                              include_artifacts=params.include_artifacts) for row in rows[:page_size]]
        return wire.ListTasksResponse(tasks=tasks, total_size=total, page_size=page_size,
                                      next_page_token=tasks[-1].id if len(rows) > page_size else "")

    @persistence_errors
    async def on_cancel_task(self, params, context):
        tenant, owner = peer(params, context)
        task_id = uuid(params.id)
        row = await lookup(tenant, owner, task_id)
        if row.state == "CANCELED" or (row[1] and row[1].status_projection == "CANCEL_REQUESTED"):
            return await render(row)
        if row.state not in ACTIVE or row[1] is None:
            raise TaskNotCancelableError()
        incident = row[1]
        try:
            async with get_session_maker()() as session:
                updated = await request_cancellation(session, tenant, incident.id, incident.status_version)
        except VersionConflict as exc:
            row = await lookup(tenant, owner, task_id)
            if row.state == "CANCELED" or row[1].status_projection == "CANCEL_REQUESTED":
                return await render(row)
            raise TaskNotCancelableError() from exc
        if updated is None:
            raise TaskNotFoundError()
        # Cancellation reaches terminal state when the durable workflow acknowledges it.
        return await render(await lookup(tenant, owner, task_id))

    async def on_message_send_stream(self, params, context):
        raise UnsupportedOperationError()
        yield

    on_subscribe_to_task = on_message_send_stream

    async def on_create_task_push_notification_config(self, params, context):
        raise PushNotificationNotSupportedError()

    on_get_task_push_notification_config = on_create_task_push_notification_config
    on_list_task_push_notification_configs = on_create_task_push_notification_config
    on_delete_task_push_notification_config = on_create_task_push_notification_config

    async def on_get_extended_agent_card(self, params, context):
        raise ExtendedAgentCardNotConfiguredError()


@lru_cache(maxsize=1)
def sdk_endpoint():
    disable_tracing()
    return create_jsonrpc_routes(OpsBlazeHandler(), "/a2a", context_builder=PeerContext())[0].endpoint


async def dispatch(request, settings):
    with trace_operation("opsblaze.a2a.rpc") as span:
        record_peer_revisions(span, settings.a2a_revision)
        return await sdk_endpoint()(request)
