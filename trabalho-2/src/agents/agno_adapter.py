from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from dotenv import load_dotenv

load_dotenv()

DEFAULT_ANTHROPIC_MODEL_ID = "claude-haiku-4-5"
DEFAULT_GROQ_MODEL_ID = "llama-3.3-70b-versatile"


@dataclass(frozen=True)
class RuleBasedFallbackModel:
    id: str = "rule-based-fallback"
    provider: str = "rules"


def _read_llm_config(llm_config: Any) -> dict[str, Any]:
    if llm_config is None:
        return {}
    if isinstance(llm_config, Mapping):
        return dict(llm_config)
    if hasattr(llm_config, "model_dump"):
        return dict(llm_config.model_dump())
    if hasattr(llm_config, "__dict__"):
        return {k: v for k, v in vars(llm_config).items() if not k.startswith("_")}
    return {}


def get_model(
    *,
    allow_rule_fallback: bool = False,
    llm_config: Any = None,
):
    cfg = _read_llm_config(llm_config)

    provider = str(cfg.get("provider") or "").strip().lower()
    configured_model_id = (
        cfg.get("model_id")
        or cfg.get("id")
        or cfg.get("model")
        or ""
    )
    anthropic_model_id = (
        cfg.get("anthropic_model_id")
        or os.getenv("ANTHROPIC_MODEL_ID")
        or (configured_model_id if provider == "anthropic" else "")
        or DEFAULT_ANTHROPIC_MODEL_ID
    )
    groq_model_id = (
        cfg.get("groq_model_id")
        or os.getenv("GROQ_MODEL_ID")
        or (configured_model_id if provider == "groq" else "")
        or DEFAULT_GROQ_MODEL_ID
    )

    if provider == "anthropic" or (not provider and os.getenv("ANTHROPIC_API_KEY")):
        if os.getenv("ANTHROPIC_API_KEY"):
            from agno.models.anthropic import Claude

            return Claude(id=str(anthropic_model_id), thinking={"type": "disabled"})

    if provider == "groq" or (not provider and os.getenv("GROQ_API_KEY")):
        if os.getenv("GROQ_API_KEY"):
            from agno.models.groq import Groq

            return Groq(id=str(groq_model_id))

    if os.getenv("ANTHROPIC_API_KEY"):
        from agno.models.anthropic import Claude

        return Claude(id=str(anthropic_model_id), thinking={"type": "disabled"})

    if os.getenv("GROQ_API_KEY"):
        from agno.models.groq import Groq

        return Groq(id=str(groq_model_id))

    if allow_rule_fallback:
        return RuleBasedFallbackModel()

    raise RuntimeError(
        "Defina ANTHROPIC_API_KEY ou GROQ_API_KEY no arquivo .env para usar um LLM."
    )