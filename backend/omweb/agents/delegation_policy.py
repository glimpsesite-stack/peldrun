# backend/omweb/agents/delegation_policy.py
"""
Per-run multi-agent delegation policy.

Responsibilities:
  * validate and normalize the policy sent by the composer (fail closed),
  * resolve the ordered model candidates for a specialist,
  * materialize a candidate into a concrete llm_config from the
    server-side vault,
  * expose the specialist allowlist and the per-agent cost cap to Core.

API keys never come from the client: only provider/model identifiers
do. Credentials are always read from the vault via
``resolve_provider_credentials``.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from omweb.agents.delegation_credentials import (
    CredentialsNotFound,
    resolve_provider_credentials,
)

logger = logging.getLogger("omweb.agents.delegation_policy")

Tier = Literal["economy", "balanced", "premium"]

# Keys on the parent llm_config that describe ITS connection. They must
# never leak into a child that talks to another provider (wrong key,
# wrong endpoint, or wrong reasoning vocabulary).
_PARENT_ONLY_KEYS = frozenset(
    {
        "api_key", "base_url", "provider", "provider_name", "model", "attachments",
        "reasoning_effort", "reasoning", "generative_ui", "delegation", "invoked_skills",
        "_peldrun_base_url", "_peldrun_api_key", "_peldrun_plugin",
        # Plugin routing hints computed by the dispatcher for the PARENT.
        # They identify the parent's adapter (e.g. "deepseek_native") and,
        # for packages, its descriptor. If they leak into a child that
        # talks to a DIFFERENT provider, ``CoreRuntimeExecutor.execute``
        # reads ``_peldrun_provider_id`` FIRST (before ``provider``) and
        # routes the child through the parent's adapter with the child's
        # model name — producing "model @cf/google/gemma-4-26b-a4b-it on
        # deepseek_native → 404" (verified in production logs, M1-fix
        # round 2).
        #
        # The child's own provider/endpoint is resolved by
        # ``resolve_provider_credentials`` below and materialised into
        # ``provider`` / ``base_url`` / ``api_key``. When those are the
        # only fields present, the executor falls through to the
        # ``openai_compat`` adapter — correct for every OpenAI-compatible
        # endpoint (deepseek chat, gemini via generativelanguage, giga
        # chat, cloudflare AI, LM Studio, Ollama).
        "_peldrun_provider_id", "_peldrun_extra_params",
    }
)


class ModelRef(BaseModel):
    """A model selection in the delegation policy (no credentials)."""

    model_config = ConfigDict(extra="ignore", protected_namespaces=())

    provider_id: str = Field(min_length=1, max_length=120)
    model_id: str = Field(min_length=1, max_length=300)
    connection_id: Optional[str] = Field(default=None, max_length=120)
    reasoning_effort: Optional[str] = Field(default=None, max_length=32)


class AgentPolicy(BaseModel):
    """Per-specialist routing rules."""

    model_config = ConfigDict(extra="ignore", protected_namespaces=())

    model: Optional[ModelRef] = None
    tiers: Dict[Tier, ModelRef] = Field(default_factory=dict)
    fallbacks: List[ModelRef] = Field(default_factory=list, max_length=3)
    max_cost_usd: Optional[float] = Field(default=None, gt=0, le=10_000)


class DelegationPolicy(BaseModel):
    """The full per-run policy as sent by the composer."""

    model_config = ConfigDict(extra="ignore", protected_namespaces=())

    version: int = 1
    enabled: bool = True
    allowed_agents: Optional[List[str]] = None
    agents: Dict[str, AgentPolicy] = Field(default_factory=dict)
    default: Optional[AgentPolicy] = None
    smart_routing: bool = False
    default_tier: Tier = "balanced"

    @field_validator("allowed_agents")
    @classmethod
    def _normalize_allowed(
        cls, value: Optional[List[str]]
    ) -> Optional[List[str]]:
        if value is None:
            return None
        seen: List[str] = []
        for item in value:
            clean = str(item).lower().strip()
            if clean and clean not in seen:
                seen.append(clean)
        return seen


def build_delegation_prompt_block(
    policy: Dict[str, Any], specialists: List[str]
) -> str:
    """Advisory text for the lead. The coordinator enforces the real allowlist.

    This block tells the lead which specialists it may target and, when
    smart routing is enabled, how to pick a tier. It is purely
    informational — every downstream decision (which specialist is
    actually invoked, which model is materialized) is enforced
    authoritatively by ``MultiAgentCoordinator._delegate_inner`` and
    ``PolicyModelRouter.candidates``. The prompt text is a hint; the
    code is the guard.

    Returns an empty string when there is nothing useful to say (no
    authorized specialists in scope). The engine MUST treat an empty
    return as "skip injection" — injecting a bare "[DELEGATION
    POLICY]" header with no bodies would confuse the model without
    giving it any new capability.
    """
    allowed = policy.get("allowed_agents")
    allowed_set: Optional[set] = None
    if isinstance(allowed, list):
        allowed_set = {str(a).lower().strip() for a in allowed if str(a).strip()}

    # Intersect the operator's allowlist with the specialists actually
    # available to this run. A run with delegation enabled but zero
    # available specialists should produce no block — the lead would
    # otherwise be told to delegate to names it cannot resolve.
    names: List[str] = []
    for s in specialists:
        sid = str(s).strip()
        if not sid:
            continue
        if allowed_set is None or sid.lower() in allowed_set:
            if sid not in names:
                names.append(sid)

    if not names:
        return ""

    lines: List[str] = ["[DELEGATION POLICY]"]
    lines.append(
        "Authorized specialists (exact ids): " + ", ".join(names) + "."
    )
    lines.append(
        "Use delegate_task to hand off focused, domain-specific sub-tasks "
        "to these specialists. Every call must include a self-contained "
        "instruction — specialists do NOT see this conversation, so put "
        "every fact, constraint and acceptance criterion into the "
        "instruction."
    )

    smart = bool(policy.get("smart_routing"))
    if smart:
        lines.append(
            "When calling delegate_task, set model_tier: "
            "'economy' for lookups, summaries and formatting; "
            "'balanced' for ordinary work; 'premium' only for "
            "complex reasoning, architecture or hard debugging."
        )
        default_tier = str(policy.get("default_tier") or "balanced")
        lines.append(
            f"If you are unsure, omit model_tier — the default tier "
            f"({default_tier}) applies automatically."
        )
    else:
        lines.append(
            "Do not set model_tier or model_override unless the user "
            "explicitly asks for a specific model."
        )

    return "\n".join(lines)


def sanitize_delegation_config(raw: Any) -> Dict[str, Any]:
    """Return a normalized policy dict, or a disabled stub when invalid.

    Fail closed: any validation error disables delegation entirely
    rather than widening it. The caller (``start_run``) treats the
    returned ``{"enabled": False}`` exactly like an explicit operator
    opt-out.
    """
    if not isinstance(raw, dict):
        return {"enabled": False}
    try:
        data = dict(raw)
        agents = data.get("agents")
        if isinstance(agents, dict):
            data["agents"] = {
                str(k).lower().strip(): v for k, v in agents.items()
            }
        return DelegationPolicy.model_validate(data).model_dump(
            mode="json", exclude_none=True
        )
    except ValidationError as exc:
        logger.warning(
            "Invalid delegation policy rejected (delegation disabled): %s",
            exc,
        )
        return {"enabled": False, "invalid": True}


class PolicyModelRouter:
    """Implements the Core ``ChildModelRouter`` contract over a policy."""

    def __init__(
        self,
        policy: Dict[str, Any],
        *,
        admin_cost_cap_nano: Optional[int] = None,
    ) -> None:
        self._policy = DelegationPolicy.model_validate(policy)
        self._admin_cap = admin_cost_cap_nano

    # -- allowlist ----------------------------------------------------------
    def allowed_agents(self) -> Optional[List[str]]:
        allowed = self._policy.allowed_agents
        return None if allowed is None else list(allowed)

    # -- model plan ---------------------------------------------------------
    def _sources(
        self, agent_id: str
    ) -> Tuple[Optional[AgentPolicy], Optional[AgentPolicy]]:
        return (
            self._policy.agents.get(str(agent_id).lower().strip()),
            self._policy.default,
        )

    def _known_refs(self) -> List[ModelRef]:
        refs: List[ModelRef] = []
        for src in [*self._policy.agents.values(), self._policy.default]:
            if src is None:
                continue
            if src.model:
                refs.append(src.model)
            refs.extend(src.tiers.values())
            refs.extend(src.fallbacks)
        return refs

    def candidates(
        self,
        agent_id: str,
        *,
        tier: Optional[str] = None,
        override: Optional[Dict[str, str]] = None,
    ) -> List[Dict[str, Any]]:
        """Ordered model candidates: override, tier, fixed, then fallbacks.

        The override gate only accepts a reference that already appears
        in the operator's policy. This prevents the lead model from
        inventing a ``provider_id`` that happens to be in the vault but
        was never authorized for delegation.
        """
        agent, default = self._sources(agent_id)
        ordered: List[ModelRef] = []

        if override:
            for known in self._known_refs():
                if (
                    known.provider_id
                    == str(override.get("provider_id", ""))
                    and known.model_id == str(override.get("model_id", ""))
                ):
                    ordered.append(known)
                    break

        if self._policy.smart_routing:
            wanted = (
                tier
                if tier in ("economy", "balanced", "premium")
                else self._policy.default_tier
            )
            for src in (agent, default):
                if src is not None and wanted in src.tiers:
                    ordered.append(src.tiers[wanted])
                    break

        for src in (agent, default):
            if src is not None and src.model is not None:
                ordered.append(src.model)
                break

        for src in (agent, default):
            if src is not None:
                ordered.extend(src.fallbacks)

        unique: List[ModelRef] = []
        seen = set()
        for ref in ordered:
            key = (ref.provider_id, ref.model_id)
            if key not in seen:
                seen.add(key)
                unique.append(ref)
        return [r.model_dump(exclude_none=True) for r in unique]

    async def materialize(
        self, ref: Dict[str, Any], parent_llm: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Resolve one candidate into a concrete ``llm_config``.

        ``parent_llm`` is used only to inherit non-connection fields
        (temperature, max_tokens, tools config, etc.) — every connection
        field is replaced by the resolved vault entry. Any field in
        ``_PARENT_ONLY_KEYS`` is stripped before the merge to prevent a
        cross-provider key leak.
        """
        provider_id = str(ref.get("provider_id") or "").strip()
        model_id = str(ref.get("model_id") or "").strip()
        if not provider_id or not model_id:
            raise CredentialsNotFound(
                "model reference is missing provider_id or model_id"
            )

        try:
            creds = resolve_provider_credentials(provider_id)
        except CredentialsNotFound:
            raise
        except Exception as exc:  # noqa: BLE001
            # Wrap unexpected vault errors in CredentialsNotFound so the
            # coordinator treats them as a provider-side failure and
            # moves to the next candidate instead of aborting the run.
            raise CredentialsNotFound(
                f"Vault lookup failed for provider {provider_id!r}: {exc}"
            ) from exc

        cfg: Dict[str, Any] = {
            k: v for k, v in parent_llm.items() if k not in _PARENT_ONLY_KEYS
        }
        cfg.update(
            {
                "provider": creds["provider"],
                "provider_name": (
                    creds.get("provider_name") or creds["provider"]
                ),
                "model": model_id,
                "base_url": creds.get("base_url"),
                "api_key": creds.get("api_key") or "EMPTY",
            }
        )
        # For Provider Packages, re-deliver the descriptor under BOTH
        # keys the executor might read:
        #   * ``_peldrun_plugin``       — the raw descriptor (some
        #     legacy paths read it directly).
        #   * ``_peldrun_extra_params`` — a dict wrapping the same
        #     descriptor under ``PLUGIN_DESCRIPTOR_KEY``. This is what
        #     ``CoreRuntimeExecutor.execute`` uses to decide which
        #     adapter to instantiate for the child.
        # Without this second form, package children fell through to
        # ``openai_compat`` even when the parent used a package adapter.
        if creds.get("_peldrun_plugin"):
            cfg["_peldrun_plugin"] = creds["_peldrun_plugin"]
            cfg["_peldrun_provider_id"] = creds["provider"]

            # Forward EVERY connection field the parent path forwards.
            # ``_inject_installed_certificates`` in
            # ``delegation_credentials.py`` already fills
            # ``ca_bundle_path`` (like dispatcher does), and
            # ``verify_ssl: false`` rides along untouched. Without this
            # propagation the plugin adapter falls back to its system
            # trust store and SSL fails — the child then appears to
            # "not use" the assigned model even though it does.
            extra = dict(creds.get("_peldrun_extra_fields") or {})
            extra["_peldrun_plugin"] = creds["_peldrun_plugin"]
            cfg["_peldrun_extra_params"] = extra
            logger.debug(
                "Child llm_config for provider %r: extra_params keys=%s",
                creds["provider"],
                sorted(extra.keys()),
            )
        if ref.get("reasoning_effort"):
            cfg["reasoning_effort"] = ref["reasoning_effort"]
        return cfg

    # -- budget -------------------------------------------------------------
    def cost_cap_nano(self, agent_id: str) -> Optional[int]:
        """User cap clamped to the administrator ceiling.

        The composer can only lower the cap; it can never raise it above
        what the operator configured in the ``delegate_task`` tool
        settings.
        """
        agent, default = self._sources(agent_id)
        src = (
            agent
            if agent is not None and agent.max_cost_usd
            else default
        )
        user_cap = (
            int(src.max_cost_usd * 1_000_000_000)
            if src is not None and src.max_cost_usd
            else None
        )
        caps = [c for c in (user_cap, self._admin_cap) if c]
        return min(caps) if caps else None
