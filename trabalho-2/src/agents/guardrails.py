from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from models.entities import Event
from models.enums import EventType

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


def _build_bot_event(
    *,
    event_type: EventType,
    run_id: str,
    round_number: int,
    payload: dict[str, Any],
    sequence: int = 1,
    occurred_at: float = 0.0,
    account_id: str = "bot",
) -> Event:
    return Event(
        sequence=sequence,
        round_number=round_number,
        occurred_at=occurred_at,
        event_type=event_type,
        run_id=run_id,
        account_id=account_id,
        payload=payload,
    )


def _extract_reason(event: Event) -> str:
    payload: Any = getattr(event, "payload", None)
    if isinstance(payload, dict) and "reason" in payload:
        return str(payload["reason"])
    return str(getattr(event, "reason", "Violação de política do bot."))


def validate_bot_decision(
    *,
    tactic: str,
    volume: int,
    unit_cost: float,
    allowed_tactics: Iterable[str],
    attack_budget_remaining: float,
    run_id: str = "default",
    round_number: int = 1,
    on_block: Callable[[Event], None] | None = None,
) -> tuple[bool, Event | None]:
    allowed_set = {str(item) for item in allowed_tactics}
    estimated_spend = max(0, volume) * max(0.0, unit_cost)

    if str(tactic) not in allowed_set:
        reason = f"Tática '{tactic}' fora do catálogo permitido."
        event = _build_bot_event(
            event_type=EventType.GUARDRAIL_BLOCKED,
            run_id=run_id,
            round_number=round_number,
            payload={
                "reason": reason,
                "tactic": str(tactic),
                "requested_spend": estimated_spend,
                "budget_limit": attack_budget_remaining,
            },
        )
        if on_block:
            on_block(event)
        return False, event

    if estimated_spend > attack_budget_remaining:
        reason = (
            f"Gasto estimado ({estimated_spend:.2f}) excede budget.attack "
            f"({attack_budget_remaining:.2f})."
        )
        event = _build_bot_event(
            event_type=EventType.GUARDRAIL_BLOCKED,
            run_id=run_id,
            round_number=round_number,
            payload={
                "reason": reason,
                "tactic": str(tactic),
                "requested_spend": estimated_spend,
                "budget_limit": attack_budget_remaining,
            },
        )
        if on_block:
            on_block(event)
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
        on_block=on_block,
    )
    if not ok and event is not None:
        raise BotPolicyViolationError(_extract_reason(event), event)