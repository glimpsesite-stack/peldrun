# backend/omweb/automation/application/workflows/template.py

"""Minimal `{{path}}` template substitution for workflow steps.

Supports exactly one syntax:

    {{path.to.value}}

Where ``path`` is a dot-separated key chain into the run context
dict. Missing keys leave the placeholder intact (visible in the
output, which makes debugging easier than silent empty strings).

Deliberately NOT a full template engine:

  * No conditionals, loops, or expressions -- a workflow step's
    inputs are configuration, not a program.
  * No escaping -- placeholders are simple tokens. A literal
    ``{{`` in text is preserved only if it is not a valid path
    (which is the common case for code samples).
  * No recursion -- one pass over the string. Nested results
    are converted via ``str()``.

For richer templating, a future iteration can swap this out for
Jinja2 with a restricted context, but that trades simplicity for
features most workflows do not need.

Context shape
-------------
The executor builds the context as:

    {
      "trigger": <run.input_payload>,   # the event's payload
      "<step_id>": <step_output>,       # every previously executed step's output
    }

Examples of valid templates:

    "{{trigger.content}}"                    -> "how are you today"
    "{{trigger.sender_external_id}}"         -> "679629322"
    "{{reply.reply}}"                        -> "Hi! How can I help?"
    "User said: {{trigger.content}}."        -> mixed text + value
"""

from __future__ import annotations

import re
from typing import Any


#: Matches ``{{ path }}`` -- one or more word/dot segments with
#: optional whitespace inside the braces.
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")


def substitute(value: Any, context: dict[str, Any]) -> Any:
    """Recursively substitute ``{{path}}`` placeholders in ``value``.

    Behaviour by type:

      * ``str``   -- placeholders replaced; unknown paths preserved.
      * ``dict``  -- each value substituted independently.
      * ``list``  -- each element substituted independently.
      * anything  -- returned unchanged (numbers, bools, None).

    Never raises. A malformed placeholder (or a path that does not
    resolve) leaves the original ``{{...}}`` token in place so the
    error is visible in the step output rather than silently
    dropping the reference.
    """
    if isinstance(value, str):
        return _substitute_str(value, context)
    if isinstance(value, dict):
        return {k: substitute(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, context) for v in value]
    return value


def _substitute_str(template: str, context: dict[str, Any]) -> str:
    def replace_one(match: re.Match[str]) -> str:
        path = match.group(1).split(".")
        cursor: Any = context
        for segment in path:
            if not isinstance(cursor, dict):
                # Path continued past a leaf; leave placeholder as-is.
                return match.group(0)
            if segment not in cursor:
                # Unknown key; leave placeholder as-is.
                return match.group(0)
            cursor = cursor[segment]
        if cursor is None:
            return ""
        if isinstance(cursor, (dict, list)):
            # Serialize non-scalar values so the template stays text.
            import json
            return json.dumps(cursor, ensure_ascii=False)
        return str(cursor)

    return _PLACEHOLDER.sub(replace_one, template)


__all__ = ["substitute"]
