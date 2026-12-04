"""Testes do motor antifraude (agents/engine.py; I-05; ADR-006, ADR-015).

Critérios de aceite da I-05: decisão determinística, só com a
``OperationalView``; ``device_limit`` não dispara contra aparelho novo por
conta (o ponto do professor); ``payer_link`` recusa ou pede verificação;
família que divide pagador cai na verificação; verificação com saída pelas
taxas da configuração; a própria conta não se recusa; o motor não grava
``limit_windows``; com mensagem genérica a resposta nunca distingue o sinal.
"""

from __future__ import annotations

import dataclasses
import inspect
import random

import pytest

from agents.engine import (
    GENERIC_MESSAGES,
    RuleEngine,
    check_public_message,
    draw_verification,
)
from models.checkout import Checkout, device_window_key
from models.config import SimulationConfig
from models.entities import Attempt, Decision, Order, Policy, Signals, SimulationState
from models.enums import EventType, Label, MessageMode, Outcome, TacticId
from models.observations import OperationalView, build_operational_view
from models.scenarios import generate_round_scenario

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _signals(n: int, **overrides: str) -> Signals:
    """Pessoa sozinha nº ``n``: sinais próprios e paga a própria conta."""

    cpf = f"100.000.000-{n:02d}"
    fields = {
        "email": f"user{n:02d}@mail.test",
        "phone": f"+55 55 9100000{n:02d}",
        "cpf": cpf,
        "device_id": f"dev-{n:012d}",
        "address": f"addr-{n:010d}",
        "payer_id": cpf,
    }
    fields.update(overrides)
    return Signals(**fields)


def _checkout(config: SimulationConfig, **policy_fields: object) -> Checkout:
    policy = Policy(version="pol_test", **policy_fields)  # type: ignore[arg-type]
    state = SimulationState(run_id="run_engine", policy=policy)
    return Checkout(state=state, config=config, engine=RuleEngine.from_config(config))


def _try(checkout: Checkout, n: int, signals: Signals, *, at: float | None = None) -> Decision:
    """Cadastra a conta ``acc_n`` e pede a decisão do motor."""

    attempt = Attempt(
        attempt_id=f"att_{n:02d}",
        account_id=f"acc_{n:02d}",
        round_number=1,
        signals=signals,
        occurred_at=float(n) if at is None else at,
    )
    checkout.register_attempt(attempt)
    return checkout.decide(attempt)


# ---------------------------------------------------------------------------
# Determinismo e fronteira de informação
# ---------------------------------------------------------------------------


def test_engine_is_deterministic_and_only_takes_the_operational_view(
    config: SimulationConfig,
) -> None:
    """Sem RNG nem LLM; o motor recebe a ``OperationalView``, nunca o estado."""

    checkout = _checkout(config, payer_link=True)
    attempt = Attempt("att_01", "acc_01", 1, _signals(1), 1.0)
    checkout.register_attempt(attempt)
    view = build_operational_view(checkout.state)
    engine = RuleEngine.from_config(config)

    assert engine.decide(attempt, view, checkout.state.policy) == engine.decide(
        attempt, view, checkout.state.policy
    )
    assert [field.name for field in dataclasses.fields(RuleEngine)] == ["thresholds"]
    parameters = inspect.signature(RuleEngine.decide).parameters
    assert list(parameters) == ["self", "attempt", "view", "policy"]
    with pytest.raises(ValueError, match="OperationalView"):
        engine.decide(attempt, checkout.state, checkout.state.policy)  # type: ignore[arg-type]


def test_engine_source_has_no_llm_or_randomness_in_the_decision() -> None:
    """A decisão não sorteia nem chama modelo: só ``draw_verification`` usa RNG."""

    source = inspect.getsource(RuleEngine)
    for forbidden in ("random", "agno", "Agent", "rng"):
        assert forbidden not in source, forbidden


# ---------------------------------------------------------------------------
# B2 e a própria conta
# ---------------------------------------------------------------------------


def test_first_attempt_is_not_refused_by_its_own_signals(config: SimulationConfig) -> None:
    """O cadastro grava os sinais antes da decisão; a própria conta não conta."""

    checkout = _checkout(config, payer_link=True, device_limit=True)
    decision = _try(checkout, 1, _signals(1))

    assert decision.outcome is Outcome.ACCEPTED
    view = build_operational_view(checkout.state)
    assert view.seen_signals["cpf"][_signals(1).cpf] == ("acc_01",)


@pytest.mark.parametrize("kind", ["phone", "cpf", "device_id"])
def test_b2_refuses_phone_cpf_or_device_repeated_in_another_account(
    config: SimulationConfig, kind: str
) -> None:
    checkout = _checkout(config)
    _try(checkout, 1, _signals(1))
    repeated = _signals(2, **{kind: getattr(_signals(1), kind)})
    if kind == "cpf":
        repeated = dataclasses.replace(repeated, payer_id=repeated.cpf)

    decision = _try(checkout, 2, repeated)

    assert decision.outcome is Outcome.COUPON_ALREADY_USED
    assert decision.internal_reason == f"b2:{kind}_repeated"


def test_b2_ignores_shared_address(config: SimulationConfig) -> None:
    """Endereço fica fora da B2: famílias e repúblicas dividem endereço (P3)."""

    checkout = _checkout(config)
    _try(checkout, 1, _signals(1))
    decision = _try(checkout, 2, _signals(2, address=_signals(1).address))

    assert decision.outcome is Outcome.ACCEPTED


# ---------------------------------------------------------------------------
# device_limit: o ponto do professor
# ---------------------------------------------------------------------------


def test_device_limit_does_not_fire_when_the_bot_uses_a_new_device_per_account(
    config: SimulationConfig,
) -> None:
    """Com aparelho emulado novo por conta, o limite por aparelho nunca dispara."""

    checkout = _checkout(config, device_limit=True)
    scenario = generate_round_scenario(
        config, tactic=TacticId.SMS_CPF_EMULATOR, volume=10, round_number=1
    )
    outcomes = [
        _try(checkout, n, plan.account.signals, at=1.0).outcome
        for n, plan in enumerate(scenario.population.bot, start=1)
    ]

    assert Outcome.RATE_LIMITED not in outcomes
    assert outcomes == [Outcome.ACCEPTED] * 10  # payer_link desligado: tudo passa


def test_device_limit_fires_on_the_same_device_within_the_window(
    config: SimulationConfig,
) -> None:
    """O limite funciona: mesmo aparelho e mesma conta, acima de N em 24 h."""

    limit = config.thresholds.am3.attempt_limit
    checkout = _checkout(config, device_limit=True)
    signals = _signals(1)
    checkout.register_attempt(Attempt("att_00", "acc_01", 1, signals, 0.0))
    outcomes = []
    for index in range(limit + 1):
        attempt = Attempt(f"att_{index + 1:02d}", "acc_01", 1, signals, float(index))
        outcomes.append(checkout.decide(attempt).outcome)

    assert outcomes[:limit] == [Outcome.ACCEPTED] * limit
    assert outcomes[limit] is Outcome.RATE_LIMITED

    # Fora da janela de 24 h o aparelho volta a passar.
    later = Attempt("att_99", "acc_01", 2, signals, 1000.0)
    assert checkout.decide(later).outcome is Outcome.ACCEPTED


def test_engine_reads_but_never_writes_limit_windows(config: SimulationConfig) -> None:
    """O motor só lê ``limit_windows``; quem grava é o checkout."""

    checkout = _checkout(config, device_limit=True)
    attempt = Attempt("att_01", "acc_01", 1, _signals(1), 1.0)
    checkout.register_attempt(attempt)
    view = build_operational_view(checkout.state)

    RuleEngine.from_config(config).decide(attempt, view, checkout.state.policy)
    assert checkout.state.limit_windows == {}
    with pytest.raises(TypeError):
        view.limit_windows["x"] = (1.0,)  # type: ignore[index]

    checkout.decide(attempt)
    assert checkout.state.limit_windows == {device_window_key(_signals(1).device_id): (1.0,)}


# ---------------------------------------------------------------------------
# payer_link e payer_verification
# ---------------------------------------------------------------------------


def test_payer_link_refuses_the_second_account_with_the_same_payer(
    config: SimulationConfig,
) -> None:
    checkout = _checkout(config, payer_link=True)
    payer = _signals(1).cpf

    first = _try(checkout, 1, _signals(1))
    second = _try(checkout, 2, _signals(2, payer_id=payer))

    assert first.outcome is Outcome.ACCEPTED
    assert second.outcome is Outcome.COUPON_ALREADY_USED
    assert second.internal_reason == "payer_link:payer_repeated"


def test_payer_verification_turns_the_refusal_into_verification(
    config: SimulationConfig,
) -> None:
    checkout = _checkout(config, payer_link=True, payer_verification=True)
    payer = _signals(1).cpf

    _try(checkout, 1, _signals(1))
    second = _try(checkout, 2, _signals(2, payer_id=payer))

    assert second.outcome is Outcome.VERIFICATION_REQUIRED
    assert second.internal_reason == "payer_link:payer_repeated:verification"


def test_payer_link_off_lets_repeated_payer_through(config: SimulationConfig) -> None:
    checkout = _checkout(config)
    _try(checkout, 1, _signals(1))
    assert _try(checkout, 2, _signals(2, payer_id=_signals(1).cpf)).outcome is Outcome.ACCEPTED


def test_bot_without_mule_is_caught_by_payer_differs_from_cpf(config: SimulationConfig) -> None:
    """``sms_cpf_emulator`` paga com o CPF do operador: ``payer_id ≠ cpf``."""

    checkout = _checkout(config, payer_link=True)
    plan = generate_round_scenario(
        config, tactic=TacticId.SMS_CPF_EMULATOR, volume=1, round_number=1
    ).population.bot[0]

    decision = _try(checkout, 1, plan.account.signals)

    assert decision.outcome is Outcome.COUPON_ALREADY_USED
    assert decision.internal_reason == "payer_link:payer_differs"


def test_mule_passes_payer_link(config: SimulationConfig) -> None:
    """O laranja paga com o próprio CPF: escapa do vínculo por pagador (a custo alto)."""

    checkout = _checkout(config, payer_link=True, device_limit=True)
    scenario = generate_round_scenario(config, tactic=TacticId.MULE, volume=5, round_number=1)
    outcomes = [
        _try(checkout, n, plan.account.signals).outcome
        for n, plan in enumerate(scenario.population.bot, start=1)
    ]
    assert outcomes == [Outcome.ACCEPTED] * 5


def test_family_where_one_pays_for_another_gets_verification(config: SimulationConfig) -> None:
    """Responsável aceito; filho pago por ele cai na verificação, não na recusa."""

    checkout = _checkout(config, payer_link=True, payer_verification=True)
    parent = _signals(1, address="addr-family")
    child = _signals(2, address="addr-family", payer_id=parent.cpf)

    assert _try(checkout, 1, parent).outcome is Outcome.ACCEPTED
    assert _try(checkout, 2, child).outcome is Outcome.VERIFICATION_REQUIRED


def test_generated_families_sharing_payer_get_verification(config: SimulationConfig) -> None:
    """Na coorte gerada, todo filho pago pelo responsável cai na verificação."""

    checkout = _checkout(config, payer_link=True, payer_verification=True)
    scenario = generate_round_scenario(config, tactic=TacticId.SMS_CPF, volume=0, round_number=1)
    plans = sorted(
        scenario.population.legit,
        key=lambda plan: plan.account.signals.payer_id != plan.account.signals.cpf,
    )  # responsáveis primeiro
    children = 0
    for n, plan in enumerate(plans, start=1):
        signals = plan.account.signals
        decision = _try(checkout, n, signals)
        if signals.payer_id != signals.cpf:
            children += 1
            assert decision.outcome is Outcome.VERIFICATION_REQUIRED
    assert children >= 1


# ---------------------------------------------------------------------------
# Verificação com saída
# ---------------------------------------------------------------------------


def test_verification_pass_rates_come_from_the_configuration(config: SimulationConfig) -> None:
    """Legítimo passa com ``legit_pass_rate``; bot sem laranja com ``bot_pass_rate``."""

    rng = random.Random(config.seeds.master)
    draws = 20_000
    legit = sum(draw_verification(rng, config.verification.legit_pass_rate) for _ in range(draws))
    bot = sum(draw_verification(rng, config.verification.bot_pass_rate) for _ in range(draws))

    assert legit / draws == pytest.approx(config.verification.legit_pass_rate, abs=0.01)
    assert bot / draws == pytest.approx(config.verification.bot_pass_rate, abs=0.01)
    assert draw_verification(random.Random(1), 0.0) is False
    assert draw_verification(random.Random(1), 1.0) is True
    with pytest.raises(ValueError, match="pass_rate"):
        draw_verification(rng, 1.5)


def test_passed_verification_unlocks_the_coupon(config: SimulationConfig) -> None:
    checkout = _checkout(config, payer_link=True, payer_verification=True)
    _try(checkout, 1, _signals(1))
    attempt = Attempt("att_02", "acc_02", 1, _signals(2, payer_id=_signals(1).cpf), 2.0)
    checkout.register_attempt(attempt)
    asked = checkout.decide(attempt)

    approved = checkout.complete_verification(attempt, asked, passed=True, occurred_at=2.5)
    outcome = checkout.complete_order(
        Order("ord_02", "acc_02", 41.9), attempt, approved, occurred_at=3.0
    )

    assert approved.outcome is Outcome.ACCEPTED
    assert outcome is Outcome.ACCEPTED
    assert checkout.state.budget_consumed == pytest.approx(config.coupon.discount)
    view = build_operational_view(checkout.state)
    assert view.aggregates.verifications_requested == 1
    assert view.aggregates.verifications_approved == 1


def test_verification_completes_only_once_per_attempt(config: SimulationConfig) -> None:
    checkout = _checkout(config, payer_link=True, payer_verification=True)
    _try(checkout, 1, _signals(1))
    attempt = Attempt("att_02", "acc_02", 1, _signals(2, payer_id=_signals(1).cpf), 2.0)
    checkout.register_attempt(attempt)
    asked = checkout.decide(attempt)
    checkout.complete_verification(attempt, asked, passed=False, occurred_at=2.5)

    with pytest.raises(ValueError, match="já concluída"):
        checkout.complete_verification(attempt, asked, passed=True, occurred_at=2.6)

    completed = [e for e in checkout.state.events if e.event_type is EventType.VERIFICATION_COMPLETED]
    assert [e.payload["passed"] for e in completed] == [False]


def test_redeciding_an_attempt_does_not_count_twice_in_the_device_window(
    config: SimulationConfig,
) -> None:
    checkout = _checkout(config)
    attempt = Attempt("att_01", "acc_01", 1, _signals(1), 1.0)
    checkout.register_attempt(attempt)
    checkout.decide(attempt)
    checkout.decide(attempt)

    window = checkout.state.limit_windows[device_window_key(attempt.signals.device_id)]
    assert window == (1.0,)


def test_failed_verification_keeps_the_coupon_locked(config: SimulationConfig) -> None:
    checkout = _checkout(config, payer_link=True, payer_verification=True)
    _try(checkout, 1, _signals(1))
    attempt = Attempt("att_02", "acc_02", 1, _signals(2, payer_id=_signals(1).cpf), 2.0)
    checkout.register_attempt(attempt)
    asked = checkout.decide(attempt)

    result = checkout.complete_verification(attempt, asked, passed=False, occurred_at=2.5)
    outcome = checkout.complete_order(
        Order("ord_02", "acc_02", 41.9), attempt, result, occurred_at=3.0
    )

    assert result.outcome is Outcome.VERIFICATION_REQUIRED
    assert outcome is Outcome.VERIFICATION_REQUIRED
    assert checkout.state.budget_consumed == 0.0
    completed = [e for e in checkout.state.events if e.event_type is EventType.VERIFICATION_COMPLETED]
    assert [e.payload["passed"] for e in completed] == [False]
    assert build_operational_view(checkout.state).aggregates.verifications_approved == 0


def test_complete_verification_requires_a_verification_decision(config: SimulationConfig) -> None:
    checkout = _checkout(config)
    attempt = Attempt("att_01", "acc_01", 1, _signals(1), 1.0)
    checkout.register_attempt(attempt)
    accepted = checkout.decide(attempt)
    with pytest.raises(ValueError, match="verification_required"):
        checkout.complete_verification(attempt, accepted, passed=True, occurred_at=1.5)


# ---------------------------------------------------------------------------
# Mensagem pública
# ---------------------------------------------------------------------------


def _refusals(config: SimulationConfig, **policy_fields: object) -> dict[str, Decision]:
    """Uma recusa de cada motivo, sob a mesma política."""

    decisions: dict[str, Decision] = {}
    for kind in ("phone", "cpf", "device_id"):
        checkout = _checkout(config, **policy_fields)
        _try(checkout, 1, _signals(1))
        repeated = _signals(2, **{kind: getattr(_signals(1), kind)})
        if kind == "cpf":
            repeated = dataclasses.replace(repeated, payer_id=repeated.cpf)
        decisions[kind] = _try(checkout, 2, repeated)
    checkout = _checkout(config, **policy_fields)
    _try(checkout, 1, _signals(1))
    decisions["payer_repeated"] = _try(checkout, 2, _signals(2, payer_id=_signals(1).cpf))
    checkout = _checkout(config, **policy_fields)
    decisions["payer_differs"] = _try(checkout, 1, _signals(1, payer_id="999.999.999-99"))
    return decisions


def test_detailed_message_tells_the_reason(config: SimulationConfig) -> None:
    decisions = _refusals(config, payer_link=True)
    messages = {kind: decision.public_message for kind, decision in decisions.items()}

    assert len(set(messages.values())) == len(messages)
    assert "telefone" in messages["phone"] and "CPF" in messages["cpf"]
    assert "aparelho" in messages["device_id"] and "pagador" in messages["payer_repeated"]


def test_generic_message_never_distinguishes_the_signal(config: SimulationConfig) -> None:
    decisions = _refusals(config, payer_link=True, message_mode=MessageMode.GENERIC)

    assert {decision.public_message for decision in decisions.values()} == {
        GENERIC_MESSAGES[Outcome.COUPON_ALREADY_USED]
    }
    assert len({decision.internal_reason for decision in decisions.values()}) == len(decisions)
    for message in GENERIC_MESSAGES.values():
        check_public_message(message, Policy(version="v", message_mode=MessageMode.GENERIC))


def test_generic_verification_and_limit_messages_do_not_reveal_the_signal(
    config: SimulationConfig,
) -> None:
    checkout = _checkout(
        config,
        payer_link=True,
        payer_verification=True,
        device_limit=True,
        message_mode=MessageMode.GENERIC,
    )
    _try(checkout, 1, _signals(1))
    asked = _try(checkout, 2, _signals(2, payer_id=_signals(1).cpf))
    assert asked.public_message == GENERIC_MESSAGES[Outcome.VERIFICATION_REQUIRED]


def test_guard_blocks_a_generic_message_that_names_the_signal() -> None:
    generic = Policy(version="v", message_mode=MessageMode.GENERIC)
    detailed = Policy(version="v")
    for leaking in (
        "Este CPF já foi usado.",
        "Aparelho repetido.",
        "Confirme o endereço.",
        "O pagador não confere.",
    ):
        with pytest.raises(ValueError, match="revela"):
            check_public_message(leaking, generic)
        assert check_public_message(leaking, detailed) == leaking


def test_engine_never_sees_labels(config: SimulationConfig) -> None:
    """Mesmo com rótulos no estado, a view do motor não os carrega (ADR-006)."""

    checkout = _checkout(config)
    checkout.state.record_labels({"acc_01": Label.FRAUDULENT}, {"acc_01": "person_fraud"})
    _try(checkout, 1, _signals(1))
    view = build_operational_view(checkout.state)

    assert isinstance(view, OperationalView)
    assert "labels" not in {field.name for field in dataclasses.fields(OperationalView)}
