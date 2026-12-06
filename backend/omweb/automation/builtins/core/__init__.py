# backend/omweb/automation/builtins/core/__init__.py

"""Built-in core nodes and their registration entry point.

This package exposes a single function, ``register_builtin_nodes``,
which is called once during Automation application startup to
populate the ``NodeCatalog`` with all core node types.

Design rules (Blueprint §8.2, §25):
  * Registration happens at startup — never on first use.
  * A missing built-in node causes a loud failure at startup, not a
    silent failure at runtime.
  * Node ordering in the registration list is alphabetical by
    ``type_id`` so startup logs are deterministic and diffable.

Adding a new core node:
    1. Create ``builtins/core/<name>.py`` exporting a
       ``<NAME>_DEFINITION`` and a ``<Name>Executor``.
    2. Import both here.
    3. Append ``(<NAME>_DEFINITION, <Name>Executor())`` to
       ``_BUILTIN_NODES``.
    4. Add a test in ``tests/unit/builtins/test_<name>.py``.
"""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import (
    register_many,
    register_node,
)
from omweb.automation.builtins.core.condition import (
    CONDITION_DEFINITION,
    ConditionExecutor,
)
from omweb.automation.builtins.core.delay import (
    DELAY_DEFINITION,
    DelayExecutor,
)
from omweb.automation.builtins.core.end import (
    END_DEFINITION,
    EndExecutor,
)
from omweb.automation.builtins.core.transform import (
    TRANSFORM_DEFINITION,
    TransformExecutor,
)
from omweb.automation.builtins.core.trigger import (
    TRIGGER_DEFINITION,
    TriggerExecutor,
)
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.ports.node_executor import NodeExecutor


# ---------------------------------------------------------------------------
# Registry of built-in nodes
# ---------------------------------------------------------------------------


_BUILTIN_NODES: tuple[
    tuple[NodeDefinition, NodeExecutor], ...
] = (
    (CONDITION_DEFINITION, ConditionExecutor()),
    (DELAY_DEFINITION, DelayExecutor()),
    (END_DEFINITION, EndExecutor()),
    (TRANSFORM_DEFINITION, TransformExecutor()),
    (TRIGGER_DEFINITION, TriggerExecutor()),
)
"""The canonical list of core nodes.

Ordering is by ``type_id`` — kept alphabetical for deterministic
startup logs. New core nodes MUST be appended (not prepended) and
MUST preserve alphabetical order.
"""


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def register_builtin_nodes(catalog: NodeCatalog) -> int:
    """Register every core node on ``catalog``.

    Returns the number of nodes registered. Called exactly once at
    startup by the Automation application bootstrap. Calling it twice
    on the same catalog is safe: ``NodeCatalog.register`` treats
    re-registration of the SAME definition+executor pair as a no-op,
    but constructing a fresh ``EndExecutor()`` / ``ConditionExecutor()``
    instance would raise. To make the bootstrap idempotent, callers
    should either:

      * Call this function ONCE per catalog instance, or
      * Wrap the call in a guard that detects the "already registered"
        case if startup code may run more than once.

    Startup code in Peldrun calls this once, at module import time,
    against the process-global catalog.
    """
    return register_many(catalog, _BUILTIN_NODES)


def register_single_builtin(
    catalog: NodeCatalog,
    type_id: str,
) -> None:
    """Register exactly one built-in node by ``type_id``.

    Used by tests that need a minimal catalog. Raises ``KeyError``
    if ``type_id`` does not match any built-in.
    """
    for definition, executor in _BUILTIN_NODES:
        if definition.type_id == type_id:
            register_node(
                catalog,
                definition=definition,
                executor=executor,
            )
            return
    raise KeyError(
        f"No built-in node with type_id {type_id!r}. "
        f"Available: "
        f"{sorted(d.type_id for d, _ in _BUILTIN_NODES)}."
    )


__all__ = [
    "register_builtin_nodes",
    "register_single_builtin",
]
