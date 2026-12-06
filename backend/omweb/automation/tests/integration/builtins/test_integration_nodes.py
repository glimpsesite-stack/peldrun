# backend/omweb/automation/tests/integration/builtins/test_integration_nodes.py

"""Integration tests for telegram.sendMessage, email.send, ai.task."""

from __future__ import annotations

import json

import pytest

from omweb.automation.builtins.integrations.ai.definition import (
    AI_TASK_DEFINITION,
)
from omweb.automation.builtins.integrations.ai.executor import (
    AiTaskExecutor,
)
from omweb.automation.builtins.integrations.email.definition import (
    EMAIL_SEND_DEFINITION,
)
from omweb.automation.builtins.integrations.email.executor import (
    EmailSendExecutor,
)
from omweb.automation.builtins.integrations.telegram.definition import (
    TELEGRAM_SEND_DEFINITION,
)
from omweb.automation.builtins.integrations.telegram.executor import (
    TelegramSendExecutor,
)
from omweb.automation.domain.automation.entity import ModelSelection
from omweb.automation.domain.workflow.graph_node import (
    GraphNode,
    NodePosition,
)
from omweb.automation.ports.execution_services import (
    ExecutionServices,
)
from omweb.automation.ports.node_executor import ExecutionContext
from omweb.automation.shared.errors import ExecutionError


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakePolicyDecision:
    def __init__(
        self,
        *,
        is_allow: bool = True,
        requires_approval: bool = False,
        approval_id: str = "",
        decision_id: str = "dec_1",
        reason_code: str = "allow",
    ):
        self.is_allow = is_allow
        self.requires_approval = requires_approval
        self.approval_id = approval_id
        self.decision_id = decision_id
        self.reason_code = reason_code


class _FakePolicyBroker:
    def __init__(self, decision: _FakePolicyDecision):
        self._decision = decision
        self.requests: list = []

    async def authorize_action(self, request, *, now_iso: str):
        self.requests.append(request)
        return self._decision


class _FakeOutboxItem:
    def __init__(self, id: str = "out_1", status: str = "pending"):
        self.id = id
        self.status = status


class _FakeDeliveryPort:
    """Minimal in-memory implementation of ``DeliveryPort``.

    Matches the real port's surface: ``enqueue_delivery`` builds the
    ``OutboxItem`` and hands it to ``add()``; a duplicate
    idempotency key is detected by ``find_by_idempotency_key``.
    """

    def __init__(self):
        self.items: list = []  # list[OutboxItem]

    async def add(self, item) -> None:
        self.items.append(item)

    async def find_by_idempotency_key(self, key: str):
        for entry in self.items:
            if entry.idempotency_key == key:
                return entry
        return None

    def payload_at(self, index: int) -> dict:
        """Parse the ``payload_json`` of ``items[index]`` for asserts."""
        return json.loads(self.items[index].payload_json)


class _FakeGatewayResult:
    def __init__(
        self,
        *,
        output: dict,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
    ):
        self.output = output
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class _FakeModelGateway:
    def __init__(self, *, result=None, raise_error=None):
        self._result = result
        self._raise = raise_error
        self.requests: list = []

    async def generate_structured(self, request):
        self.requests.append(request)
        if self._raise:
            raise self._raise
        return self._result


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _node(
    type_id: str,
    *,
    parameters: dict | None = None,
    credential_refs: dict | None = None,
) -> GraphNode:
    return GraphNode(
        id="n1",
        type_id=type_id,
        version=1,
        position=NodePosition(x=0, y=0),
        parameters=parameters or {},
        credential_refs=credential_refs or {},
    )


def _ctx(
    *,
    data: dict | None = None,
    services: ExecutionServices | None = None,
) -> ExecutionContext:
    return ExecutionContext(
        run_id="run_x",
        node_id="n1",
        attempt=1,
        data_context=data or {},
        credentials={},
        now_iso="2026-12-06T10:00:00Z",
        services=services,
    )


def _services(
    *,
    broker=None,
    delivery=None,
    gateway=None,
    automation_id: str = "auto-1",
    default_model=None,
) -> ExecutionServices:
    return ExecutionServices(
        policy_broker=broker,
        delivery_port=delivery,
        model_gateway=gateway,
        automation_id=automation_id,
        project_id=None,
        default_model=default_model,
    )


# ---------------------------------------------------------------------------
# telegram.sendMessage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_telegram_happy_path():
    broker = _FakePolicyBroker(_FakePolicyDecision())
    delivery = _FakeDeliveryPort()
    services = _services(broker=broker, delivery=delivery)

    node = _node(
        "telegram.sendMessage",
        parameters={"chat_id": "123", "text": "hi"},
        credential_refs={"telegram": "conn-tg-1"},
    )
    result = await TelegramSendExecutor().execute(
        node=node,
        definition=TELEGRAM_SEND_DEFINITION,
        context=_ctx(services=services),
    )

    assert result.selected_outputs == ("success",)
    assert result.output["status"] == "queued"
    assert result.output["connection_id"] == "conn-tg-1"
    assert len(delivery.items) == 1
    assert delivery.items[0].connection_id == "conn-tg-1"
    assert delivery.items[0].channel_kind == "telegram"
    payload = delivery.payload_at(0)
    assert payload["chat_id"] == "123"
    assert payload["text"] == "hi"


@pytest.mark.asyncio
async def test_telegram_template_substitution():
    broker = _FakePolicyBroker(_FakePolicyDecision())
    delivery = _FakeDeliveryPort()
    services = _services(broker=broker, delivery=delivery)

    node = _node(
        "telegram.sendMessage",
        parameters={
            "chat_id": "{{trigger.chat}}",
            "text": "Hello {{trigger.name}}!",
        },
        credential_refs={"telegram": "conn-tg-1"},
    )
    result = await TelegramSendExecutor().execute(
        node=node,
        definition=TELEGRAM_SEND_DEFINITION,
        context=_ctx(
            data={"trigger": {"chat": "999", "name": "Alice"}},
            services=services,
        ),
    )

    assert result.selected_outputs == ("success",)
    payload = delivery.payload_at(0)
    assert payload["chat_id"] == "999"
    assert payload["text"] == "Hello Alice!"


@pytest.mark.asyncio
async def test_telegram_policy_denied():
    broker = _FakePolicyBroker(
        _FakePolicyDecision(
            is_allow=False, reason_code="no_telegram_allowed"
        )
    )
    delivery = _FakeDeliveryPort()
    services = _services(broker=broker, delivery=delivery)

    node = _node(
        "telegram.sendMessage",
        parameters={"chat_id": "123", "text": "hi"},
        credential_refs={"telegram": "conn-tg-1"},
    )
    result = await TelegramSendExecutor().execute(
        node=node,
        definition=TELEGRAM_SEND_DEFINITION,
        context=_ctx(services=services),
    )

    assert result.selected_outputs == ("error",)
    assert result.output["status"] == "denied"
    assert result.output["reason_code"] == "no_telegram_allowed"
    assert len(delivery.items) == 0


@pytest.mark.asyncio
async def test_telegram_requires_approval():
    broker = _FakePolicyBroker(
        _FakePolicyDecision(
            is_allow=False,
            requires_approval=True,
            approval_id="appr-1",
        )
    )
    delivery = _FakeDeliveryPort()
    services = _services(broker=broker, delivery=delivery)

    node = _node(
        "telegram.sendMessage",
        parameters={"chat_id": "123", "text": "hi"},
        credential_refs={"telegram": "conn-tg-1"},
    )
    result = await TelegramSendExecutor().execute(
        node=node,
        definition=TELEGRAM_SEND_DEFINITION,
        context=_ctx(services=services),
    )

    assert result.selected_outputs == ("error",)
    assert result.output["status"] == "requires_approval"
    assert result.output["approval_id"] == "appr-1"
    assert len(delivery.items) == 0


@pytest.mark.asyncio
async def test_telegram_missing_services():
    node = _node(
        "telegram.sendMessage",
        parameters={"chat_id": "123", "text": "hi"},
        credential_refs={"telegram": "conn-tg-1"},
    )
    with pytest.raises(ExecutionError) as exc_info:
        await TelegramSendExecutor().execute(
            node=node,
            definition=TELEGRAM_SEND_DEFINITION,
            context=_ctx(services=None),
        )
    assert exc_info.value.extra.get("reason") == "missing_services"


@pytest.mark.asyncio
async def test_telegram_missing_credential_ref():
    broker = _FakePolicyBroker(_FakePolicyDecision())
    delivery = _FakeDeliveryPort()
    services = _services(broker=broker, delivery=delivery)

    node = _node(
        "telegram.sendMessage",
        parameters={"chat_id": "123", "text": "hi"},
        credential_refs={},
    )
    with pytest.raises(ExecutionError) as exc_info:
        await TelegramSendExecutor().execute(
            node=node,
            definition=TELEGRAM_SEND_DEFINITION,
            context=_ctx(services=services),
        )
    assert exc_info.value.extra.get("reason") == "missing_credential"


# ---------------------------------------------------------------------------
# email.send
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_email_happy_path():
    broker = _FakePolicyBroker(_FakePolicyDecision())
    delivery = _FakeDeliveryPort()
    services = _services(broker=broker, delivery=delivery)

    node = _node(
        "email.send",
        parameters={
            "to": "user@example.com",
            "subject": "Test",
            "body": "Hello",
        },
        credential_refs={"email": "conn-email-1"},
    )
    result = await EmailSendExecutor().execute(
        node=node,
        definition=EMAIL_SEND_DEFINITION,
        context=_ctx(services=services),
    )

    assert result.selected_outputs == ("success",)
    assert result.output["status"] == "queued"
    assert delivery.items[0].channel_kind == "email"
    payload = delivery.payload_at(0)
    assert payload["to"] == ["user@example.com"]
    assert payload["subject"] == "Test"


@pytest.mark.asyncio
async def test_email_multiple_recipients():
    broker = _FakePolicyBroker(_FakePolicyDecision())
    delivery = _FakeDeliveryPort()
    services = _services(broker=broker, delivery=delivery)

    node = _node(
        "email.send",
        parameters={
            "to": ["a@example.com", "b@example.com"],
            "cc": "c@example.com",
            "subject": "Test",
            "body": "Hello",
        },
        credential_refs={"email": "conn-email-1"},
    )
    await EmailSendExecutor().execute(
        node=node,
        definition=EMAIL_SEND_DEFINITION,
        context=_ctx(services=services),
    )

    payload = delivery.payload_at(0)
    assert payload["to"] == ["a@example.com", "b@example.com"]
    assert payload["cc"] == ["c@example.com"]


@pytest.mark.asyncio
async def test_email_missing_to_raises():
    broker = _FakePolicyBroker(_FakePolicyDecision())
    delivery = _FakeDeliveryPort()
    services = _services(broker=broker, delivery=delivery)

    node = _node(
        "email.send",
        parameters={"subject": "Test", "body": "Hello"},
        credential_refs={"email": "conn-email-1"},
    )
    with pytest.raises(ExecutionError):
        await EmailSendExecutor().execute(
            node=node,
            definition=EMAIL_SEND_DEFINITION,
            context=_ctx(services=services),
        )


# ---------------------------------------------------------------------------
# ai.task
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ai_task_happy_path_with_default_model():
    fake_result = _FakeGatewayResult(
        output={"text": "hello"},
        input_tokens=10,
        output_tokens=5,
    )
    gateway = _FakeModelGateway(result=fake_result)
    services = _services(
        gateway=gateway,
        default_model=ModelSelection(
            provider_id="openai", model_id="gpt-4o-mini"
        ),
    )

    node = _node(
        "ai.task",
        parameters={
            "system_prompt": "You are helpful.",
            "user_prompt": "Say {{trigger.word}}",
            "output_schema": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
            },
        },
    )
    result = await AiTaskExecutor().execute(
        node=node,
        definition=AI_TASK_DEFINITION,
        context=_ctx(
            data={"trigger": {"word": "hello"}}, services=services
        ),
    )

    assert result.selected_outputs == ("success",)
    assert result.output == {"text": "hello"}
    assert result.metadata["token_usage"] == {
        "input_tokens": 10,
        "output_tokens": 5,
    }
    assert len(gateway.requests) == 1
    req = gateway.requests[0]
    assert req.model.provider_id == "openai"
    assert req.user_prompt == "Say hello"
    assert req.system_prompt == "You are helpful."


@pytest.mark.asyncio
async def test_ai_task_node_model_override():
    fake_result = _FakeGatewayResult(output={"ok": True})
    gateway = _FakeModelGateway(result=fake_result)
    services = _services(
        gateway=gateway,
        default_model=ModelSelection(
            provider_id="openai", model_id="gpt-4o-mini"
        ),
    )

    node = _node(
        "ai.task",
        parameters={
            "user_prompt": "test",
            "model": {
                "provider_id": "anthropic",
                "model_id": "claude-3-5-sonnet",
            },
        },
    )
    await AiTaskExecutor().execute(
        node=node,
        definition=AI_TASK_DEFINITION,
        context=_ctx(services=services),
    )

    req = gateway.requests[0]
    assert req.model.provider_id == "anthropic"


@pytest.mark.asyncio
async def test_ai_task_gateway_error_routes_to_error_handle():
    gateway = _FakeModelGateway(
        raise_error=RuntimeError("Rate limited")
    )
    services = _services(
        gateway=gateway,
        default_model=ModelSelection(
            provider_id="openai", model_id="gpt-4o-mini"
        ),
    )

    node = _node("ai.task", parameters={"user_prompt": "test"})
    result = await AiTaskExecutor().execute(
        node=node,
        definition=AI_TASK_DEFINITION,
        context=_ctx(services=services),
    )

    assert result.selected_outputs == ("error",)
    assert "Rate limited" in result.output["error"]["message"]


@pytest.mark.asyncio
async def test_ai_task_missing_services():
    node = _node("ai.task", parameters={"user_prompt": "test"})
    with pytest.raises(ExecutionError) as exc_info:
        await AiTaskExecutor().execute(
            node=node,
            definition=AI_TASK_DEFINITION,
            context=_ctx(services=None),
        )
    assert exc_info.value.extra.get("reason") == "missing_services"


@pytest.mark.asyncio
async def test_ai_task_no_model_raises():
    gateway = _FakeModelGateway(result=_FakeGatewayResult(output={}))
    services = _services(gateway=gateway, default_model=None)

    node = _node("ai.task", parameters={"user_prompt": "test"})
    with pytest.raises(ExecutionError) as exc_info:
        await AiTaskExecutor().execute(
            node=node,
            definition=AI_TASK_DEFINITION,
            context=_ctx(services=services),
        )
    assert exc_info.value.extra.get("reason") == "no_model"
