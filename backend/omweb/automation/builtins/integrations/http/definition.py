# backend/omweb/automation/builtins/integrations/http/definition.py

"""NodeDefinition for ``http.request``."""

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


HTTP_REQUEST_DEFINITION = NodeDefinition(
    type_id="http.request",
    version=1,
    name="HTTP Request",
    category="integration",
    description=(
        "Make an HTTP request to an external service. Supports "
        "GET/POST/PUT/PATCH/DELETE/HEAD with template substitution "
        "in URL, headers, and body. Blocks private IPs, cloud "
        "metadata endpoints, and non-HTTP protocols (SSRF "
        "protection). Credentials via the 'auth' slot are "
        "reserved but not yet wired — a future phase will add "
        "automatic bearer/basic injection."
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
            description="2xx response.",
        ),
        output_port(
            "error",
            data_type=DataType.JSON,
            description=(
                "4xx/5xx response, network failure, timeout, "
                "or SSRF block."
            ),
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "format": "uri",
                "description": (
                    "Full URL to fetch. Supports {{path}} templates."
                ),
            },
            "method": {
                "type": "string",
                "enum": [
                    "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD",
                ],
                "default": "GET",
            },
            "headers": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "default": {},
                "description": (
                    "Additional HTTP headers. Values support "
                    "{{path}} templates."
                ),
            },
            "body": {
                "description": (
                    "Request body. Strings are sent verbatim; "
                    "objects are JSON-encoded with "
                    "Content-Type: application/json. Supports "
                    "templates."
                ),
            },
            "timeout_ms": {
                "type": "integer",
                "minimum": 100,
                "maximum": 60000,
                "default": 10000,
                "description": "Client-side timeout in milliseconds.",
            },
            "follow_redirects": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Follow HTTP redirects. Disabled by default "
                    "for SSRF safety — enabling allows redirects "
                    "to any host that passes SSRF checks."
                ),
            },
        },
        "required": ["url", "method"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status_code": {"type": "integer"},
            "headers": {"type": "object"},
            "body": {},
            "content_type": {"type": "string"},
        },
        "description": (
            "On success: status_code, headers, body, content_type. "
            "On error from network/SSRF: {error: {code, message}}."
        ),
    },
    ui_schema={
        "fields": [
            {
                "name": "method",
                "type": "select",
                "label": "Method",
                "required": True,
                "options": [
                    {"value": "GET", "label": "GET"},
                    {"value": "POST", "label": "POST"},
                    {"value": "PUT", "label": "PUT"},
                    {"value": "PATCH", "label": "PATCH"},
                    {"value": "DELETE", "label": "DELETE"},
                    {"value": "HEAD", "label": "HEAD"},
                ],
            },
            {
                "name": "url",
                "type": "expression",
                "label": "URL",
                "required": True,
                "placeholder": "https://api.example.com/endpoint",
            },
            {
                "name": "headers",
                "type": "json",
                "label": "Headers",
                "required": False,
            },
            {
                "name": "body",
                "type": "textarea",
                "label": "Body",
                "required": False,
                "placeholder": '{"key": "{{trigger.value}}"}',
            },
            {
                "name": "timeout_ms",
                "type": "number",
                "label": "Timeout (ms)",
                "required": False,
                "placeholder": "10000",
            },
            {
                "name": "follow_redirects",
                "type": "boolean",
                "label": "Follow redirects",
                "required": False,
            },
        ],
    },
    executor_key="http.request.executor",
    capabilities=(
        NodeCapability.NETWORK,
        NodeCapability.SIDE_EFFECT,
    ),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
)


__all__ = ["HTTP_REQUEST_DEFINITION"]
