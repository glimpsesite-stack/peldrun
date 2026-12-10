# backend/omweb/automation/builtins/integrations/max/definition.py

"""NodeDefinition for ``max.sendMessage``."""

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


MAX_SEND_DEFINITION = NodeDefinition(
    type_id="max.sendMessage",
    version=1,
    name="Send MAX Message",
    category="communication",
    icon_name="max",
    brand_color="#5B4BF0",
    description=(
        "Send a text message via a MAX (max.ru) bot. The bot is "
        "selected by the 'max' credential slot — its value must "
        "be the id of a configured MAX connection. The message "
        "is enqueued to the outbox and delivered asynchronously "
        "by the existing outbox worker via the MaxChannel; the "
        "node returns as soon as the item is queued, not when "
        "the message is delivered. Failures after enqueue "
        "surface through the outbox worker's retry/uncertainty "
        "handling, not through this node."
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
                "services."
            ),
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "connection_id": {
                "type": "string",
                "description": (
                    "The ID of the MAX connection to use. "
                    "Copy it from the Connection page."
                ),
            },
            "chat_id": {
                "type": "string",
                "description": (
                    "Target chat id or user id. Use {{trigger.thread_key}} "
                    "to reply to a chat, or {{trigger.sender_external_id}} "
                    "to reply directly to a user. Supports {{path}} templates."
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
                "enum": ["", "html", "markdown"],
                "default": "",
                "description": (
                    "MAX text formatting mode. Empty string "
                    "means plain text. MAX accepts 'html' and "
                    "'markdown'."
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
                "placeholder": "{{trigger.thread_key}}",
            },
            {
                "name": "text",
                "type": "expression",
                "label": "Message",
                "required": True,
                "placeholder": "Hello {{trigger.sender_display_name}}!",
            },
            {
                "name": "parse_mode",
                "type": "select",
                "label": "Formatting",
                "required": False,
                "options": [
                    {"value": "", "label": "Plain text"},
                    {"value": "html", "label": "HTML"},
                    {"value": "markdown", "label": "Markdown"},
                ],
            },
        ],
    },
    executor_key="max.sendMessage.executor",
    capabilities=(
        NodeCapability.NETWORK,
        NodeCapability.SIDE_EFFECT,
    ),
    # Sending is not idempotent at the API level. Retrying a
    # successful send produces a second message.
    supports_retry=False,
    supports_timeout=True,
    requires_credentials=True,
)


__all__ = ["MAX_SEND_DEFINITION"]
