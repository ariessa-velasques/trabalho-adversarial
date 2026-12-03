"""Catálogo fechado de táticas do bot (I-03; ADR-003; ADR-012).

A tática é uma decisão **por rodada** do bot (ADR-011 §3). Este módulo só
conhece a ordem de escalada e o custo configurado por tentativa; os sinais
concretos continuam em ``models/scenarios.py`` e a escolha da tática fica em
``agents/bot.py``. Nenhum identificador de tática vaza para o motor: o vínculo
tentativa → tática vive no ``AttackLedger`` (ADR-006; ADR-012 §6).
"""

from __future__ import annotations

import math

from models.config import SimulationConfig
from models.enums import TacticId

__all__ = ["TACTIC_ESCALATION", "next_tactic", "tactic_cost"]


#: Ordem de escalada do bot no recorte AM2 → AM3. Uma tática fora da lista
#: (quando o catálogo crescer) continua sendo tratada como patamar final.
TACTIC_ESCALATION: tuple[TacticId, ...] = (
    TacticId.SMS_CPF,
    TacticId.SMS_CPF_EMULATOR,
    TacticId.MULE,
)


def tactic_cost(config: SimulationConfig, tactic: TacticId) -> float:
    """Custo configurado de uma tentativa da tática (ADR-012 §3).

    O custo é cobrado por tentativa, independentemente de aprovação
    (ADR-012 §2), e vem de ``costs.tactics`` — nunca de constante no código.
    """

    if not isinstance(config, SimulationConfig):
        raise ValueError(f"config: esperado SimulationConfig, obtido {type(config).__name__}")
    if not isinstance(tactic, TacticId):
        raise ValueError(f"tactic: esperado TacticId, obtido {tactic!r}")
    try:
        cost = config.costs.tactics[tactic.value]
    except KeyError as exc:  # pragma: no cover - a config valida o catálogo
        raise ValueError(f"tactic: sem custo configurado para {tactic.value!r}") from exc
    if not math.isfinite(cost) or cost < 0:
        raise ValueError("costs.tactics: esperado custo finito não negativo")
    return cost


def next_tactic(tactic: TacticId) -> TacticId:
    """Próxima tática da escalada AM2 → AM3 (patamar final fica igual)."""

    if not isinstance(tactic, TacticId):
        raise ValueError(f"tactic: esperado TacticId, obtido {tactic!r}")
    try:
        index = TACTIC_ESCALATION.index(tactic)
    except ValueError:
        return tactic
    return TACTIC_ESCALATION[min(index + 1, len(TACTIC_ESCALATION) - 1)]
