"""Testes das rodadas conectadas com ``Workflow`` + ``Loop`` (I-07; ADR-011).

Critérios de aceite da issue #25: três rodadas conectadas com fallbacks, sem
rede; o ``Loop`` nunca passa do máximo e só para por estabilidade a partir do
mínimo; o estado da rodada 1 chega à rodada 3; conta que concluiu a primeira
compra continua inelegível; a parada por estabilidade fica no
``round_closed``; a rodada com o bot recuado (volume zero) fecha sem erro; e
não há ``Team`` nem estado global.
"""

from __future__ import annotations

import ast
from pathlib import Path

from agno.workflow import Loop, Workflow

from agents.bot import BotDecision
from agents.analyst import initial_policy
from controllers.rounds import RoundController, StopReason
from models.config import SimulationConfig
from models.entities import Decision
from models.enums import EventType, Outcome, TacticId
from models.observations import OperationalView, PublicView

ROUNDS_SOURCE = Path(__file__).resolve().parents[1] / "src" / "controllers" / "rounds.py"


# ---------------------------------------------------------------------------
# Dublês determinísticos
# ---------------------------------------------------------------------------


class FixedBot:
    """Bot sem adaptação: sempre a mesma tática e o mesmo volume."""

    def __init__(self, decision: BotDecision) -> None:
        self.decision = decision

    def decide(self, view: PublicView) -> BotDecision:
        return self.decision


class FixedAnalyst:
    """Analista sem adaptação: devolve sempre a política inicial."""

    def __init__(self, policy) -> None:
        self.policy = policy

    def decide(self, view: OperationalView):
        return self.policy


class AlternatingBot:
    """Bot que muda de tática a cada rodada, para testar o teto do ``Loop``."""

    def decide(self, view: PublicView) -> BotDecision:
        tactic = TacticId.SMS_CPF if view.round_number % 2 == 1 else TacticId.MULE
        return BotDecision(tactic, 0, f"round_{view.round_number}")


class VerifyingEngine:
    """Motor de teste: pede verificação para toda tentativa (I-05)."""

    def decide(self, attempt, view, policy) -> Decision:
        return Decision(
            attempt_id=attempt.attempt_id,
            outcome=Outcome.VERIFICATION_REQUIRED,
            public_message="Confirme seus dados.",
            internal_reason="forced_verification",
            policy_version=policy.version,
        )


class RecordingBot:
    """Bot que só adapta depois de observar a rodada 1 (prova de persistência)."""

    def __init__(self) -> None:
        self.views: list[PublicView] = []

    def decide(self, view: PublicView) -> BotDecision:
        self.views.append(view)
        saw_round_one = any(own.round_number == 1 for own in view.own_attempts)
        if saw_round_one:
            return BotDecision(TacticId.MULE, 1, "round_one_observed")
        return BotDecision(TacticId.SMS_CPF, 1, "initial")


def _config(write_config, **rounds: int) -> SimulationConfig:
    loaded, _ = write_config(
        overrides={
            "rounds": {
                "count": 3,
                "min": 3,
                "legit_customers": 4,
                **rounds,
            }
        }
    )
    return loaded


# ---------------------------------------------------------------------------
# Três rodadas conectadas e condição de parada
# ---------------------------------------------------------------------------


def test_three_connected_rounds_run_offline_with_fallbacks(config: SimulationConfig) -> None:
    """Os fallbacks rodam 3+ rodadas conectadas sem rede e sem LLM."""

    result = RoundController(config).run()

    assert 3 <= result.rounds <= config.rounds.count
    assert result.stopped_by in {StopReason.STABILITY, StopReason.MAX_ROUNDS}
    assert {event.round_number for event in result.round_events} == set(
        range(1, result.rounds + 1)
    )
    assert len({attempt.round_number for attempt in result.state.attempts}) >= 3


def test_no_change_stops_after_the_minimum(write_config) -> None:
    """Sem mudança em nenhum lado, o ``Loop`` roda 3 e para por estabilidade."""

    config = _config(write_config, count=5, min=3)
    bot = FixedBot(BotDecision(TacticId.SMS_CPF, 1, "fixed"))
    analyst = FixedAnalyst(initial_policy(config))

    result = RoundController(config, bot=bot, analyst=analyst).run()

    assert result.rounds == config.rounds.min == 3
    assert result.stopped_by is StopReason.STABILITY
    last = result.round_events[-1]
    assert last.event_type is EventType.ROUND_CLOSED
    assert last.payload["stable"] is True
    assert last.payload["stop_reason"] == "stability"


def test_loop_never_passes_the_configured_maximum(write_config) -> None:
    """Um lado que muda em toda rodada leva o ``Loop`` ao máximo, nunca além."""

    config = _config(write_config, count=5, min=3)
    analyst = FixedAnalyst(initial_policy(config))

    result = RoundController(config, bot=AlternatingBot(), analyst=analyst).run()

    assert result.rounds == config.rounds.count == 5
    assert result.stopped_by is StopReason.MAX_ROUNDS
    assert result.round_events[-1].payload["stop_reason"] == "max_rounds"


def test_round_one_state_is_visible_in_round_three(write_config) -> None:
    """A decisão da rodada 3 depende de tentativas persistidas da rodada 1."""

    config = _config(write_config)
    bot = RecordingBot()
    analyst = FixedAnalyst(initial_policy(config))

    result = RoundController(config, bot=bot, analyst=analyst).run()

    assert len(bot.views) == result.rounds == 3
    third_view = bot.views[2]
    assert any(own.round_number == 1 for own in third_view.own_attempts)
    assert result.round_events[2].payload["action"]["bot"]["tactic"] == "mule"


# ---------------------------------------------------------------------------
# Elegibilidade permanente e bot recuado
# ---------------------------------------------------------------------------


def test_completed_first_purchase_accounts_stay_ineligible(write_config) -> None:
    """Quem concluiu a primeira compra na rodada 1 continua inelegível ao fim."""

    config = _config(write_config, legit_customers=8)
    bot = FixedBot(BotDecision(TacticId.SMS_CPF, 2, "fixed"))
    analyst = FixedAnalyst(initial_policy(config))

    result = RoundController(config, bot=bot, analyst=analyst).run()

    first_round_redemptions = {
        event.account_id
        for event in result.state.events
        if event.event_type is EventType.REDEMPTION_COMPLETED and event.round_number == 1
    }
    completed = [
        account
        for account in result.state.accounts.values()
        if account.first_purchase_completed
    ]
    assert completed
    assert first_round_redemptions
    for account_id in first_round_redemptions:
        stored = result.state.accounts[account_id]
        assert stored.first_purchase_completed is True
        assert stored.is_eligible is False
    assert all(not account.is_eligible for account in completed)


def test_retreated_bot_round_closes_and_counts_toward_the_minimum(write_config) -> None:
    """Volume zero faz só a coorte legítima passar; a rodada conta para o mínimo."""

    config = _config(write_config)
    bot = FixedBot(BotDecision(TacticId.SMS_CPF, 0, "retreated"))
    analyst = FixedAnalyst(initial_policy(config))

    result = RoundController(config, bot=bot, analyst=analyst).run()

    assert result.rounds == 3
    assert result.state.attack_ledger.entries == []
    assert all(event.payload["action"]["bot"]["volume"] == 0 for event in result.round_events)
    assert all(event.payload["response"]["bot_attempts"] == 0 for event in result.round_events)
    assert all(event.payload["response"]["legit_attempts"] > 0 for event in result.round_events)
    assert sum(event.payload["response"]["attempts"] for event in result.round_events) == len(
        result.state.attempts
    )


def test_executor_draws_verification_with_the_actor_rate(write_config) -> None:
    """A verificação usa a taxa do ator: legítimo passa, conta do bot falha."""

    loaded, _ = write_config(
        overrides={
            "rounds": {"count": 3, "min": 3, "legit_customers": 2},
            "verification": {"legit_pass_rate": 1.0, "bot_pass_rate": 0.0},
        }
    )
    bot = FixedBot(BotDecision(TacticId.SMS_CPF, 1, "fixed"))
    analyst = FixedAnalyst(initial_policy(loaded))

    result = RoundController(
        loaded, bot=bot, analyst=analyst, engine=VerifyingEngine()
    ).run()

    completed = [
        event
        for event in result.state.events
        if event.event_type is EventType.VERIFICATION_COMPLETED
    ]
    assert completed
    bot_ids = {
        event.payload["attempt_id"]
        for event in result.state.events
        if event.event_type is EventType.SIGNUP_COMPLETED
        and event.payload["attempt_id"] in result.state.attack_ledger.attempt_ids()
    }
    assert bot_ids
    by_attempt = {event.payload["attempt_id"]: event.payload["passed"] for event in completed}
    assert all(by_attempt[attempt_id] is False for attempt_id in bot_ids)
    legit_results = [
        passed for attempt_id, passed in by_attempt.items() if attempt_id not in bot_ids
    ]
    assert legit_results and all(passed is True for passed in legit_results)


# ---------------------------------------------------------------------------
# Workflow, não Team; estado por controller
# ---------------------------------------------------------------------------


def test_controller_builds_a_loop_workflow_without_team(write_config) -> None:
    """A ordem é fixa em um ``Workflow`` com ``Loop``; nenhum ``Team`` aparece."""

    config = _config(write_config)
    controller = RoundController(config)

    workflow = controller.build_workflow()
    assert isinstance(workflow, Workflow)
    assert len(workflow.steps) == 1
    loop = workflow.steps[0]
    assert isinstance(loop, Loop)
    assert loop.max_iterations == config.rounds.count
    assert len(loop.steps) == 4

    tree = ast.parse(ROUNDS_SOURCE.read_text(encoding="utf-8"))
    imported = {
        (node.module or "")
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    assert not any(module == "agno.team" or module.startswith("agno.team.") for module in imported)
    assert not any(
        isinstance(node, ast.Name) and node.id == "Team" for node in ast.walk(tree)
    )


def test_each_controller_owns_its_state(write_config) -> None:
    """Não há singleton nem estado global: duas execuções não compartilham estado."""

    config = _config(write_config)
    first = RoundController(config)
    second = RoundController(config)

    assert first.state is not second.state
    first.state.budget_consumed = 20.0
    assert second.state.budget_consumed == 0.0


def test_round_closed_records_the_causal_chain(write_config) -> None:
    """O ``round_closed`` guarda ação, resposta, observação e adaptação."""

    config = _config(write_config)
    bot = FixedBot(BotDecision(TacticId.SMS_CPF, 1, "fixed"))
    analyst = FixedAnalyst(initial_policy(config))

    result = RoundController(config, bot=bot, analyst=analyst).run()
    payload = result.round_events[0].payload

    assert payload["chain"] == ["action", "response", "observation", "adaptation"]
    assert set(payload) >= {"action", "response", "observation", "adaptation", "stable"}
    assert payload["response"]["attempts"] == len(result.state.attempts) // result.rounds
    assert "policy" in payload["adaptation"]


def test_fallback_bot_retreats_by_roi(config: SimulationConfig) -> None:
    """O fallback do bot aplica o gatilho econômico da ADR-012 no cenário real."""

    result = RoundController(config).run()
    volumes = [event.payload["action"]["bot"]["volume"] for event in result.round_events]

    assert volumes[0] > 0
    assert volumes[-1] == 0
    assert result.stopped_by in (StopReason.STABILITY, StopReason.MAX_ROUNDS)


def test_reference_scenario_shows_t1_defense_before_payer_link(config: SimulationConfig) -> None:
    """Cenário de referência (ADR-015): a defesa do T1 vem antes do vínculo por pagador.

    Uma família tem no máximo 4 contas no mesmo pagador, e ``payer_accounts_min``
    fica acima disso: o ``payer_link`` não dispara por causa de família. Assim
    existe uma rodada com a defesa do T1 ligada e o bot com emulador ainda
    aprovado (o ponto do professor), e o ``payer_link`` vem depois dela.
    """

    result = RoundController(config).run()
    triggers = [
        event.payload["observed_trigger"]
        for event in result.state.events
        if event.event_type == EventType.POLICY_CHANGED
    ]
    assert triggers[:2] == ["probing", "accounts_per_payer"]

    rounds = result.round_events
    # A política que vale na rodada N é a que a rodada N - 1 deixou no ``round_closed``.
    t1_only = [
        current
        for previous, current in zip(rounds, rounds[1:])
        if previous.payload["adaptation"]["policy"]["device_limit"]
        and not previous.payload["adaptation"]["policy"]["payer_link"]
    ]
    assert t1_only, "nenhuma rodada com só a defesa do T1 ligada"
    assert all(
        event.payload["action"]["bot"]["tactic"] == "sms_cpf_emulator" for event in t1_only
    )


def test_generate_bot_attempts_respects_volume_and_zero_retreat(config: SimulationConfig) -> None:
    """generate_bot_attempts gera exatamente o volume pedido (0 no recuo)."""

    from models.scenarios import generate_bot_attempts

    active = generate_bot_attempts(config, tactic=TacticId.SMS_CPF, volume=3, round_number=1)
    retreated = generate_bot_attempts(config, tactic=TacticId.SMS_CPF, volume=0, round_number=2)

    assert len(active) == 3
    assert retreated == ()
