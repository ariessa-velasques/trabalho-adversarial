from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from models.config import SimulationConfig
from models.enums import Outcome, TacticId

__all__ = [
    "DEFAULT_AVOIDS_SIGNALS",
    "BotDecisionPayload",
    "LastRoundSummary",
    "TacticSpec",
    "build_catalog",
    "build_last_round_summary_from_public_view",
    "choose_fallback_decision",
    "compute_last_round_cost_per_approval",
    "is_tactic_profitable",
    "summarize_public_view_for_tool",
]


#: Sinais que cada tática contorna, na ordem do catálogo (ADR-012 §4). O
#: emulador troca o aparelho e evita a verificação; o laranja também troca
#: endereço e pagador. A comparação com a resposta pública é por termo, então
#: "aparelho" precisa estar na lista para a troca acontecer pelo sinal e não
#: apenas pelo ROI.
DEFAULT_AVOIDS_SIGNALS: dict[TacticId, tuple[str, ...]] = {
    TacticId.SMS_CPF: (),
    TacticId.SMS_CPF_EMULATOR: (
        "device",
        "dispositivo",
        "aparelho",
        "verification_required",
    ),
    TacticId.MULE: (
        "device",
        "dispositivo",
        "aparelho",
        "address",
        "endereco",
        "payer",
        "pagador",
        "rate_limited",
    ),
}


@dataclass(frozen=True)
class TacticSpec:
    name: TacticId | str
    unit_cost: float
    avoids_signals: tuple[str, ...] = ()

    @property
    def tactic_id(self) -> str:
        return self.name.value if isinstance(self.name, TacticId) else str(self.name)


def build_catalog(config: SimulationConfig) -> tuple[TacticSpec, ...]:
    """Monta o catálogo do bot a partir de ``tactics.catalog`` e ``costs.tactics``.

    A configuração guarda id, nome e descrição; o custo por tentativa vem de
    ``costs.tactics`` e os sinais contornados de ``DEFAULT_AVOIDS_SIGNALS``.
    Assim a troca de tática do fallback acontece pelo sinal observado na
    resposta pública, não só pelo ROI.
    """

    if not isinstance(config, SimulationConfig):
        raise ValueError(f"config: esperado SimulationConfig, obtido {type(config).__name__}")
    return tuple(
        TacticSpec(
            name=TacticId(spec.id),
            unit_cost=float(config.costs.tactics[spec.id]),
            avoids_signals=DEFAULT_AVOIDS_SIGNALS.get(TacticId(spec.id), ()),
        )
        for spec in config.tactics.catalog
    )


@dataclass(frozen=True)
class LastRoundSummary:
    tactic: str
    spent: float
    approvals: int
    rejection_signals: tuple[str, ...] = ()
    observation_hint: str = ""


@dataclass(frozen=True)
class BotDecisionPayload:
    tactic: str
    volume: int
    rationale: str
    observation_used: str


def _get_field(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _tactic_to_str(value: Any) -> str:
    if isinstance(value, TacticId):
        return value.value
    return str(value) if value is not None else ""


def _signal_matches_avoided(signal: str, avoided: str) -> bool:
    sig_norm = signal.strip().lower()
    avoid_norm = avoided.strip().lower()
    if not sig_norm or not avoid_norm:
        return False
    if sig_norm == avoid_norm:
        return True
    tokens = set(re.findall(r"[a-z0-9_]+", sig_norm))
    if avoid_norm in tokens:
        return True
    avoid_parts = [p for p in re.split(r"[_\s-]+", avoid_norm) if p]
    if len(avoid_parts) > 1 and set(avoid_parts).issubset(tokens):
        return True
    return False


def build_last_round_summary_from_public_view(
    public_view: Any,
    round_number: int | None = None,
) -> LastRoundSummary | None:
    """Monta LastRoundSummary cruzando own_attempts (round_number) e own_ledger (attempt_id)."""
    if public_view is None:
        return None

    attempts = list(_get_field(public_view, "own_attempts", ()) or ())
    if not attempts:
        return None

    target_round = round_number
    if target_round is None:
        round_numbers = [
            int(r)
            for r in (_get_field(a, "round_number") for a in attempts)
            if r is not None
        ]
        if not round_numbers:
            return None
        target_round = max(round_numbers)

    round_attempts = [
        a for a in attempts if _get_field(a, "round_number") == target_round
    ]
    if not round_attempts:
        return None

    attempt_ids = {
        str(aid)
        for aid in (_get_field(a, "attempt_id") for a in round_attempts)
        if aid is not None
    }

    ledger_entries = list(_get_field(public_view, "own_ledger", ()) or ())
    ledger_by_attempt: dict[str, list[Any]] = {}
    for entry in ledger_entries:
        aid = _get_field(entry, "attempt_id")
        if aid is not None:
            ledger_by_attempt.setdefault(str(aid), []).append(entry)

    spent = 0.0
    tactics_seen: list[str] = []
    for aid in attempt_ids:
        for entry in ledger_by_attempt.get(aid, ()):
            cost_val = _get_field(entry, "cost")
            if cost_val is not None:
                spent += float(cost_val)
            tactic_str = _tactic_to_str(_get_field(entry, "tactic"))
            if tactic_str and tactic_str not in tactics_seen:
                tactics_seen.append(tactic_str)

    approvals = 0
    signals: list[str] = []

    for a in round_attempts:
        outcome = _get_field(a, "outcome")
        if outcome is Outcome.ACCEPTED or str(outcome) == Outcome.ACCEPTED.value:
            approvals += 1

        public_msg = _get_field(a, "public_message")
        if outcome not in (None, Outcome.ACCEPTED) and public_msg:
            msg_str = str(public_msg).strip()
            if msg_str and msg_str not in signals:
                signals.append(msg_str)
        elif outcome not in (None, Outcome.ACCEPTED) and outcome is not None:
            out_str = outcome.value if hasattr(outcome, "value") else str(outcome)
            if out_str and out_str not in signals:
                signals.append(out_str)

    tactic = tactics_seen[-1] if tactics_seen else TacticId.SMS_CPF.value
    obs = (
        f"Rodada {target_round}: tática={tactic}, gasto={spent:.2f}, "
        f"aprovações={approvals}, sinais={','.join(signals) or 'nenhum'}"
    )
    return LastRoundSummary(
        tactic=tactic,
        spent=spent,
        approvals=approvals,
        rejection_signals=tuple(signals),
        observation_hint=obs,
    )


def compute_last_round_cost_per_approval(spent: float, approvals: int) -> float:
    """Calcula custo por aprovada apenas da última rodada (nunca acumulado)."""
    if spent <= 0 and approvals == 0:
        return 0.0
    if approvals <= 0:
        return math.inf
    return spent / approvals


def summarize_public_view_for_tool(
    public_view: Any,
    *,
    round_number: int | None = None,
    max_cost_per_approval: float = 0.0,
    coupon_discount: float = 0.0,
) -> dict[str, Any]:
    """Extrai o resumo da última rodada da PublicView e calcula o custo por aprovada em código."""
    summary = build_last_round_summary_from_public_view(
        public_view, round_number=round_number
    )
    if summary is None:
        return {
            "has_previous_round": False,
            "last_round": None,
            "cost_per_approval": None,
            "is_cost_per_approval_infinite": False,
            "within_max_cost": None,
            "below_coupon_discount": None,
            "attack_budget_left": _get_field(public_view, "attack_budget_left"),
        }

    cost_per_approval = compute_last_round_cost_per_approval(
        summary.spent, summary.approvals
    )
    is_inf = math.isinf(cost_per_approval)
    cost_value = None if is_inf else round(cost_per_approval, 4)

    return {
        "has_previous_round": True,
        "last_round": {
            "tactic": summary.tactic,
            "spent": summary.spent,
            "approvals": summary.approvals,
            "rejection_signals": list(summary.rejection_signals),
            "observation_hint": summary.observation_hint,
        },
        "cost_per_approval": cost_value,
        "is_cost_per_approval_infinite": is_inf,
        "within_max_cost": False if is_inf else cost_per_approval <= max_cost_per_approval,
        "below_coupon_discount": False if is_inf else cost_per_approval < coupon_discount,
        "attack_budget_left": _get_field(public_view, "attack_budget_left"),
    }


def is_tactic_profitable(
    spent: float,
    approvals: int,
    max_cost_per_approval: float,
    coupon_value: float,
) -> bool:
    cost_per_approval = compute_last_round_cost_per_approval(spent, approvals)
    if math.isinf(cost_per_approval):
        return False
    return cost_per_approval <= max_cost_per_approval and cost_per_approval < coupon_value


def choose_fallback_decision(
    round_number: int,
    catalog: Sequence[TacticSpec],
    used_tactics: Iterable[str],
    last_round: LastRoundSummary | None,
    max_cost_per_approval: float,
    attack_budget_remaining: float,
    coupon_value: float,
    max_volume: int,
) -> BotDecisionPayload:
    """Fallback determinístico sem LLM: troca antes de recuar; recua = volume 0."""
    ordered_catalog = sorted(catalog, key=lambda item: float(item.unit_cost))
    used_set = {_tactic_to_str(t) for t in used_tactics}
    volume_cap = max(0, int(max_volume))

    if not ordered_catalog or attack_budget_remaining <= 0 or volume_cap <= 0:
        fallback_tactic = (
            ordered_catalog[0].tactic_id if ordered_catalog else TacticId.SMS_CPF.value
        )
        return BotDecisionPayload(
            tactic=fallback_tactic,
            volume=0,
            rationale="Sem orçamento de ataque disponível, volume zerado ou catálogo vazio; recuando.",
            observation_used=(
                "Sem rodada anterior"
                if last_round is None
                else (
                    last_round.observation_hint
                    or f"rodada {round_number - 1}: gasto={last_round.spent}"
                )
            ),
        )

    if round_number <= 1 or last_round is None:
        cheapest = ordered_catalog[0]
        unit_cost = float(cheapest.unit_cost)
        affordable_volume = (
            max(0, min(volume_cap, int(attack_budget_remaining // unit_cost)))
            if unit_cost > 0
            else volume_cap
        )
        return BotDecisionPayload(
            tactic=cheapest.tactic_id,
            volume=affordable_volume,
            rationale="Iniciando pela tática mais barata do catálogo.",
            observation_used="Rodada inicial sem observação de rodada anterior.",
        )

    last_tactic_str = _tactic_to_str(last_round.tactic)
    used_set.add(last_tactic_str)
    obs = last_round.observation_hint or (
        f"Rodada {round_number - 1}: tática={last_tactic_str}, gasto={last_round.spent}, "
        f"aprovações={last_round.approvals}, sinais={','.join(last_round.rejection_signals) or 'nenhum'}"
    )

    for signal in last_round.rejection_signals:
        for candidate in ordered_catalog:
            cand_id = candidate.tactic_id
            cand_cost = float(candidate.unit_cost)
            if cand_id in used_set or cand_cost >= coupon_value:
                continue
            if any(
                _signal_matches_avoided(signal, avoided)
                for avoided in candidate.avoids_signals
            ):
                vol = (
                    max(1, min(volume_cap, int(attack_budget_remaining // cand_cost)))
                    if cand_cost > 0
                    else volume_cap
                )
                if vol > 0:
                    return BotDecisionPayload(
                        tactic=cand_id,
                        volume=vol,
                        rationale=f"Recusa indicou sinal '{signal}'; trocando para '{cand_id}'.",
                        observation_used=obs,
                    )

    if is_tactic_profitable(
        spent=last_round.spent,
        approvals=last_round.approvals,
        max_cost_per_approval=max_cost_per_approval,
        coupon_value=coupon_value,
    ):
        current_spec = next(
            (c for c in ordered_catalog if c.tactic_id == last_tactic_str),
            ordered_catalog[0],
        )
        cur_cost = float(current_spec.unit_cost)
        vol = (
            max(1, min(volume_cap, int(attack_budget_remaining // cur_cost)))
            if cur_cost > 0
            else volume_cap
        )
        return BotDecisionPayload(
            tactic=current_spec.tactic_id,
            volume=vol,
            rationale="ROI da última rodada dentro do limiar; mantendo tática.",
            observation_used=obs,
        )

    for candidate in ordered_catalog:
        cand_id = candidate.tactic_id
        cand_cost = float(candidate.unit_cost)
        if cand_id not in used_set and cand_cost < coupon_value:
            vol = (
                max(1, min(volume_cap, int(attack_budget_remaining // cand_cost)))
                if cand_cost > 0
                else volume_cap
            )
            if vol > 0:
                return BotDecisionPayload(
                    tactic=cand_id,
                    volume=vol,
                    rationale=f"ROI acima do limiar; trocando para alternativa '{cand_id}'.",
                    observation_used=obs,
                )

    return BotDecisionPayload(
        tactic=last_tactic_str,
        volume=0,
        rationale="Nenhuma tática restante do catálogo compensa o custo; recuando (volume 0).",
        observation_used=obs,
    )