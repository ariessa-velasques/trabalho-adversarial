"""Projeções do estado: o que cada ator pode ver (ADR-006; I-03).

Ninguém lê o ``SimulationState`` direto. Cada ator recebe uma projeção
``frozen``, montada por função pura a partir do estado:

- ``PublicView`` (bot): só o que é do próprio bot — as próprias tentativas com
  a resposta pública, as próprias linhas do registro de custo, o gasto, as
  aprovações e o orçamento de ataque que sobra. Sem política, sem sinais de
  outras contas e sem ``internal_reason``: o bot só sabe o que a resposta
  pública diz.
- ``OperationalView`` (motor e analista): política vigente, tentativas com os
  sinais, histórico de sinais por tipo, janelas de limite, decisões (com o
  motivo interno) e agregados. Sem rótulos, sem tática e sem custo do bot.
- ``EvaluationView`` (avaliador): tudo da ``OperationalView`` mais os
  rótulos, o mapa pessoa↔conta e o registro de custo completo.

As funções não alteram o estado, e as coleções devolvidas são imutáveis
(tuplas e ``MappingProxyType``), na ordem do histórico — a mesma execução dá
sempre a mesma projeção (ADR-007 §6).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from models.entities import (
    SIGNAL_KINDS,
    AttackEntry,
    Attempt,
    Decision,
    Policy,
    SimulationState,
)
from models.enums import EventType, Label, Outcome


# ---------------------------------------------------------------------------
# Linhas das projeções
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OwnAttempt:
    """Tentativa do bot como ele a enxerga: rodada, conta e resposta pública.

    ``round_number`` permite ao bot calcular o ROI só da última rodada.
    ``outcome`` e ``public_message`` ficam ``None`` enquanto a tentativa não
    tem decisão.
    """

    attempt_id: str
    account_id: str
    round_number: int
    outcome: Outcome | None
    public_message: str | None


@dataclass(frozen=True)
class Aggregates:
    """Números da execução para o motor e o analista (sem rótulos).

    ``conversion`` é a fração das contas cadastradas que concluiu a primeira
    compra (0 quando ainda não há conta).
    """

    attempts: int
    redemptions: int
    verifications_requested: int
    verifications_approved: int
    budget_consumed: float
    conversion: float


# ---------------------------------------------------------------------------
# Projeções
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PublicView:
    """O que o bot vê: só o que é dele (ADR-006 §1)."""

    round_number: int
    own_attempts: tuple[OwnAttempt, ...]
    own_ledger: tuple[AttackEntry, ...]
    own_spend: float
    own_approvals: int
    attack_budget_left: float


@dataclass(frozen=True)
class OperationalView:
    """O que o motor e o analista veem: sinais e decisões, sem rótulos.

    ``seen_signals`` é o histórico para repetição e vínculo:
    ``{tipo → {valor → (account_id, ...)}}``. ``limit_windows`` é só leitura
    (quem grava é o checkout).
    """

    round_number: int
    policy: Policy
    attempts: tuple[Attempt, ...]
    seen_signals: Mapping[str, Mapping[str, tuple[str, ...]]]
    limit_windows: Mapping[str, tuple[float, ...]]
    decisions: tuple[Decision, ...]
    aggregates: Aggregates


@dataclass(frozen=True)
class EvaluationView:
    """O que o avaliador vê: a ``OperationalView`` mais a verdade de campo."""

    operational: OperationalView
    labels: Mapping[str, Label]
    person_of_account: Mapping[str, str]
    attack_ledger: tuple[AttackEntry, ...]


# ---------------------------------------------------------------------------
# Funções de projeção (puras)
# ---------------------------------------------------------------------------


def _require_state(state: SimulationState) -> None:
    if not isinstance(state, SimulationState):
        raise ValueError(f"state: esperado SimulationState, obtido {type(state).__name__}")


def _last_decision_by_attempt(state: SimulationState) -> dict[str, Decision]:
    """Decisão corrente de cada tentativa: a última registrada."""

    latest: dict[str, Decision] = {}
    for decision in state.decisions:
        latest[decision.attempt_id] = decision
    return latest


def build_public_view(state: SimulationState, *, attack_budget: float) -> PublicView:
    """Projeção do bot. ``attack_budget`` é o orçamento total de ataque
    (``budget.attack`` da configuração).

    Uma tentativa é do bot quando tem linha no registro de custo; aprovação
    é tentativa com decisão corrente ``accepted``. Cada tentativa traz a
    rodada, e a linha do registro tem o mesmo ``attempt_id``: o bot cruza os
    dois para saber gasto e aprovações de uma rodada só.
    """

    _require_state(state)
    if (
        not isinstance(attack_budget, (int, float))
        or isinstance(attack_budget, bool)
        or not math.isfinite(attack_budget)
        or attack_budget < 0
    ):
        raise ValueError("attack_budget: esperado número finito maior ou igual a zero")

    own_ids = state.attack_ledger.attempt_ids()
    latest = _last_decision_by_attempt(state)
    own_attempts: list[OwnAttempt] = []
    for attempt in state.attempts:
        if attempt.attempt_id not in own_ids:
            continue
        decision = latest.get(attempt.attempt_id)
        own_attempts.append(
            OwnAttempt(
                attempt_id=attempt.attempt_id,
                account_id=attempt.account_id,
                round_number=attempt.round_number,
                outcome=decision.outcome if decision else None,
                public_message=decision.public_message if decision else None,
            )
        )
    own_spend = state.attack_ledger.total_cost()
    return PublicView(
        round_number=state.round_number,
        own_attempts=tuple(own_attempts),
        own_ledger=tuple(state.attack_ledger.entries),
        own_spend=own_spend,
        own_approvals=sum(1 for own in own_attempts if own.outcome is Outcome.ACCEPTED),
        attack_budget_left=round(attack_budget * 100 - own_spend * 100) / 100,
    )


def _seen_signals(attempts: tuple[Attempt, ...]) -> Mapping[str, Mapping[str, tuple[str, ...]]]:
    """``{tipo → {valor → (account_id, ...)}}`` na ordem do histórico."""

    seen: dict[str, dict[str, list[str]]] = {kind: {} for kind in SIGNAL_KINDS}
    for attempt in attempts:
        for kind, value in attempt.signals.as_dict().items():
            accounts = seen[kind].setdefault(value, [])
            if attempt.account_id not in accounts:
                accounts.append(attempt.account_id)
    return MappingProxyType(
        {
            kind: MappingProxyType({value: tuple(ids) for value, ids in values.items()})
            for kind, values in seen.items()
        }
    )


def _aggregates(state: SimulationState) -> Aggregates:
    event_counts: dict[EventType, int] = {}
    for event in state.events:
        event_counts[event.event_type] = event_counts.get(event.event_type, 0) + 1
    accounts = len(state.accounts)
    completed = sum(1 for account in state.accounts.values() if account.first_purchase_completed)
    return Aggregates(
        attempts=len(state.attempts),
        redemptions=event_counts.get(EventType.REDEMPTION_COMPLETED, 0),
        verifications_requested=event_counts.get(EventType.VERIFICATION_REQUESTED, 0),
        verifications_approved=sum(
            1
            for event in state.events
            if event.event_type is EventType.VERIFICATION_COMPLETED and event.payload.get("passed")
        ),
        budget_consumed=state.budget_consumed,
        conversion=completed / accounts if accounts else 0.0,
    )


def build_operational_view(state: SimulationState) -> OperationalView:
    """Projeção do motor e do analista: nada de rótulo, tática ou custo do bot."""

    _require_state(state)
    attempts = tuple(state.attempts)
    return OperationalView(
        round_number=state.round_number,
        policy=state.policy,
        attempts=attempts,
        seen_signals=_seen_signals(attempts),
        limit_windows=MappingProxyType(
            {scope: tuple(window) for scope, window in sorted(state.limit_windows.items())}
        ),
        decisions=tuple(state.decisions),
        aggregates=_aggregates(state),
    )


def build_evaluation_view(state: SimulationState) -> EvaluationView:
    """Projeção do avaliador: a operacional mais rótulos, mapa e registro."""

    _require_state(state)
    return EvaluationView(
        operational=build_operational_view(state),
        labels=MappingProxyType(dict(sorted(state.labels.items()))),
        person_of_account=MappingProxyType(dict(sorted(state.person_of_account.items()))),
        attack_ledger=tuple(state.attack_ledger.entries),
    )
