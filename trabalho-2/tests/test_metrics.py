"""Métricas da execução conferidas à mão (I-10; ADR-012 §7).

Cenário pequeno, montado pelo checkout real com um motor dublê:

- rodada 1: 1 conta do bot (``sms_cpf_emulator``, R$ 6) e 1 conta legítima,
  as duas aceitas e com pedido de R$ 41,90 (resgate de R$ 20, comissão R$ 8,38);
- rodada 2: 1 conta do bot (R$ 6) e 1 legítima, as duas com verificação pedida
  e não superada.

Conta feita à mão:

- rodada 1 — bot: gasto R$ 6, 1 aprovada, custo por aprovada R$ 6, receita
  R$ 20, lucro R$ 14, ROI 14/6; legítimo: 1 conversão, 0 falso positivo;
  plataforma: R$ 40 de orçamento, perda pela fraude R$ 20 − R$ 8,38 = R$ 11,62;
- rodada 2 — bot: gasto R$ 6, 0 aprovada → "sem aprovação", lucro − R$ 6,
  ROI −1; legítimo: 0 conversão, 1 falso positivo; orçamento R$ 0;
- total — bot: gasto R$ 12, 1 aprovada, custo por aprovada R$ 12, lucro R$ 8.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from evaluation.metrics import (
    NO_APPROVAL,
    compute_metrics,
    format_cost_per_approved,
    load_events_jsonl,
    metrics_rows,
    render_markdown,
)
from models.checkout import Checkout
from models.config import SimulationConfig
from models.entities import (
    AttackEntry,
    Attempt,
    Decision,
    Order,
    Policy,
    Signals,
    SimulationState,
)
from models.enums import Label, Outcome, TacticId
from models.observations import build_evaluation_view

SRC = Path(__file__).resolve().parents[1] / "src"


class _ByAccountEngine:
    """Motor dublê: resultado fixo por conta. Aceita as duas assinaturas
    de ``decide`` (com o estado ou com a projeção e a política)."""

    def __init__(self, outcomes: dict[str, Outcome]) -> None:
        self.outcomes = outcomes

    def decide(self, attempt: Attempt, *_: object) -> Decision:
        outcome = self.outcomes[attempt.account_id]
        return Decision(
            attempt_id=attempt.attempt_id,
            outcome=outcome,
            public_message="ok" if outcome is Outcome.ACCEPTED else "Não foi possível aplicar o cupom.",
            internal_reason="accepted" if outcome is Outcome.ACCEPTED else "payer_repeated",
            policy_version=f"pol_r{attempt.round_number}",
        )


def _signals(index: int) -> Signals:
    return Signals(
        email=f"user{index}@mail.test",
        phone=f"+55 55 90000000{index}",
        cpf=f"111.222.333-0{index}",
        device_id=f"dev-00000000000{index}",
        address=f"addr-000000000{index}",
        payer_id=f"999.888.777-0{index}",
    )


OUTCOMES = {
    "bot_1": Outcome.ACCEPTED,
    "leg_1": Outcome.ACCEPTED,
    "bot_2": Outcome.VERIFICATION_REQUIRED,
    "leg_2": Outcome.VERIFICATION_REQUIRED,
}


def _run(config: SimulationConfig) -> SimulationState:
    state = SimulationState(run_id="run_metrics", policy=Policy(version="pol_r1"))
    checkout = Checkout(state=state, config=config, engine=_ByAccountEngine(OUTCOMES))
    plan = [("bot_1", 1), ("leg_1", 1), ("bot_2", 2), ("leg_2", 2)]
    for index, (account_id, round_number) in enumerate(plan, start=1):
        attempt = Attempt(
            attempt_id=f"att_{account_id}",
            account_id=account_id,
            round_number=round_number,
            signals=_signals(index),
            occurred_at=float(index),
        )
        checkout.register_attempt(attempt)
        if account_id.startswith("bot"):
            state.attack_ledger.record(
                AttackEntry(attempt.attempt_id, TacticId.SMS_CPF_EMULATOR, 6.0)
            )
        decision = checkout.decide(attempt)
        order = Order(order_id=f"ord_{account_id}", account_id=account_id, value=41.90)
        checkout.complete_order(order, attempt, decision, occurred_at=float(index) + 0.5)
    state.record_labels(
        {
            "bot_1": Label.FRAUDULENT,
            "bot_2": Label.FRAUDULENT,
            "leg_1": Label.LEGITIMATE,
            "leg_2": Label.LEGITIMATE,
        },
        {"bot_1": "p_bot", "bot_2": "p_bot", "leg_1": "p_1", "leg_2": "p_2"},
    )
    return state


@pytest.fixture()
def state(config: SimulationConfig) -> SimulationState:
    return _run(config)


def test_round_one_matches_the_hand_count(state: SimulationState) -> None:
    metrics = compute_metrics(build_evaluation_view(state), state.events)
    first = metrics.rounds[0]

    assert first.round_number == 1
    assert first.policy_versions == ("pol_r1",)
    assert first.bot.tactics == (TacticId.SMS_CPF_EMULATOR,)
    assert first.bot.attempts == 1
    assert first.bot.spend == 6.0
    assert first.bot.approvals == 1
    assert first.bot.redemptions == 1
    assert first.bot.revenue == 20.0
    assert first.bot.net == 14.0
    assert first.bot.cost_per_approved == 6.0
    assert first.bot.roi == pytest.approx(14 / 6)
    assert first.legit.attempts == 1
    assert first.legit.conversions == 1
    assert first.legit.false_positives == 0
    assert first.platform.fraudulent_redemptions == 1
    assert first.platform.legitimate_redemptions == 1
    assert first.platform.budget_consumed == 40.0
    assert first.platform.fraud_commission == 8.38
    assert first.platform.fraud_net_loss == 11.62


def test_round_without_approval_is_reported_without_dividing_by_zero(
    state: SimulationState,
) -> None:
    second = compute_metrics(build_evaluation_view(state), state.events).rounds[1]

    assert second.bot.spend == 6.0
    assert second.bot.approvals == 0
    assert second.bot.cost_per_approved is None
    assert second.bot.no_approval is True
    assert format_cost_per_approved(second.bot) == NO_APPROVAL
    assert second.bot.net == -6.0
    assert second.bot.roi == -1.0
    assert second.legit.conversions == 0
    assert second.legit.false_positives == 1
    assert second.platform.budget_consumed == 0.0


def test_totals_add_rounds_without_double_counting(state: SimulationState) -> None:
    metrics = compute_metrics(build_evaluation_view(state), state.events)

    assert metrics.bot_total.spend == 12.0
    assert metrics.bot_total.approvals == 1
    assert metrics.bot_total.cost_per_approved == 12.0
    assert metrics.bot_total.net == 8.0
    assert metrics.legit_total.conversion_rate == 0.5
    assert metrics.platform_total.budget_consumed == state.budget_consumed == 40.0
    assert metrics.platform_total.fraudulent_redemptions == 1


def test_metrics_read_the_events_jsonl_the_same_way(
    state: SimulationState, tmp_path: Path
) -> None:
    path = tmp_path / "events.jsonl"
    with path.open("w", encoding="utf-8") as handle:
        for event in state.events:
            row = {
                "sequence": event.sequence,
                "round_number": event.round_number,
                "event_type": event.event_type.value,
                "account_id": event.account_id,
                "payload": dict(event.payload),
            }
            handle.write(json.dumps(row) + "\n")

    view = build_evaluation_view(state)
    assert compute_metrics(view, load_events_jsonl(path)) == compute_metrics(view, state.events)


def test_duplicated_redemption_event_is_rejected(state: SimulationState) -> None:
    events = list(state.events)
    redemption = next(e for e in events if e.event_type.value == "redemption_completed")

    with pytest.raises(ValueError, match="resgate duplicado"):
        compute_metrics(build_evaluation_view(state), [*events, redemption])


def test_metrics_do_not_change_the_state(state: SimulationState) -> None:
    before = (len(state.events), len(state.decisions), state.budget_consumed)
    compute_metrics(build_evaluation_view(state), state.events)
    assert (len(state.events), len(state.decisions), state.budget_consumed) == before


def test_table_and_rows_show_no_approval_and_total(state: SimulationState) -> None:
    metrics = compute_metrics(build_evaluation_view(state), state.events)
    table = render_markdown(metrics)
    rows = metrics_rows(metrics)

    assert NO_APPROVAL in table
    assert "**Total**" in table
    assert [row["round"] for row in rows] == [1, 2, "total"]
    assert rows[1]["bot_no_approval"] is True


def test_agents_and_checkout_never_import_evaluation() -> None:
    """Regra dura do AGENTS.md §5: só o avaliador lê rótulos."""

    code = (
        "import sys, importlib, pkgutil, agents, models.checkout\n"
        "for m in pkgutil.walk_packages(agents.__path__, 'agents.'):\n"
        "    importlib.import_module(m.name)\n"
        "print(any(name.startswith('evaluation') for name in sys.modules))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env={"PYTHONPATH": str(SRC)},
    )
    assert result.stdout.strip() == "False"
