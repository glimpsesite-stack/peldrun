# backend/omweb/automation/builtins/integrations/email/definition.py

"""NodeDefinition for ``email.send``."""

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


EMAIL_SEND_DEFINITION = NodeDefinition(
    type_id="email.send",
    version=1,
    name="Send Email",
    category="communication",
    icon_name="email",
    brand_color="#EA4335",
    description=(
        "Send an email via a configured SMTP connection. The "
        "connection is selected by the 'email' credential slot — "
        "its value must be the id of a configured Email "
        "connection. The email is enqueued to the outbox and "
        "delivered asynchronously; the node returns as soon as the "
        "item is queued."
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
                "Email accepted for delivery. Contains the outbox "
                "item id."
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
            "to": {
                "description": (
                    "Recipient email address, or list of "
                    "addresses. Supports {{path}} templates on "
                    "each address."
                ),
            },
            "subject": {
                "type": "string",
                "description": (
                    "Email subject line. Supports {{path}} "
                    "templates."
                ),
            },
            "body": {
                "type": "string",
                "description": (
                    "Plain-text email body. Supports {{path}} "
                    "templates."
                ),
            },
            "html_body": {
                "type": "string",
                "description": (
                    "Optional HTML body. When provided, sent as a "
                    "multipart/alternative alongside the plain "
                    "body. Supports templates."
                ),
            },
            "cc": {
                "description": (
                    "Optional CC recipients (string or list)."
                ),
            },
            "bcc": {
                "description": (
                    "Optional BCC recipients (string or list)."
                ),
            },
        },
        "required": ["to", "subject", "body"],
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
            "to": {},
            "subject": {"type": "string"},
            "connection_id": {"type": "string"},
            "reason_code": {"type": "string"},
            "decision_id": {"type": "string"},
        },
    },
    ui_schema={
        "fields": [
            {
                "name": "to",
                "type": "expression",
                "label": "To",
                "required": True,
                "placeholder": "{{trigger.email}}",
            },
            {
                "name": "subject",
                "type": "expression",
                "label": "Subject",
                "required": True,
                "placeholder": "Re: {{trigger.subject}}",
            },
            {
                "name": "body",
                "type": "textarea",
                "label": "Body (plain text)",
                "required": True,
            },
            {
                "name": "html_body",
                "type": "textarea",
                "label": "Body (HTML, optional)",
                "required": False,
            },
            {
                "name": "cc",
                "type": "text",
                "label": "CC (optional)",
                "required": False,
            },
            {
                "name": "bcc",
                "type": "text",
                "label": "BCC (optional)",
                "required": False,
            },
        ],
    },
    executor_key="email.send.executor",
    capabilities=(
        NodeCapability.NETWORK,
        NodeCapability.SIDE_EFFECT,
    ),
    supports_retry=False,  # Duplicate email = duplicate delivery
    supports_timeout=True,
    requires_credentials=True,
)


__all__ = ["EMAIL_SEND_DEFINITION"]
