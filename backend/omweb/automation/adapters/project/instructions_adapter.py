# backend/omweb/automation/adapters/project/instructions_adapter.py

"""Adapter for reading Project Instructions.

Wraps the user-authored instructions that PELDRUN's project
prompting subsystem attaches to chat/agent prompts
(``project_prompting.build_instructions_block``). Automation
reads the RAW text, not the formatted block, so the
``ContextResolver`` can decide how to present it.

Design notes
------------

1. **Config loader is injected.**

   Project data comes from a source we cannot depend on at
   module load -- the project repository (whatever module owns
   it) is not part of Automation. The composition root supplies
   a callable that returns the project's config dict (or
   ``None`` when the project is missing). Tests pass a lambda.
   This keeps the adapter independent of where project config
   is stored today and free to migrate tomorrow.

2. **Strict enable check matches project_prompting.**

   ``build_instructions_block`` uses ``is not True`` on
   ``project_instructions_enabled``. We mirror that: a string
   ``"true"``, a number ``1``, or any truthy non-``True`` value
   does not enable the feature. This is a correctness boundary
   the existing router established; deviating would produce
   different behavior between chat and automation.

3. **Trimming and capping match the source.**

   ``MAX_INSTRUCTIONS_CHARS`` is imported from the source
   module so the two code paths cannot diverge. If the limit
   changes in ``project_prompting.py``, this adapter inherits
   the change automatically.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from omweb.automation.ports.project_context import InstructionsResult
from omweb.automation.shared.errors import ValidationError


class InstructionsAdapter:
    """Read-only Project Instructions access."""

    def __init__(
        self,
        config_loader: Callable[[str], Mapping[str, Any] | None],
    ) -> None:
        # ``config_loader(project_id)`` returns the project's
        # config dict or ``None``. The exact source (repository,
        # router, JSON file) is the composition root's concern.
        self._load_config = config_loader

    async def get_instructions(
        self, project_id: str
    ) -> InstructionsResult:
        """Return the project's instructions as a typed result."""
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValidationError(
                "InstructionsAdapter.get_instructions requires a "
                "non-empty project_id.",
                extra={"project_id": project_id},
            )

        # Lazy import -- see the ``KnowledgeAdapter`` design note.
        from omweb.projects.project_prompting import (
            MAX_INSTRUCTIONS_CHARS,
        )

        project = self._load_config(project_id)
        if not isinstance(project, Mapping):
            return InstructionsResult(enabled=False, text="")

        # Strict check mirroring project_prompting.build_instructions_block.
        if project.get("project_instructions_enabled") is not True:
            return InstructionsResult(enabled=False, text="")

        raw = project.get("project_instructions")
        if not isinstance(raw, str):
            return InstructionsResult(enabled=False, text="")

        trimmed = raw.strip()
        if not trimmed:
            return InstructionsResult(enabled=False, text="")

        return InstructionsResult(
            enabled=True,
            text=trimmed[:MAX_INSTRUCTIONS_CHARS],
        )


__all__ = ["InstructionsAdapter"]
