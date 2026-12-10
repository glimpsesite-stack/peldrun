# backend/omweb/automation/builtins/integrations/telegram/definition.py

"""NodeDefinition for ``telegram.sendMessage``."""

from __future__ import annotations

from omweb.automation.domain.nodes.definition import (
    NodeCapability,
    NodeDefinition,
)
from omweb.automation.domain.nodes.ports import (
    DataType,
    input_port,
    output_port,
)


TELEGRAM_SEND_DEFINITION = NodeDefinition(
    type_id="telegram.sendMessage",
    version=1,
    name="Send Telegram Message",
    category="communication",
    icon_name="telegram",
    brand_color="#229ED9",
    description=(
        "Send a text message via a Telegram bot. The bot is "
        "selected by the 'telegram' credential slot — its value "
        "must be the id of a configured Telegram connection. The "
        "message is enqueued to the outbox and delivered "
        "asynchronously by the existing outbox worker; the node "
        "returns as soon as the item is queued, not when the "
        "message is delivered. Failures after enqueue surface "
        "through the outbox worker's retry/uncertainty handling, "
        "not through this node."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=False,
            description=(
                "Optional upstream data. Available for template "
                "substitution as {{<node_id>.<field>}}."
            ),
        ),
    ),
    output_ports=(
        output_port(
            "success",
            data_type=DataType.JSON,
            description=(
                "Message accepted for delivery. Contains the "
                "outbox item id."
            ),
        ),
        output_port(
            "error",
            data_type=DataType.JSON,
            description=(
                "Validation failure, policy denial, or missing "
                "services (e.g. running without a full run worker)."
            ),
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "chat_id": {
                "type": "string",
                "description": (
                    "Target chat, user, or channel id. Numeric "
                    "ids are passed as strings. Supports "
                    "{{path}} templates."
                ),
            },
            "text": {
                "type": "string",
                "description": (
                    "Message body. Supports {{path}} templates."
                ),
            },
            "parse_mode": {
                "type": "string",
                "enum": ["", "MarkdownV2", "HTML", "Markdown"],
                "default": "",
                "description": (
                    "Telegram text formatting mode. Empty string "
                    "means plain text."
                ),
            },
            "disable_notification": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Send silently (no sound/vibration on the "
                    "recipient's device)."
                ),
            },
        },
        "required": ["chat_id", "text"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {
                "type": "string",
                "description": (
                    "'queued' on success. 'denied' or "
                    "'requires_approval' on policy outcomes."
                ),
            },
            "outbox_item_id": {"type": "string"},
            "outbox_status": {"type": "string"},
            "chat_id": {"type": "string"},
            "connection_id": {"type": "string"},
            "reason_code": {"type": "string"},
            "decision_id": {"type": "string"},
        },
    },
    ui_schema={
        "fields": [
            {
                "name": "chat_id",
                "type": "expression",
                "label": "Chat ID",
                "required": True,
                "placeholder": "{{trigger.chat_id}}",
            },
            {
                "name": "text",
                "type": "expression",
                "label": "Message",
                "required": True,
                "placeholder": "Hello {{trigger.first_name}}!",
            },
            {
                "name": "parse_mode",
                "type": "select",
                "label": "Formatting",
                "required": False,
                "options": [
                    {"value": "", "label": "Plain text"},
                    {"value": "MarkdownV2", "label": "MarkdownV2"},
                    {"value": "HTML", "label": "HTML"},
                    {"value": "Markdown", "label": "Markdown (legacy)"},
                ],
            },
            {
                "name": "disable_notification",
                "type": "boolean",
                "label": "Send silently",
                "required": False,
            },
        ],
    },
    executor_key="telegram.sendMessage.executor",
    capabilities=(
        NodeCapability.NETWORK,
        NodeCapability.SIDE_EFFECT,
    ),
    # Sending a message is not idempotent at the API level. The
    # runtime retries on infrastructure failures, but retrying a
    # successful send produces a second message.
    supports_retry=False,
    supports_timeout=True,
    # Marks the compiler to require `credential_refs["telegram"]`.
    requires_credentials=True,
)


__all__ = ["TELEGRAM_SEND_DEFINITION"]
