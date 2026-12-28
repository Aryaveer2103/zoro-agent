"""D112: fixed coding-agent provider status and builder/reviewer model identity.

Status comes only from Zoro's own Phase 8 tool-surface and credential-boundary audit (D111).
No config, project file, memory or model/worker output can change it; enabling a provider is a
code change after its official CLI passes `scripts/phase8_agent_cli_audit.py` and an owner
decision. The guest launcher keeps its own matching `SPLIT_PLANE` set as the final refusal.
"""

import re
from types import MappingProxyType
from typing import Literal

Status = Literal["operational", "unavailable_due_to_tool_surface", "unaudited"]

PROVIDER_STATUS: MappingProxyType[str, Status] = MappingProxyType(
    {
        "claude": "operational",
        # Codex 0.162.1 keeps an in-process built-in apply_patch tool with every documented
        # feature disabled. Enabling it needs an official way to drop every built-in
        # file/shell/patch tool, or to run them all in a separate credential-less process.
        "codex": "unavailable_due_to_tool_surface",
    }
)
# An explicit model ID, never a CLI alias: two aliases, or an alias and an ID, can resolve to
# the same model and let it review its own work. Re-check a provider's ID form on enabling it.
EXPLICIT_MODEL = {
    "claude": re.compile(r"claude-[a-z0-9][a-z0-9.-]*"),
    "codex": re.compile(r"gpt-[0-9][a-z0-9.-]*"),
}
SNAPSHOT = re.compile(r"-(\d{8}|latest)$")


def provider_status(provider: str) -> Status:
    return PROVIDER_STATUS.get(provider, "unaudited")


def operational_providers() -> frozenset[str]:
    return frozenset(p for p, s in PROVIDER_STATUS.items() if s == "operational")


def model_identity(model: str) -> str:
    """Case, `-latest` and `-YYYYMMDD` snapshot spellings of one model share one identity."""
    return SNAPSHOT.sub("", model.casefold())


def require_workflow_roles(builder: tuple[str, str], reviewer: tuple[str, str]) -> None:
    """Both roles audited and operational, explicit model IDs, different model identities."""
    for provider, model in (builder, reviewer):
        status = provider_status(provider)
        if status != "operational":
            raise ValueError(f"Workflow provider {provider} is {status}; it cannot take a role")
        pattern = EXPLICIT_MODEL.get(provider)
        if pattern is None or not pattern.fullmatch(model.casefold()):
            raise ValueError("Workflow roles need an explicit model ID, not a CLI alias")
    if model_identity(builder[1]) == model_identity(reviewer[1]):
        raise ValueError("Builder and reviewer must be different model identities")
