# backend/diag_delegation.py — TEMPORARY diagnostic, safe to delete
import asyncio
import json

from omweb.routers.config_rtr import load_vault_from_disk
from omweb.agents.delegation_credentials import resolve_provider_credentials
from omweb.agents.delegation_policy import PolicyModelRouter


def hr(title):
    print("=" * 70)
    print(title)
    print("=" * 70)


hr("STEP 1: Vault provider_connections[gigachat].fields")
vault = load_vault_from_disk()
gigachat_conns = [
    c for c in vault.get("provider_connections", [])
    if c.get("provider_package_id") == "gigachat"
]
if not gigachat_conns:
    print("  NO gigachat connection found!")
else:
    for c in gigachat_conns:
        print(f"  connection_id: {c.get('id')}")
        print(f"  name:          {c.get('name')}")
        print(f"  is_active:     {c.get('is_active')}")
        print(f"  enabled:       {c.get('enabled')}")
        print("  fields:")
        print(json.dumps(c.get("fields", {}), indent=4, ensure_ascii=False))


hr("STEP 2: resolve_provider_credentials('gigachat')")
try:
    creds = resolve_provider_credentials("gigachat")
    for k, v in creds.items():
        if k == "_peldrun_plugin":
            print(f"  {k} = <descriptor, {len(v)} keys>")
        elif k == "_peldrun_extra_fields":
            print(f"  {k} =")
            print(json.dumps(v, indent=4, ensure_ascii=False))
        else:
            print(f"  {k} = {v!r}")
    print()
    print("  >>> _peldrun_extra_fields present?",
          "_peldrun_extra_fields" in creds)
    if "_peldrun_extra_fields" in creds:
        ef = creds["_peldrun_extra_fields"]
        print("  >>> ca_bundle_path in extra_fields?",
              "ca_bundle_path" in ef)
        print("  >>> ca_bundle_path value:",
              ef.get("ca_bundle_path"))
except Exception as e:
    import traceback
    print("FAILED:", type(e).__name__, str(e))
    traceback.print_exc()


hr("STEP 3: materialize() output")
router = PolicyModelRouter({
    "version": 1,
    "enabled": True,
    "agents": {
        "t": {"model": {"provider_id": "gigachat", "model_id": "GigaChat-2"}},
    },
    "smart_routing": False,
    "default_tier": "balanced",
})


async def _t():
    cands = router.candidates("t")
    print("  candidates:", cands)
    if not cands:
        print("  NO CANDIDATES — that is itself a bug.")
        return
    cfg = await router.materialize(cands[0], {})
    extra = cfg.get("_peldrun_extra_params") or {}
    print("  _peldrun_provider_id     =", cfg.get("_peldrun_provider_id"))
    print("  provider                 =", cfg.get("provider"))
    print("  model                    =", cfg.get("model"))
    print("  base_url                 =", cfg.get("base_url"))
    print("  _peldrun_extra_params keys =", sorted(extra.keys()))
    print("  ca_bundle_path           =", extra.get("ca_bundle_path"))


asyncio.run(_t())
print()
print("DONE.")