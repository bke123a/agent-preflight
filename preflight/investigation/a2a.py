import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from time import monotonic
from urllib.parse import urlsplit

import httpx
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.helpers.proto_helpers import get_data_parts, new_data_message, new_data_part, new_task
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events.event_queue_v2 import EventQueue
from a2a.server.request_handlers.default_request_handler_v2 import DefaultRequestHandlerV2
from a2a.server.routes.agent_card_routes import create_agent_card_routes
from a2a.server.routes.jsonrpc_routes import create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    Role,
    SendMessageRequest,
    TaskState,
)
from opentelemetry import propagate, trace
from starlette.applications import Starlette

from preflight.investigation.contracts import AgentRole, Finding, InvestigationRequest

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)
MEDIA = "application/json"
TITLES = {"telemetry": "发布遥测", "changes": "变更分析", "history": "历史案例检索"}


class Specialist(AgentExecutor):
    def __init__(self, run: Callable[[InvestigationRequest], Finding]) -> None:
        self.run = run

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        message = context.message
        await event_queue.enqueue_event(
            new_task(
                task_id=context.task_id,
                context_id=context.context_id,
                state=TaskState.TASK_STATE_SUBMITTED,
            )
        )
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        try:
            parts = get_data_parts(message.parts)
            request = InvestigationRequest.model_validate(parts[0])
            with tracer.start_as_current_span(
                "agent.investigate",
                context=propagate.extract(get_data_parts_metadata(message)),
            ) as span:
                span.set_attribute("preflight.observation_id", str(request.observation_id))
                finding = await asyncio.to_thread(self.run, request)
            await updater.add_artifact(
                [new_data_part(finding.model_dump(mode="json"))], name="evidence"
            )
            await updater.update_status(TaskState.TASK_STATE_COMPLETED)
        except Exception:
            logger.exception("Agent could not complete task %s", context.task_id)
            await updater.update_status(TaskState.TASK_STATE_FAILED)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await TaskUpdater(event_queue, context.task_id, context.context_id).update_status(
            TaskState.TASK_STATE_CANCELED,
        )


def create_agent(
    role: AgentRole, url: str, run: Callable[[InvestigationRequest], Finding]
) -> Starlette:
    card = AgentCard(
        name=TITLES[role],
        description=f"Agent Preflight {TITLES[role]}",
        supported_interfaces=[
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0")
        ],
        version="1.0.0",
        capabilities=AgentCapabilities(),
        default_input_modes=[MEDIA],
        default_output_modes=[MEDIA],
        skills=[
            AgentSkill(id=role, name=TITLES[role], description=TITLES[role], tags=["rollout", role])
        ],
    )
    handler = DefaultRequestHandlerV2(Specialist(run), InMemoryTaskStore(), card)

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        yield
        await handler.aclose()

    routes = create_agent_card_routes(card) + create_jsonrpc_routes(handler, "/")
    return Starlette(routes=routes, lifespan=lifespan)


class AgentClient:
    def __init__(self, urls: dict[AgentRole, str], timeout: float = 4) -> None:
        self.urls = urls
        self.timeout = timeout

    async def send(self, role: AgentRole, request: InvestigationRequest) -> Finding:
        url = self.urls[role]
        start = monotonic()
        with tracer.start_as_current_span(f"agent.call.{role}") as span:
            try:
                async with asyncio.timeout(self.timeout):
                    finding = await self.get_finding(role, url, request)
            except Exception as error:
                span.record_exception(error)
                logger.warning("A2A agent %s unavailable: %s", role, type(error).__name__)
                finding = Finding(role=role, state="unavailable", summary="调查服务暂时不可用。")
            elapsed = round((monotonic() - start) * 1000)
            span.set_attribute("preflight.agent_state", finding.state)
            return finding.model_copy(update={"elapsed_ms": elapsed})

    async def get_finding(
        self,
        role: AgentRole,
        url: str,
        request: InvestigationRequest,
    ) -> Finding:
        async with httpx.AsyncClient(trust_env=False) as http:
            card = await A2ACardResolver(http, url).get_agent_card()
            if (
                not any(skill.id == role for skill in card.skills)
                or not card.supported_interfaces
                or any(
                    (urlsplit(item.url).scheme, urlsplit(item.url).netloc)
                    != (urlsplit(url).scheme, urlsplit(url).netloc)
                    for item in card.supported_interfaces
                )
            ):
                raise ValueError("Unexpected Agent Card")
            factory = ClientFactory(ClientConfig(httpx_client=http, streaming=False))
            client = factory.create(card)
            metadata = {}
            propagate.inject(metadata)
            message = new_data_message(
                request.model_dump(mode="json"),
                media_type=MEDIA,
                role=Role.ROLE_USER,
            )
            message.metadata.update(metadata)
            try:
                async for reply in client.send_message(SendMessageRequest(message=message)):
                    task = reply.task
                    if task.status.state != TaskState.TASK_STATE_COMPLETED:
                        raise ValueError("A2A did not return a completed task")
                    for artifact in task.artifacts:
                        if artifact.name == "evidence":
                            finding = Finding.model_validate(get_data_parts(artifact.parts)[0])
                            if finding.role != role:
                                raise ValueError("Unexpected specialist finding")
                            return finding.model_copy(update={"task_id": task.id})
            finally:
                await client.close()
        raise ValueError("A2A evidence artifact missing")


def get_data_parts_metadata(message) -> dict[str, str]:
    return {key: value for key, value in message.metadata.items() if isinstance(value, str)}
