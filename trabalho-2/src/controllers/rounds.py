"""Protocolo das rodadas adversariais com um ``Workflow`` do Agno (I-07).

A ordem da rodada é fixa em código — **workflow**, não time (aula 12): um
líder LLM de um ``Team`` escolheria o caminho e enxergaria os dois lados, o
que violaria a separação de informação (ADR-006) e tornaria o protocolo não
determinístico. O ``Loop`` tem quatro passos, sempre na mesma ordem:

1. ``PublicView`` → **bot** decide tática e volume;
2. **executor** roda PE1 → motor → PE2/PE3 para as contas do bot e para a
   coorte legítima, preenche o ``AttackLedger`` e sorteia a verificação;
3. ``OperationalView`` → **analista** decide a política da próxima rodada;
4. **fechamento**: evento ``round_closed`` com a cadeia ação → resposta →
   observação → adaptação.

``max_iterations = rounds.count`` (máximo de 5). O ``end_condition`` do Agno
3.1.7 recebe só as saídas dos passos (``List[StepOutput]``), então ele consulta
o ``SimulationState``: o ``Loop`` só para por estabilidade a partir de
``rounds.min = 3`` e nunca passa do máximo. O estado é uma instância do
controller, sem singleton nem estado global (ADR-005 §2).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from agno.workflow import Loop, StepInput, StepOutput, Workflow

from agents.analyst import Analyst, PolicyDecision, commit_decision, initial_policy
from agents.bot import BotDecision, BotPolicy, CouponBot
from agents.engine import RuleEngine
from controllers.execution import RoundExecution, RoundExecutor
from models.checkout import Checkout
from models.config import SimulationConfig
from models.entities import Event, Policy, SimulationState
from models.enums import EventType
from models.events import round_closed
from models.observations import build_operational_view, build_public_view
from models.scenarios import GroundTruth

__all__ = ["RoundController", "RoundRunResult", "StopReason"]


#: Estágios da cadeia causal registrada no fechamento da rodada.
CHAIN_STAGES: tuple[str, ...] = ("action", "response", "observation", "adaptation")


class StopReason(StrEnum):
    """Por que o ``Loop`` encerrou."""

    STABILITY = "stability"
    MAX_ROUNDS = "max_rounds"
    INCOMPLETE = "incomplete"


@dataclass(frozen=True)
class RoundRunResult:
    """Resultado de uma execução completa do workflow."""

    run_id: str
    state: SimulationState
    rounds: int
    stopped_by: StopReason
    round_events: tuple[Event, ...]
    ground_truths: tuple[GroundTruth, ...]


class RoundController:
    """Dono do ``SimulationState`` e do ``Workflow`` de rodadas conectadas.

    As dependências são injetáveis para os testes e para a migração das
    issues I-04 (bot), I-05 (motor) e I-06 (analista): o controller só exige
    as portas ``BotPolicy``, ``Analyst``/``PolicyDecision`` e
    ``DecisionEngine``. O fallback determinístico é usado quando nada é
    injetado.
    """

    def __init__(
        self,
        config: SimulationConfig,
        *,
        state: SimulationState | None = None,
        bot: BotPolicy | None = None,
        analyst: AnalystPolicy | None = None,
        engine: object | None = None,
        checkout: Checkout | None = None,
        run_id: str | None = None,
    ) -> None:
        if not isinstance(config, SimulationConfig):
            raise ValueError(f"config: esperado SimulationConfig, obtido {type(config).__name__}")
        self.config = config

        if state is None:
            self.state = SimulationState(
                run_id=run_id or f"run_{config.hash[:12]}",
                policy=initial_policy(config),
            )
        else:
            if not isinstance(state, SimulationState):
                raise ValueError(
                    f"state: esperado SimulationState, obtido {type(state).__name__}"
                )
            if run_id is not None and state.run_id != run_id:
                raise ValueError(
                    f"run_id: diverge do estado (esperado {state.run_id!r}; obtido {run_id!r})"
                )
            self.state = state

        self.bot: BotPolicy = bot or CouponBot.from_config(config, state=self.state)
        self.analyst: object = analyst or Analyst(config)
        self._require_decision_port(self.bot, "bot")
        self._require_decision_port(self.analyst, "analyst")

        if checkout is None:
            decision_engine = engine or RuleEngine.from_config(config)
            if not callable(getattr(decision_engine, "decide", None)):
                raise ValueError("engine: esperado motor com decide(attempt, view, policy)")
            self.checkout = Checkout(self.state, config, decision_engine)  # type: ignore[arg-type]
        else:
            if not isinstance(checkout, Checkout):
                raise ValueError(f"checkout: esperado Checkout, obtido {type(checkout).__name__}")
            if checkout.state is not self.state:
                raise ValueError("checkout: deve operar sobre o mesmo SimulationState do controller")
            self.checkout = checkout

        self.executor = RoundExecutor(self.state, config, self.checkout)
        self._round_bot_decision: BotDecision | None = None
        self._round_execution: RoundExecution | None = None
        self._policy_in: Policy | None = None
        self._previous_bot_decision: BotDecision | None = None
        self._ground_truths: list[GroundTruth] = []
        self._round_closed_events: list[Event] = []
        self._stop_reason = StopReason.INCOMPLETE

    # -- API pública --------------------------------------------------------

    def build_workflow(self) -> Workflow:
        """Monta o ``Workflow`` com um único ``Loop`` de quatro passos."""

        loop = Loop(
            name="adversarial_round",
            description=(
                "PublicView → bot → executor → OperationalView → analista → "
                "round_closed"
            ),
            steps=[
                self._bot_step,
                self._execute_step,
                self._analyst_step,
                self._close_step,
            ],
            max_iterations=self.config.rounds.count,
            end_condition=self._should_end,
        )
        return Workflow(
            name="pedeja_adversarial_rounds",
            description="Rodadas conectadas do resgate do cupom BEMVINDO",
            steps=[loop],
            telemetry=False,
        )

    def run(self) -> RoundRunResult:
        """Executa o workflow e devolve o resultado auditável da execução."""

        workflow = self.build_workflow()
        workflow.run()
        if not self._round_closed_events:
            raise RuntimeError(
                "workflow: nenhuma rodada foi fechada; verifique as saídas dos passos"
            )
        return RoundRunResult(
            run_id=self.state.run_id,
            state=self.state,
            rounds=len(self._round_closed_events),
            stopped_by=self._stop_reason,
            round_events=tuple(self._round_closed_events),
            ground_truths=tuple(self._ground_truths),
        )

    # -- passos do Workflow -------------------------------------------------

    def _bot_step(self, step_input: StepInput) -> StepOutput:
        """Passo 1: o bot decide tática e volume a partir da projeção pública."""

        view = build_public_view(
            self.state, attack_budget=self.config.budget.attack
        )
        decision = self.bot.decide(view)
        if not isinstance(decision, BotDecision):
            raise ValueError(
                f"bot: esperado BotDecision, obtido {type(decision).__name__}"
            )
        self._round_bot_decision = decision
        return StepOutput(
            step_name="bot_decision",
            content={
                "round_number": self.state.round_number,
                "tactic": decision.tactic.value,
                "volume": decision.volume,
                "reason": decision.reason,
            },
        )

    def _execute_step(self, step_input: StepInput) -> StepOutput:
        """Passo 2: o executor aplica a tática e executa o checkout da rodada."""

        decision = self._round_bot_decision
        if decision is None:
            raise RuntimeError("executor: decisão do bot ausente no passo anterior")
        execution = self.executor.execute(decision, round_number=self.state.round_number)
        self._round_execution = execution
        self._ground_truths.append(execution.scenario.ground_truth)
        return StepOutput(
            step_name="execute_round",
            content={
                "round_number": execution.round_number,
                **execution.aggregates.as_dict(),
            },
        )

    def _analyst_step(self, step_input: StepInput) -> StepOutput:
        """Passo 3: o analista decide a política da rodada seguinte."""

        self._policy_in = self.state.policy
        view = build_operational_view(self.state)
        result = self.analyst.decide(view)
        if isinstance(result, PolicyDecision):
            policy = commit_decision(self.state, result)
        elif isinstance(result, Policy):
            self.state.policy = result
            policy = result
        else:
            raise ValueError(
                "analyst: esperado PolicyDecision ou Policy, "
                f"obtido {type(result).__name__}"
            )
        return StepOutput(
            step_name="analyst_decision",
            content={
                "round_number": self.state.round_number,
                "policy_in": self._policy_in.version,
                "policy_out": policy.version,
            },
        )

    def _close_step(self, step_input: StepInput) -> StepOutput:
        """Passo 4: fecha a rodada e registra a cadeia causal no ``round_closed``."""

        execution = self._round_execution
        decision = self._round_bot_decision
        if execution is None or decision is None:
            raise RuntimeError("fechamento: rodada sem execução ou sem decisão do bot")

        policy_in = self._policy_in or self.state.policy
        round_number = execution.round_number
        previous_bot = self._previous_bot_decision
        bot_changed = previous_bot is not None and (
            decision.tactic != previous_bot.tactic
            or decision.volume != previous_bot.volume
        )
        policy_changed = policy_in != self.state.policy
        stable = not bot_changed and not policy_changed

        if round_number >= self.config.rounds.count:
            stop_reason: StopReason | None = StopReason.MAX_ROUNDS
        elif round_number >= self.config.rounds.min and stable:
            stop_reason = StopReason.STABILITY
        else:
            stop_reason = None

        aggregates = execution.aggregates
        payload = {
            "round_number": round_number,
            "chain": list(CHAIN_STAGES),
            "action": {
                "bot": {
                    "tactic": decision.tactic.value,
                    "volume": decision.volume,
                    "reason": decision.reason,
                }
            },
            "response": aggregates.as_dict(),
            "observation": {
                "policy_version": policy_in.version,
                "verification": policy_in.verification.value,
                "message_mode": policy_in.message_mode.value,
                "bot_attempts": aggregates.bot_attempts,
                "bot_spend": aggregates.bot_spend,
                "attack_budget_left": aggregates.attack_budget_left,
            },
            "adaptation": {
                "bot_changed": bot_changed,
                "policy_changed": policy_changed,
                "bot_reason": decision.reason,
                "policy": {
                    "version": self.state.policy.version,
                    "verification": self.state.policy.verification.value,
                    "message_mode": self.state.policy.message_mode.value,
                    "device_limit": self.state.policy.device_limit,
                    "payer_link": self.state.policy.payer_link,
                    "payer_verification": self.state.policy.payer_verification,
                },
            },
            "stable": stable,
            "stop_reason": stop_reason.value if stop_reason else "continue",
        }
        event = round_closed(
            self.state,
            round_number=round_number,
            occurred_at=round_number * self.config.rounds.days_per_round * 24,
            payload=payload,
        )
        self._round_closed_events.append(event)
        self._previous_bot_decision = decision

        if stop_reason is None:
            self.state.round_number = round_number + 1
        else:
            self._stop_reason = stop_reason

        return StepOutput(
            step_name="round_closed",
            content={
                "round_number": round_number,
                "stable": stable,
                "stop_reason": stop_reason.value if stop_reason else "continue",
            },
        )

    # -- condição de parada do Loop ----------------------------------------

    def _should_end(self, iteration_results: list[StepOutput]) -> bool:
        """Para por estabilidade a partir de ``rounds.min`` ou no máximo.

        O Agno 3.1.7 entrega apenas as saídas dos passos; a rodada corrente é
        lida do ``SimulationState``, que persiste entre as iterações.
        """

        if not self.state.events:
            return False
        last = self.state.events[-1]
        if last.event_type is not EventType.ROUND_CLOSED:
            return False
        if last.round_number < self.config.rounds.min:
            return False
        return bool(last.payload.get("stable", False)) or (
            last.round_number >= self.config.rounds.count
        )

    # -- validação de portas ------------------------------------------------

    @staticmethod
    def _require_decision_port(port: object, name: str) -> None:
        if not callable(getattr(port, "decide", None)):
            raise ValueError(f"{name}: esperado objeto com decide(view)")
