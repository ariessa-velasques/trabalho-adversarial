"""Eventos canônicos do caminho PE1 → decisão → PE2 (ADR-005 §5; ADR-011 §2.3).

Fábricas tipadas que anexam eventos ao log append-only do
``SimulationState``. Todo evento sai com o ``run_id`` da execução, o
``round_number`` da rodada e o ``account_id`` da conta preenchidos, com
sequência estritamente crescente (ADR-007); o ``payload`` é opaco e
imutável, e as projeções decidem, por whitelist, o que expor a bot, motor e
revisão (ADR-006 §1–§2). Por isso o motivo interno da ``Decision`` nunca
entra no log — só o resultado público (ADR-006 §5).

Mapeamento dos nomes desta etapa para o vocabulário canônico de
``models.enums.EventType`` (fixado por ``tests/test_entities.py`` e pelo
Trabalho 1 §6.3) — divergência de nomenclatura registrada conforme AGENTS.md
§2; os valores do enum não mudam:

- ``account_created``        → ``signup_completed`` (cadastro concluído em PE1);
- ``verification_requested`` → ``verification_requested``;
- ``verification_completed`` → ``verification_completed`` (passou ou não);
- ``coupon_decided``         → ``coupon_decided``;
- ``rate_limited``           → ``limit_triggered`` (o resultado público
  permanece ``rate_limited`` no vocabulário fechado de ``Outcome``, ADR-011 §4);
- ``redemption_completed``   → ``redemption_completed``;
- ``round_closed``           → ``round_closed`` (fechamento do controller);
- ``contestation_opened``    → ``contestation_opened``;
- ``contestation_reviewed``  → ``contestation_resolved``.

A aritmética monetária do payload é feita em centavos e exposta em reais
(ordenada a dois), exatamente como a UI consome; nada é debitado ou
creditado aqui — os eventos apenas registram o que o checkout já aplicou.
"""

from __future__ import annotations

import math

from models.entities import (
    Attempt,
    Decision,
    Event,
    Order,
    Policy,
    Redemption,
    SimulationState,
)
from models.enums import ContestationStatus, EventType, Outcome, TacticId

__all__ = [
    "account_created",
    "budget_alert",
    "coupon_decided",
    "contestation_opened",
    "contestation_reviewed",
    "guardrail_blocked",
    "order_completed",
    "policy_changed",
    "policy_snapshot",
    "rate_limited",
    "redemption_completed",
    "round_closed",
    "tactic_chosen",
    "verification_completed",
    "verification_requested",
]


# ---------------------------------------------------------------------------
# Anexação ao log append-only (única porta de escrita de eventos)
# ---------------------------------------------------------------------------


def _append(
    state: SimulationState,
    *,
    event_type: EventType,
    round_number: int,
    occurred_at: float,
    account_id: str | None,
    payload: dict[str, object],
) -> Event:
    """Cria o evento com identidade completa e anexa ao estado (ADR-005 §2)."""

    event = Event(
        sequence=len(state.events) + 1,
        round_number=round_number,
        occurred_at=occurred_at,
        event_type=event_type,
        run_id=state.run_id,
        account_id=account_id,
        payload=payload,
    )
    return state.record_event(event)


def _check_state_and_attempt(state: SimulationState, attempt: Attempt) -> None:
    """Falha se o estado ou a tentativa não forem do tipo esperado."""

    if not isinstance(state, SimulationState):
        raise ValueError(f"state: esperado SimulationState, obtido {type(state).__name__}")
    if not isinstance(attempt, Attempt):
        raise ValueError(f"attempt: esperado Attempt, obtido {type(attempt).__name__}")


# ---------------------------------------------------------------------------
# PE1: cadastro
# ---------------------------------------------------------------------------


def account_created(state: SimulationState, attempt: Attempt) -> Event:
    """Cadastro concluído (PE1): conta registrada com os sinais apresentados.

    Os sinais saem na ordem canônica de ``SIGNAL_KINDS`` para o log ser
    determinístico (ADR-007 §6).
    """

    _check_state_and_attempt(state, attempt)
    return _append(
        state,
        event_type=EventType.SIGNUP_COMPLETED,
        round_number=attempt.round_number,
        occurred_at=attempt.occurred_at,
        account_id=attempt.account_id,
        payload={"attempt_id": attempt.attempt_id, "signals": attempt.signals.as_dict()},
    )


# ---------------------------------------------------------------------------
# Decisão do motor sobre a tentativa
# ---------------------------------------------------------------------------


def coupon_decided(
    state: SimulationState,
    attempt: Attempt,
    decision: Decision,
) -> Event:
    """Decisão do motor sobre o cupom da tentativa (resultado público).

    O motivo interno da ``Decision`` fica de fora do log: as projeções
    expõem só ``outcome`` e ``public_message`` (ADR-006 §5).
    """

    _check_state_and_attempt(state, attempt)
    if not isinstance(decision, Decision):
        raise ValueError(f"decision: esperado Decision, obtido {type(decision).__name__}")
    return _append(
        state,
        event_type=EventType.COUPON_DECIDED,
        round_number=attempt.round_number,
        occurred_at=attempt.occurred_at,
        account_id=attempt.account_id,
        payload={
            "attempt_id": attempt.attempt_id,
            "outcome": decision.outcome.value,
            "public_message": decision.public_message,
            "policy_version": decision.policy_version,
        },
    )


def verification_requested(
    state: SimulationState,
    attempt: Attempt,
    decision: Decision,
) -> Event:
    """Verificação extra pedida pelo motor (recusa com semântica própria)."""

    _check_state_and_attempt(state, attempt)
    if not isinstance(decision, Decision):
        raise ValueError(f"decision: esperado Decision, obtido {type(decision).__name__}")
    if decision.outcome is not Outcome.VERIFICATION_REQUIRED:
        raise ValueError(
            f"decision: verification_requested exige outcome "
            f"'verification_required', obtido {decision.outcome.value!r}"
        )
    return _append(
        state,
        event_type=EventType.VERIFICATION_REQUESTED,
        round_number=attempt.round_number,
        occurred_at=attempt.occurred_at,
        account_id=attempt.account_id,
        payload={
            "attempt_id": attempt.attempt_id,
            "policy_version": decision.policy_version,
            "verification_level": state.policy.verification.value,
        },
    )


def verification_completed(
    state: SimulationState,
    attempt: Attempt,
    *,
    passed: bool,
    occurred_at: float,
) -> Event:
    """Resultado da verificação pedida pelo motor (PE1 → PE2; I-05).

    O executor sorteia o resultado com o RNG do ator e registra aqui. O
    evento diz apenas se a verificação passou; a decisão pública resultante
    continua sendo anexada por ``coupon_decided``. ``occurred_at`` é o
    instante simulado da conclusão.
    """

    _check_state_and_attempt(state, attempt)
    if not isinstance(passed, bool):
        raise ValueError("passed: esperado booleano")
    return _append(
        state,
        event_type=EventType.VERIFICATION_COMPLETED,
        round_number=attempt.round_number,
        occurred_at=occurred_at,
        account_id=attempt.account_id,
        payload={"attempt_id": attempt.attempt_id, "passed": passed},
    )


def rate_limited(state: SimulationState, attempt: Attempt) -> Event:
    """Tentativa bloqueada por limite (evento ``limit_triggered``).

    O resultado público permanece ``rate_limited`` no vocabulário fechado
    (ADR-011 §4); os detalhes do limite pertencem à política vigente.
    """

    _check_state_and_attempt(state, attempt)
    return _append(
        state,
        event_type=EventType.LIMIT_TRIGGERED,
        round_number=attempt.round_number,
        occurred_at=attempt.occurred_at,
        account_id=attempt.account_id,
        payload={"attempt_id": attempt.attempt_id, "policy_version": state.policy.version},
    )


def budget_alert(
    state: SimulationState,
    attempt: Attempt,
    order: Order,
    *,
    remaining_cents: int,
    requested_discount_cents: int,
) -> Event:
    """Orçamento de aquisição insuficiente para concluir o pedido (PE2).

    Evento operacional do motor: expõe o reste e o desconto pedidos — o bot
    nunca o recebe (ADR-006 §1). Valores em centavos, exatos.
    """

    _check_state_and_attempt(state, attempt)
    if not isinstance(order, Order):
        raise ValueError(f"order: esperado Order, obtido {type(order).__name__}")
    if order.account_id != attempt.account_id:
        raise ValueError(
            f"order {order.order_id}: conta diverge da tentativa "
            f"(esperado {attempt.account_id!r}; obtido {order.account_id!r})"
        )
    return _append(
        state,
        event_type=EventType.BUDGET_ALERT,
        round_number=attempt.round_number,
        occurred_at=attempt.occurred_at,
        account_id=attempt.account_id,
        payload={
            "attempt_id": attempt.attempt_id,
            "order_id": order.order_id,
            "remaining_cents": remaining_cents,
            "requested_discount_cents": requested_discount_cents,
        },
    )


# ---------------------------------------------------------------------------
# PE2: conclusão do pedido e resgate
# ---------------------------------------------------------------------------


def order_completed(
    state: SimulationState,
    attempt: Attempt,
    order: Order,
    *,
    occurred_at: float,
) -> Event:
    """Pedido concluído sem resgate do cupom (PE2).

    Registra a primeira compra de valor até o mínimo do cupom: o pedido é
    concluído **sem desconto** e a conta perde a elegibilidade para sempre —
    o cupom vale só para a primeira compra (decisão do grupo, plano revisado
    §11). Nada é debitado do orçamento e não há ``redemption_completed``;
    este evento é o registro auditável da conclusão.
    """

    _check_state_and_attempt(state, attempt)
    if not isinstance(order, Order):
        raise ValueError(f"order: esperado Order, obtido {type(order).__name__}")
    if order.account_id != attempt.account_id:
        raise ValueError(
            f"order {order.order_id}: conta diverge da tentativa "
            f"(esperado {attempt.account_id!r}; obtido {order.account_id!r})"
        )
    return _append(
        state,
        event_type=EventType.ORDER_COMPLETED,
        round_number=attempt.round_number,
        occurred_at=occurred_at,
        account_id=attempt.account_id,
        payload={
            "attempt_id": attempt.attempt_id,
            "order_id": order.order_id,
            "order_value": order.value,
            "discount": 0.0,
        },
    )


def redemption_completed(
    state: SimulationState,
    attempt: Attempt,
    order: Order,
    redemption: Redemption,
    *,
    commission_cents: int,
    occurred_at: float | None = None,
) -> Event:
    """Resgate concluído: desconto debitado e comissão creditada no mesmo evento.

    ``commission_cents`` é a comissão da plataforma sobre o pedido (fração
    configurada em ``config.coupon.commission_rate``), calculada e debitada
    pelo checkout — aqui ela só é registrada, uma única vez, no mesmo evento
    do resgate (AGENTS.md §6).
    """

    _check_state_and_attempt(state, attempt)
    if not isinstance(order, Order):
        raise ValueError(f"order: esperado Order, obtido {type(order).__name__}")
    if not isinstance(redemption, Redemption):
        raise ValueError(f"redemption: esperado Redemption, obtido {type(redemption).__name__}")
    if order.account_id != attempt.account_id:
        raise ValueError(
            f"order {order.order_id}: conta diverge da tentativa "
            f"(esperado {attempt.account_id!r}; obtido {order.account_id!r})"
        )
    if redemption.order_id != order.order_id:
        raise ValueError(
            f"redemption {redemption.redemption_id}: pedido diverge "
            f"(esperado {order.order_id!r}; obtido {redemption.order_id!r})"
        )
    if redemption.round_number != attempt.round_number:
        raise ValueError(
            f"redemption {redemption.redemption_id}: rodada diverge da tentativa "
            f"(esperado {attempt.round_number!r}; obtido {redemption.round_number!r})"
        )
    return _append(
        state,
        event_type=EventType.REDEMPTION_COMPLETED,
        round_number=attempt.round_number,
        occurred_at=attempt.occurred_at if occurred_at is None else occurred_at,
        account_id=attempt.account_id,
        payload={
            "redemption_id": redemption.redemption_id,
            "attempt_id": attempt.attempt_id,
            "order_id": order.order_id,
            "order_value": order.value,
            "discount": redemption.discount,
            "commission": commission_cents / 100,
        },
    )


# ---------------------------------------------------------------------------
# Fechamento da rodada (controller / Workflow)
# ---------------------------------------------------------------------------


def round_closed(
    state: SimulationState,
    *,
    round_number: int,
    occurred_at: float,
    payload: dict[str, object],
) -> Event:
    """Fecha a rodada com a cadeia ação → resposta → observação → adaptação.

    Evento de escopo da execução (sem conta): o controller grava a decisão
    do bot, o resultado do checkout, a observação do analista e a adaptação
    aplicada para a rodada seguinte. ``stable`` e ``stop_reason`` dizem se o
    ``Loop`` do Agno vai parar por estabilidade ou por atingir o máximo de
    rodadas.
    """

    if not isinstance(state, SimulationState):
        raise ValueError(f"state: esperado SimulationState, obtido {type(state).__name__}")
    return _append(
        state,
        event_type=EventType.ROUND_CLOSED,
        round_number=round_number,
        occurred_at=occurred_at,
        account_id=None,
        payload=payload,
    )


# ---------------------------------------------------------------------------
# Canal de contestação da AM3
# ---------------------------------------------------------------------------


def contestation_opened(
    state: SimulationState,
    attempt: Attempt,
    reason: str,
) -> Event:
    """Contestação aberta no canal da AM3 contra a recusa da tentativa."""

    _check_state_and_attempt(state, attempt)
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("reason: esperado texto não vazio")
    return _append(
        state,
        event_type=EventType.CONTESTATION_OPENED,
        round_number=attempt.round_number,
        occurred_at=attempt.occurred_at,
        account_id=attempt.account_id,
        payload={
            "attempt_id": attempt.attempt_id,
            "reason": reason,
            "policy_version": state.policy.version,
        },
    )


def contestation_reviewed(
    state: SimulationState,
    attempt: Attempt,
    status: ContestationStatus,
) -> Event:
    """Revisão da contestação concluída (evento ``contestation_resolved``).

    Reverter não é aprovar automaticamente: o checkout reavalia primeira
    compra, valor e orçamento em uma decisão nova (Trabalho 1 §6.2).
    """

    _check_state_and_attempt(state, attempt)
    if not isinstance(status, ContestationStatus):
        raise ValueError(
            f"status: esperado ContestationStatus, obtido {status!r}"
        )
    return _append(
        state,
        event_type=EventType.CONTESTATION_RESOLVED,
        round_number=attempt.round_number,
        occurred_at=attempt.occurred_at,
        account_id=attempt.account_id,
        payload={
            "attempt_id": attempt.attempt_id,
            "status": status.value,
            "policy_version": state.policy.version,
        },
    )


# ---------------------------------------------------------------------------
# Política: mudança decidida pelo analista entre rodadas (I-06)
# ---------------------------------------------------------------------------


def policy_snapshot(policy: Policy) -> dict[str, object]:
    """Política como dicionário serializável (versão e alavancas, em ordem fixa)."""

    if not isinstance(policy, Policy):
        raise ValueError(f"policy: esperado Policy, obtido {type(policy).__name__}")
    return {
        "version": policy.version,
        "verification": policy.verification.value,
        "message_mode": policy.message_mode.value,
        "device_limit": policy.device_limit,
        "payer_link": policy.payer_link,
        "payer_verification": policy.payer_verification,
    }


def _check_policy_event_args(
    state: SimulationState, round_number: int, occurred_at: float, source: str
) -> None:
    if not isinstance(state, SimulationState):
        raise ValueError(f"state: esperado SimulationState, obtido {type(state).__name__}")
    if isinstance(round_number, bool) or not isinstance(round_number, int) or round_number < 1:
        raise ValueError("round_number: esperado inteiro maior que zero")
    if (
        isinstance(occurred_at, bool)
        or not isinstance(occurred_at, (int, float))
        or not math.isfinite(occurred_at)
        or occurred_at < 0
    ):
        raise ValueError("occurred_at: esperado número finito maior ou igual a zero")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source: esperado texto não vazio")


def policy_changed(
    state: SimulationState,
    previous: Policy,
    new: Policy,
    *,
    round_number: int,
    occurred_at: float,
    observed_trigger: str,
    observed_value: float,
    threshold: float | None = None,
    rationale: str = "",
    source: str = "fallback",
) -> Event:
    """Mudança de política entre rodadas: anterior, nova, gatilho e valor observado.

    ``round_number`` é a rodada que acabou de fechar; a nova política vale
    a partir da seguinte (``effective_from_round``). Toda mudança gera um
    evento (ADR-011 §7); proposta sem mudança não gera. ``source`` diz quem
    decidiu: ``agent`` (LLM) ou ``fallback`` (regras equivalentes).
    """

    _check_policy_event_args(state, round_number, occurred_at, source)
    if not isinstance(previous, Policy) or not isinstance(new, Policy):
        raise ValueError("previous/new: esperado Policy")
    if policy_snapshot(previous) == policy_snapshot(new):
        raise ValueError("policy_changed: a nova política é igual à anterior")
    if new.version == previous.version:
        raise ValueError("policy_changed: a nova política precisa de outra versão")
    if not isinstance(observed_trigger, str) or not observed_trigger.strip():
        raise ValueError("observed_trigger: esperado texto não vazio")
    if (
        isinstance(observed_value, bool)
        or not isinstance(observed_value, (int, float))
        or not math.isfinite(observed_value)
    ):
        raise ValueError("observed_value: esperado número finito")
    return _append(
        state,
        event_type=EventType.POLICY_CHANGED,
        round_number=round_number,
        occurred_at=occurred_at,
        account_id=None,
        payload={
            "previous": policy_snapshot(previous),
            "new": policy_snapshot(new),
            "observed_trigger": observed_trigger,
            "observed_value": observed_value,
            "threshold": threshold,
            "rationale": rationale,
            "source": source,
            "effective_from_round": round_number + 1,
        },
    )


def tactic_chosen(
    state: SimulationState,
    *,
    tactic: TacticId | str,
    volume: int,
    observation_used: str,
    rationale: str = "",
    round_number: int | None = None,
    occurred_at: float = 0.0,
    account_id: str = "bot",
) -> Event:
    """Registra a escolha de tática e volume do bot na rodada (sem relógio)."""

    if not isinstance(state, SimulationState):
        raise ValueError(f"state: esperado SimulationState, obtido {type(state).__name__}")
    tactic_value = tactic.value if isinstance(tactic, TacticId) else str(tactic)
    target_round = state.current_round if round_number is None else round_number
    return _append(
        state,
        event_type=EventType.TACTIC_CHOSEN,
        round_number=target_round,
        occurred_at=occurred_at,
        account_id=account_id,
        payload={
            "tactic": tactic_value,
            "volume": int(volume),
            "observation_used": observation_used,
            "rationale": rationale,
        },
    )


def guardrail_blocked(
    state: SimulationState,
    *,
    reason: str,
    tactic: TacticId | str | None = None,
    requested_spend: float | None = None,
    budget_limit: float | None = None,
    round_number: int | None = None,
    occurred_at: float = 0.0,
    account_id: str = "bot",
) -> Event:
    """Registra bloqueio de decisão do bot pelo guardrail (sem relógio)."""

    if not isinstance(state, SimulationState):
        raise ValueError(f"state: esperado SimulationState, obtido {type(state).__name__}")
    tactic_value = (
        tactic.value if isinstance(tactic, TacticId) else (str(tactic) if tactic is not None else None)
    )
    target_round = state.current_round if round_number is None else round_number
    return _append(
        state,
        event_type=EventType.GUARDRAIL_BLOCKED,
        round_number=target_round,
        occurred_at=occurred_at,
        account_id=account_id,
        payload={
            "reason": reason,
            "tactic": tactic_value,
            "requested_spend": requested_spend,
            "budget_limit": budget_limit,
        },
    )