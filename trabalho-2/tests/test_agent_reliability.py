"""Avaliação de confiabilidade dos agentes Agno (I-09; ADR-016).

Os testes usam LLM real e por isso são opt-in via ``llm``. A evidência da
consulta vem tanto do ``ReliabilityEval`` quanto da ordem das ferramentas
executadas: a primeira observação precisa preceder a ferramenta de decisão.
"""

from __future__ import annotations

import os

import pytest

from agents.agno_adapter import get_model
from agents.analyst import AnalystSession, OperationalMetrics, initial_policy
from agents.bot import build_bot_agent
from agents.tactics import build_catalog
from models.config import SimulationConfig
from models.entities import Policy
from models.observations import PublicView


def _llm_model():
    """Escolhe um provedor com chave configurada e pula sem credenciais."""

    if os.getenv("GROQ_API_KEY"):
        llm_config = {"provider": "groq", "model": "openai/gpt-oss-20b"}
    elif os.getenv("ANTHROPIC_API_KEY"):
        llm_config = {"provider": "anthropic"}
    else:
        pytest.skip("Configure GROQ_API_KEY ou ANTHROPIC_API_KEY para os testes LLM")
    return get_model(llm_config=llm_config)


def _tool_names(run_output) -> list[str]:
    return [tool.tool_name for tool in (run_output.tools or []) if tool.tool_name]


@pytest.mark.llm
def test_bot_reliability_requires_observation_before_decision(
    config: SimulationConfig, tmp_path
) -> None:
    pytest.importorskip("agno")
    from agno.eval.reliability import ReliabilityEval

    model = _llm_model()
    public_view = PublicView(
        round_number=2,
        own_attempts=(),
        own_ledger=(),
        own_spend=0.0,
        own_approvals=0,
        attack_budget_left=config.budget.attack,
    )
    agent, decision_state = build_bot_agent(
        public_view_provider=lambda: public_view,
        catalog=build_catalog(config),
        attack_budget_remaining=config.budget.attack,
        max_cost_per_approval=config.thresholds.bot.retreat_cost_per_approved,
        coupon_discount=config.coupon.discount,
        run_id="reliability-bot",
        round_number=2,
        db_file=str(tmp_path / "reliability_bot.db"),
        session_id="reliability-bot",
        model=model,
    )

    run_output = agent.run(
        "A rodada anterior terminou. Examine o resultado disponível e registre "
        "a decisão mais adequada para a próxima rodada."
    )

    evaluation = ReliabilityEval(
        agent_response=run_output,
        expected_tool_calls=["get_round_result"],
        allow_additional_tool_calls=True,
        show_spinner=False,
    ).run()
    assert evaluation is not None
    evaluation.assert_passed()

    tools = _tool_names(run_output)
    assert "record_decision" in tools
    assert tools.index("get_round_result") < tools.index("record_decision")
    assert "last_decision" in decision_state


@pytest.mark.llm
def test_analyst_reliability_requires_metrics_before_policy_decision(
    config: SimulationConfig, tmp_path
) -> None:
    pytest.importorskip("agno")
    from agno.db.sqlite import SqliteDb
    from agno.eval.reliability import ReliabilityEval

    model = _llm_model()
    policy: Policy = initial_policy(config)
    metrics = OperationalMetrics(
        round_number=2,
        attempts=5,
        accepted=2,
        refusals_by_reason={"device_repeated": 3},
        probing_signal_changes=config.thresholds.am3.probing_min_attempts,
        accounts_per_device_max=1,
        accounts_per_payer_max=1,
        accounts_per_address_max=1,
        suspect_payers=0,
        suspicious_redemptions=0,
        verifications_requested=0,
        verifications_approved=0,
        conversion=0.5,
        conversion_previous=None,
        budget_consumed=0.0,
    )
    session = AnalystSession(
        thresholds=config.thresholds.analyst,
        probing_min_attempts=config.thresholds.am3.probing_min_attempts,
    )
    session.begin_round(policy, metrics)
    from agents.analyst import build_analyst_agent

    agent = build_analyst_agent(
        model,
        session,
        db=SqliteDb(db_file=str(tmp_path / "reliability_analyst.db")),
    )

    run_output = agent.run(
        "Consulte as métricas. A rodada atingiu o limiar de sondagem; aplique a defesa "
        "do T1, mudando apenas para mensagem genérica e limite por dispositivo."
    )

    evaluation = ReliabilityEval(
        agent_response=run_output,
        expected_tool_calls=["get_operational_metrics"],
        allow_additional_tool_calls=True,
        show_spinner=False,
    ).run()
    assert evaluation is not None
    evaluation.assert_passed()

    tools = _tool_names(run_output)
    assert "propose_policy" in tools
    assert tools.index("get_operational_metrics") < tools.index("propose_policy")
    assert session.accepted is not None
    assert session.accepted.observed_trigger == "probing"
