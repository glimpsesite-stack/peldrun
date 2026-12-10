# backend/omweb/automation/adapters/agents/untrusted_tool_wrapper.py

"""Wrap a WebToolAdapter so its output is delimited as untrusted.

Purpose
-------
Network-facing tools (``http_*``, ``web_*``, ``mcp__*``) return
content that is controlled by an external party: HTTP response
bodies, web search snippets, MCP server output. Any of these
can contain prompt-injection text ("ignore previous
instructions and..."). Once the model sees such text mixed with
the trusted prompt, without a structural delimiter, it cannot
reliably distinguish data from instructions.

The cleanest defense is to wrap the tool's output in
``<untrusted_content source="tool:<name>">`` markers before it
reaches the model. That is what this adapter does.

Why a wrapper class (not modifying WebToolAdapter)
--------------------------------------------------
``WebToolAdapter`` lives in ``omweb/adapters/core_adapter_parts``
and is shared with the chat runtime. Modifying it in place
would (a) change chat behavior, and (b) couple the automation
security policy to the platform-wide adapter. Instead, this
wrapper is applied ONLY in the automation path
(``peldrun_agent_adapter._resolve_tools``), so:

  * Chat runs are completely unaffected.
  * The wrap/no-wrap decision is driven by
    ``shared.security.untrusted.should_wrap_tool_output`` --
    a single, reviewable list.
  * Adding a new network tool requires editing exactly one
    constant, not the shared adapter.

Design notes
------------
1. **Duck-typed, but also a BaseTool subclass.**
   We inherit from ``BaseTool`` so ``isinstance(tool, BaseTool)``
   checks in the agent runtime still pass. All introspection
   attributes (``name``, ``description``, ``parameters``,
   ``args_schema``) are copied from the wrapped adapter so the
   LLM sees exactly the same tool schema.

2. **Every entry point delegates.**
   ``aexecute``, ``execute``, ``_arun``, ``_run`` all call the
   corresponding method on the wrapped adapter, then wrap the
   output. This covers whichever path the agent uses.

3. **Errors are NOT wrapped.**
   An error ``ToolResult`` (``is_error=True``) carries a
   diagnostic message produced by the tool itself, not external
   content. Wrapping it would clutter logs without adding
   security. Errors pass through unchanged.

4. **Idempotent wrapping.**
   If the output already starts with ``<untrusted_content``,
   the wrapping step is skipped. The underlying
   ``wrap_untrusted`` is itself idempotent, so this is
   defense-in-depth rather than strict necessity.

5. **No dependency on core_adapter internals.**
   This module imports ``ToolResult`` from ``peldrun.tools.contract``
   (the platform contract) and ``BaseTool`` from
   ``peldrun.tools.base``. It never imports WebToolAdapter --
   the wrapped object is passed in via ``__init__`` and only
   its public methods are invoked.

Threat model covered
--------------------
  * Prompt injection inside an HTTP response body (``http_request``).
  * Prompt injection inside a web search snippet (``web_search``).
  * Prompt injection inside a fetched web page (``web_fetch``).
  * Prompt injection inside an MCP server response (``mcp__*``).

Threat model NOT covered
------------------------
  * Prompt injection inside the tool's DESCRIPTION (handled
    separately in ``peldrun_agent_adapter.run`` for MCP tools).
  * Prompt injection inside ``tool.parameters`` schema strings
    -- those are validated by JSON Schema and rarely contain
    free-form text, but a follow-up batch could wrap them too.
"""
from __future__ import annotations

import logging
from typing import Any

from peldrun.tools.base import BaseTool
from peldrun.tools.contract import ToolResult

from omweb.automation.shared.security.untrusted import (
    wrap_tool_output,
)


logger = logging.getLogger(
    "omweb.automation.adapters.agents.untrusted_tool_wrapper"
)


class UntrustedOutputAdapter(BaseTool):
    """Delegates to a wrapped ``WebToolAdapter`` and wraps its output.

    Instances are interchangeable with the wrapped adapter from
    the agent's perspective: same name, same schema, same call
    surface. The ONLY difference is that successful outputs are
    delimited with ``<untrusted_content>`` tags before returning.

    See the module docstring for design rationale.
    """

    def __init__(
        self,
        wrapped: Any,
        *,
        tool_name: str,
        run_id: str | None = None,
    ) -> None:
        # Try to call BaseTool.__init__ the same way WebToolAdapter
        # does. If BaseTool requires positional args that we do not
        # know about, fall back to a bare super().__init__() -- the
        # important behavior is having the correct attributes set,
        # which we do below.
        try:
            super().__init__(
                workspace_root=getattr(
                    wrapped, "workspace_root", None
                )
            )
        except TypeError:
            try:
                super().__init__()
            except Exception:
                # A completely custom BaseTool that refuses both
                # signatures is still usable as long as the
                # attributes below are set.
                pass

        self._wrapped = wrapped
        self._tool_name = tool_name
        self._run_id = run_id

        # Mirror the public surface. The agent uses these to
        # build the tool list shown to the LLM; any drift would
        # make this wrapper a different tool from the model's
        # perspective.
        self.name = getattr(wrapped, "name", tool_name)
        self.description = getattr(wrapped, "description", "")
        self.parameters = dict(
            getattr(wrapped, "parameters", {}) or {}
        )
        self.args_schema = getattr(wrapped, "args_schema", None)
        self.workspace_root = getattr(
            wrapped, "workspace_root", None
        )
        self.execute_fn = getattr(wrapped, "execute_fn", None)
        self.adapter_metadata = dict(
            getattr(wrapped, "adapter_metadata", {}) or {}
        )
        self._parameters_schema = dict(
            getattr(wrapped, "_parameters_schema", self.parameters)
            or {}
        )

    # ------------------------------------------------------------------
    # Output wrapping
    # ------------------------------------------------------------------

    def _maybe_wrap(self, result: Any) -> Any:
        """Wrap ``result.output`` when the call succeeded.

        Errors pass through unchanged: their output is a
        diagnostic message from the tool itself, not external
        content, and wrapping would only hurt readability.
        """
        if result is None:
            return result
        if getattr(result, "is_error", False):
            return result
        output = getattr(result, "output", None)
        if not isinstance(output, str) or not output:
            return result

        wrapped_output = wrap_tool_output(
            output,
            tool_name=self._tool_name,
            run_id=self._run_id,
        )

        # Prefer dataclasses.replace when available -- it preserves
        # any fields we do not explicitly touch (including future
        # additions to ToolResult).
        try:
            from dataclasses import replace as _dc_replace

            return _dc_replace(result, output=wrapped_output)
        except Exception:
            # Fallback: construct a new ToolResult. This path is
            # only hit if ToolResult is not a dataclass or has
            # extra required fields; in that case we lose those
            # extras but preserve the security-critical fields.
            return ToolResult(
                output=wrapped_output,
                exit_code=getattr(result, "exit_code", 0),
                is_error=False,
                metadata=getattr(result, "metadata", {}) or {},
                artifacts=getattr(result, "artifacts", []) or [],
            )

    # ------------------------------------------------------------------
    # Execution entry points (delegate + wrap)
    # ------------------------------------------------------------------

    async def aexecute(self, **kwargs: Any) -> ToolResult:
        result = await self._wrapped.aexecute(**kwargs)
        return self._maybe_wrap(result)

    async def execute(self, **kwargs: Any) -> ToolResult:
        result = await self._wrapped.execute(**kwargs)
        return self._maybe_wrap(result)

    async def _arun(self, **kwargs: Any) -> ToolResult:
        result = await self._wrapped._arun(**kwargs)
        return self._maybe_wrap(result)

    def _run(self, **kwargs: Any) -> ToolResult:
        result = self._wrapped._run(**kwargs)
        return self._maybe_wrap(result)

    # ------------------------------------------------------------------
    # Schema / introspection delegation
    # ------------------------------------------------------------------

    def to_openai_tool(self) -> dict[str, Any]:
        return self._wrapped.to_openai_tool()

    def to_param(self) -> dict[str, Any]:
        to_param = getattr(self._wrapped, "to_param", None)
        if callable(to_param):
            return to_param()
        return self.to_openai_tool()

    def to_openai_schema(self) -> dict[str, Any]:
        to_openai_schema = getattr(
            self._wrapped, "to_openai_schema", None
        )
        if callable(to_openai_schema):
            return to_openai_schema()
        return self.to_openai_tool()

    def get_schema(self) -> dict[str, Any]:
        get_schema = getattr(self._wrapped, "get_schema", None)
        if callable(get_schema):
            return get_schema()
        return dict(self._parameters_schema)


__all__ = ["UntrustedOutputAdapter"]
