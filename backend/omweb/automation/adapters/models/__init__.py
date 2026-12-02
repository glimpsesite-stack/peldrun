# backend/omweb/automation/adapters/models/__init__.py

"""Adapters for the ModelGateway port.

This package hosts the concrete implementation of the
``ModelGateway`` port plus the ``BudgetedModelGateway`` decorator
that enforces Automation budget limits.

The two exports form the standard wiring::

    from omweb.automation.adapters.models import (
        PeldrunModelGateway,
        VaultResolver,
    )
    from omweb.automation.adapters.models import (
        BudgetedModelGateway,
    )

    raw = PeldrunModelGateway(VaultResolver())
    gateway = BudgetedModelGateway(
        raw, budget_port,
        run_id=..., automation_id=..., step_id=..., budgets=...,
    )

Passing dependencies explicitly (rather than defaulting inside the
classes) keeps the dependency graph visible and lets tests inject
fakes without touching the filesystem or the DB.
"""

from __future__ import annotations

from omweb.automation.adapters.models.budgeted_model_gateway import (
    BudgetedModelGateway,
    estimate_tokens_for_request,
)
from omweb.automation.adapters.models.peldrun_model_gateway import (
    PeldrunModelGateway,
)
from omweb.automation.adapters.models.vault_resolver import VaultResolver

__all__ = [
    "BudgetedModelGateway",
    "PeldrunModelGateway",
    "VaultResolver",
    "estimate_tokens_for_request",
]
