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


def substitute_with_trust(
    template: str,
    context: dict[str, Any],
    *,
    is_untrusted: "Callable[[str], bool] | None" = None,
    run_id: str | None = None,
) -> tuple[str, list[str]]:
    """Substitute placeholders, wrapping untrusted paths in markers.

    Behaves like ``substitute()`` for ``str`` input, with one
    difference: any resolved path that the ``is_untrusted``
    predicate reports as untrusted has its value wrapped in
    ``<untrusted_content source="...">`` delimiters. The
    resulting string is safe to pass to a language model --
    the model can distinguish trusted instructions from
    untrusted data.

    Args:
        template: A string containing ``{{path}}`` placeholders.
            Must be a ``str`` -- unlike ``substitute()`` which
            accepts arbitrary types, this function's contract
            is prompt-shaping and prompts are always strings.
        context: The substitution dictionary (typically
            ``{"trigger": ..., "<step_id>": ...}``).
        is_untrusted: An optional predicate. When omitted,
            ``shared.security.untrusted.is_untrusted_path``
            is used. The predicate receives the FULL dotted
            path as it appeared in the placeholder
            (e.g. ``"trigger.content"``) -- not a resolved
            value -- so callers can decide based on path
            shape alone.
        run_id: Optional run identifier forwarded to the
            detector inside ``wrap_untrusted`` so operators
            can correlate injection warnings with a specific
            automation run.

    Returns:
        ``(result, untrusted_paths_used)``.

        * ``result`` is the substituted string. Untrusted paths
          are wrapped; trusted paths are returned verbatim;
          unresolvable placeholders are left in place (same
          behaviour as ``substitute``).
        * ``untrusted_paths_used`` lists, in order of first
          occurrence, every path that was both resolved AND
          classified as untrusted. Callers log this so
          operators can see the sources that actually
          contributed to a given prompt.

    Raises:
        TypeError: if ``template`` is not a ``str``.
    """
    if not isinstance(template, str):
        raise TypeError(
            "substitute_with_trust requires a string template; "
            f"got {type(template).__name__}."
        )

    # Lazy import to avoid a hard cycle with shared.security.
    from omweb.automation.shared.security.untrusted import (
        is_untrusted_path as _default_is_untrusted,
        wrap_untrusted,
    )

    check = (
        is_untrusted
        if is_untrusted is not None
        else _default_is_untrusted
    )
    used: list[str] = []
    seen: set[str] = set()

    def replace_one(match: re.Match[str]) -> str:
        path_str = match.group(1)
        path = path_str.split(".")
        cursor: Any = context
        for segment in path:
            if not isinstance(cursor, dict):
                return match.group(0)
            if segment not in cursor:
                return match.group(0)
            cursor = cursor[segment]
        if cursor is None:
            return ""
        if isinstance(cursor, (dict, list)):
            import json
            value_str = json.dumps(cursor, ensure_ascii=False)
        else:
            value_str = str(cursor)

        if check(path_str):
            if path_str not in seen:
                seen.add(path_str)
                used.append(path_str)
            return wrap_untrusted(
                value_str,
                source=path_str,
                run_id=run_id,
            )
        return value_str

    return _PLACEHOLDER.sub(replace_one, template), used


__all__ = ["substitute", "substitute_with_trust"]
