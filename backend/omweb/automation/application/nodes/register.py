# backend/omweb/automation/application/nodes/register.py

"""Helpers for registering node definitions on a NodeCatalog.

Node registration is a routine operation: a developer defines a
NodeDefinition, provides a NodeExecutor, and calls a single function.
This module provides the ergonomic surface on top of the raw
``NodeCatalog.register`` call.

Design rules:
  * ``register_node`` is the canonical entry point for a single node.
  * ``register_many`` is the canonical entry point for a batch (used
    by ``builtins.core.register_builtin_nodes``).
  * Both functions validate at registration time, not at use time.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from typing import Iterable

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.ports.node_executor import NodeExecutor
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Single registration
# ---------------------------------------------------------------------------


def register_node(
    catalog: NodeCatalog,
    *,
    definition: NodeDefinition,
    executor: NodeExecutor,
) -> None:
    """Register one node definition + executor on ``catalog``.

    Semantics match ``NodeCatalog.register`` — this is a thin alias
    that exists to give call sites a stable, discoverable name.

    Raises:
        ValidationError: on duplicate registration with a different
            executor, or on executor_key collisions.
    """
    if catalog is None:
        raise ValidationError("catalog must not be None.")
    if definition is None:
        raise ValidationError("definition must not be None.")
    if executor is None:
        raise ValidationError("executor must not be None.")
    catalog.register(definition, executor)


# ---------------------------------------------------------------------------
# Batch registration
# ---------------------------------------------------------------------------


def register_many(
    catalog: NodeCatalog,
    registrations: Iterable[tuple[NodeDefinition, NodeExecutor]],
) -> int:
    """Register a batch of ``(definition, executor)`` pairs.

    Returns the number of pairs registered. Duplicates are governed
    by ``NodeCatalog.register``'s idempotency rules.

    Raises:
        ValidationError: on any duplicate conflict.
    """
    if catalog is None:
        raise ValidationError("catalog must not be None.")
    count = 0
    for definition, executor in registrations:
        register_node(catalog, definition=definition, executor=executor)
        count += 1
    return count


# ---------------------------------------------------------------------------
# Validation helper
# ---------------------------------------------------------------------------


def assert_registered(
    catalog: NodeCatalog,
    *,
    type_id: str,
    version: int,
) -> NodeDefinition:
    """Return the definition or raise a structured error.

    Used by startup code to fail loudly if a required built-in node
    was forgotten. Fails with ``ValidationError`` (not ``KeyError``)
    so callers do not need to catch a bare exception during startup.
    """
    definition = catalog.try_get_definition(type_id, version)
    if definition is None:
        raise ValidationError(
            f"Required node {type_id!r}@{version} is not registered "
            f"in the catalog. This is a startup configuration error.",
            extra={"type_id": type_id, "version": version},
        )
    return definition


__all__ = ["assert_registered", "register_many", "register_node"]
