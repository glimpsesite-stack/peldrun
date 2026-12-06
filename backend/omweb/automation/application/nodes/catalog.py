# backend/omweb/automation/application/nodes/catalog.py

"""NodeCatalog — the central registry of node definitions and executors.

The catalog is the ONLY source of truth for "what nodes exist in this
process". The Graph Compiler queries it to validate that a graph
references known node types; the Graph Runtime queries it to resolve
``executor_key`` to a concrete ``NodeExecutor``. No component is
allowed to hard-code ``if node.type_id == "..."`` (ADR-006).

Design rules (Blueprint ADR-003, ADR-006, §8, §25):
  * A definition is registered by ``(type_id, version)``. Two
    definitions with the same key are a programming error — the
    catalog raises at registration time, not at use time.
  * An executor is registered by ``executor_key``. Multiple
    definitions MAY share an executor (e.g. all nodes of a connector
    share one HTTP executor), but one definition MUST map to exactly
    one executor.
  * The catalog is populated once at process startup. It is NOT
    safe to mutate concurrently — registration is a
    single-threaded startup operation. Reads are lock-free because
    the registry is frozen after startup.
  * ``list_all`` returns a stable, sorted tuple so tests and
    documentation can rely on the order.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from typing import Iterable

from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.ports.node_executor import NodeExecutor
from omweb.automation.shared.errors import ValidationError


class NodeCatalog:
    """Central registry for node definitions and their executors.

    Lifecycle:
        1. Instantiate at process startup.
        2. ``register(...)`` each built-in node (from
           ``builtins.core.register_builtin_nodes``).
        3. Optionally load connector- and plugin-provided nodes.
        4. Hand the catalog to the Graph Compiler and Graph Runtime
           as a read-only singleton.
        5. Never mutate after startup.

    Test usage:
        Tests that need an isolated catalog should construct a fresh
        instance per test and register only what the test requires.
        ``NodeCatalog`` is intentionally mutable via ``register`` —
        it is the caller's responsibility to freeze it after startup.
    """

    def __init__(self) -> None:
        self._definitions: dict[tuple[str, int], NodeDefinition] = {}
        self._executors: dict[str, NodeExecutor] = {}
        # Reverse index: definition key -> executor_key, used for
        # fast ``resolve_executor(definition)`` lookups.
        self._definition_to_executor_key: dict[
            tuple[str, int], str
        ] = {}

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def register(
        self,
        definition: NodeDefinition,
        executor: NodeExecutor,
    ) -> None:
        """Register a node definition and its executor.

        Idempotency:
            Re-registering the SAME ``(type_id, version)`` with the
            SAME executor object is a no-op. Re-registering with a
            DIFFERENT executor object raises ``ValidationError`` —
            this catches double-registration at startup while
            tolerating accidental duplicate imports.

        Raises:
            ValidationError: on duplicate definition key with a
                different executor, or on an executor_key collision
                between two different executor objects.
        """
        key = definition.key  # (type_id, version)

        existing_key = self._definition_to_executor_key.get(key)
        if existing_key is not None:
            existing_executor = self._executors[existing_key]
            if existing_executor is executor:
                # Same definition key + same executor object = safe
                # no-op (accidental double registration).
                return
            raise ValidationError(
                f"Node definition {definition.type_id!r}@"
                f"{definition.version} is already registered with a "
                f"different executor. Registration is not idempotent "
                f"across executor objects."
            )

        executor_key = definition.executor_key
        existing_for_key = self._executors.get(executor_key)
        if existing_for_key is not None and existing_for_key is not executor:
            raise ValidationError(
                f"executor_key {executor_key!r} is already bound to a "
                f"different NodeExecutor instance. Use a distinct "
                f"executor_key per executor object, or share the "
                f"same instance across definitions."
            )

        self._definitions[key] = definition
        self._executors[executor_key] = executor
        self._definition_to_executor_key[key] = executor_key

    # ------------------------------------------------------------------
    # Lookups
    # ------------------------------------------------------------------

    def get_definition(
        self,
        type_id: str,
        version: int,
    ) -> NodeDefinition:
        """Return the definition for ``(type_id, version)``.

        Raises:
            KeyError: if not registered. The compiler treats a
                ``KeyError`` as ``unknown_node_type`` /
                ``unsupported_node_version``.
        """
        key = (type_id, version)
        try:
            return self._definitions[key]
        except KeyError:
            raise KeyError(
                f"Unknown node definition: {type_id!r}@{version}."
            ) from None

    def try_get_definition(
        self,
        type_id: str,
        version: int,
    ) -> NodeDefinition | None:
        """Non-raising variant of ``get_definition``."""
        return self._definitions.get((type_id, version))

    def resolve_executor(
        self,
        definition: NodeDefinition,
    ) -> NodeExecutor:
        """Return the executor bound to ``definition.executor_key``.

        Raises:
            KeyError: if the definition was never registered (its
                executor was not stored).
        """
        key = definition.key
        executor_key = self._definition_to_executor_key.get(key)
        if executor_key is None:
            raise KeyError(
                f"Definition {definition.type_id!r}@"
                f"{definition.version} is not registered."
            )
        return self._executors[executor_key]

    # ------------------------------------------------------------------
    # Enumerations
    # ------------------------------------------------------------------

    def list_all(self) -> tuple[NodeDefinition, ...]:
        """Return all definitions, sorted by ``(type_id, version)``."""
        return tuple(
            self._definitions[k]
            for k in sorted(self._definitions.keys())
        )

    def list_latest(self) -> tuple[NodeDefinition, ...]:
        """Return the LATEST version of each type_id, sorted.

        Useful for the Node Catalog UI, which shows one card per
        node type (not per version).
        """
        latest: dict[str, NodeDefinition] = {}
        for (type_id, version), definition in self._definitions.items():
            current = latest.get(type_id)
            if current is None or current.version < version:
                latest[type_id] = definition
        return tuple(
            latest[type_id] for type_id in sorted(latest.keys())
        )

    def list_by_category(
        self,
        category: str,
    ) -> tuple[NodeDefinition, ...]:
        """Return all definitions in ``category`` (latest versions only)."""
        return tuple(
            d for d in self.list_latest() if d.category == category
        )

    def categories(self) -> tuple[str, ...]:
        """Return all distinct categories present, sorted."""
        return tuple(
            sorted({d.category for d in self._definitions.values()})
        )

    # ------------------------------------------------------------------
    # Test utilities
    # ------------------------------------------------------------------

    def clear(self) -> None:
        """Remove all registrations. Intended for tests only."""
        self._definitions.clear()
        self._executors.clear()
        self._definition_to_executor_key.clear()

    def __len__(self) -> int:
        return len(self._definitions)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, tuple) and key in self._definitions


__all__ = ["NodeCatalog"]
