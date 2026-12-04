"""Testes do checkout: PE1 → decisão → PE2 (models/checkout.py; AGENTS.md §6).

Cobre os critérios de aceite da issue: débito único na conclusão, recusa sem
débito, orçamento esgotado bloqueando com resposta pública genérica,
comissão creditada uma vez e conta inelegível após a primeira compra. O
motor é um dublê determinístico: a lógica de risco dele é outra issue; aqui
vale apenas o contrato ``DecisionEngine``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from models.checkout import (
    GENERIC_UNAVAILABLE_MESSAGE,
    Checkout,
    DecisionEngine,
)
from models.config import SimulationConfig
from models.entities import (
    Attempt,
    Decision,
    Order,
    Policy,
    Signals,
    SimulationState,
)
from models.enums import (
    ContestationStatus,
    EventType,
    Outcome,
)
from models.events import contestation_opened, contestation_reviewed
from models.observations import OperationalView, build_operational_view
from models.rules.coupon import reais_to_cents

CHECKOUT_SOURCE = Path(__file__).resolve().parents[1] / "src" / "models" / "checkout.py"


# ---------------------------------------------------------------------------
# Dublê do motor antifraude (só o contrato; risco é outra issue)
# ---------------------------------------------------------------------------


class ScriptedEngine:
    """Motor de teste: devolve sempre a mesma decisão roteirizada.

    ``decision_attempt_id`` força uma decisão de outra tentativa, para
    exercitar a validação de ligação entre tentativa e decisão.
    """

    def __init__(
        self,
        outcome: Outcome = Outcome.ACCEPTED,
        message: str = "Cupom aplicado.",
        reason: str = "elegivel: primeira compra",
        decision_attempt_id: str | None = None,
    ) -> None:
        self.outcome = outcome
        self.message = message
        self.reason = reason
        self.decision_attempt_id = decision_attempt_id
        self.calls: list[tuple[Attempt, OperationalView, Policy]] = []

    def decide(self, attempt: Attempt, view: OperationalView, policy: Policy) -> Decision:
        self.calls.append((attempt, view, policy))
        return Decision(
            attempt_id=self.decision_attempt_id or attempt.attempt_id,
            outcome=self.outcome,
            public_message=self.message,
            internal_reason=self.reason,
            policy_version=policy.version,
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _policy() -> Policy:
    """Política de linha de base do recorte (B2, controles desligados)."""

    return Policy(version="pol_v1")


def _attempt(attempt_id: str = "att_001", account_id: str = "acc_001") -> Attempt:
    """Tentativa de cadastro com sinais tipados (sem tática: o motor não a vê)."""

    return Attempt(
        attempt_id=attempt_id,
        account_id=account_id,
        round_number=1,
        signals=SIGNALS,
        occurred_at=0.5,
    )


SIGNALS = Signals(
    email="a1b2c3@mail.test",
    phone="+55 55 900000001",
    cpf="111.222.333-44",
    device_id="dev-000000000001",
    address="addr-0000000001",
    payer_id="999.888.777-66",
)


def _order(order_id: str = "ord_001", account_id: str = "acc_001", value: float = 41.90) -> Order:
    """Pedido acima do mínimo do cupom (R$ 41,90), pela mesma conta."""

    return Order(order_id=order_id, account_id=account_id, value=value)


def _checkout(
    config: SimulationConfig,
    engine: DecisionEngine | None = None,
) -> Checkout:
    """Checkout com estado próprio e motor dublê."""

    state = SimulationState(run_id="run_test", policy=_policy())
    return Checkout(state=state, config=config, engine=engine or ScriptedEngine())


def _redeem(checkout: Checkout, index: int) -> Outcome:
    """Caminho completo de uma conta: PE1 → decisão → PE2."""

    attempt = _attempt(f"att_{index:03d}", f"acc_{index:03d}")
    order = _order(f"ord_{index:03d}", f"acc_{index:03d}")
    checkout.register_attempt(attempt)
    decision = checkout.decide(attempt)
    return checkout.complete_order(order, attempt, decision, occurred_at=1.0)


def _redemption_events(checkout: Checkout) -> list[EventType]:
    return [
        event.event_type
        for event in checkout.state.events
        if event.event_type is EventType.REDEMPTION_COMPLETED
    ]


# ---------------------------------------------------------------------------
# Caminho completo: PE1 → decisão → PE2
# ---------------------------------------------------------------------------


def test_full_path_emits_account_decision_and_redemption_events(config: SimulationConfig) -> None:
    """O caminho de toda tentativa registra os três eventos canônicos em ordem."""

    checkout = _checkout(config)
    outcome = _redeem(checkout, 1)

    assert outcome is Outcome.ACCEPTED
    assert checkout.event_types() == [
        EventType.SIGNUP_COMPLETED,
        EventType.COUPON_DECIDED,
        EventType.REDEMPTION_COMPLETED,
    ]
    assert checkout.state.accounts["acc_001"].first_purchase_completed is True
    assert checkout.state.accounts["acc_001"].is_eligible is False
    assert checkout.state.accounts["acc_001"].signals == SIGNALS
    assert [attempt.attempt_id for attempt in checkout.state.attempts] == ["att_001"]
    assert [decision.attempt_id for decision in checkout.state.decisions] == ["att_001"]
    signup = checkout.state.events[0]
    assert signup.payload["signals"] == SIGNALS.as_dict()


def test_decide_delegates_to_the_engine_by_interface(config: SimulationConfig) -> None:
    """A decisão vem do motor por interface; checkout não implementa risco."""

    engine = ScriptedEngine()
    checkout = _checkout(config, engine)
    attempt = _attempt()
    checkout.register_attempt(attempt)
    decision = checkout.decide(attempt)

    [(called_attempt, view, policy)] = engine.calls
    assert called_attempt == attempt
    assert isinstance(view, OperationalView)  # nunca o SimulationState inteiro
    assert not isinstance(view, SimulationState)
    assert policy is checkout.state.policy
    assert view.attempts == (attempt,)
    assert decision.attempt_id == "att_001"
    assert decision.policy_version == "pol_v1"


def test_registration_is_required_before_decision_and_completion(
    config: SimulationConfig,
) -> None:
    """PE1 vem antes: decidir ou concluir sem cadastro é erro, não recusa."""

    checkout = _checkout(config)
    attempt = _attempt()
    decision = ScriptedEngine().decide(
        attempt, build_operational_view(checkout.state), checkout.state.policy
    )

    with pytest.raises(ValueError, match="cadastro"):
        checkout.decide(attempt)
    with pytest.raises(ValueError, match="cadastro"):
        checkout.complete_order(_order(), attempt, decision, occurred_at=1.0)


def test_duplicate_registration_is_rejected(config: SimulationConfig) -> None:
    """Cada conta passa pelo cadastro uma única vez."""

    checkout = _checkout(config)
    checkout.register_attempt(_attempt())
    with pytest.raises(ValueError, match="já registrada"):
        checkout.register_attempt(_attempt())


def test_decision_must_match_the_attempt(config: SimulationConfig) -> None:
    """Decisão de outra tentativa não é aceita nem concluída (ligação auditável)."""

    mismatched_engine = ScriptedEngine(decision_attempt_id="att_999")

    deciding = _checkout(config, mismatched_engine)
    deciding.register_attempt(_attempt())
    with pytest.raises(ValueError, match="diverge"):
        deciding.decide(_attempt())

    completing = _checkout(config, mismatched_engine)
    completing.register_attempt(_attempt())
    mismatched = mismatched_engine.decide(
        _attempt(), build_operational_view(completing.state), completing.state.policy
    )
    with pytest.raises(ValueError, match="diverge"):
        completing.complete_order(_order(), _attempt(), mismatched, occurred_at=1.0)


# ---------------------------------------------------------------------------
# Débito único e inelegibilidade permanente (critérios de aceite)
# ---------------------------------------------------------------------------


def test_budget_final_is_exactly_acquisition_minus_20_per_redemption(
    config: SimulationConfig,
) -> None:
    """Critério de aceite: orçamento final = aquisição − 20 × resgates."""

    checkout = _checkout(config)
    for index in range(1, 4):
        assert _redeem(checkout, index) is Outcome.ACCEPTED

    assert checkout.state.budget_consumed == pytest.approx(60.0)
    assert checkout.state.budget_consumed == config.coupon.discount * 3
    remaining = config.budget.acquisition - 20.0 * 3
    assert config.budget.acquisition - checkout.state.budget_consumed == remaining


def test_debit_happens_once_and_account_never_eligible_again(config: SimulationConfig) -> None:
    """Débito único: segunda conclusão da mesma conta não cobra o desconto."""

    checkout = _checkout(config)
    checkout.register_attempt(_attempt())
    first_decision = checkout.decide(_attempt())
    first = checkout.complete_order(_order(), _attempt(), first_decision, occurred_at=1.0)
    assert first is Outcome.ACCEPTED
    assert checkout.state.budget_consumed == pytest.approx(20.0)

    # Segunda tentativa da mesma conta: cadastro não se repete, mas o pedido
    # novo chega ao PE2 — e a conta já não é elegível.
    second_attempt = _attempt(attempt_id="att_002")
    second_decision = checkout.decide(second_attempt)
    second = checkout.complete_order(
        _order(order_id="ord_002"), second_attempt, second_decision, occurred_at=2.0
    )

    assert second is Outcome.COUPON_ALREADY_USED
    assert checkout.state.budget_consumed == pytest.approx(20.0)
    assert len(_redemption_events(checkout)) == 1


def test_refused_order_does_not_debit_or_generate_redemption(config: SimulationConfig) -> None:
    """Critério de aceite: pedido recusado não altera o orçamento."""

    engine = ScriptedEngine(
        outcome=Outcome.COUPON_ALREADY_USED,
        message="Este CPF já foi usado.",
        reason="shared_cpf",
    )
    checkout = _checkout(config, engine)
    outcome = _redeem(checkout, 1)

    assert outcome is Outcome.COUPON_ALREADY_USED
    assert checkout.state.budget_consumed == pytest.approx(0.0)
    assert _redemption_events(checkout) == []
    assert [event.event_type for event in checkout.state.events] == [
        EventType.SIGNUP_COMPLETED,
        EventType.COUPON_DECIDED,
    ]


def test_verification_required_does_not_debit_and_is_recorded(
    config: SimulationConfig,
) -> None:
    """Verificação pedida é recusa com semântica própria: sem débito."""

    engine = ScriptedEngine(
        outcome=Outcome.VERIFICATION_REQUIRED,
        message="Verifique seu telefone.",
        reason="unverified_phone",
    )
    checkout = _checkout(config, engine)
    outcome = _redeem(checkout, 1)

    assert outcome is Outcome.VERIFICATION_REQUIRED
    assert checkout.state.budget_consumed == pytest.approx(0.0)
    assert _redemption_events(checkout) == []
    assert EventType.VERIFICATION_REQUESTED in checkout.event_types()


def test_engine_rate_limit_records_the_public_block(config: SimulationConfig) -> None:
    """Motor bloqueando por limite anexa o evento ``limit_triggered``."""

    engine = ScriptedEngine(
        outcome=Outcome.RATE_LIMITED,
        message="Muitas tentativas. Aguarde.",
        reason="attempt_limit_reached",
    )
    checkout = _checkout(config, engine)
    outcome = _redeem(checkout, 1)

    assert outcome is Outcome.RATE_LIMITED
    assert checkout.state.budget_consumed == pytest.approx(0.0)
    assert EventType.LIMIT_TRIGGERED in checkout.event_types()
    assert _redemption_events(checkout) == []


# ---------------------------------------------------------------------------
# Orçamento esgotado (critério de aceite)
# ---------------------------------------------------------------------------


def test_exhausted_budget_blocks_completion_with_generic_public_response(
    write_config,
) -> None:
    """Orçamento esgotado bloqueia novas conclusões sem revelar a regra."""

    config, _ = write_config(overrides={"budget": {"acquisition": 50.0}})
    checkout = _checkout(config)

    assert _redeem(checkout, 1) is Outcome.ACCEPTED
    assert _redeem(checkout, 2) is Outcome.ACCEPTED
    blocked = _redeem(checkout, 3)

    assert blocked is Outcome.RATE_LIMITED
    # Critério de aceite: orçamento final exato = aquisição − 20 × resgates.
    assert checkout.state.budget_consumed == pytest.approx(40.0)
    assert config.budget.acquisition - checkout.state.budget_consumed == pytest.approx(10.0)
    assert len(_redemption_events(checkout)) == 2
    # Evento operacional para o motor; o bot nunca o vê (ADR-006 §1).
    assert EventType.BUDGET_ALERT in checkout.event_types()
    alert = next(
        event for event in checkout.state.events
        if event.event_type is EventType.BUDGET_ALERT
    )
    assert alert.payload["remaining_cents"] == 1000
    assert alert.payload["requested_discount_cents"] == reais_to_cents(config.coupon.discount)

    # Resposta pública genérica: nada de orçamento, regra interna ou valores.
    decided = [
        event for event in checkout.state.events
        if event.event_type is EventType.COUPON_DECIDED
    ]
    message = decided[-1].payload["public_message"]
    assert message == GENERIC_UNAVAILABLE_MESSAGE
    assert "orçamento" not in message.lower()
    assert "budget" not in message.lower()


def test_partial_budget_still_funds_when_it_covers_the_discount(write_config) -> None:
    """Orçamento que cobre exatamente mais um desconto conclui o resgate."""

    config, _ = write_config(overrides={"budget": {"acquisition": 40.0}})
    checkout = _checkout(config)

    assert _redeem(checkout, 1) is Outcome.ACCEPTED
    assert _redeem(checkout, 2) is Outcome.ACCEPTED
    blocked = _redeem(checkout, 3)

    assert blocked is Outcome.RATE_LIMITED
    assert checkout.state.budget_consumed == pytest.approx(40.0)


# ---------------------------------------------------------------------------
# Comissão (critério de aceite)
# ---------------------------------------------------------------------------


def test_commission_is_credited_once_in_the_redemption_event(
    config: SimulationConfig,
) -> None:
    """Comissão de 20% sobre o pedido entra uma única vez, no mesmo evento."""

    checkout = _checkout(config)
    assert _redeem(checkout, 1) is Outcome.ACCEPTED

    redemptions = [
        event for event in checkout.state.events
        if event.event_type is EventType.REDEMPTION_COMPLETED
    ]
    assert len(redemptions) == 1
    payload = redemptions[0].payload
    assert payload["order_value"] == pytest.approx(41.90)
    assert payload["discount"] == pytest.approx(20.0)
    assert payload["commission"] == pytest.approx(config.coupon.commission_rate * 41.90)
    assert payload["commission"] == pytest.approx(8.38)
    assert checkout.state.budget_consumed == pytest.approx(20.0)


# ---------------------------------------------------------------------------
# Regra do cupom aplicada no PE2 (borda do domínio e 1ª compra ≤ mínimo, I-01)
# ---------------------------------------------------------------------------


def test_first_order_at_the_minimum_completes_without_discount(
    config: SimulationConfig,
) -> None:
    """R$ 30,00 na 1ª compra conclui sem desconto; R$ 30,01 resgata (AGENTS.md §6)."""

    below = _checkout(config)
    below.register_attempt(_attempt())
    decision = below.decide(_attempt())
    outcome = below.complete_order(
        _order(value=30.00), _attempt(), decision, occurred_at=1.0
    )
    assert outcome is Outcome.ACCEPTED
    assert below.state.budget_consumed == pytest.approx(0.0)
    assert _redemption_events(below) == []
    assert EventType.ORDER_COMPLETED in below.event_types()
    assert below.state.accounts["acc_001"].first_purchase_completed is True
    assert below.state.accounts["acc_001"].is_eligible is False

    above = _checkout(config)
    above.register_attempt(_attempt())
    decision = above.decide(_attempt())
    outcome = above.complete_order(
        _order(value=30.01), _attempt(), decision, occurred_at=1.0
    )
    assert outcome is Outcome.ACCEPTED
    assert above.state.budget_consumed == pytest.approx(20.0)


def test_first_purchase_below_minimum_consumes_eligibility_forever(
    config: SimulationConfig,
) -> None:
    """Critério de aceite (I-01): 1ª compra de R$ 25 conclui sem desconto e
    sem ``coupon_already_used``; um 2º pedido de R$ 50 não recebe o cupom."""

    checkout = _checkout(config)
    attempt = _attempt()
    checkout.register_attempt(attempt)
    decision = checkout.decide(attempt)
    first = checkout.complete_order(_order(value=25.00), attempt, decision, occurred_at=1.0)

    # Conclui sem desconto: aceito, sem débito, sem resgate e sem a recusa
    # ``coupon_already_used`` — o cupom nunca foi usado.
    assert first is Outcome.ACCEPTED
    assert checkout.state.budget_consumed == pytest.approx(0.0)
    assert _redemption_events(checkout) == []
    outcomes = [event.payload.get("outcome") for event in checkout.state.events]
    assert Outcome.COUPON_ALREADY_USED.value not in outcomes
    assert EventType.ORDER_COMPLETED in checkout.event_types()
    account = checkout.state.accounts["acc_001"]
    assert account.first_purchase_completed is True
    assert account.is_eligible is False

    # A conta perdeu a elegibilidade para sempre: o segundo pedido, mesmo
    # acima do mínimo, não recebe o cupom nem debita o orçamento.
    second_attempt = _attempt(attempt_id="att_002")
    second_decision = checkout.decide(second_attempt)
    second = checkout.complete_order(
        _order(order_id="ord_002", value=50.00), second_attempt, second_decision, occurred_at=2.0
    )
    assert second is Outcome.COUPON_ALREADY_USED
    assert checkout.state.budget_consumed == pytest.approx(0.0)
    assert _redemption_events(checkout) == []


# ---------------------------------------------------------------------------
# Identidade dos eventos (critério de aceite)
# ---------------------------------------------------------------------------


def test_every_generated_event_has_run_id_round_and_account(write_config) -> None:
    """Critério de aceite: todo evento carrega run_id, round e account_id."""

    config, _ = write_config(overrides={"budget": {"acquisition": 50.0}})
    checkout = _checkout(config)
    _redeem(checkout, 1)
    _redeem(checkout, 2)
    _redeem(checkout, 3)  # bloqueado por orçamento: budget_alert + coupon_decided

    accounts = {f"acc_{index:03d}" for index in (1, 2, 3)}
    assert checkout.state.events
    for event in checkout.state.events:
        assert event.run_id == "run_test", event.event_type
        assert event.round_number == 1, event.event_type
        assert event.account_id in accounts, event.event_type

    # Cada evento pertence à conta da tentativa que o gerou, na ordem.
    grouped = [event.account_id for event in checkout.state.events]
    assert grouped == [
        "acc_001", "acc_001", "acc_001",
        "acc_002", "acc_002", "acc_002",
        "acc_003", "acc_003", "acc_003", "acc_003",
    ]


def test_contestation_events_carry_full_identity(config: SimulationConfig) -> None:
    """Canal da AM3: contestação abre e é revisada com identidade completa."""

    checkout = _checkout(config)
    attempt = _attempt()
    checkout.register_attempt(attempt)

    opened = contestation_opened(checkout.state, attempt, "recusa indevida")
    reviewed = contestation_reviewed(checkout.state, attempt, ContestationStatus.REVERTED)

    assert opened.event_type is EventType.CONTESTATION_OPENED
    assert reviewed.event_type is EventType.CONTESTATION_RESOLVED
    for event in (opened, reviewed):
        assert event.run_id == "run_test"
        assert event.round_number == 1
        assert event.account_id == "acc_001"


def test_coupon_decided_event_keeps_only_public_fields(config: SimulationConfig) -> None:
    """O motivo interno da decisão nunca entra no log (ADR-006 §5)."""

    engine = ScriptedEngine(reason="internal_rule_shared_device")
    checkout = _checkout(config, engine)
    checkout.register_attempt(_attempt())
    checkout.decide(_attempt())

    decided = next(
        event for event in checkout.state.events
        if event.event_type is EventType.COUPON_DECIDED
    )
    assert decided.payload["outcome"] == "accepted"
    assert "internal_rule_shared_device" not in str(decided.payload)


# ---------------------------------------------------------------------------
# Fronteira de imports (ADR-006; AGENTS.md §6)
# ---------------------------------------------------------------------------

FORBIDDEN_IMPORT_ROOTS = {"agents", "evaluation", "views", "controllers", "streamlit"}


def test_checkout_module_has_no_agent_or_evaluation_imports() -> None:
    """O checkout nunca importa ``agents/`` nem ``evaluation/`` (AGENTS.md §6)."""

    tree = ast.parse(CHECKOUT_SOURCE.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    assert roots, "esperado ao menos um import no módulo"
    assert not roots & FORBIDDEN_IMPORT_ROOTS


# ---------------------------------------------------------------------------
# Regra do cupom parametrizada pela configuração (I-01; ADR-005 §3)
# ---------------------------------------------------------------------------


def test_checkout_applies_the_coupon_rule_from_the_config(write_config) -> None:
    """Desconto e mínimo vêm da configuração, não de constantes do código."""

    config, _ = write_config(overrides={"coupon": {"discount": 25.0, "min_order": 40.0}})
    checkout = _checkout(config)
    assert checkout.rule.discount_cents == 2500
    assert checkout.rule.min_order_cents == 4000

    # Borda nova: R$ 40,00 na 1ª compra conclui sem desconto.
    attempt = _attempt()
    checkout.register_attempt(attempt)
    decision = checkout.decide(attempt)
    first = checkout.complete_order(
        _order(value=40.00), attempt, decision, occurred_at=1.0
    )
    assert first is Outcome.ACCEPTED
    assert checkout.state.budget_consumed == pytest.approx(0.0)
    assert _redemption_events(checkout) == []

    # R$ 40,01 em outra conta: resgate com o desconto configurado (R$ 25).
    other_attempt = _attempt(attempt_id="att_002", account_id="acc_002")
    checkout.register_attempt(other_attempt)
    other_decision = checkout.decide(other_attempt)
    second = checkout.complete_order(
        _order(order_id="ord_002", account_id="acc_002", value=40.01),
        other_attempt,
        other_decision,
        occurred_at=2.0,
    )
    assert second is Outcome.ACCEPTED
    assert checkout.state.budget_consumed == pytest.approx(25.0)
    assert len(_redemption_events(checkout)) == 1
