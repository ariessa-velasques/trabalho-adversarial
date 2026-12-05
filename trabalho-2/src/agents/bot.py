from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path
from typing import Any, Protocol

from agno.agent import Agent
from agno.db.sqlite import SqliteDb
from agno.guardrails import PIIDetectionGuardrail

from agents.agno_adapter import RuleBasedFallbackModel, get_model
from agents.guardrails import enforce_bot_decision
from agents.tactics import (
    BotDecisionPayload,
    LastRoundSummary,
    TacticSpec,
    build_catalog,
    build_last_round_summary_from_public_view,
    choose_fallback_decision,
    summarize_public_view_for_tool,
)
from models.config import SimulationConfig
from models.entities import Event, SimulationState
from models.enums import TacticId
from models.events import tactic_chosen
from models.observations import PublicView, build_public_view

__all__ = [
    "BotDecision",
    "BotPolicy",
    "CouponBot",
    "DEFAULT_VOLUME_DIVISOR",
    "build_bot_agent",
    "decide_bot_round",
]


#: Divisor do fallback para derivar o volume inicial da coorte configurada.
DEFAULT_VOLUME_DIVISOR = 6


@dataclass(frozen=True)
class BotDecision:
    """Decisão do bot para uma rodada: tática, volume e gatilho observado.

    Forma consumida pelo controller/executor; o agente Agno devolve
    ``BotDecisionPayload`` (com ``rationale``/``observation_used``) e o
    ``CouponBot`` converte para esta decisão.
    """

    tactic: TacticId
    volume: int
    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.tactic, TacticId):
            raise ValueError(f"tactic: esperado TacticId, obtido {self.tactic!r}")
        if not isinstance(self.volume, int) or isinstance(self.volume, bool) or self.volume < 0:
            raise ValueError("volume: esperado inteiro maior ou igual a zero")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason: esperado texto não vazio")


class BotPolicy(Protocol):
    """Porta do bot: recebe a ``PublicView`` e devolve a decisão da rodada."""

    def decide(self, view: PublicView) -> BotDecision:
        """Escolhe a tática e o volume da rodada corrente."""
        ...


def _serialize_public_view(public_view: Any) -> dict[str, Any]:
    if public_view is None:
        return {}
    if isinstance(public_view, dict):
        return dict(public_view)
    if is_dataclass(public_view) and not isinstance(public_view, type):
        return asdict(public_view)
    if hasattr(public_view, "model_dump"):
        return public_view.model_dump()
    if hasattr(public_view, "__dict__"):
        return {k: v for k, v in vars(public_view).items() if not k.startswith("_")}
    return {"value": public_view}


def _resolve_bot_db_file(*, run_id: str, db_file: str | None) -> str:
    if db_file:
        return db_file
    safe_run_id = run_id.strip() or "default"
    path = Path("saidas") / "runs" / safe_run_id / "bot_memory.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def build_bot_agent(
    *,
    public_view_provider: Callable[[], Any],
    catalog: Sequence[TacticSpec],
    attack_budget_remaining: float,
    max_cost_per_approval: float,
    coupon_discount: float,
    run_id: str = "default",
    round_number: int = 1,
    db_file: str | None = None,
    session_id: str = "session-default",
    tool_call_limit: int = 6,
    llm_config: Any = None,
    simulation_state: SimulationState | None = None,
    on_event: Callable[[Event], None] | None = None,
    on_tactic_chosen: Callable[[Event], None] | None = None,
    on_guardrail_blocked: Callable[[Event], None] | None = None,
    model: Any | None = None,
) -> tuple[Agent, dict[str, BotDecisionPayload]]:
    resolved_model = (
        model
        if model is not None
        else get_model(allow_rule_fallback=True, llm_config=llm_config)
    )
    catalog_map = {spec.tactic_id: spec for spec in catalog}
    state: dict[str, BotDecisionPayload] = {}
    resolved_db_file = _resolve_bot_db_file(run_id=run_id, db_file=db_file)
    effective_run_id = (
        simulation_state.run_id if simulation_state is not None else run_id
    )
    effective_round = (
        simulation_state.current_round
        if simulation_state is not None and round_number == 1
        else round_number
    )

    def _dispatch_event(event: Event, *, is_guardrail: bool) -> None:
        if on_event:
            on_event(event)
        if is_guardrail and on_guardrail_blocked:
            on_guardrail_blocked(event)
        elif not is_guardrail and on_tactic_chosen:
            on_tactic_chosen(event)

    def get_round_result() -> dict[str, Any]:
        """Retorna a PublicView com resumo da última rodada e custo por aprovada calculado."""
        raw_view = public_view_provider()
        summary_data = summarize_public_view_for_tool(
            raw_view,
            round_number=effective_round - 1 if effective_round > 1 else None,
            max_cost_per_approval=max_cost_per_approval,
            coupon_discount=coupon_discount,
        )
        serialized = _serialize_public_view(raw_view)
        return {
            **serialized,
            **summary_data,
            "public_view": serialized,
        }

    def record_decision(
        tactic: str,
        volume: int,
        rationale: str,
        observation_used: str,
    ) -> dict[str, Any]:
        """Registra a decisão estruturada do bot após validar catálogo e orçamento."""
        spec = catalog_map.get(tactic)
        unit_cost = float(spec.unit_cost) if spec is not None else 0.0

        def _handle_guardrail_block(event: Event) -> None:
            _dispatch_event(event, is_guardrail=True)

        enforce_bot_decision(
            tactic=tactic,
            volume=volume,
            unit_cost=unit_cost,
            allowed_tactics=catalog_map.keys(),
            attack_budget_remaining=attack_budget_remaining,
            run_id=effective_run_id,
            round_number=effective_round,
            simulation_state=simulation_state,
            on_block=_handle_guardrail_block,
        )

        payload = BotDecisionPayload(
            tactic=tactic,
            volume=volume,
            rationale=rationale,
            observation_used=observation_used,
        )
        state["last_decision"] = payload

        if simulation_state is not None:
            event = tactic_chosen(
                simulation_state,
                tactic=tactic,
                volume=volume,
                observation_used=observation_used,
                rationale=rationale,
                round_number=effective_round,
            )
            _dispatch_event(event, is_guardrail=False)

        return {
            "status": "recorded",
            "tactic": tactic,
            "volume": volume,
            "observation_used": observation_used,
        }

    catalog_desc = ", ".join(
        f"{spec.tactic_id} (custo={float(spec.unit_cost):.2f})" for spec in catalog
    )
    instructions = [
        f"Você é o agente bot caçador de cupons na simulação do cupom BEMVINDO (desconto de R$ {coupon_discount:.2f}).",
        f"Seu objetivo econômico é maximizar lucro = R$ {coupon_discount:.2f} * resgates - gasto.",
        f"Catálogo disponível: {catalog_desc}.",
        f"Orçamento restante de ataque nesta rodada: R$ {attack_budget_remaining:.2f}.",
        f"Limiar máximo de custo por aprovação (apenas última rodada): R$ {max_cost_per_approval:.2f}.",
        "Na rodada 2 em diante, chame get_round_result() antes de record_decision() e cite na observation_used algo da rodada anterior.",
        "Se a tática atual não compensar, troque de tática antes de recuar; só use volume=0 se nenhuma alternativa compensar.",
        "Não use nem tente adivinhar regras internas do motor antifraude.",
    ]

    cpf_guardrail = PIIDetectionGuardrail(custom_patterns={"cpf": r"\d{3}\.\d{3}\.\d{3}-\d{2}"})
    db = SqliteDb(db_file=resolved_db_file)
    agent_model = None if isinstance(resolved_model, RuleBasedFallbackModel) else resolved_model

    agent = Agent(
        model=agent_model,
        instructions=instructions,
        tools=[get_round_result, record_decision],
        db=db,
        add_history_to_context=True,
        user_id="bot",
        session_id=session_id,
        tool_call_limit=tool_call_limit,
        pre_hooks=[cpf_guardrail],
    )
    agent.model = resolved_model
    return agent, state


def decide_bot_round(
    *,
    agent: Agent,
    state: dict[str, BotDecisionPayload],
    round_number: int,
    catalog: Sequence[TacticSpec],
    used_tactics: Iterable[str],
    last_round: LastRoundSummary | None,
    max_cost_per_approval: float,
    attack_budget_remaining: float,
    coupon_discount: float,
    max_volume: int,
    simulation_state: SimulationState | None = None,
    on_tactic_chosen: Callable[[Event], None] | None = None,
    prompt_message: str | None = None,
) -> BotDecisionPayload:
    if isinstance(agent.model, RuleBasedFallbackModel):
        decision = choose_fallback_decision(
            round_number=round_number,
            catalog=catalog,
            used_tactics=used_tactics,
            last_round=last_round,
            max_cost_per_approval=max_cost_per_approval,
            attack_budget_remaining=attack_budget_remaining,
            coupon_value=coupon_discount,
            max_volume=max_volume,
        )
        state["last_decision"] = decision
        if simulation_state is not None:
            event = tactic_chosen(
                simulation_state,
                tactic=decision.tactic,
                volume=decision.volume,
                observation_used=decision.observation_used,
                rationale=decision.rationale,
                round_number=round_number,
            )
            if on_tactic_chosen:
                on_tactic_chosen(event)
        return decision

    msg = prompt_message or (
        f"Rodada {round_number}: chame get_round_result() e depois record_decision() "
        "com tactic, volume, rationale e observation_used."
    )
    agent.run(msg, user_id="bot")
    if "last_decision" not in state:
        raise RuntimeError("O agente não chamou record_decision() na rodada.")
    return state["last_decision"]

# ---------------------------------------------------------------------------
# Adaptador do controller: Agno + fallback com o estado da execução
# ---------------------------------------------------------------------------


@dataclass
class CouponBot:
    """Bot padrão do controller: ``Agent`` do Agno com fallback determinístico.

    O agente é montado sob demanda, uma vez por execução, e reaproveitado
    entre as rodadas (memória/histórico). ``decide`` passa o
    ``SimulationState`` para ``decide_bot_round``, de modo que o
    ``tactic_chosen`` entre no log de eventos. O recuo (volume zero) é um
    patamar: a próxima rodada também recua, mesmo sem tentativas anteriores
    na ``PublicView``.
    """

    config: SimulationConfig
    state: SimulationState
    initial_volume: int | None = None
    mode: str = "rules"
    _catalog: tuple[TacticSpec, ...] = field(init=False, repr=False)
    _agent: Any | None = field(default=None, init=False, repr=False)
    _agent_state: dict[str, BotDecisionPayload] = field(default_factory=dict, init=False, repr=False)
    _last_decision: BotDecision | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.config, SimulationConfig):
            raise ValueError(
                f"config: esperado SimulationConfig, obtido {type(self.config).__name__}"
            )
        if not isinstance(self.state, SimulationState):
            raise ValueError(
                f"state: esperado SimulationState, obtido {type(self.state).__name__}"
            )
        if self.mode not in {"llm", "rules"}:
            raise ValueError("mode: esperado 'llm' ou 'rules'")
        self._catalog = build_catalog(self.config)
        if self.initial_volume is None:
            self.initial_volume = max(
                1, self.config.rounds.legit_customers // DEFAULT_VOLUME_DIVISOR
            )

    @classmethod
    def from_config(
        cls, config: SimulationConfig, *, state: SimulationState, mode: str = "rules"
    ) -> CouponBot:
        """Cria o bot padrão amarrado ao estado da execução."""

        return cls(config=config, state=state, mode=mode)

    # -- porta do controller ------------------------------------------------

    def decide(self, view: PublicView) -> BotDecision:
        """Decide a rodada; o recuo é mantido como patamar."""

        if not isinstance(view, PublicView):
            raise ValueError(f"view: esperado PublicView, obtido {type(view).__name__}")

        if self._last_decision is not None and self._last_decision.volume == 0:
            decision = BotDecision(self._last_decision.tactic, 0, "retreated")
            tactic_chosen(
                self.state,
                tactic=decision.tactic,
                volume=0,
                observation_used="Recuo anterior mantido; nenhuma tática compensa o custo.",
                rationale=decision.reason,
                round_number=view.round_number,
            )
            self._last_decision = decision
            return decision

        self._ensure_agent()
        last_round = (
            build_last_round_summary_from_public_view(
                view, round_number=view.round_number - 1
            )
            if view.round_number > 1
            else None
        )
        payload = decide_bot_round(
            agent=self._agent,
            state=self._agent_state,
            round_number=view.round_number,
            catalog=self._catalog,
            used_tactics=[entry.tactic.value for entry in self.state.attack_ledger.entries],
            last_round=last_round,
            max_cost_per_approval=self._max_cost_per_approval(),
            attack_budget_remaining=self._attack_budget_remaining(),
            coupon_discount=self.config.coupon.discount,
            max_volume=self._max_volume(),
            simulation_state=self.state,
        )
        decision = BotDecision(
            tactic=TacticId(payload.tactic),
            volume=payload.volume,
            reason=payload.rationale,
        )
        self._last_decision = decision
        return decision

    # -- montagem e limites -------------------------------------------------

    def _ensure_agent(self) -> None:
        if self._agent is not None:
            return
        model = (
            RuleBasedFallbackModel()
            if self.mode == "rules"
            else get_model(allow_rule_fallback=False, llm_config=self.config.llm)
        )
        self._agent, self._agent_state = build_bot_agent(
            public_view_provider=lambda: build_public_view(
                self.state, attack_budget=self.config.budget.attack
            ),
            catalog=self._catalog,
            attack_budget_remaining=self._attack_budget_remaining(),
            max_cost_per_approval=self._max_cost_per_approval(),
            coupon_discount=self.config.coupon.discount,
            run_id=self.state.run_id,
            session_id=f"bot-{self.state.run_id}",
            simulation_state=self.state,
            model=model,
        )

    def _attack_budget_remaining(self) -> float:
        return max(0.0, self.config.budget.attack - self.state.attack_ledger.total_cost())

    def _max_cost_per_approval(self) -> float:
        bot = self.config.thresholds.bot
        return bot.retreat_cost_per_approved * (1 - bot.safety_margin)

    def _max_volume(self) -> int:
        return max(1, int(self.initial_volume or 1))
