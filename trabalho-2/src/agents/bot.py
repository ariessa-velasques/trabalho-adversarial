"""Bot caçador de cupons — decisão de tática e volume por rodada (I-04).

O bot vê apenas a ``PublicView``: as próprias tentativas com a resposta
pública, as próprias linhas de custo, o gasto, as aprovações e o orçamento de
ataque que resta (ADR-006 §1; ADR-011 §4). A decisão é **uma por rodada**, no
início dela, e só muda a tática na rodada seguinte (ADR-011 §3).

``CouponBot`` é o fallback determinístico da suíte offline: aplica as regras
da ADR-011 §7 e da ADR-012 §4 sem LLM nem rede. O modo ``llm`` (ADR-003)
entra por outro objeto que satisfaça ``BotPolicy``; o controller não muda.
O comportamento é intencionalmente conservador — escalar a tática quando a
aceitação cai e recuar para volume zero quando o custo por aprovação passa do
limiar configurado.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Protocol

from agents.tactics import next_tactic, tactic_cost
from models.config import SimulationConfig
from models.enums import Outcome, TacticId
from models.observations import PublicView, OwnAttempt

__all__ = ["BotDecision", "BotPolicy", "CouponBot", "DEFAULT_VOLUME_DIVISOR"]


#: Divisor usado só pelo fallback para derivar um volume inicial da coorte
#: configurada. O volume continua sendo decisão do bot, não parâmetro de
#: negócio de ``models/``.
DEFAULT_VOLUME_DIVISOR = 6


@dataclass(frozen=True)
class BotDecision:
    """Decisão do bot para uma rodada: tática, volume e gatilho observado."""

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


@dataclass
class CouponBot:
    """Fallback determinístico do bot, guiado só pela ``PublicView``.

    A memória da última decisão pertence ao próprio bot — é uma ação dele,
    não estado global nem campo do ``SimulationState``. Com volume zero
    (recuo), o bot permanece recuado nas chamadas seguintes, mesmo que a
    ``PublicView`` não tenha tentativas da rodada anterior para observar.
    """

    config: SimulationConfig
    initial_tactic: TacticId = TacticId.SMS_CPF
    initial_volume: int | None = None
    _last_decision: BotDecision | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.config, SimulationConfig):
            raise ValueError(
                f"config: esperado SimulationConfig, obtido {type(self.config).__name__}"
            )
        if not isinstance(self.initial_tactic, TacticId):
            raise ValueError(f"initial_tactic: esperado TacticId, obtido {self.initial_tactic!r}")
        volume = self.initial_volume
        if volume is None:
            volume = max(1, self.config.rounds.legit_customers // DEFAULT_VOLUME_DIVISOR)
        if not isinstance(volume, int) or isinstance(volume, bool) or volume < 0:
            raise ValueError("initial_volume: esperado inteiro maior ou igual a zero")
        self.initial_volume = volume

    @classmethod
    def from_config(cls, config: SimulationConfig) -> CouponBot:
        """Cria o fallback com tática e volume iniciais derivados da config."""

        if not isinstance(config, SimulationConfig):
            raise ValueError(f"config: esperado SimulationConfig, obtido {type(config).__name__}")
        return cls(config=config)

    def decide(self, view: PublicView) -> BotDecision:
        """Aplica as regras de adaptação sobre a projeção pública."""

        if not isinstance(view, PublicView):
            raise ValueError(f"view: esperado PublicView, obtido {type(view).__name__}")

        if self._last_decision is None:
            return self._remember(
                BotDecision(
                    tactic=self.initial_tactic,
                    volume=self.initial_volume or 0,
                    reason="initial",
                )
            )

        last = self._last_decision
        if last.volume == 0:
            # Recuo é um patamar, não um estado temporário: sem tentativas na
            # rodada anterior, a PublicView não teria como reconstruí-lo.
            return self._remember(BotDecision(last.tactic, 0, "retreated"))

        previous_round = view.round_number - 1
        last_attempts = [own for own in view.own_attempts if own.round_number == previous_round]
        if not last_attempts:
            return self._remember(BotDecision(last.tactic, last.volume, "no_attempts_observed"))

        spend, approvals = self._last_round_numbers(view, last_attempts)
        cost_per_approved = (
            math.inf if approvals == 0 and spend > 0 else (spend / approvals if approvals else 0.0)
        )
        retreat_limit = self.config.thresholds.bot.retreat_cost_per_approved * (
            1 - self.config.thresholds.bot.safety_margin
        )
        if cost_per_approved >= retreat_limit:
            return self._remember(BotDecision(last.tactic, 0, "retreat_cost_per_approved"))

        approval_rate = approvals / len(last_attempts)
        if approval_rate < 0.50:
            tactic = next_tactic(last.tactic)
            reason = "approval_rate_below_50pct"
        else:
            tactic = last.tactic
            reason = "maintain"

        cost = tactic_cost(self.config, tactic)
        volume = last.volume
        if cost > 0:
            affordable = int(view.attack_budget_left // cost)
            if affordable < volume:
                volume = max(0, affordable)
                reason = "attack_budget_capped" if volume else "attack_budget_exhausted"

        return self._remember(BotDecision(tactic=tactic, volume=volume, reason=reason))

    @staticmethod
    def _last_round_numbers(
        view: PublicView, attempts: list[OwnAttempt]
    ) -> tuple[float, int]:
        """Gasto e aprovações só da rodada anterior (ROI observável)."""

        last_ids = {attempt.attempt_id for attempt in attempts}
        spend = sum(
            entry.cost for entry in view.own_ledger if entry.attempt_id in last_ids
        )
        approvals = sum(1 for attempt in attempts if attempt.outcome is Outcome.ACCEPTED)
        return round(spend, 2), approvals

    def _remember(self, decision: BotDecision) -> BotDecision:
        self._last_decision = decision
        return decision
