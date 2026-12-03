"""Métricas da execução, por rodada e no total (I-10; ADR-012, ADR-015).

Único módulo que lê rótulos: consome a ``EvaluationView`` (rótulos, mapa
pessoa↔conta, registro de custo do ataque e a visão operacional) e o log de
eventos canônicos da execução. Nenhum módulo de ``agents/`` ou
``models/checkout.py`` importa este (ADR-006).

Duas contas separadas, nunca somadas (ADR-012 §1):

- **atacante:** gasto por tentativa (``AttackLedger``), aprovações, resgates,
  receita (descontos recebidos), lucro líquido, custo por conta aprovada e ROI;
- **plataforma:** orçamento consumido, comissão e perda líquida atribuída à
  fraude (desconto − comissão dos resgates fraudulentos).

Definições:

- **aprovação** — tentativa cuja decisão corrente (a última) é ``accepted``;
- **resgate** — evento ``redemption_completed`` da tentativa;
- **custo por conta aprovada** — gasto ÷ aprovações; com gasto e **0
  aprovações** o valor é ``None`` e aparece como "sem aprovação" (custo
  infinito para o bot), nunca uma divisão por zero;
- **ROI** — lucro líquido ÷ gasto; ``None`` sem gasto;
- **falso positivo** — tentativa legítima cuja decisão corrente não é
  ``accepted`` por decisão do motor (recusa, verificação pedida ou não
  superada, limite). Bloqueio por orçamento esgotado e cupom já usado não
  são decisão do motor e ficam de fora;
- **conversão legítima** — tentativas legítimas com pedido concluído (com ou
  sem desconto) ÷ tentativas legítimas.

Sem dupla contagem (ADR-012 §7): desconto e comissão são lidos uma única vez,
do evento ``redemption_completed``; o gasto do bot, uma única vez, do registro
de custo. Toda soma monetária é feita em centavos inteiros.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from models.entities import Decision, Event
from models.enums import EventType, Label, Outcome, TacticId
from models.observations import EvaluationView

__all__ = [
    "NO_APPROVAL",
    "BotMetrics",
    "LegitMetrics",
    "PlatformMetrics",
    "RoundMetrics",
    "RunMetrics",
    "compute_metrics",
    "format_cost_per_approved",
    "load_events_jsonl",
    "metrics_rows",
    "render_markdown",
]

#: Texto exibido quando o bot gastou e não teve nenhuma aprovação.
NO_APPROVAL = "sem aprovação"

#: Motivos internos de recusa que não são decisão do motor antifraude.
_NOT_ENGINE_REASONS = frozenset({"budget_exhausted", "first_purchase_completed"})


# ---------------------------------------------------------------------------
# Resultados
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BotMetrics:
    """Conta do atacante numa rodada (ou no total, com ``round_number = 0``)."""

    round_number: int
    tactics: tuple[TacticId, ...]
    attempts: int
    spend: float
    approvals: int
    redemptions: int
    revenue: float
    net: float
    cost_per_approved: float | None
    roi: float | None

    @property
    def no_approval(self) -> bool:
        """Gastou e não teve nenhuma aprovação: custo por aprovada infinito."""

        return self.spend > 0 and self.approvals == 0

    @property
    def approval_rate(self) -> float | None:
        """Aprovações ÷ tentativas; ``None`` sem tentativas."""

        return self.approvals / self.attempts if self.attempts else None


@dataclass(frozen=True)
class LegitMetrics:
    """Coorte legítima numa rodada (ou no total)."""

    attempts: int
    approvals: int
    conversions: int
    false_positives: int

    @property
    def conversion_rate(self) -> float | None:
        return self.conversions / self.attempts if self.attempts else None

    @property
    def false_positive_rate(self) -> float | None:
        return self.false_positives / self.attempts if self.attempts else None


@dataclass(frozen=True)
class PlatformMetrics:
    """Conta da plataforma: orçamento e perda atribuída à fraude."""

    fraudulent_redemptions: int
    legitimate_redemptions: int
    budget_consumed: float
    fraud_discount: float
    fraud_commission: float

    @property
    def fraud_net_loss(self) -> float:
        """Desconto − comissão dos resgates fraudulentos (R$ 14 por resgate de R$ 30)."""

        return (round(self.fraud_discount * 100) - round(self.fraud_commission * 100)) / 100


@dataclass(frozen=True)
class RoundMetrics:
    """Métricas de uma rodada."""

    round_number: int
    policy_versions: tuple[str, ...]
    bot: BotMetrics
    legit: LegitMetrics
    platform: PlatformMetrics


@dataclass(frozen=True)
class RunMetrics:
    """Métricas da execução: uma linha por rodada e o total."""

    rounds: tuple[RoundMetrics, ...]
    bot_total: BotMetrics
    legit_total: LegitMetrics
    platform_total: PlatformMetrics


# ---------------------------------------------------------------------------
# Leitura dos eventos
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _EventRow:
    event_type: EventType
    round_number: int
    account_id: str | None
    payload: Mapping[str, object]


def _event_row(event: Event | Mapping[str, object]) -> _EventRow:
    """Aceita o ``Event`` do estado ou a linha do ``events.jsonl`` (dicionário)."""

    if isinstance(event, Event):
        return _EventRow(event.event_type, event.round_number, event.account_id, event.payload)
    if isinstance(event, Mapping):
        try:
            return _EventRow(
                EventType(event["event_type"]),
                int(event["round_number"]),  # type: ignore[arg-type]
                event.get("account_id"),  # type: ignore[arg-type]
                event.get("payload") or {},  # type: ignore[arg-type]
            )
        except (KeyError, ValueError, TypeError) as error:
            raise ValueError(f"evento inválido: {event!r}") from error
    raise ValueError(f"evento: esperado Event ou dicionário, obtido {type(event).__name__}")


def load_events_jsonl(path: str | Path) -> list[dict[str, object]]:
    """Lê o ``events.jsonl`` de uma execução (uma linha JSON por evento)."""

    rows: list[dict[str, object]] = []
    with Path(path).open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
    return rows


# ---------------------------------------------------------------------------
# Cálculo
# ---------------------------------------------------------------------------


def _cents(value: object) -> int:
    return round(float(value) * 100)  # type: ignore[arg-type]


def _ratio(numerator_cents: int, denominator: int) -> float | None:
    return round(numerator_cents / denominator) / 100 if denominator else None


def _bot_metrics(
    round_number: int,
    attempt_ids: list[str],
    tactic_of: Mapping[str, TacticId],
    cost_cents_of: Mapping[str, int],
    latest: Mapping[str, Decision],
    redeemed_discount_cents: Mapping[str, int],
) -> BotMetrics:
    tactics: list[TacticId] = []
    for attempt_id in attempt_ids:
        tactic = tactic_of[attempt_id]
        if tactic not in tactics:
            tactics.append(tactic)
    spend = sum(cost_cents_of[attempt_id] for attempt_id in attempt_ids)
    approvals = sum(
        1
        for attempt_id in attempt_ids
        if attempt_id in latest and latest[attempt_id].outcome is Outcome.ACCEPTED
    )
    redeemed = [attempt_id for attempt_id in attempt_ids if attempt_id in redeemed_discount_cents]
    revenue = sum(redeemed_discount_cents[attempt_id] for attempt_id in redeemed)
    net = revenue - spend
    return BotMetrics(
        round_number=round_number,
        tactics=tuple(tactics),
        attempts=len(attempt_ids),
        spend=spend / 100,
        approvals=approvals,
        redemptions=len(redeemed),
        revenue=revenue / 100,
        net=net / 100,
        cost_per_approved=_ratio(spend, approvals),
        roi=net / spend if spend else None,
    )


def _legit_metrics(
    attempt_ids: list[str],
    latest: Mapping[str, Decision],
    converted: set[str],
) -> LegitMetrics:
    approvals = 0
    false_positives = 0
    for attempt_id in attempt_ids:
        decision = latest.get(attempt_id)
        if decision is None:
            continue
        if decision.outcome is Outcome.ACCEPTED:
            approvals += 1
        elif decision.internal_reason not in _NOT_ENGINE_REASONS:
            false_positives += 1
    return LegitMetrics(
        attempts=len(attempt_ids),
        approvals=approvals,
        conversions=sum(1 for attempt_id in attempt_ids if attempt_id in converted),
        false_positives=false_positives,
    )


def _platform_metrics(
    redemptions: list[tuple[str, int, int]],
    label_of_attempt: Mapping[str, Label],
) -> PlatformMetrics:
    fraud = [r for r in redemptions if label_of_attempt.get(r[0]) is Label.FRAUDULENT]
    legit = [r for r in redemptions if label_of_attempt.get(r[0]) is Label.LEGITIMATE]
    return PlatformMetrics(
        fraudulent_redemptions=len(fraud),
        legitimate_redemptions=len(legit),
        budget_consumed=sum(discount for _, discount, _ in redemptions) / 100,
        fraud_discount=sum(discount for _, discount, _ in fraud) / 100,
        fraud_commission=sum(commission for _, _, commission in fraud) / 100,
    )


def compute_metrics(
    view: EvaluationView,
    events: Iterable[Event | Mapping[str, object]],
) -> RunMetrics:
    """Calcula as métricas por rodada e no total. Não altera nada.

    ``events`` é o log da execução: os ``Event`` do estado ou as linhas do
    ``events.jsonl`` (``load_events_jsonl``). Uma tentativa é do bot quando
    tem linha no registro de custo; é legítima quando a conta tem rótulo
    ``legitimate``.
    """

    if not isinstance(view, EvaluationView):
        raise ValueError(f"view: esperado EvaluationView, obtido {type(view).__name__}")

    operational = view.operational
    attempts = operational.attempts
    round_of = {attempt.attempt_id: attempt.round_number for attempt in attempts}
    account_of = {attempt.attempt_id: attempt.account_id for attempt in attempts}

    latest: dict[str, Decision] = {}
    for decision in operational.decisions:
        latest[decision.attempt_id] = decision

    tactic_of = {entry.attempt_id: entry.tactic for entry in view.attack_ledger}
    cost_cents_of = {entry.attempt_id: _cents(entry.cost) for entry in view.attack_ledger}
    unknown = set(tactic_of) - set(round_of)
    if unknown:
        raise ValueError(f"registro de custo com tentativas fora do estado: {sorted(unknown)}")

    label_of_attempt = {
        attempt_id: view.labels[account_id]
        for attempt_id, account_id in account_of.items()
        if account_id in view.labels
    }

    redeemed_discount_cents: dict[str, int] = {}
    redemptions: list[tuple[str, int, int]] = []
    converted: set[str] = set()
    for raw in events:
        row = _event_row(raw)
        attempt_id = row.payload.get("attempt_id")
        if not isinstance(attempt_id, str):
            continue
        if row.event_type is EventType.REDEMPTION_COMPLETED:
            if attempt_id in redeemed_discount_cents:
                raise ValueError(f"resgate duplicado para a tentativa {attempt_id!r}")
            discount = _cents(row.payload.get("discount", 0))
            commission = _cents(row.payload.get("commission", 0))
            redeemed_discount_cents[attempt_id] = discount
            redemptions.append((attempt_id, discount, commission))
            converted.add(attempt_id)
        elif row.event_type is EventType.ORDER_COMPLETED:
            converted.add(attempt_id)

    round_numbers = sorted(set(round_of.values()))
    bot_ids_by_round: dict[int, list[str]] = {n: [] for n in round_numbers}
    legit_ids_by_round: dict[int, list[str]] = {n: [] for n in round_numbers}
    for attempt in attempts:
        if attempt.attempt_id in tactic_of:
            bot_ids_by_round[attempt.round_number].append(attempt.attempt_id)
        elif label_of_attempt.get(attempt.attempt_id) is Label.LEGITIMATE:
            legit_ids_by_round[attempt.round_number].append(attempt.attempt_id)

    rounds: list[RoundMetrics] = []
    for number in round_numbers:
        ids_in_round = {a.attempt_id for a in attempts if a.round_number == number}
        versions: list[str] = []
        for decision in operational.decisions:
            if decision.attempt_id in ids_in_round and decision.policy_version not in versions:
                versions.append(decision.policy_version)
        rounds.append(
            RoundMetrics(
                round_number=number,
                policy_versions=tuple(versions),
                bot=_bot_metrics(
                    number,
                    bot_ids_by_round[number],
                    tactic_of,
                    cost_cents_of,
                    latest,
                    redeemed_discount_cents,
                ),
                legit=_legit_metrics(legit_ids_by_round[number], latest, converted),
                platform=_platform_metrics(
                    [r for r in redemptions if round_of.get(r[0]) == number],
                    label_of_attempt,
                ),
            )
        )

    all_bot = [a.attempt_id for a in attempts if a.attempt_id in tactic_of]
    all_legit = [i for n in round_numbers for i in legit_ids_by_round[n]]
    return RunMetrics(
        rounds=tuple(rounds),
        bot_total=_bot_metrics(
            0, all_bot, tactic_of, cost_cents_of, latest, redeemed_discount_cents
        ),
        legit_total=_legit_metrics(all_legit, latest, converted),
        platform_total=_platform_metrics(redemptions, label_of_attempt),
    )


# ---------------------------------------------------------------------------
# Apresentação (tabela para o CSV e para a análise)
# ---------------------------------------------------------------------------


def format_cost_per_approved(bot: BotMetrics) -> str:
    """``R$ x,xx``, ``sem aprovação`` (gastou sem aprovar) ou ``—`` (sem gasto)."""

    if bot.cost_per_approved is not None:
        return _brl(bot.cost_per_approved)
    return NO_APPROVAL if bot.no_approval else "—"


def _brl(value: float) -> str:
    sign = "−" if value < 0 else ""
    text = f"{abs(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{sign}R$ {text}"


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.0f} %"


def metrics_rows(metrics: RunMetrics) -> list[dict[str, object]]:
    """Uma linha por rodada mais a linha ``total`` (para CSV)."""

    rows: list[dict[str, object]] = []
    items: list[tuple[object, BotMetrics, LegitMetrics, PlatformMetrics, str]] = [
        (r.round_number, r.bot, r.legit, r.platform, " ".join(r.policy_versions))
        for r in metrics.rounds
    ]
    items.append(("total", metrics.bot_total, metrics.legit_total, metrics.platform_total, ""))
    for label, bot, legit, platform, versions in items:
        rows.append(
            {
                "round": label,
                "policy_versions": versions,
                "bot_tactics": " ".join(t.value for t in bot.tactics),
                "bot_attempts": bot.attempts,
                "bot_spend": bot.spend,
                "bot_approvals": bot.approvals,
                "bot_approval_rate": bot.approval_rate,
                "bot_redemptions": bot.redemptions,
                "bot_revenue": bot.revenue,
                "bot_net": bot.net,
                "bot_cost_per_approved": bot.cost_per_approved,
                "bot_no_approval": bot.no_approval,
                "bot_roi": bot.roi,
                "legit_attempts": legit.attempts,
                "legit_conversions": legit.conversions,
                "legit_conversion_rate": legit.conversion_rate,
                "false_positives": legit.false_positives,
                "fraudulent_redemptions": platform.fraudulent_redemptions,
                "legitimate_redemptions": platform.legitimate_redemptions,
                "budget_consumed": platform.budget_consumed,
                "fraud_net_loss": platform.fraud_net_loss,
            }
        )
    return rows


def render_markdown(metrics: RunMetrics) -> str:
    """Tabela Markdown por rodada, para colar na análise a partir de uma execução."""

    header = (
        "| Rodada | Tática do bot | Tentativas | Gasto | Aprovadas | Custo por aprovada | Lucro do bot | "
        "Resgates fraudulentos | Falsos positivos | Conversão legítima | Orçamento consumido |\n"
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|\n"
    )
    lines = []
    items = [(str(r.round_number), r.bot, r.legit, r.platform) for r in metrics.rounds]
    items.append(("**Total**", metrics.bot_total, metrics.legit_total, metrics.platform_total))
    for label, bot, legit, platform in items:
        tactics = ", ".join(f"`{t.value}`" for t in bot.tactics) or "recuou (volume 0)"
        lines.append(
            f"| {label} | {tactics} | {bot.attempts} | {_brl(bot.spend)} | {bot.approvals} | "
            f"{format_cost_per_approved(bot)} | {_brl(bot.net)} | {platform.fraudulent_redemptions} | "
            f"{legit.false_positives} | {_pct(legit.conversion_rate)} | {_brl(platform.budget_consumed)} |"
        )
    return header + "\n".join(lines) + "\n"
