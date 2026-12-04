from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from models.entities import Event, Policy, SimulationState
from models.events import guardrail_blocked

try:
    from agno.exceptions import OutputCheckError
except ImportError:
    class OutputCheckError(Exception):
        pass


class BotPolicyViolationError(OutputCheckError):
    def __init__(self, message: str, event: Event) -> None:
        super().__init__(message)
        self.event = event
        self.reason = message


def _extract_reason(event: Event) -> str:
    payload: Any = getattr(event, "payload", None)
    if isinstance(payload, dict) and "reason" in payload:
        return str(payload["reason"])
    return str(getattr(event, "reason", "Violação de política do bot."))


def _emit_blocked_event(
    *,
    simulation_state: SimulationState | None,
    reason: str,
    tactic: str,
    requested_spend: float,
    budget_limit: float,
    run_id: str,
    round_number: int,
    on_block: Callable[[Event], None] | None,
) -> Event:
    if simulation_state is not None:
        event = guardrail_blocked(
            simulation_state,
            reason=reason,
            tactic=tactic,
            requested_spend=requested_spend,
            budget_limit=budget_limit,
            round_number=round_number,
        )
    else:
        effective_run_id = run_id.strip() if run_id and run_id.strip() else "default"
        fallback_state = SimulationState(
            run_id=effective_run_id,
            policy=Policy(version="pol_v1"),
        )
        event = guardrail_blocked(
            fallback_state,
            reason=reason,
            tactic=tactic,
            requested_spend=requested_spend,
            budget_limit=budget_limit,
            round_number=round_number,
        )
    if on_block:
        on_block(event)
    return event


def validate_bot_decision(
    *,
    tactic: str,
    volume: int,
    unit_cost: float,
    allowed_tactics: Iterable[str],
    attack_budget_remaining: float,
    run_id: str = "default",
    round_number: int = 1,
    simulation_state: SimulationState | None = None,
    on_block: Callable[[Event], None] | None = None,
) -> tuple[bool, Event | None]:
    allowed_set = {str(item) for item in allowed_tactics}
    estimated_spend = max(0, volume) * max(0.0, unit_cost)

    if str(tactic) not in allowed_set:
        reason = f"Tática '{tactic}' fora do catálogo permitido."
        event = _emit_blocked_event(
            simulation_state=simulation_state,
            reason=reason,
            tactic=str(tactic),
            requested_spend=estimated_spend,
            budget_limit=attack_budget_remaining,
            run_id=run_id,
            round_number=round_number,
            on_block=on_block,
        )
        return False, event

    if estimated_spend > attack_budget_remaining:
        reason = (
            f"Gasto estimado ({estimated_spend:.2f}) excede budget.attack "
            f"({attack_budget_remaining:.2f})."
        )
        event = _emit_blocked_event(
            simulation_state=simulation_state,
            reason=reason,
            tactic=str(tactic),
            requested_spend=estimated_spend,
            budget_limit=attack_budget_remaining,
            run_id=run_id,
            round_number=round_number,
            on_block=on_block,
        )
        return False, event

    return True, None


def enforce_bot_decision(
    *,
    tactic: str,
    volume: int,
    unit_cost: float,
    allowed_tactics: Iterable[str],
    attack_budget_remaining: float,
    run_id: str = "default",
    round_number: int = 1,
    simulation_state: SimulationState | None = None,
    on_block: Callable[[Event], None] | None = None,
) -> None:
    ok, event = validate_bot_decision(
        tactic=tactic,
        volume=volume,
        unit_cost=unit_cost,
        allowed_tactics=allowed_tactics,
        attack_budget_remaining=attack_budget_remaining,
        run_id=run_id,
        round_number=round_number,
        simulation_state=simulation_state,
        on_block=on_block,
    )
    if not ok and event is not None:
        raise BotPolicyViolationError(_extract_reason(event), event)