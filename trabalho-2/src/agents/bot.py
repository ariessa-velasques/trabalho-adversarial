from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from agno.agent import Agent
from agno.db.sqlite import SqliteDb
from agno.guardrails import PIIDetectionGuardrail

from agents.agno_adapter import RuleBasedFallbackModel, get_model
from agents.guardrails import _build_bot_event, enforce_bot_decision
from agents.tactics import (
    BotDecisionPayload,
    LastRoundSummary,
    TacticSpec,
    choose_fallback_decision,
)
from models.entities import Event
from models.enums import EventType


def _serialize_public_view(public_view: Any) -> dict[str, Any]:
    if public_view is None:
        return {}
    if isinstance(public_view, dict):
        return dict(public_view)
    if is_dataclass(public_view) and not isinstance(public_view, type):
        return asdict(public_view)
    if hasattr(public_view, "model_dump"):
        return public_view.model_dump()
    if hasattr(public_view, "__dict__"):
        return {k: v for k, v in vars(public_view).items() if not k.startswith("_")}
    return {"value": public_view}


def _resolve_bot_db_file(*, run_id: str, db_file: str | None) -> str:
    if db_file:
        return db_file
    safe_run_id = run_id.strip() or "default"
    path = Path("saidas") / "runs" / safe_run_id / "bot_memory.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def build_bot_agent(
    *,
    public_view_provider: Callable[[], Any],
    catalog: Sequence[TacticSpec],
    attack_budget_remaining: float,
    max_cost_per_approval: float,
    coupon_discount: float,
    run_id: str = "default",
    round_number: int = 1,
    db_file: str | None = None,
    session_id: str = "session-default",
    tool_call_limit: int = 6,
    on_event: Callable[[Event], None] | None = None,
    on_tactic_chosen: Callable[[Event], None] | None = None,
    on_guardrail_blocked: Callable[[Event], None] | None = None,
    model: Any | None = None,
) -> tuple[Agent, dict[str, BotDecisionPayload]]:
    resolved_model = model if model is not None else get_model(allow_rule_fallback=True)
    catalog_map = {spec.tactic_id: spec for spec in catalog}
    state: dict[str, BotDecisionPayload] = {}
    resolved_db_file = _resolve_bot_db_file(run_id=run_id, db_file=db_file)
    event_seq = 0

    def _next_seq() -> int:
        nonlocal event_seq
        event_seq += 1
        return event_seq

    def _emit_event(event_type: EventType, payload: dict[str, Any]) -> None:
        event = _build_bot_event(
            event_type=event_type,
            run_id=run_id,
            round_number=round_number,
            payload=payload,
            sequence=_next_seq(),
        )
        if on_event:
            on_event(event)
        if event_type == EventType.TACTIC_CHOSEN and on_tactic_chosen:
            on_tactic_chosen(event)
        elif event_type == EventType.GUARDRAIL_BLOCKED and on_guardrail_blocked:
            on_guardrail_blocked(event)

    def get_round_result() -> dict[str, Any]:
        """Retorna a PublicView da rodada anterior."""
        return _serialize_public_view(public_view_provider())

    def record_decision(
        tactic: str,
        volume: int,
        rationale: str,
        observation_used: str,
    ) -> dict[str, Any]:
        """Registra a decisão estruturada do bot após validar catálogo e orçamento."""
        spec = catalog_map.get(tactic)
        unit_cost = float(spec.unit_cost) if spec is not None else 0.0

        def _handle_guardrail_block(event: Event) -> None:
            if on_event:
                on_event(event)
            if on_guardrail_blocked:
                on_guardrail_blocked(event)

        enforce_bot_decision(
            tactic=tactic,
            volume=volume,
            unit_cost=unit_cost,
            allowed_tactics=catalog_map.keys(),
            attack_budget_remaining=attack_budget_remaining,
            run_id=run_id,
            round_number=round_number,
            on_block=_handle_guardrail_block,
        )

        payload = BotDecisionPayload(
            tactic=tactic,
            volume=volume,
            rationale=rationale,
            observation_used=observation_used,
        )
        state["last_decision"] = payload

        _emit_event(
            EventType.TACTIC_CHOSEN,
            {
                "tactic": tactic,
                "volume": volume,
                "unit_cost": unit_cost,
                "rationale": rationale,
                "observation_used": observation_used,
            },
        )

        return {
            "status": "recorded",
            "tactic": tactic,
            "volume": volume,
            "observation_used": observation_used,
        }

    catalog_desc = ", ".join(
        f"{spec.tactic_id} (custo={float(spec.unit_cost):.2f})" for spec in catalog
    )
    instructions = [
        f"Você é o agente bot caçador de cupons na simulação do cupom BEMVINDO (desconto de R$ {coupon_discount:.2f}).",
        f"Seu objetivo econômico é maximizar lucro = R$ {coupon_discount:.2f} * resgates - gasto.",
        f"Catálogo disponível: {catalog_desc}.",
        f"Orçamento restante de ataque nesta rodada: R$ {attack_budget_remaining:.2f}.",
        f"Limiar máximo de custo por aprovação (apenas última rodada): R$ {max_cost_per_approval:.2f}.",
        "Na rodada 2 em diante, chame get_round_result() antes de record_decision() e cite na observation_used algo da rodada anterior.",
        "Se a tática atual não compensar, troque de tática antes de recuar; só use volume=0 se nenhuma alternativa compensar.",
        "Não use nem tente adivinhar regras internas do motor antifraude.",
    ]

    cpf_guardrail = PIIDetectionGuardrail(custom_patterns={"cpf": r"\d{3}\.\d{3}\.\d{3}-\d{2}"})
    db = SqliteDb(db_file=resolved_db_file)
    agent_model = None if isinstance(resolved_model, RuleBasedFallbackModel) else resolved_model

    agent = Agent(
        model=agent_model,
        instructions=instructions,
        tools=[get_round_result, record_decision],
        db=db,
        add_history_to_context=True,
        user_id="bot",
        session_id=session_id,
        tool_call_limit=tool_call_limit,
        pre_hooks=[cpf_guardrail],
    )
    agent.model = resolved_model
    return agent, state


def decide_bot_round(
    *,
    agent: Agent,
    state: dict[str, BotDecisionPayload],
    round_number: int,
    catalog: Sequence[TacticSpec],
    used_tactics: Iterable[str],
    last_round: LastRoundSummary | None,
    max_cost_per_approval: float,
    attack_budget_remaining: float,
    coupon_discount: float,
    max_volume: int,
    prompt_message: str | None = None,
) -> BotDecisionPayload:
    if isinstance(agent.model, RuleBasedFallbackModel):
        decision = choose_fallback_decision(
            round_number=round_number,
            catalog=catalog,
            used_tactics=used_tactics,
            last_round=last_round,
            max_cost_per_approval=max_cost_per_approval,
            attack_budget_remaining=attack_budget_remaining,
            coupon_value=coupon_discount,
            max_volume=max_volume,
        )
        state["last_decision"] = decision
        return decision

    msg = prompt_message or (
        f"Rodada {round_number}: chame get_round_result() e depois record_decision() "
        "com tactic, volume, rationale e observation_used."
    )
    agent.run(msg, user_id="bot")
    if "last_decision" not in state:
        raise RuntimeError("O agente não chamou record_decision() na rodada.")
    return state["last_decision"]