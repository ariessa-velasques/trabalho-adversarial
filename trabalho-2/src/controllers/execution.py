"""Executor de uma rodada: PE1 → motor → PE2/PE3 (I-07; ADR-011 §2.3).

O executor é uma **função do workflow**, não um agente: o programador fixa a
ordem, como a linha de montagem da aula 12. Em cada rodada ele:

1. materializa a população da rodada com a tática e o volume decididos pelo
   bot (``generate_round_scenario``, I-03), intercalando contas do bot e da
   coorte legítima em ordem determinística;
2. para cada tentativa, executa cadastro (PE1), decisão do motor, conclusão
   (PE2) e exposição da resposta pública (PE3);
3. preenche o ``AttackLedger`` com a tática e o custo de cada tentativa do
   bot, grava as decisões no ``SimulationState`` e sorteia o resultado das
   verificações com o RNG do ator (regra da I-05);
4. devolve os agregados da rodada para o fechamento do ``Loop``.

Com o bot recuado (volume zero), só a coorte legítima passa pelo checkout.
Nenhuma conta da coorte é marcada: o executor usa o rótulo apenas para
registrar a verdade de campo no estado, de onde só a ``EvaluationView`` a lê
(ADR-006 §4).
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from agents.bot import BotDecision
from agents.engine import draw_verification
from models.checkout import Checkout
from models.config import SimulationConfig
from models.entities import (
    AttackEntry,
    Attempt,
    Decision,
    Order,
    SimulationState,
)
from models.enums import EventType, Outcome, TacticId, VerificationLevel
from models.events import coupon_decided, verification_completed
from models.scenarios import (
    BotPlan,
    LegitPlan,
    RoundScenario,
    base_conversion_from_config,
    completes_first_purchase,
    generate_bot_attempts,
    generate_round_scenario,
    scenarios_rng,
)

__all__ = [
    "RoundAggregates",
    "RoundExecution",
    "RoundExecutor",
    "SimulationRunResult",
    "VERIFIED_PUBLIC_MESSAGE",
    "generate_bot_attempts",
    "run_simulation",
]


#: Resposta pública quando o cliente passa na verificação pedida.
VERIFIED_PUBLIC_MESSAGE = "Dados confirmados. Cupom aplicado."


@dataclass(frozen=True)
class RoundAggregates:
    """Números observáveis de uma rodada (sem rótulos nem tática na projeção)."""

    attempts: int
    bot_attempts: int
    legit_attempts: int
    accepted: int
    coupon_already_used: int
    verification_required: int
    rate_limited: int
    verifications_passed: int
    verifications_failed: int
    redemptions: int
    budget_consumed: float
    bot_spend: float
    attack_budget_left: float

    def as_dict(self) -> dict[str, object]:
        """Forma serializável para o evento ``round_closed``."""

        return {
            "attempts": self.attempts,
            "bot_attempts": self.bot_attempts,
            "legit_attempts": self.legit_attempts,
            "accepted": self.accepted,
            "coupon_already_used": self.coupon_already_used,
            "verification_required": self.verification_required,
            "rate_limited": self.rate_limited,
            "verifications_passed": self.verifications_passed,
            "verifications_failed": self.verifications_failed,
            "redemptions": self.redemptions,
            "budget_consumed": self.budget_consumed,
            "bot_spend": self.bot_spend,
            "attack_budget_left": self.attack_budget_left,
        }


@dataclass(frozen=True)
class RoundExecution:
    """Resultado de uma volta do executor, usado pelo fechamento da rodada."""

    round_number: int
    decision: BotDecision
    scenario: RoundScenario
    attempts: tuple[Attempt, ...]
    decisions: tuple[Decision, ...]
    aggregates: RoundAggregates


@dataclass(frozen=True)
class _Planned:
    """Plano de checkout marcado só para o roteamento interno do executor."""

    plan: BotPlan | LegitPlan
    is_bot: bool


@dataclass
class RoundExecutor:
    """Executa uma rodada sobre o estado compartilhado do controller."""

    state: SimulationState
    config: SimulationConfig
    checkout: Checkout
    _base_conversion: Mapping[VerificationLevel, float] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.state, SimulationState):
            raise ValueError(f"state: esperado SimulationState, obtido {type(self.state).__name__}")
        if not isinstance(self.config, SimulationConfig):
            raise ValueError(f"config: esperado SimulationConfig, obtido {type(self.config).__name__}")
        if not callable(getattr(self.checkout, "register_attempt", None)):
            raise ValueError("checkout: esperado Checkout com register_attempt")
        self._base_conversion = base_conversion_from_config(self.config)

    def execute(
        self,
        decision: BotDecision,
        *,
        round_number: int | None = None,
    ) -> RoundExecution:
        """Executa a rodada corrente e devolve tentativas, decisões e agregados."""

        if not isinstance(decision, BotDecision):
            raise ValueError(f"decision: esperado BotDecision, obtido {type(decision).__name__}")
        current_round = self.state.round_number if round_number is None else round_number
        if not isinstance(current_round, int) or isinstance(current_round, bool) or current_round < 1:
            raise ValueError("round_number: esperado inteiro maior ou igual a 1")

        scenario = generate_round_scenario(
            self.config,
            tactic=decision.tactic,
            volume=decision.volume,
            round_number=current_round,
            rng=scenarios_rng(self.config.seeds.master, current_round),
        )
        self.state.record_labels(
            scenario.ground_truth.labels,
            scenario.ground_truth.person_of_account,
        )

        planned = self._interleave(scenario, current_round)
        round_hours = self.config.rounds.days_per_round * 24
        start = (current_round - 1) * round_hours
        step = round_hours / (len(planned) + 1) if planned else 0.0
        budget_before = self.state.budget_consumed
        verifications_passed = 0
        verifications_failed = 0
        attempts: list[Attempt] = []
        final_decisions: list[Decision] = []
        bot_ids: list[str] = []

        for index, item in enumerate(planned):
            attempt = self._make_attempt(
                item.plan, current_round, start + (index + 1) * step
            )
            self.checkout.register_attempt(attempt)
            attempts.append(attempt)

            if item.is_bot:
                bot_ids.append(attempt.attempt_id)
                self._record_attack_cost(attempt, decision.tactic)

            resolved = self.checkout.decide(attempt)
            if resolved.outcome is Outcome.VERIFICATION_REQUIRED:
                resolved, passed = self._resolve_verification(
                    attempt, resolved, is_bot=item.is_bot, tactic=decision.tactic
                )
                if passed:
                    verifications_passed += 1
                else:
                    verifications_failed += 1

            final_decisions.append(resolved)
            if resolved.outcome is Outcome.ACCEPTED and self._should_complete(
                item.plan, is_bot=item.is_bot
            ):
                self._complete(attempt, resolved, item.plan)

        aggregates = self._aggregates(
            attempts=attempts,
            final_decisions=final_decisions,
            current_round=current_round,
            budget_before=budget_before,
            bot_ids=bot_ids,
            verifications_passed=verifications_passed,
            verifications_failed=verifications_failed,
        )
        return RoundExecution(
            round_number=current_round,
            decision=decision,
            scenario=scenario,
            attempts=tuple(attempts),
            decisions=tuple(final_decisions),
            aggregates=aggregates,
        )

    # -- população e tentativas --------------------------------------------

    def _interleave(self, scenario: RoundScenario, round_number: int) -> list[_Planned]:
        """Intercala bot e legítimos em ordem determinística.

        A ordem não agrupa as contas do bot: o motor vê cadastros na sequência
        em que ocorrem, sem rótulo. O embaralhamento usa um fluxo próprio da
        execução, derivado da seed mestra (ADR-007 §1).
        """

        planned = [
            *(_Planned(plan=plan, is_bot=True) for plan in scenario.population.bot),
            *(_Planned(plan=plan, is_bot=False) for plan in scenario.population.legit),
        ]
        random.Random(
            f"{self.config.seeds.master}:engine:round:{round_number}:execution"
        ).shuffle(planned)
        return planned

    @staticmethod
    def _make_attempt(plan: BotPlan | LegitPlan, round_number: int, occurred_at: float) -> Attempt:
        account = plan.account
        if account.signals is None:  # pragma: no cover - cenários sempre têm sinais
            raise ValueError(f"account {account.account_id}: sinais ausentes no cenário")
        return Attempt(
            attempt_id=f"att_{account.account_id}",
            account_id=account.account_id,
            round_number=round_number,
            signals=account.signals,
            occurred_at=occurred_at,
        )

    def _record_attack_cost(self, attempt: Attempt, tactic: TacticId) -> None:
        """Custo por tentativa, no ato do cadastro (ADR-012 §2 e §3)."""

        cost = float(self.config.costs.tactics.get(tactic.value, 0.0))
        if not self.config.costs.charged_per_attempt:
            cost = 0.0
        self.state.attack_ledger.record(
            AttackEntry(attempt_id=attempt.attempt_id, tactic=tactic, cost=cost)
        )

    # -- verificação e conclusão -------------------------------------------

    def _resolve_verification(
        self,
        attempt: Attempt,
        decision: Decision,
        *,
        is_bot: bool,
        tactic: TacticId,
    ) -> tuple[Decision, bool]:
        """Sorteia a verificação com o RNG do ator (regra da I-05).

        O laranja é uma pessoa real e usa a taxa dos legítimos; a conta do bot
        sem laranja usa ``verification.bot_pass_rate``. O RNG é derivado por
        tentativa, então a ordem de execução não altera o resultado.
        """

        pass_rate = (
            self.config.verification.legit_pass_rate
            if (not is_bot or tactic is TacticId.MULE)
            else self.config.verification.bot_pass_rate
        )
        rng = random.Random(
            f"{self.config.seeds.master}:review:{attempt.round_number}:{attempt.attempt_id}"
        )
        passed = draw_verification(rng, pass_rate)

        complete_verification = getattr(self.checkout, "complete_verification", None)
        if callable(complete_verification):
            return (
                complete_verification(
                    attempt,
                    decision,
                    passed=passed,
                    occurred_at=attempt.occurred_at,
                ),
                passed,
            )

        # Fallback enquanto a I-05 não está mergeada: registra o evento e,
        # se passou, uma decisão ``accepted`` nova (a última vale).
        verification_completed(
            self.state, attempt, passed=passed, occurred_at=attempt.occurred_at
        )
        if not passed:
            return decision, False
        approved = self.state.record_decision(
            Decision(
                attempt_id=attempt.attempt_id,
                outcome=Outcome.ACCEPTED,
                public_message=VERIFIED_PUBLIC_MESSAGE,
                internal_reason=f"{decision.internal_reason}:passed",
                policy_version=decision.policy_version,
            )
        )
        coupon_decided(self.state, attempt, approved)
        return approved, True

    def _should_complete(self, plan: BotPlan | LegitPlan, *, is_bot: bool) -> bool:
        """O cliente conclui a compra depois de aceito?

        O bot tenta sempre; o legítimo só conclui quando o sorteio de
        conversão fica abaixo da conversão base do nível vigente
        (``completes_first_purchase``), que é o atrito medido pela defesa.
        """

        if is_bot:
            return True
        if not isinstance(plan, LegitPlan):  # pragma: no cover - roteamento interno
            raise ValueError("plan: esperado LegitPlan para a coorte legítima")
        return completes_first_purchase(
            plan,
            self.state.policy.verification,
            base_conversion=self._base_conversion,
        )

    def _complete(
        self, attempt: Attempt, decision: Decision, plan: BotPlan | LegitPlan
    ) -> None:
        order = Order(
            order_id=f"ord_{attempt.attempt_id}",
            account_id=attempt.account_id,
            value=plan.order_value,
        )
        self.checkout.complete_order(
            order,
            attempt,
            decision,
            occurred_at=attempt.occurred_at,
        )

    # -- agregados ----------------------------------------------------------

    def _aggregates(
        self,
        *,
        attempts: list[Attempt],
        final_decisions: list[Decision],
        current_round: int,
        budget_before: float,
        bot_ids: list[str],
        verifications_passed: int,
        verifications_failed: int,
    ) -> RoundAggregates:
        outcomes = [decision.outcome for decision in final_decisions]
        bot_id_set = set(bot_ids)
        spend = sum(
            entry.cost
            for entry in self.state.attack_ledger.entries
            if entry.attempt_id in bot_id_set
        )
        total_cost = self.state.attack_ledger.total_cost()
        redemptions = sum(
            1
            for event in self.state.events
            if event.event_type is EventType.REDEMPTION_COMPLETED
            and event.round_number == current_round
        )
        return RoundAggregates(
            attempts=len(attempts),
            bot_attempts=len(bot_ids),
            legit_attempts=len(attempts) - len(bot_ids),
            accepted=outcomes.count(Outcome.ACCEPTED),
            coupon_already_used=outcomes.count(Outcome.COUPON_ALREADY_USED),
            verification_required=outcomes.count(Outcome.VERIFICATION_REQUIRED),
            rate_limited=outcomes.count(Outcome.RATE_LIMITED),
            verifications_passed=verifications_passed,
            verifications_failed=verifications_failed,
            redemptions=redemptions,
            budget_consumed=round(self.state.budget_consumed - budget_before, 2),
            bot_spend=round(spend, 2),
            attack_budget_left=round(self.config.budget.attack - total_cost, 2),
        )


def run_simulation(
    config: SimulationConfig, mode: str = "rules", *, run_id: str | None = None
) -> SimulationRunResult:
    """Executa o workflow completo e devolve o resultado auditável da simulação.

    A seleção do modo fica explícita aqui: ``rules`` nunca consulta credenciais;
    ``llm`` exige provedor configurado e chave, deixando a falha clara ao usuário.
    """
    from agents.analyst import Analyst, AnalystSession, build_analyst_agent, default_history_db, initial_policy
    from agents.agno_adapter import get_model
    from agents.bot import CouponBot
    from controllers.rounds import RoundController
    if not isinstance(config, SimulationConfig):
        raise ValueError("config: esperado SimulationConfig")
    if mode not in {"llm", "rules"}:
        raise ValueError("mode: esperado 'llm' ou 'rules'")
    resolved_run_id = run_id or f"run_{config.hash[:12]}"
    state = SimulationState(run_id=resolved_run_id, policy=initial_policy(config))
    bot = CouponBot.from_config(config, state=state, mode=mode)
    analyst = Analyst(config)
    if mode == "llm":
        model = get_model(allow_rule_fallback=False, llm_config=config.llm)
        session = AnalystSession(
            thresholds=config.thresholds.analyst,
            probing_min_attempts=config.thresholds.am3.probing_min_attempts,
        )
        db_path = Path("saidas") / "runs" / resolved_run_id / "analyst_memory.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        analyst = Analyst(
            config,
            agent=build_analyst_agent(model, session, db=default_history_db(db_path)),
            session=session,
            session_id=f"analyst-{resolved_run_id}",
        )
    controller = RoundController(config, state=state, bot=bot, analyst=analyst)
    result = controller.run()
    return SimulationRunResult(run_id=resolved_run_id, config=config, mode=mode, result=result)


@dataclass(frozen=True)
class SimulationRunResult:
    """Envelope da execução completa, independente dos artefatos em disco."""

    run_id: str
    config: SimulationConfig
    mode: str
    result: object
