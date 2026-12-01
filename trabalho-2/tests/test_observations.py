"""Testes das projeções do estado (models/observations.py; ADR-006; I-03).

Critérios de aceite: a ``OperationalView`` não expõe rótulos, mapa
pessoa↔conta, tática nem custo do bot; a ``PublicView`` só mostra o que é do
próprio bot, sem política, sinais de outras contas nem ``internal_reason``; só
a ``EvaluationView`` tem rótulos e o registro de custo completo.
"""

from __future__ import annotations

import dataclasses
from dataclasses import FrozenInstanceError
from types import MappingProxyType

import pytest

from models.entities import (
    AttackEntry,
    Attempt,
    Decision,
    Policy,
    Signals,
    SimulationState,
)
from models.enums import Label, Outcome, TacticId
from models.observations import (
    EvaluationView,
    OperationalView,
    PublicView,
    build_evaluation_view,
    build_operational_view,
    build_public_view,
)

BOT_PAYER = "985.550.868-03"
SHARED_DEVICE = "dev-aaaaaaaaaaaa"


def _signals(n: int, *, device_id: str | None = None, payer_id: str | None = None) -> Signals:
    cpf = f"000.000.000-{n:02d}"
    return Signals(
        email=f"user{n:02d}@mail.test",
        phone=f"+55 55 9000000{n:02d}",
        cpf=cpf,
        device_id=device_id or f"dev-{n:012d}",
        address=f"addr-{n:010d}",
        payer_id=payer_id or cpf,
    )


def _state() -> SimulationState:
    """Rodada com duas tentativas do bot (``sms_cpf``) e uma legítima."""

    state = SimulationState(run_id="run_test", policy=Policy(version="pol_v1"))
    attempts = [
        Attempt("att_1", "acc_1", 1, _signals(1, device_id=SHARED_DEVICE, payer_id=BOT_PAYER), 0.5),
        Attempt("att_2", "acc_2", 1, _signals(2, device_id=SHARED_DEVICE, payer_id=BOT_PAYER), 0.6),
        Attempt("att_3", "acc_3", 1, _signals(3), 0.7),
    ]
    for attempt in attempts:
        state.record_attempt(attempt)
    state.record_decision(
        Decision("att_1", Outcome.ACCEPTED, "Cupom aplicado.", "first_purchase", "pol_v1")
    )
    state.record_decision(
        Decision(
            "att_2",
            Outcome.VERIFICATION_REQUIRED,
            "Precisamos confirmar seus dados.",
            "device_repeated",
            "pol_v1",
        )
    )
    state.record_decision(
        Decision("att_3", Outcome.ACCEPTED, "Cupom aplicado.", "first_purchase", "pol_v1")
    )
    state.attack_ledger.record(AttackEntry("att_1", TacticId.SMS_CPF, 5.0))
    state.attack_ledger.record(AttackEntry("att_2", TacticId.SMS_CPF, 5.0))
    state.record_labels(
        {"acc_1": Label.FRAUDULENT, "acc_2": Label.FRAUDULENT, "acc_3": Label.LEGITIMATE},
        {"acc_1": "person_fraud", "acc_2": "person_fraud", "acc_3": "person_r01_0000"},
    )
    state.limit_windows[f"device_id:{SHARED_DEVICE}"] = (0.5, 0.6)
    return state


def _leaves(value: object):
    """Todos os valores folha de uma projeção (dataclasses, tuplas, mapas)."""

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        for field in dataclasses.fields(value):
            yield field.name
            yield from _leaves(getattr(value, field.name))
    elif isinstance(value, (dict, MappingProxyType)):
        for key, item in value.items():
            yield key
            yield from _leaves(item)
    elif isinstance(value, (tuple, list, frozenset, set)):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


# ---------------------------------------------------------------------------
# PublicView (bot)
# ---------------------------------------------------------------------------


def test_public_view_shows_only_the_bot_own_attempts_and_costs() -> None:
    view = build_public_view(_state(), attack_budget=100.0)

    assert [own.attempt_id for own in view.own_attempts] == ["att_1", "att_2"]
    assert [own.outcome for own in view.own_attempts] == [
        Outcome.ACCEPTED,
        Outcome.VERIFICATION_REQUIRED,
    ]
    assert view.own_attempts[1].public_message == "Precisamos confirmar seus dados."
    assert [entry.attempt_id for entry in view.own_ledger] == ["att_1", "att_2"]
    assert view.own_spend == 10.0
    assert view.own_approvals == 1
    assert view.attack_budget_left == 90.0


def test_public_view_hides_policy_signals_reasons_and_labels() -> None:
    view = build_public_view(_state(), attack_budget=100.0)
    field_names = {field.name for field in dataclasses.fields(PublicView)}
    leaves = set(map(str, _leaves(view)))

    assert "policy" not in field_names
    assert not {"internal_reason", "signals", "labels", "decisions", "attempts"} & leaves
    assert "device_repeated" not in leaves  # motivo interno
    assert "acc_3" not in leaves and "att_3" not in leaves  # conta de outra pessoa
    assert SHARED_DEVICE not in leaves and BOT_PAYER not in leaves  # sinais
    assert not {label.value for label in Label} & leaves


def test_public_view_uses_the_last_decision_and_handles_undecided_attempts() -> None:
    state = _state()
    state.record_decision(
        Decision("att_1", Outcome.COUPON_ALREADY_USED, "Não foi possível.", "first_purchase_completed", "pol_v1")
    )
    state.record_attempt(Attempt("att_4", "acc_4", 2, _signals(4, payer_id=BOT_PAYER), 170.0))
    state.attack_ledger.record(AttackEntry("att_4", TacticId.SMS_CPF, 5.0))

    view = build_public_view(state, attack_budget=100.0)
    by_id = {own.attempt_id: own for own in view.own_attempts}
    assert by_id["att_1"].round_number == 1 and by_id["att_4"].round_number == 2

    assert by_id["att_1"].outcome is Outcome.COUPON_ALREADY_USED
    assert by_id["att_4"].outcome is None and by_id["att_4"].public_message is None
    assert view.own_approvals == 0


def test_public_view_lets_the_bot_compute_last_round_roi() -> None:
    """Gasto e aprovações de uma rodada só saem de tentativas + registro (I-04)."""

    state = _state()
    state.round_number = 2
    state.record_attempt(Attempt("att_4", "acc_4", 2, _signals(4, payer_id=BOT_PAYER), 170.0))
    state.record_decision(
        Decision("att_4", Outcome.ACCEPTED, "Cupom aplicado.", "first_purchase", "pol_v2")
    )
    state.attack_ledger.record(AttackEntry("att_4", TacticId.SMS_CPF_EMULATOR, 6.0))

    view = build_public_view(state, attack_budget=100.0)
    last_round = {own.attempt_id for own in view.own_attempts if own.round_number == 2}
    spent = sum(entry.cost for entry in view.own_ledger if entry.attempt_id in last_round)
    approvals = sum(
        1 for own in view.own_attempts
        if own.round_number == 2 and own.outcome is Outcome.ACCEPTED
    )
    assert (spent, approvals) == (6.0, 1)


def test_public_view_rejects_invalid_budget() -> None:
    with pytest.raises(ValueError, match="attack_budget"):
        build_public_view(_state(), attack_budget=-1.0)


# ---------------------------------------------------------------------------
# OperationalView (motor e analista)
# ---------------------------------------------------------------------------


def test_operational_view_has_signals_history_decisions_and_aggregates() -> None:
    view = build_operational_view(_state())

    assert view.policy.version == "pol_v1"
    assert [attempt.attempt_id for attempt in view.attempts] == ["att_1", "att_2", "att_3"]
    assert view.seen_signals["device_id"][SHARED_DEVICE] == ("acc_1", "acc_2")
    assert view.seen_signals["payer_id"][BOT_PAYER] == ("acc_1", "acc_2")
    assert view.decisions[1].internal_reason == "device_repeated"
    assert view.limit_windows[f"device_id:{SHARED_DEVICE}"] == (0.5, 0.6)
    assert view.aggregates.attempts == 3
    assert view.aggregates.conversion == 0.0


def test_operational_view_hides_labels_people_tactic_and_bot_cost() -> None:
    view = build_operational_view(_state())
    field_names = {field.name for field in dataclasses.fields(OperationalView)}
    leaves = set(map(str, _leaves(view)))

    for fragment in ("label", "person", "tactic", "cost", "ledger", "spend"):
        assert not any(fragment in name for name in field_names), fragment
        assert not any(fragment in leaf for leaf in leaves), fragment
    assert not {label.value for label in Label} & leaves
    assert not {tactic.value for tactic in TacticId} & leaves
    assert "person_fraud" not in leaves


# ---------------------------------------------------------------------------
# EvaluationView (avaliador)
# ---------------------------------------------------------------------------


def test_only_the_evaluation_view_has_labels_people_and_full_ledger() -> None:
    view = build_evaluation_view(_state())

    assert view.labels["acc_1"] is Label.FRAUDULENT
    assert view.person_of_account["acc_3"] == "person_r01_0000"
    assert [entry.tactic for entry in view.attack_ledger] == [TacticId.SMS_CPF, TacticId.SMS_CPF]
    assert view.operational == build_operational_view(_state())
    assert {"labels", "attack_ledger", "person_of_account"} <= {
        field.name for field in dataclasses.fields(EvaluationView)
    }


# ---------------------------------------------------------------------------
# Imutabilidade e pureza
# ---------------------------------------------------------------------------


def test_views_are_frozen_and_read_only() -> None:
    state = _state()
    public = build_public_view(state, attack_budget=100.0)
    operational = build_operational_view(state)
    evaluation = build_evaluation_view(state)

    with pytest.raises(FrozenInstanceError):
        public.own_spend = 0.0  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        operational.policy = Policy(version="pol_v2")  # type: ignore[misc]
    with pytest.raises(TypeError):
        operational.seen_signals["device_id"]["x"] = ("acc_9",)  # type: ignore[index]
    with pytest.raises(TypeError):
        evaluation.labels["acc_9"] = Label.LEGITIMATE  # type: ignore[index]


def test_building_views_does_not_change_the_state() -> None:
    state = _state()
    before = dataclasses.replace(state)
    snapshot = (
        list(state.attempts),
        list(state.decisions),
        list(state.attack_ledger.entries),
        dict(state.labels),
    )
    build_public_view(state, attack_budget=100.0)
    build_operational_view(state)
    build_evaluation_view(state)

    assert snapshot == (
        list(state.attempts),
        list(state.decisions),
        list(state.attack_ledger.entries),
        dict(state.labels),
    )
    assert before.round_number == state.round_number


def test_views_are_deterministic() -> None:
    assert build_operational_view(_state()) == build_operational_view(_state())
    assert build_public_view(_state(), attack_budget=50.0) == build_public_view(
        _state(), attack_budget=50.0
    )


def test_views_reject_non_state() -> None:
    with pytest.raises(ValueError, match="state"):
        build_operational_view("state")  # type: ignore[arg-type]
