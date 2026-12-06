# backend/peldrun/agents/multi/model_router.py
"""Core-side contract for per-specialist model routing (implemented by the Web layer)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


@runtime_checkable
class ChildModelRouter(Protocol):
    """Protocol implemented by ``omweb.agents.delegation_policy.PolicyModelRouter``.

    Kept in Core so that ``MultiAgentCoordinator`` can consume a router
    without importing the Web layer. Every method is synchronous except
    ``materialize`` (which reads vault state).
    """

    def allowed_agents(self) -> Optional[List[str]]:
        """Return the authorized specialist IDs, or ``None`` for "all eligible"."""
        ...

    def candidates(
        self,
        agent_id: str,
        *,
        tier: Optional[str] = None,
        override: Optional[Dict[str, str]] = None,
    ) -> List[Dict[str, Any]]:
        """Ordered list of model references (provider_id + model_id + optional fields)."""
        ...

    async def materialize(
        self, ref: Dict[str, Any], parent_llm: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Resolve one reference into a concrete ``llm_config`` dict."""
        ...

    def cost_cap_nano(self, agent_id: str) -> Optional[int]:
        """Per-child cost ceiling in nano-USD, or ``None`` for no cap."""
        ...
