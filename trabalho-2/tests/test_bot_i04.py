from __future__ import annotations

import json
import math
import os
import re

import pytest

from agents.bot import _resolve_bot_db_file, build_bot_agent, decide_bot_round
from agents.guardrails import BotPolicyViolationError, enforce_bot_decision
from agents.tactics import (
    LastRoundSummary,
    TacticSpec,
    build_last_round_summary_from_public_view,
    choose_fallback_decision,
    compute_last_round_cost_per_approval,
)
from models.entities import AttackEntry
from models.enums import Outcome, TacticId
from models.observations import OwnAttempt, PublicView


CATALOG = [
    TacticSpec(name=TacticId.SMS_CPF, unit_cost=5.0, avoids_signals=()),
    TacticSpec(
        name=TacticId.SMS_CPF_EMULATOR,
        unit_cost=6.0,
        avoids_signals=("device", "dispositivo", "aparelho", "verification_required"),
    ),
    TacticSpec(
        name=TacticId.MULE,
        unit_cost=12.0,
        avoids_signals=("device", "dispositivo", "aparelho", "address", "payer", "rate_limited"),
    ),
]


def test_zero_approvals_gives_inf_and_retreats_when_no_alternative():
    assert math.isinf(compute_last_round_cost_per_approval(spent=25.0, approvals=0))

    decision = choose_fallback_decision(
        round_number=2,
        catalog=[TacticSpec(name=TacticId.SMS_CPF, unit_cost=5.0)],
        used_tactics=[TacticId.SMS_CPF.value],
        last_round=LastRoundSummary(tactic=TacticId.SMS_CPF.value, spent=25.0, approvals=0),
        max_cost_per_approval=15.0,
        attack_budget_remaining=50.0,
        coupon_value=20.0,
        max_volume=10,
    )
    assert decision.volume == 0


def test_switches_from_sms_cpf_to_emulator_when_device_flagged():
    decision = choose_fallback_decision(
        round_number=2,
        catalog=CATALOG,
        used_tactics=[TacticId.SMS_CPF.value],
        last_round=LastRoundSummary(
            tactic=TacticId.SMS_CPF.value,
            spent=50.0,
            approvals=1,
            rejection_signals=("device",),
            observation_hint="Rodada 1: 1 aprovação em 10 com sms_cpf; sinal device recusado.",
        ),
        max_cost_per_approval=15.0,
        attack_budget_remaining=100.0,
        coupon_value=20.0,
        max_volume=10,
    )
    assert decision.tactic == TacticId.SMS_CPF_EMULATOR.value
    assert decision.volume > 0
    assert "Rodada 1" in decision.observation_used


def test_roi_uses_only_last_round_not_cumulative_loss():
    decision = choose_fallback_decision(
        round_number=3,
        catalog=[TacticSpec(name=TacticId.SMS_CPF_EMULATOR, unit_cost=6.0)],
        used_tactics=[TacticId.SMS_CPF.value, TacticId.SMS_CPF_EMULATOR.value],
        last_round=LastRoundSummary(
            tactic=TacticId.SMS_CPF_EMULATOR.value,
            spent=12.0,
            approvals=2,
            rejection_signals=(),
            observation_hint="Rodada 2: 2 aprovações com custo 6.0 cada.",
        ),
        max_cost_per_approval=15.0,
        attack_budget_remaining=60.0,
        coupon_value=20.0,
        max_volume=10,
    )
    assert decision.tactic == TacticId.SMS_CPF_EMULATOR.value
    assert decision.volume > 0


def test_guardrail_blocks_unknown_tactic_and_budget_exceeded():
    blocked = []

    with pytest.raises(BotPolicyViolationError) as exc_tactic:
        enforce_bot_decision(
            tactic="invalid_tactic",
            volume=1,
            unit_cost=5.0,
            allowed_tactics=[TacticId.SMS_CPF.value],
            attack_budget_remaining=50.0,
            run_id="run-guardrail",
            round_number=1,
            on_block=blocked.append,
        )
    assert str(exc_tactic.value.event.event_type) == "guardrail_blocked"

    with pytest.raises(BotPolicyViolationError) as exc_budget:
        enforce_bot_decision(
            tactic=TacticId.SMS_CPF.value,
            volume=20,
            unit_cost=5.0,
            allowed_tactics=[TacticId.SMS_CPF.value],
            attack_budget_remaining=30.0,
            run_id="run-guardrail",
            round_number=1,
            on_block=blocked.append,
        )
    assert str(exc_budget.value.event.event_type) == "guardrail_blocked"
    assert len(blocked) == 2


def test_public_view_summary_and_db_isolation_per_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db_run_1 = _resolve_bot_db_file(run_id="run-alpha", db_file=None)
    db_run_2 = _resolve_bot_db_file(run_id="run-beta", db_file=None)
    assert db_run_1 != db_run_2
    assert "run-alpha" in db_run_1
    assert "run-beta" in db_run_2

    view = PublicView(
        round_number=2,
        own_attempts=(
            OwnAttempt(
                attempt_id="att-1",
                account_id="acc-1",
                round_number=1,
                outcome=Outcome.ACCEPTED,
                public_message="ok",
            ),
            OwnAttempt(
                attempt_id="att-2",
                account_id="acc-2",
                round_number=1,
                outcome=Outcome.RATE_LIMITED,
                public_message="rate_limited",
            ),
        ),
        own_ledger=(
            AttackEntry(attempt_id="att-1", tactic=TacticId.SMS_CPF, cost=5.0),
            AttackEntry(attempt_id="att-2", tactic=TacticId.SMS_CPF, cost=5.0),
        ),
        own_spend=10.0,
        own_approvals=1,
        attack_budget_left=40.0,
    )

    summary = build_last_round_summary_from_public_view(view, round_number=1)
    assert summary is not None
    assert summary.tactic == TacticId.SMS_CPF.value
    assert summary.spent == 10.0
    assert summary.approvals == 1
    assert "rate_limited" in summary.rejection_signals

    agent, state = build_bot_agent(
        public_view_provider=lambda: view,
        catalog=CATALOG,
        attack_budget_remaining=40.0,
        max_cost_per_approval=15.0,
        coupon_discount=20.0,
        run_id="run-alpha",
        session_id="test-session",
    )
    get_tool = next(t for t in agent.tools if getattr(t, "__name__", "") == "get_round_result")
    data = get_tool()
    assert data["own_approvals"] == 1
    serialized = json.dumps(data, ensure_ascii=False)
    assert re.search(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b", serialized) is None
    assert "payer_id" not in serialized
    assert "label" not in serialized
    assert "985.550.868-03" not in serialized
    assert state == {}


def test_bot_pii_guardrail_blocks_a_cpf_before_the_model(tmp_path):
    pytest.importorskip("agno")
    from agno.exceptions import InputCheckError
    from agno.run.agent import RunInput

    view = PublicView(
        round_number=1,
        own_attempts=(),
        own_ledger=(),
        own_spend=0.0,
        own_approvals=0,
        attack_budget_left=40.0,
    )
    agent, _ = build_bot_agent(
        public_view_provider=lambda: view,
        catalog=CATALOG,
        attack_budget_remaining=40.0,
        max_cost_per_approval=15.0,
        coupon_discount=20.0,
        db_file=str(tmp_path / "bot_guardrail.db"),
    )

    with pytest.raises(InputCheckError, match="PII detected"):
        agent.pre_hooks[0].check(RunInput("Não envie este CPF: 123.456.789-09"))


@pytest.mark.llm
def test_groq_tool_call_and_decision(tmp_path):
    if not os.getenv("GROQ_API_KEY"):
        pytest.skip("GROQ_API_KEY não configurada")

    view = PublicView(
        round_number=2,
        own_attempts=(
            OwnAttempt(
                attempt_id="att-1",
                account_id="acc-1",
                round_number=1,
                outcome=Outcome.ACCEPTED,
                public_message="ok",
            ),
        ),
        own_ledger=(
            AttackEntry(attempt_id="att-1", tactic=TacticId.SMS_CPF, cost=5.0),
        ),
        own_spend=5.0,
        own_approvals=1,
        attack_budget_left=45.0,
    )

    agent, state = build_bot_agent(
        public_view_provider=lambda: view,
        catalog=CATALOG,
        attack_budget_remaining=45.0,
        max_cost_per_approval=15.0,
        coupon_discount=20.0,
        run_id="run-groq",
        round_number=2,
        db_file=str(tmp_path / "bot_llm.db"),
        session_id="groq-test",
    )
    try:
        decision = decide_bot_round(
            agent=agent,
            state=state,
            round_number=2,
            catalog=CATALOG,
            used_tactics=[TacticId.SMS_CPF.value],
            last_round=LastRoundSummary(tactic=TacticId.SMS_CPF.value, spent=5.0, approvals=1),
            max_cost_per_approval=15.0,
            attack_budget_remaining=45.0,
            coupon_discount=20.0,
            max_volume=10,
        )
    except Exception as exc:
        msg = str(exc).lower()
        if "429" in msg or "rate limit" in msg or "rate_limit" in msg or "too many requests" in msg:
            pytest.skip(f"Groq rate limit atingido: {exc}")
        raise
    assert decision.tactic in {c.tactic_id for c in CATALOG}
    assert decision.observation_used.strip() != ""
