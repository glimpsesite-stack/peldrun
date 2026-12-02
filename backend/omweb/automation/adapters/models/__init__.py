# backend/omweb/automation/adapters/models/__init__.py

"""Adapters for the ModelGateway port.

This package hosts the concrete implementation of the
``ModelGateway`` port declared in
``omweb.automation.ports.model_gateway``. It depends on the
existing PELDRUN LLM infrastructure (``peldrun.llm``) -- it does
NOT reimplement provider resolution, vault parsing, or dispatcher
logic. See plan §18 ("لن ننشئ Dispatcher جديدًا").

The two exports here form the standard wiring::

    from omweb.automation.adapters.models import (
        PeldrunModelGateway,
        VaultResolver,
    )

    gateway = PeldrunModelGateway(VaultResolver())

Passing ``VaultResolver`` explicitly (rather than defaulting inside
``PeldrunModelGateway``) keeps the dependency graph explicit and lets
tests inject a fake resolver without touching the filesystem.
"""

from __future__ import annotations

from omweb.automation.adapters.models.peldrun_model_gateway import (
    PeldrunModelGateway,
)
from omweb.automation.adapters.models.vault_resolver import VaultResolver

__all__ = [
    "PeldrunModelGateway",
    "VaultResolver",
]
