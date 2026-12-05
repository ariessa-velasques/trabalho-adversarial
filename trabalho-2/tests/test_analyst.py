"""Analista do motor (I-06): métricas, fallback, guardrail e eventos.

Offline (ADR-009): o analista roda no fallback e, para o caminho do agente, com
um agente falso que chama ``propose_policy`` como o LLM faria. O teste do
``Agent`` real do Agno só confere a montagem (ferramentas, guardrail, histórico)
e é pulado se o Agno não estiver instalado.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import re
from pathlib import Path

import pytest

from agents import analyst as analyst_module
from agents.analyst import (
    CPF_PATTERN,
    TRIGGERS,
    Analyst,
    AnalystSession,
    PolicyDecision,
    check_proposal,
    commit_decision,
    compute_operational_metrics,
    initial_policy,
    next_version,
)
from models.config import SimulationConfig
from models.entities import Account, Attempt, Decision, Policy, Signals, SimulationState
from models.enums import EventType, MessageMode, Outcome
from models.observations import build_evaluation_view, build_operational_view

# ---------------------------------------------------------------------------
# Montagem de estados à mão (só sinais e decisões, como o analista os vê)
# ---------------------------------------------------------------------------

_REASONS = {
    Outcome.ACCEPTED: "accepted",
    Outcome.COUPON_ALREADY_USED: "b2:device_id_repeated",
    Outcome.RATE_LIMITED: "device_limit:reached",
    Outcome.VERIFICATION_REQUIRED: "payer_link:payer_repeated:verification",
}


def _state(policy: Policy, *, round_number: int = 1) -> SimulationState:
    return SimulationState(run_id="run_test", policy=policy, round_number=round_number)


def _add(
    state: SimulationState,
    n: int,
    *,
    payer: int | None = None,
    device: int | None = None,
    phone: int | None = None,
    cpf: int | None = None,
    address: int | None = None,
    outcome: Outcome = Outcome.ACCEPTED,
    reason: str | None = None,
    completed: bool = False,
) -> None:
    """Registra a conta ``n`` com tentativa e decisão na rodada vigente do estado."""

    signals = Signals(
        email=f"mail{n}@example.com",
        phone=f"phone-{n if phone is None else phone}",
        cpf=f"{n if cpf is None else cpf:011d}",
        device_id=f"dev-{n if device is None else device}",
        address=f"addr-{n if address is None else address}",
        payer_id=f"{n if payer is None else payer:011d}",
    )
    attempt = Attempt(
        attempt_id=f"att_{n:03d}",
        account_id=f"acc_{n:03d}",
        round_number=state.round_number,
        signals=signals,
        occurred_at=float(n),
    )
    state.accounts[attempt.account_id] = Account(
        account_id=attempt.account_id,
        signals=signals,
        is_eligible=not completed,
        first_purchase_completed=completed,
    )
    state.record_attempt(attempt)
    state.record_decision(
        Decision(
            attempt_id=attempt.attempt_id,
            outcome=outcome,
            public_message="msg",
            internal_reason=_REASONS[outcome] if reason is None else reason,
            policy_version=state.policy.version,
        )
    )


def _probing_round(state: SimulationState, start: int, *, payer: int = 900) -> int:
    """Um pagador cujo aparelho foi citado na recusa e muda nas contas seguintes.

    Devolve o próximo número livre. A primeira conta é recusada por aparelho
    repetido; as três seguintes trocam o aparelho (sondagem) e passam.
    """

    _add(state, start, payer=payer, device=1, outcome=Outcome.COUPON_ALREADY_USED)
    for offset in range(1, 4):
        _add(state, start + offset, payer=payer, device=start + offset)
    return start + 4


def _suspect_payer_round(state: SimulationState, start: int, *, payer: int = 800) -> int:
    """Seis resgates no mesmo pagador (acima de ``payer_accounts_min`` e dos resgates altos)."""

    for offset in range(6):
        _add(state, start + offset, payer=payer, device=start + offset)
    return start + 6


def _decide(
    config: SimulationConfig, state: SimulationState, analyst: Analyst | None = None
) -> PolicyDecision:
    return (analyst or Analyst(config)).decide(build_operational_view(state))


@pytest.fixture
def policy(config: SimulationConfig) -> Policy:
    return initial_policy(config)


# ---------------------------------------------------------------------------
# Política inicial e configuração
# ---------------------------------------------------------------------------


def test_initial_policy_comes_from_the_config(config: SimulationConfig) -> None:
    policy = initial_policy(config)

    assert policy.message_mode is MessageMode.DETAILED
    assert (policy.device_limit, policy.payer_link, policy.payer_verification) == (
        False,
        False,
        False,
    )
    assert policy.version == "pol_v1"


def test_config_dropped_the_old_mode_keys(
    config: SimulationConfig, scenarios_path: Path
) -> None:
    raw = json.loads(scenarios_path.read_text(encoding="utf-8"))

    assert set(raw["modes"]) == {"run"}
    assert [f.name for f in dataclasses.fields(config.modes)] == ["run"]
    assert set(raw["policy"]["initial"]) == {
        "message_mode",
        "device_limit",
        "payer_link",
        "payer_verification",
    }


def test_next_version_increments_the_counter() -> None:
    assert next_version("pol_v1") == "pol_v2"
    assert next_version("pol_v9") == "pol_v10"


# ---------------------------------------------------------------------------
# Métricas: só contagens, nada de CPF, payer_id ou account_id
# ---------------------------------------------------------------------------


def test_metrics_output_has_no_cpf_nor_payer_id(config: SimulationConfig, policy: Policy) -> None:
    state = _state(policy)
    _probing_round(state, 1)
    _suspect_payer_round(state, 10)
    metrics = compute_operational_metrics(build_operational_view(state), config.thresholds.analyst)

    text = json.dumps(metrics.as_dict(), ensure_ascii=False)

    assert re.search(CPF_PATTERN, text) is None
    for attempt in state.attempts:
        assert attempt.signals.cpf not in text
        assert attempt.signals.payer_id not in text
        assert attempt.account_id not in text
        assert attempt.attempt_id not in text
    assert set(metrics.as_dict()["refusals_by_reason"]) <= {
        "phone_repeated",
        "cpf_repeated",
        "device_repeated",
        "payer_repeated",
        "payer_differs",
        "device_limit",
        "first_purchase_completed",
        "budget_exhausted",
        "other",
    }


def test_metrics_count_the_round_only_and_the_history_for_relations(
    config: SimulationConfig, policy: Policy
) -> None:
    state = _state(policy)
    _add(state, 1, payer=7, device=1)
    _add(state, 2, payer=7, device=1, outcome=Outcome.COUPON_ALREADY_USED)
    state.round_number = 2
    _add(state, 3, payer=7, device=3)
    _add(state, 4, payer=8, device=4, outcome=Outcome.RATE_LIMITED)
    _add(state, 5, payer=9, device=5, outcome=Outcome.VERIFICATION_REQUIRED)

    metrics = compute_operational_metrics(build_operational_view(state), config.thresholds.analyst)

    assert metrics.round_number == 2
    assert (metrics.attempts, metrics.accepted) == (3, 1)
    assert dict(metrics.refusals_by_reason) == {"device_limit": 1}
    assert metrics.verifications_requested == 1
    assert metrics.accounts_per_device_max == 2  # aparelho 1, contas 1 e 2 (rodada 1)
    assert metrics.accounts_per_payer_max == 3  # pagador 7


# ---------------------------------------------------------------------------
# Fallback: gatilhos em regras equivalentes
# ---------------------------------------------------------------------------


def test_probing_turns_on_generic_message_and_device_limit(
    config: SimulationConfig, policy: Policy
) -> None:
    state = _state(policy)
    _probing_round(state, 1)

    decision = _decide(config, state)

    assert decision.metrics.probing_signal_changes >= config.thresholds.am3.probing_min_attempts
    assert decision.changed
    assert decision.policy.message_mode is MessageMode.GENERIC
    assert decision.policy.device_limit is True
    assert decision.policy.payer_link is False
    assert decision.observed_trigger == "probing"
    assert decision.source == "fallback"


def test_many_accounts_per_payer_and_high_redemptions_turn_on_payer_link(
    config: SimulationConfig, policy: Policy
) -> None:
    state = _state(policy)
    _suspect_payer_round(state, 1)

    decision = _decide(config, state)

    assert decision.changed
    assert decision.policy.payer_link is True
    assert decision.policy.message_mode is MessageMode.DETAILED
    assert decision.policy.device_limit is False
    assert decision.observed_trigger == "accounts_per_payer"
    assert decision.observed_value == decision.metrics.suspicious_redemptions


def test_probing_and_payer_accounts_in_the_same_round_turn_on_only_the_t1_defense(
    config: SimulationConfig, policy: Policy
) -> None:
    """Uma alavanca por rodada; o ``payer_link`` entra na seguinte se o gatilho continuar."""

    state = _state(policy)
    next_number = _probing_round(state, 1)
    _suspect_payer_round(state, next_number)
    analyst = Analyst(config)

    first = analyst.decide(build_operational_view(state))
    assert first.observed_trigger == "probing"
    assert (first.policy.payer_link, first.policy.payer_verification) == (False, False)
    commit_decision(state, first)

    # Rodada 2: o gatilho de pagador continua e a sondagem já foi atendida.
    state.round_number = 2
    _suspect_payer_round(state, 100)
    second = analyst.decide(build_operational_view(state))

    assert second.observed_trigger == "accounts_per_payer"
    assert second.policy.payer_link is True
    assert second.policy.message_mode is MessageMode.GENERIC  # a defesa do T1 segue ligada
    assert second.policy.version == "pol_v3"


def test_payer_refusals_and_falling_conversion_turn_on_payer_verification(
    config: SimulationConfig,
) -> None:
    policy = Policy(version="pol_v2", payer_link=True)
    state = _state(policy)
    for n in range(1, 11):
        _add(state, n, completed=n <= 8)  # conversão 0,8
    analyst = Analyst(config)
    assert analyst.decide(build_operational_view(state)).changed is False

    state.round_number = 2
    for n in range(11, 17):
        _add(state, n, payer=500, outcome=Outcome.COUPON_ALREADY_USED, reason="payer_link:payer_repeated")
    decision = analyst.decide(build_operational_view(state))

    assert decision.metrics.payer_refusals == 6
    assert decision.metrics.conversion_previous == pytest.approx(0.8)
    assert decision.metrics.conversion == pytest.approx(0.5)
    assert decision.changed
    assert decision.policy.payer_verification is True
    assert decision.observed_trigger == "payer_refusals_conversion_drop"


def test_no_trigger_keeps_the_policy_and_emits_no_event(
    config: SimulationConfig, policy: Policy
) -> None:
    state = _state(policy)
    for n in range(1, 4):
        _add(state, n)
    decision = _decide(config, state)

    assert decision.changed is False
    assert decision.policy == policy
    assert commit_decision(state, decision) == policy
    assert state.events == []


# ---------------------------------------------------------------------------
# policy_changed e guardrail_blocked
# ---------------------------------------------------------------------------


def test_every_policy_change_records_policy_changed_with_trigger_and_observed_value(
    config: SimulationConfig, policy: Policy
) -> None:
    state = _state(policy)
    _probing_round(state, 1)
    decision = _decide(config, state)

    committed = commit_decision(state, decision)

    assert committed == decision.policy == state.policy
    events = [e for e in state.events if e.event_type is EventType.POLICY_CHANGED]
    assert len(events) == 1
    payload = events[0].payload
    assert payload["previous"]["version"] == "pol_v1"
    assert payload["new"]["version"] == "pol_v2"
    assert payload["new"]["message_mode"] == "generic"
    assert payload["new"]["device_limit"] is True
    assert payload["observed_trigger"] == "probing"
    assert payload["observed_value"] == decision.metrics.probing_signal_changes
    assert payload["effective_from_round"] == 2
    assert events[0].account_id is None


def test_commit_rejects_a_decision_made_over_another_policy(
    config: SimulationConfig, policy: Policy
) -> None:
    state = _state(policy)
    _probing_round(state, 1)
    decision = _decide(config, state)
    state.policy = Policy(version="pol_v7")

    with pytest.raises(ValueError, match="vigente"):
        commit_decision(state, decision)


class _FakeAgent:
    """Faz o papel do LLM: chama ``propose_policy`` com as propostas dadas."""

    def __init__(self, session: AnalystSession, proposals: list[dict[str, object]]) -> None:
        self.session = session
        self.proposals = proposals
        self.runs: list[str] = []

    def run(self, text: str, session_id: str) -> None:
        self.runs.append(session_id)
        for proposal in self.proposals:
            self.session.propose(proposal)


def _proposal(policy: Policy, **changes: object) -> dict[str, object]:
    base: dict[str, object] = {
        "message_mode": policy.message_mode.value,
        "device_limit": policy.device_limit,
        "payer_link": policy.payer_link,
        "payer_verification": policy.payer_verification,
        "rationale": "teste",
        "observed_trigger": "accounts_per_payer",
    }
    base.update(changes)
    return base


def _agent_analyst(
    config: SimulationConfig, proposals: list[dict[str, object]]
) -> tuple[Analyst, _FakeAgent]:
    session = AnalystSession(
        thresholds=config.thresholds.analyst,
        probing_min_attempts=config.thresholds.am3.probing_min_attempts,
    )
    agent = _FakeAgent(session, proposals)
    return Analyst(config, agent=agent, session=session, session_id="run_test"), agent


def test_guardrail_blocks_turning_off_payer_link_with_high_suspicious_redemptions_and_records_it(
    config: SimulationConfig,
) -> None:
    policy = Policy(version="pol_v2", payer_link=True)
    state = _state(policy)
    _suspect_payer_round(state, 1)
    analyst, agent = _agent_analyst(config, [_proposal(policy, payer_link=False)])

    decision = analyst.decide(build_operational_view(state))
    commit_decision(state, decision)

    assert agent.runs == ["run_test"]
    assert decision.metrics.suspicious_redemptions >= config.thresholds.analyst.suspicious_redemptions_high
    assert decision.changed is False
    assert state.policy.payer_link is True
    assert [b.code for b in decision.blocked] == ["payer_link_off_with_suspicious_redemptions"]
    blocked = [e for e in state.events if e.event_type is EventType.GUARDRAIL_BLOCKED]
    assert len(blocked) == 1
    assert str(blocked[0].payload["reason"]).startswith("payer_link_off_with_suspicious_redemptions:")
    assert blocked[0].round_number == decision.round_number


def test_guardrail_allows_turning_off_payer_link_when_the_suspicious_redemptions_fell(
    config: SimulationConfig,
) -> None:
    policy = Policy(version="pol_v2", payer_link=True)
    state = _state(policy)
    for n in range(1, 4):
        _add(state, n)
    analyst, _ = _agent_analyst(config, [_proposal(policy, payer_link=False)])

    decision = analyst.decide(build_operational_view(state))

    assert decision.changed
    assert decision.source == "agent"
    assert decision.policy.payer_link is False


def test_guardrail_blocks_more_than_one_lever_in_the_same_round(
    config: SimulationConfig, policy: Policy
) -> None:
    state = _state(policy)
    _suspect_payer_round(state, 1)
    both = _proposal(policy, payer_link=True, payer_verification=True)
    analyst, _ = _agent_analyst(config, [both])

    decision = analyst.decide(build_operational_view(state))

    assert [b.code for b in decision.blocked] == ["multiple_levers"]
    # Barrada, o analista cai no fallback, que liga só o payer_link.
    assert decision.source == "fallback"
    assert decision.policy.payer_link is True
    assert decision.policy.payer_verification is False


def test_guardrail_blocks_values_outside_the_schema(
    config: SimulationConfig, policy: Policy
) -> None:
    state = _state(policy)
    _add(state, 1)
    metrics = compute_operational_metrics(build_operational_view(state), config.thresholds.analyst)
    probing_min = config.thresholds.am3.probing_min_attempts

    for bad in (
        _proposal(policy, message_mode="verbose"),
        _proposal(policy, device_limit="yes"),
        _proposal(policy, observed_trigger="vibes"),
        _proposal(policy, rationale=""),
    ):
        accepted, verdict = check_proposal(
            policy, bad, metrics, config.thresholds.analyst, probing_min_attempts=probing_min
        )
        assert accepted is None and verdict.code == "invalid_value", bad

    extra = {**_proposal(policy), "verification": "b1"}
    accepted, verdict = check_proposal(
        policy, extra, metrics, config.thresholds.analyst, probing_min_attempts=probing_min
    )
    assert accepted is None and verdict.code == "invalid_value"  # a política não tem B1/B2


def test_guardrail_enforces_the_lever_order_for_the_llm(
    config: SimulationConfig, policy: Policy
) -> None:
    """Com sondagem disparada, o LLM não pode pular a defesa do T1 e ligar o payer_link."""

    state = _state(policy)
    next_number = _probing_round(state, 1)
    _suspect_payer_round(state, next_number)
    analyst, _ = _agent_analyst(config, [_proposal(policy, payer_link=True)])

    decision = analyst.decide(build_operational_view(state))

    assert [b.code for b in decision.blocked] == ["lever_order"]
    assert decision.source == "fallback"
    assert decision.observed_trigger == "probing"


def test_the_agent_can_choose_to_keep_the_policy_without_falling_back(
    config: SimulationConfig, policy: Policy
) -> None:
    state = _state(policy)
    _suspect_payer_round(state, 1)  # há gatilho, mas o agente decide manter
    analyst, _ = _agent_analyst(config, [_proposal(policy)])

    decision = analyst.decide(build_operational_view(state))

    assert decision.changed is False
    assert decision.source == "agent"
    assert decision.blocked == ()


def test_the_analyst_falls_back_when_the_agent_fails(
    config: SimulationConfig, policy: Policy
) -> None:
    class _Broken:
        def run(self, text: str, session_id: str) -> None:
            raise ConnectionError("sem rede")

    state = _state(policy)
    _suspect_payer_round(state, 1)
    session = AnalystSession(
        thresholds=config.thresholds.analyst,
        probing_min_attempts=config.thresholds.am3.probing_min_attempts,
    )
    analyst = Analyst(config, agent=_Broken(), session=session)

    decision = analyst.decide(build_operational_view(state))

    assert decision.source == "fallback"
    assert decision.policy.payer_link is True
    assert decision.fallback_reason is not None and "ConnectionError" in decision.fallback_reason


def test_tools_return_only_counts_and_propose_policy_goes_through_the_guardrail(
    config: SimulationConfig, policy: Policy
) -> None:
    state = _state(policy)
    _suspect_payer_round(state, 1)
    session = AnalystSession(
        thresholds=config.thresholds.analyst,
        probing_min_attempts=config.thresholds.am3.probing_min_attempts,
    )
    metrics = compute_operational_metrics(build_operational_view(state), config.thresholds.analyst)
    session.begin_round(policy, metrics)
    get_metrics, propose = session.tools()

    assert get_metrics.__name__ == "get_operational_metrics"
    assert propose.__name__ == "propose_policy"
    serialized_metrics = json.dumps(get_metrics(), ensure_ascii=False)
    assert re.search(CPF_PATTERN, serialized_metrics) is None
    assert "payer_id" not in serialized_metrics
    for attempt in state.attempts:
        assert attempt.signals.cpf not in serialized_metrics
        assert attempt.signals.payer_id not in serialized_metrics
        assert attempt.account_id not in serialized_metrics
    answer = propose("detailed", False, True, True, "tentativa", "accounts_per_payer")
    assert answer.startswith("BLOQUEADA (multiple_levers)")
    assert propose("detailed", False, True, False, "ok", "accounts_per_payer").startswith("Proposta aceita")
    assert set(TRIGGERS) == {"probing", "accounts_per_payer", "payer_refusals_conversion_drop"}


# ---------------------------------------------------------------------------
# Separação de informação (ADR-006)
# ---------------------------------------------------------------------------


def test_the_analyst_only_takes_the_operational_view(
    config: SimulationConfig, policy: Policy
) -> None:
    state = _state(policy)
    _add(state, 1)
    analyst = Analyst(config)

    with pytest.raises(ValueError, match="OperationalView"):
        analyst.decide(build_evaluation_view(state))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="OperationalView"):
        analyst.decide(state)  # type: ignore[arg-type]
    assert list(inspect.signature(Analyst.decide).parameters) == ["self", "view"]


def test_the_analyst_module_never_touches_labels_tactics_or_bot_cost() -> None:
    source = inspect.getsource(analyst_module)
    imports = "\n".join(line for line in source.splitlines() if line.startswith(("from ", "import ")))

    for forbidden in ("evaluation", "tactics", "bot"):
        assert forbidden not in imports, forbidden
    for forbidden in (
        "build_evaluation_view",
        "EvaluationView",
        "attack_ledger",
        "person_of_account",
        "labels",
        "AttackEntry",
    ):
        assert forbidden not in source, forbidden


# ---------------------------------------------------------------------------
# Agente Agno: só a montagem (pulado sem o Agno)
# ---------------------------------------------------------------------------


def test_the_agno_agent_has_tools_pii_guardrail_and_history(config: SimulationConfig) -> None:
    pytest.importorskip("agno")
    from agents.analyst import build_analyst_agent

    session = AnalystSession(
        thresholds=config.thresholds.analyst,
        probing_min_attempts=config.thresholds.am3.probing_min_attempts,
    )
    agent = build_analyst_agent(None, session)

    assert agent.add_history_to_context is True
    assert [tool.__name__ for tool in agent.tools] == [
        "get_operational_metrics",
        "propose_policy",
    ]
    guardrail = agent.pre_hooks[0]
    assert type(guardrail).__name__ == "PIIDetectionGuardrail"
    assert guardrail.pii_patterns["cpf"].search("meu cpf é 123.456.789-09") is not None
    assert guardrail.pii_patterns["cpf"].search("conversão 0.52") is None

    from agno.exceptions import InputCheckError
    from agno.run.agent import RunInput

    with pytest.raises(InputCheckError, match="PII detected"):
        guardrail.check(RunInput("Não envie este CPF: 123.456.789-09"))
