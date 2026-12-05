"""Analista antifraude — escolha da política da próxima rodada (I-06).

O analista vê a ``OperationalView``: sinais, histórico, janelas de limite,
decisões e agregados, sem rótulos, tática ou custo do bot (ADR-006 §2;
ADR-011 §5). Ele devolve uma ``Policy`` imutável e versionada para a rodada
seguinte; o controller grava o gatilho da mudança no evento ``round_closed``
(ADR-011 §7).

``RuleAnalyst`` é o fallback determinístico: liga os controles do redesenho
quando observa repetição de sinais ou verificação pedida, e sobe de B1 para B2
quando o volume de cadastros passa do dobro da coorte legítima. Nenhum LLM é
chamado na suíte padrão.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Protocol

from models.config import SimulationConfig
from models.entities import Policy
from models.enums import MessageMode, VerificationLevel
from models.observations import OperationalView

__all__ = ["AnalystPolicy", "RuleAnalyst", "initial_policy"]


def initial_policy(config: SimulationConfig) -> Policy:
    """Política da rodada 1, derivada dos modos configurados (ADR-005 §3).

    ``defense = b1|b2`` fixa o nível de verificação; ``redesign`` usa B2 e
    liga os controles da AM3 que estiverem habilitados em ``modes``. A versão
    inicial é sempre ``pol_v1``.
    """

    if not isinstance(config, SimulationConfig):
        raise ValueError(f"config: esperado SimulationConfig, obtido {type(config).__name__}")
    defense = config.modes.defense
    verification = (
        VerificationLevel.B1 if defense == "b1" else VerificationLevel.B2
    )
    return Policy(
        version="pol_v1",
        verification=verification,
        message_mode=(
            MessageMode.GENERIC if config.modes.generic_message else MessageMode.DETAILED
        ),
        device_limit=config.modes.attempt_limit_on,
        payer_link=defense == "redesign",
        payer_verification=False,
    )


class AnalystPolicy(Protocol):
    """Porta do analista: recebe a ``OperationalView`` e devolve a política."""

    def decide(self, view: OperationalView) -> Policy:
        """Escolhe a política que vale a partir da rodada seguinte."""
        ...


@dataclass(frozen=True)
class RuleAnalyst:
    """Fallback determinístico do analista (I-06)."""

    config: SimulationConfig

    def __post_init__(self) -> None:
        if not isinstance(self.config, SimulationConfig):
            raise ValueError(
                f"config: esperado SimulationConfig, obtido {type(self.config).__name__}"
            )

    @classmethod
    def from_config(cls, config: SimulationConfig) -> RuleAnalyst:
        return cls(config=config)

    def decide(self, view: OperationalView) -> Policy:
        """Aplica os gatilhos observáveis e versiona a política resultante."""

        if not isinstance(view, OperationalView):
            raise ValueError(
                f"view: esperado OperationalView, obtido {type(view).__name__}"
            )

        policy = view.policy
        changes: dict[str, object] = {}

        repeated_signal = any(
            len(accounts) > 1
            for by_value in view.seen_signals.values()
            for accounts in by_value.values()
        )
        if repeated_signal:
            if not policy.payer_link:
                changes["payer_link"] = True
            if not policy.device_limit:
                changes["device_limit"] = True

        if (
            view.aggregates.verifications_requested > 0
            and policy.message_mode is not MessageMode.GENERIC
        ):
            changes["message_mode"] = MessageMode.GENERIC

        if (
            policy.verification is VerificationLevel.B1
            and view.aggregates.attempts > 2 * self.config.rounds.legit_customers
        ):
            changes["verification"] = VerificationLevel.B2

        if not changes:
            return policy

        return replace(policy, version=f"pol_v{view.round_number + 1}", **changes)
