"""Agente analista do motor: escolhe a política da próxima rodada (I-06; ADR-011 §7).

É a metade defensora da adaptação. Ao fim de cada rodada o analista olha só a
``OperationalView`` (ADR-006) — contagens agregadas, nunca CPF, ``payer_id`` ou
``account_id`` — e escolhe a política seguinte num conjunto fechado de
alavancas. Duas peças, como na ADR-002:

- **Núcleo puro e determinístico** (sem Agno, sem rede): métricas operacionais,
  regras de *fallback* (o que o analista faz sem chave de LLM), o *guardrail* e
  o ``Analyst.decide``, que devolve uma ``PolicyDecision``. É o que a suíte
  padrão testa.
- **Adaptador Agno** (``build_analyst_agent``): o ``Agent`` com as ferramentas
  ``get_operational_metrics`` e ``propose_policy``, o histórico entre rodadas
  (``db`` + ``add_history_to_context``) e o ``PIIDetectionGuardrail`` como
  ``pre_hook``. Só é importado quando se constrói o agente.

Uma alavanca por rodada, a de menor atrito para o cliente legítimo primeiro:

1. defesa do T1 (``message_mode = generic`` + ``device_limit``);
2. ``payer_link``;
3. ``payer_verification`` (suaviza o ``payer_link``: pagador repetido vai
   para verificação em vez de recusa).

Isso vale para o LLM (instruções + guardrail) e para o fallback. A decisão
estruturada do LLM é a chamada de ``propose_policy``; o analista não escreve
no estado: devolve a decisão e ``commit_decision`` — chamada pelo controller —
grava a nova política e os eventos ``policy_changed`` e ``guardrail_blocked``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

from models.config import AnalystThresholds, SimulationConfig
from models.entities import Decision, Policy, SimulationState
from models.enums import MessageMode, Outcome
from models.events import guardrail_blocked, policy_changed
from models.observations import OperationalView, build_operational_view

__all__ = [
    "ANALYST_INSTRUCTIONS",
    "CPF_PATTERN",
    "LEVERS",
    "TRIGGERS",
    "Analyst",
    "AnalystSession",
    "BlockedProposal",
    "GuardrailVerdict",
    "OperationalMetrics",
    "PendingTrigger",
    "PolicyDecision",
    "PolicyProposal",
    "build_analyst_agent",
    "check_proposal",
    "commit_decision",
    "compute_operational_metrics",
    "default_history_db",
    "initial_policy",
    "next_version",
    "pending_triggers",
]

#: Alavancas, da de menor atrito para o cliente legítimo à de maior.
LEVERS: tuple[str, ...] = ("t1_defense", "payer_link", "payer_verification")

#: Gatilhos fechados que o analista pode citar em ``observed_trigger``.
TRIGGERS: tuple[str, ...] = (
    "probing",
    "accounts_per_payer",
    "payer_refusals_conversion_drop",
)

#: CPF com ou sem pontuação; é o padrão do ``PIIDetectionGuardrail`` do agente
#: e o que a I-09 usa para checar a saída das ferramentas.
CPF_PATTERN = r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b"

#: Sinais que a B2 cita numa recusa → nome do sinal (para a sondagem).
_CITED_SIGNAL: dict[str, str] = {
    "b2:phone_repeated": "phone",
    "b2:cpf_repeated": "cpf",
    "b2:device_id_repeated": "device_id",
}

#: Motivo interno da decisão → chave agregada exposta como contagem.
_REASON_KEYS: dict[str, str] = {
    "b2:phone_repeated": "phone_repeated",
    "b2:cpf_repeated": "cpf_repeated",
    "b2:device_id_repeated": "device_repeated",
    "payer_link:payer_repeated": "payer_repeated",
    "payer_link:payer_differs": "payer_differs",
    "device_limit:reached": "device_limit",
    "first_purchase_completed": "first_purchase_completed",
    "budget_exhausted": "budget_exhausted",
}


# ---------------------------------------------------------------------------
# Política inicial e versões
# ---------------------------------------------------------------------------


def initial_policy(config: SimulationConfig) -> Policy:
    """Política da rodada 1, de ``policy.initial`` na configuração."""

    if not isinstance(config, SimulationConfig):
        raise ValueError(f"config: esperado SimulationConfig, obtido {type(config).__name__}")
    initial = config.policy.initial
    return Policy(
        version="pol_v1",
        message_mode=MessageMode(initial.message_mode),
        device_limit=initial.device_limit,
        payer_link=initial.payer_link,
        payer_verification=initial.payer_verification,
    )


def next_version(version: str) -> str:
    """``pol_v1`` → ``pol_v2``; versão fora do padrão ganha o sufixo ``.next``."""

    match = re.fullmatch(r"(.*?)(\d+)", version)
    if match is None:
        return f"{version}.next"
    return f"{match.group(1)}{int(match.group(2)) + 1}"


# ---------------------------------------------------------------------------
# Métricas operacionais (só contagens)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OperationalMetrics:
    """O que o analista enxerga ao fim da rodada: só contagens e frações.

    Nenhum CPF, ``payer_id`` ou ``account_id`` entra aqui: ``refusals_by_reason``
    usa um vocabulário fechado de motivos. Os campos ``accounts_per_*_max`` e
    ``conversion`` são acumulados da execução; o resto é da rodada.

    ``probing_signal_changes`` é a sondagem: tentativas da rodada em que um
    sinal **citado numa recusa anterior** deixou de se repetir numa conta
    nova, enquanto o pagador continua o mesmo. ``suspicious_redemptions`` são
    as aceitações da rodada em pagador com contas demais.
    """

    round_number: int
    attempts: int
    accepted: int
    refusals_by_reason: Mapping[str, int]
    probing_signal_changes: int
    accounts_per_device_max: int
    accounts_per_payer_max: int
    accounts_per_address_max: int
    suspect_payers: int
    suspicious_redemptions: int
    verifications_requested: int
    verifications_approved: int
    conversion: float
    conversion_previous: float | None
    budget_consumed: float

    @property
    def payer_refusals(self) -> int:
        """Recusas da rodada por vínculo de pagador."""

        return self.refusals_by_reason.get("payer_repeated", 0) + self.refusals_by_reason.get(
            "payer_differs", 0
        )

    def as_dict(self) -> dict[str, Any]:
        """Saída da ferramenta ``get_operational_metrics``: JSON puro, sem ids."""

        return {
            "round_number": self.round_number,
            "attempts": self.attempts,
            "accepted": self.accepted,
            "refusals_by_reason": dict(sorted(self.refusals_by_reason.items())),
            "probing_signal_changes": self.probing_signal_changes,
            "accounts_per_device_max": self.accounts_per_device_max,
            "accounts_per_payer_max": self.accounts_per_payer_max,
            "accounts_per_address_max": self.accounts_per_address_max,
            "suspect_payers": self.suspect_payers,
            "suspicious_redemptions": self.suspicious_redemptions,
            "verifications_requested": self.verifications_requested,
            "verifications_approved": self.verifications_approved,
            "conversion": self.conversion,
            "conversion_previous": self.conversion_previous,
            "budget_consumed": self.budget_consumed,
        }


def _reason_key(internal_reason: str) -> str:
    if internal_reason in _REASON_KEYS:
        return _REASON_KEYS[internal_reason]
    if internal_reason.startswith("payer_link:") and internal_reason.endswith(":verification"):
        return "payer_verification"
    return "other"


def _decisions_by_attempt(
    decisions: tuple[Decision, ...],
) -> tuple[dict[str, Decision], set[str], set[str]]:
    """Decisão corrente por tentativa, e as tentativas com verificação pedida/aprovada."""

    latest: dict[str, Decision] = {}
    requested: set[str] = set()
    for decision in decisions:
        latest[decision.attempt_id] = decision
        if decision.outcome is Outcome.VERIFICATION_REQUIRED:
            requested.add(decision.attempt_id)
    approved = {
        attempt_id
        for attempt_id in requested
        if latest[attempt_id].outcome is Outcome.ACCEPTED
    }
    return latest, requested, approved


def _max_accounts(view: OperationalView, kind: str) -> int:
    values = view.seen_signals.get(kind, {})
    return max((len(accounts) for accounts in values.values()), default=0)


def _probing_signal_changes(view: OperationalView, latest: Mapping[str, Decision]) -> int:
    """Sondagem: sinal citado numa recusa que deixa de se repetir no mesmo pagador."""

    by_payer: dict[str, list[Any]] = {}
    for attempt in view.attempts:
        by_payer.setdefault(attempt.signals.payer_id, []).append(attempt)

    changes = 0
    for attempts in by_payer.values():
        cited: set[str] = set()
        seen_values: dict[str, set[str]] = {}
        for attempt in attempts:
            fresh_cited = any(
                getattr(attempt.signals, signal) not in seen_values.get(signal, set())
                for signal in cited
            )
            if attempt.round_number == view.round_number and fresh_cited:
                changes += 1
            for signal in ("phone", "cpf", "device_id"):
                seen_values.setdefault(signal, set()).add(getattr(attempt.signals, signal))
            decision = latest.get(attempt.attempt_id)
            if decision is not None and decision.outcome is not Outcome.ACCEPTED:
                signal = _CITED_SIGNAL.get(decision.internal_reason)
                if signal is not None:
                    cited.add(signal)
    return changes


def compute_operational_metrics(
    view: OperationalView,
    thresholds: AnalystThresholds,
    *,
    previous_conversion: float | None = None,
) -> OperationalMetrics:
    """Métricas da rodada que fechou, calculadas só a partir da ``OperationalView``."""

    if not isinstance(view, OperationalView):
        raise ValueError(f"view: esperado OperationalView, obtido {type(view).__name__}")
    if not isinstance(thresholds, AnalystThresholds):
        raise ValueError(f"thresholds: esperado AnalystThresholds, obtido {type(thresholds).__name__}")

    latest, requested, approved = _decisions_by_attempt(view.decisions)
    round_attempts = [a for a in view.attempts if a.round_number == view.round_number]
    round_ids = {a.attempt_id for a in round_attempts}

    suspect = {
        payer
        for payer, accounts in view.seen_signals.get("payer_id", {}).items()
        if len(accounts) >= thresholds.payer_accounts_min
    }
    accepted = 0
    suspicious = 0
    refusals: dict[str, int] = {}
    for attempt in round_attempts:
        decision = latest.get(attempt.attempt_id)
        if decision is None:
            continue
        if decision.outcome is Outcome.ACCEPTED:
            accepted += 1
            if attempt.signals.payer_id in suspect:
                suspicious += 1
        elif decision.outcome is not Outcome.VERIFICATION_REQUIRED:
            key = _reason_key(decision.internal_reason)
            refusals[key] = refusals.get(key, 0) + 1

    return OperationalMetrics(
        round_number=view.round_number,
        attempts=len(round_attempts),
        accepted=accepted,
        refusals_by_reason=dict(sorted(refusals.items())),
        probing_signal_changes=_probing_signal_changes(view, latest),
        accounts_per_device_max=_max_accounts(view, "device_id"),
        accounts_per_payer_max=_max_accounts(view, "payer_id"),
        accounts_per_address_max=_max_accounts(view, "address"),
        suspect_payers=len(suspect),
        suspicious_redemptions=suspicious,
        verifications_requested=len(requested & round_ids),
        verifications_approved=len(approved & round_ids),
        conversion=view.aggregates.conversion,
        conversion_previous=previous_conversion,
        budget_consumed=view.aggregates.budget_consumed,
    )


# ---------------------------------------------------------------------------
# Gatilhos (regras do fallback) e propostas
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PendingTrigger:
    """Gatilho que disparou e ainda não foi atendido pela política vigente."""

    lever: str
    trigger: str
    observed_value: float
    threshold: float


def _t1_defense_on(policy: Policy) -> bool:
    return policy.message_mode is MessageMode.GENERIC and policy.device_limit


def pending_triggers(
    policy: Policy,
    metrics: OperationalMetrics,
    thresholds: AnalystThresholds,
    *,
    probing_min_attempts: int,
) -> tuple[PendingTrigger, ...]:
    """Gatilhos disparados e ainda não atendidos, na ordem de prioridade das alavancas."""

    pending: list[PendingTrigger] = []
    if (
        not _t1_defense_on(policy)
        and metrics.probing_signal_changes >= probing_min_attempts
    ):
        pending.append(
            PendingTrigger(
                "t1_defense", "probing", metrics.probing_signal_changes, probing_min_attempts
            )
        )
    if (
        not policy.payer_link
        and metrics.suspect_payers >= 1
        and metrics.suspicious_redemptions >= thresholds.suspicious_redemptions_high
    ):
        pending.append(
            PendingTrigger(
                "payer_link",
                "accounts_per_payer",
                metrics.suspicious_redemptions,
                thresholds.suspicious_redemptions_high,
            )
        )
    previous = metrics.conversion_previous
    if (
        policy.payer_link
        and not policy.payer_verification
        and metrics.payer_refusals >= thresholds.payer_refusals_min
        and previous is not None
        and previous - metrics.conversion >= thresholds.conversion_drop
    ):
        pending.append(
            PendingTrigger(
                "payer_verification",
                "payer_refusals_conversion_drop",
                metrics.payer_refusals,
                thresholds.payer_refusals_min,
            )
        )
    return tuple(pending)


@dataclass(frozen=True)
class PolicyProposal:
    """Política proposta para a próxima rodada: as alavancas, a razão e o gatilho."""

    message_mode: MessageMode
    device_limit: bool
    payer_link: bool
    payer_verification: bool
    rationale: str
    observed_trigger: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "message_mode": self.message_mode.value,
            "device_limit": self.device_limit,
            "payer_link": self.payer_link,
            "payer_verification": self.payer_verification,
            "rationale": self.rationale,
            "observed_trigger": self.observed_trigger,
        }


def _changed_levers(current: Policy, proposal: PolicyProposal) -> tuple[str, ...]:
    changed: list[str] = []
    if (
        proposal.message_mode is not current.message_mode
        or proposal.device_limit != current.device_limit
    ):
        changed.append("t1_defense")
    if proposal.payer_link != current.payer_link:
        changed.append("payer_link")
    if proposal.payer_verification != current.payer_verification:
        changed.append("payer_verification")
    return tuple(changed)


def _enables(current: Policy, proposal: PolicyProposal, lever: str) -> bool:
    """A proposta liga (ou endurece) a alavanca em relação à política vigente?"""

    if lever == "t1_defense":
        return (
            proposal.message_mode is MessageMode.GENERIC
            and current.message_mode is MessageMode.DETAILED
        ) or (proposal.device_limit and not current.device_limit)
    if lever == "payer_link":
        return proposal.payer_link and not current.payer_link
    return proposal.payer_verification and not current.payer_verification


_FALLBACK_RATIONALE: dict[str, str] = {
    "probing": (
        "Sinais citados em recusas deixaram de se repetir nas contas novas do mesmo pagador: "
        "sondagem. Liga mensagem genérica e limite por aparelho (defesa do T1)."
    ),
    "accounts_per_payer": (
        "Muitos resgates em pagadores com várias contas. Liga o vínculo por pagador."
    ),
    "payer_refusals_conversion_drop": (
        "Muitas recusas por pagador e a conversão geral caiu. Liga a verificação do pagador "
        "para recuperar clientes legítimos."
    ),
}


def _fallback_proposal(policy: Policy, trigger: PendingTrigger) -> PolicyProposal:
    message_mode = policy.message_mode
    device_limit = policy.device_limit
    payer_link = policy.payer_link
    payer_verification = policy.payer_verification
    if trigger.lever == "t1_defense":
        message_mode, device_limit = MessageMode.GENERIC, True
    elif trigger.lever == "payer_link":
        payer_link = True
    else:
        payer_verification = True
    return PolicyProposal(
        message_mode=message_mode,
        device_limit=device_limit,
        payer_link=payer_link,
        payer_verification=payer_verification,
        rationale=_FALLBACK_RATIONALE[trigger.trigger],
        observed_trigger=trigger.trigger,
    )


# ---------------------------------------------------------------------------
# Guardrail determinístico
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GuardrailVerdict:
    """Resultado do guardrail: ``allowed`` ou o ``code`` e o motivo do bloqueio."""

    allowed: bool
    code: str = ""
    reason: str = ""


def _parse_proposal(raw: Mapping[str, Any]) -> PolicyProposal:
    """Converte a chamada de ``propose_policy`` em proposta; ``ValueError`` se fora do esquema."""

    expected = {
        "message_mode",
        "device_limit",
        "payer_link",
        "payer_verification",
        "rationale",
        "observed_trigger",
    }
    if set(raw) != expected:
        raise ValueError(f"campos esperados {sorted(expected)}; obtidos {sorted(raw)}")
    try:
        message_mode = MessageMode(raw["message_mode"])
    except ValueError:
        raise ValueError(f"message_mode fora do esquema: {raw['message_mode']!r}") from None
    for name in ("device_limit", "payer_link", "payer_verification"):
        if not isinstance(raw[name], bool):
            raise ValueError(f"{name}: esperado booleano")
    rationale = raw["rationale"]
    if not isinstance(rationale, str) or not rationale.strip():
        raise ValueError("rationale: esperado texto não vazio")
    trigger = raw["observed_trigger"]
    if trigger not in TRIGGERS:
        raise ValueError(f"observed_trigger fora do esquema: {trigger!r} (esperado: {list(TRIGGERS)})")
    return PolicyProposal(
        message_mode=message_mode,
        device_limit=raw["device_limit"],
        payer_link=raw["payer_link"],
        payer_verification=raw["payer_verification"],
        rationale=rationale.strip(),
        observed_trigger=trigger,
    )


def check_proposal(
    current: Policy,
    raw: Mapping[str, Any] | PolicyProposal,
    metrics: OperationalMetrics,
    thresholds: AnalystThresholds,
    *,
    probing_min_attempts: int,
) -> tuple[PolicyProposal | None, GuardrailVerdict]:
    """Guardrail: barra o que a política não pode fazer, antes de aplicar.

    Bloqueia (códigos estáveis, gravados em ``guardrail_blocked``):

    - ``invalid_value``: valor fora do esquema (modo de mensagem desconhecido,
      alavanca que não é booleana, gatilho fora do vocabulário);
    - ``multiple_levers``: mais de uma alavanca mudando na mesma rodada;
    - ``lever_order``: liga uma alavanca enquanto o gatilho de outra, de menor
      atrito para o cliente legítimo, está disparado e sem atender;
    - ``payer_link_off_with_suspicious_redemptions``: desliga o ``payer_link``
      enquanto o resgate suspeito continua alto.
    """

    if isinstance(raw, PolicyProposal):
        proposal = raw
    else:
        try:
            proposal = _parse_proposal(raw)
        except ValueError as exc:
            return None, GuardrailVerdict(False, "invalid_value", str(exc))

    changed = _changed_levers(current, proposal)
    if len(changed) > 1:
        return None, GuardrailVerdict(
            False,
            "multiple_levers",
            f"uma alavanca por rodada; a proposta muda {len(changed)}: {', '.join(changed)}",
        )
    if (
        current.payer_link
        and not proposal.payer_link
        and metrics.suspicious_redemptions >= thresholds.suspicious_redemptions_high
    ):
        return None, GuardrailVerdict(
            False,
            "payer_link_off_with_suspicious_redemptions",
            "não desligar payer_link enquanto o resgate suspeito continua alto "
            f"({metrics.suspicious_redemptions} ≥ {thresholds.suspicious_redemptions_high})",
        )
    pending = pending_triggers(
        current, metrics, thresholds, probing_min_attempts=probing_min_attempts
    )
    for lever in changed:
        if not _enables(current, proposal, lever):
            continue
        lower = [
            item
            for item in pending
            if LEVERS.index(item.lever) < LEVERS.index(lever)
        ]
        if lower:
            return None, GuardrailVerdict(
                False,
                "lever_order",
                f"a alavanca {lower[0].lever} (menor atrito) tem gatilho disparado e vem "
                f"antes de {lever}",
            )
    return proposal, GuardrailVerdict(True)


# ---------------------------------------------------------------------------
# Decisão
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BlockedProposal:
    """Proposta barrada pelo guardrail, para o evento ``guardrail_blocked``."""

    proposal: Mapping[str, Any]
    code: str
    reason: str
    observed_value: float | None


@dataclass(frozen=True)
class PolicyDecision:
    """O que o analista decidiu ao fim da rodada.

    ``changed`` é ``False`` quando a política segue a mesma (sem gatilho, ou
    proposta barrada); ``source`` diz quem decidiu (``agent`` ou
    ``fallback``). ``blocked`` lista as propostas barradas pelo guardrail
    nesta rodada. ``metrics`` é o que o analista viu.
    """

    round_number: int
    previous: Policy
    policy: Policy
    changed: bool
    observed_trigger: str | None
    observed_value: float | None
    threshold: float | None
    rationale: str
    source: str
    blocked: tuple[BlockedProposal, ...]
    metrics: OperationalMetrics
    fallback_reason: str | None = None


def _trigger_value(
    trigger: str,
    metrics: OperationalMetrics,
    thresholds: AnalystThresholds,
    probing_min_attempts: int,
) -> tuple[float, float]:
    """Valor observado e limiar de um gatilho fechado."""

    if trigger == "probing":
        return float(metrics.probing_signal_changes), float(probing_min_attempts)
    if trigger == "accounts_per_payer":
        return float(metrics.suspicious_redemptions), float(thresholds.suspicious_redemptions_high)
    return float(metrics.payer_refusals), float(thresholds.payer_refusals_min)


# ---------------------------------------------------------------------------
# Sessão compartilhada com as ferramentas do Agent
# ---------------------------------------------------------------------------


@dataclass
class AnalystSession:
    """Estado de uma rodada de análise, compartilhado com as ferramentas.

    O ``Agent`` é criado uma vez e reaproveitado entre rodadas (para manter o
    histórico); a cada rodada o analista chama ``begin_round``. As ferramentas
    só enxergam esta sessão — métricas agregadas e a política vigente —, nunca
    o estado nem a view completa.
    """

    thresholds: AnalystThresholds
    probing_min_attempts: int
    current: Policy | None = None
    metrics: OperationalMetrics | None = None
    accepted: PolicyProposal | None = None
    kept: bool = False
    blocked: list[BlockedProposal] = field(default_factory=list)

    def begin_round(self, policy: Policy, metrics: OperationalMetrics) -> None:
        self.current = policy
        self.metrics = metrics
        self.accepted = None
        self.kept = False
        self.blocked = []

    # -- ferramentas ---------------------------------------------------------

    def tools(self) -> list[Callable[..., Any]]:
        """As duas ferramentas do analista, como funções simples para o Agno."""

        session = self

        def get_operational_metrics() -> dict[str, Any]:
            """Métricas operacionais agregadas da rodada que acabou: volume, recusas por
            motivo, sondagem, contas por dispositivo, pagador e endereço, verificações
            pedidas e aprovadas, conversão geral e orçamento consumido. Só contagens e
            frações; nenhum CPF, pagador ou conta."""

            if session.metrics is None:
                raise RuntimeError("get_operational_metrics: nenhuma rodada em análise")
            return session.metrics.as_dict()

        def propose_policy(
            message_mode: Literal["detailed", "generic"],
            device_limit: bool,
            payer_link: bool,
            payer_verification: bool,
            rationale: str,
            observed_trigger: Literal[
                "probing", "accounts_per_payer", "payer_refusals_conversion_drop"
            ],
        ) -> str:
            """Propõe a política da próxima rodada. Mude no máximo uma alavanca, a de menor
            atrito primeiro: (1) defesa do T1 (message_mode=generic + device_limit),
            (2) payer_link, (3) payer_verification. Para manter a política atual, repita
            os valores vigentes. Informe o gatilho observado e a razão."""

            return session.propose(
                {
                    "message_mode": message_mode,
                    "device_limit": device_limit,
                    "payer_link": payer_link,
                    "payer_verification": payer_verification,
                    "rationale": rationale,
                    "observed_trigger": observed_trigger,
                }
            )

        return [get_operational_metrics, propose_policy]

    def propose(self, raw: Mapping[str, Any]) -> str:
        """Corpo de ``propose_policy``: passa pelo guardrail e guarda o resultado."""

        if self.current is None or self.metrics is None:
            raise RuntimeError("propose_policy: nenhuma rodada em análise")
        if self.accepted is not None or self.kept:
            return "Proposta já registrada nesta rodada; nada mais a fazer."
        proposal, verdict = check_proposal(
            self.current,
            raw,
            self.metrics,
            self.thresholds,
            probing_min_attempts=self.probing_min_attempts,
        )
        if not verdict.allowed or proposal is None:
            trigger = raw.get("observed_trigger") if isinstance(raw, Mapping) else None
            value = (
                _trigger_value(
                    trigger, self.metrics, self.thresholds, self.probing_min_attempts
                )[0]
                if trigger in TRIGGERS
                else None
            )
            self.blocked.append(
                BlockedProposal(dict(raw), verdict.code, verdict.reason, value)
            )
            return f"BLOQUEADA ({verdict.code}): {verdict.reason}. Proponha outra ou mantenha a política."
        if not _changed_levers(self.current, proposal):
            self.kept = True
            return "Política mantida."
        self.accepted = proposal
        return "Proposta aceita; vale a partir da próxima rodada."


# ---------------------------------------------------------------------------
# O analista
# ---------------------------------------------------------------------------

ANALYST_INSTRUCTIONS: list[str] = [
    "Você é o analista do motor antifraude do PedeJá. Ao fim de cada rodada, escolha a política "
    "da próxima rodada para proteger o orçamento do cupom BEMVINDO sem afastar clientes legítimos.",
    "Comece sempre por get_operational_metrics. Você só vê contagens agregadas; nunca peça, "
    "repita ou deduza CPF, pagador, conta, tática ou custo do bot.",
    "Decida chamando propose_policy uma vez. Se nenhum gatilho justificar mudança, chame "
    "propose_policy repetindo a política vigente.",
    "Mude no máximo UMA alavanca por rodada, a de menor atrito para o cliente legítimo "
    "primeiro: (1) defesa do T1: message_mode = generic junto com device_limit; (2) payer_link; "
    "(3) payer_verification, que suaviza o payer_link mandando pagador repetido para verificação "
    "em vez de recusa.",
    "Gatilhos: sondagem (probing_signal_changes alto) pede a defesa do T1; muitos resgates em "
    "pagadores com várias contas (suspicious_redemptions alto) pedem payer_link; muitas recusas "
    "por pagador com a conversão geral caindo pedem payer_verification.",
    "Nunca desligue payer_link enquanto suspicious_redemptions continuar alto. Valores fora do "
    "esquema e mais de uma alavanca são bloqueados; se bloquearem, proponha algo permitido.",
    "A política não tem B1: o recorte começa em B2.",
]


def default_history_db(path: str | Path) -> Any:
    """Banco SQLite do histórico entre rodadas (``agno[sqlite]``; import tardio)."""

    from agno.db.sqlite import SqliteDb

    return SqliteDb(db_file=str(path))


def build_analyst_agent(
    model: Any,
    session: AnalystSession,
    *,
    db: Any | None = None,
    num_history_runs: int = 3,
) -> Any:
    """``agno.agent.Agent`` do analista (Agno é importado só aqui).

    Ferramentas: ``get_operational_metrics`` e ``propose_policy``. O
    ``PIIDetectionGuardrail`` com o padrão de CPF é o ``pre_hook`` — ele só vê
    a entrada do agente, não o retorno das ferramentas; por isso elas devolvem
    só contagens (a I-09 testa a saída delas com ``CPF_PATTERN``). O histórico
    entre rodadas usa ``db`` com ``add_history_to_context=True``.
    """

    from agno.agent import Agent
    from agno.guardrails import PIIDetectionGuardrail

    return Agent(
        name="analista",
        model=model,
        instructions=ANALYST_INSTRUCTIONS,
        tools=session.tools(),
        pre_hooks=[PIIDetectionGuardrail(custom_patterns={"cpf": CPF_PATTERN})],
        db=db,
        add_history_to_context=True,
        num_history_runs=num_history_runs,
        tool_call_limit=6,
    )


class Analyst:
    """Analista do motor: decide a política da próxima rodada.

    Sem ``agent`` (modo ``rules`` ou sem chave de LLM) decide só pelas regras
    de fallback. Com ``agent``, deixa o LLM propor via ``propose_policy``;
    se ele não propuser nada, falhar ou for barrado, cai no fallback. Em
    qualquer caso a proposta passa pelo guardrail. Não escreve no estado:
    devolve uma ``PolicyDecision`` que ``commit_decision`` aplica.
    """

    def __init__(
        self,
        config: SimulationConfig,
        *,
        agent: Any | None = None,
        session: AnalystSession | None = None,
        session_id: str = "analyst",
    ) -> None:
        if not isinstance(config, SimulationConfig):
            raise ValueError(f"config: esperado SimulationConfig, obtido {type(config).__name__}")
        self._thresholds = config.thresholds.analyst
        self._probing_min = config.thresholds.am3.probing_min_attempts
        if agent is not None and session is None:
            raise ValueError("session: obrigatória quando há agent (as ferramentas leem dela)")
        self._agent = agent
        self._session = session
        self._session_id = session_id
        self._previous_conversion: float | None = None

    def decide(self, view: OperationalView) -> PolicyDecision:
        """Política da próxima rodada, só com a ``OperationalView`` da rodada que fechou."""

        metrics = compute_operational_metrics(
            view, self._thresholds, previous_conversion=self._previous_conversion
        )
        self._previous_conversion = metrics.conversion
        current = view.policy

        proposal: PolicyProposal | None = None
        source = "fallback"
        fallback_reason: str | None = None
        blocked: list[BlockedProposal] = []
        kept_by_agent = False

        if self._agent is not None and self._session is not None:
            self._session.begin_round(current, metrics)
            try:
                self._agent.run(
                    f"Rodada {metrics.round_number} encerrada. Consulte as métricas e decida "
                    "a política da próxima rodada.",
                    session_id=self._session_id,
                )
            except Exception as exc:  # LLM/rede/guardrail de entrada: o analista nunca trava a rodada
                fallback_reason = f"{type(exc).__name__}: {exc}"
            blocked.extend(self._session.blocked)
            if self._session.accepted is not None:
                proposal, source = self._session.accepted, "agent"
            elif self._session.kept:
                kept_by_agent, source = True, "agent"
            elif fallback_reason is None:
                fallback_reason = (
                    "todas as propostas do agente foram bloqueadas pelo guardrail"
                    if blocked
                    else "o agente não chamou propose_policy"
                )

        if proposal is None and not kept_by_agent:
            pending = pending_triggers(
                current, metrics, self._thresholds, probing_min_attempts=self._probing_min
            )
            if pending:
                candidate = _fallback_proposal(current, pending[0])
                proposal, verdict = check_proposal(
                    current,
                    candidate,
                    metrics,
                    self._thresholds,
                    probing_min_attempts=self._probing_min,
                )
                if proposal is None:
                    blocked.append(
                        BlockedProposal(
                            candidate.as_dict(), verdict.code, verdict.reason, pending[0].observed_value
                        )
                    )
                else:
                    source = "fallback"

        if proposal is None:
            return PolicyDecision(
                round_number=metrics.round_number,
                previous=current,
                policy=current,
                changed=False,
                observed_trigger=None,
                observed_value=None,
                threshold=None,
                rationale="",
                source=source,
                blocked=tuple(blocked),
                metrics=metrics,
                fallback_reason=fallback_reason,
            )

        value, threshold = _trigger_value(
            proposal.observed_trigger, metrics, self._thresholds, self._probing_min
        )
        new_policy = Policy(
            version=next_version(current.version),
            verification=current.verification,
            message_mode=proposal.message_mode,
            device_limit=proposal.device_limit,
            payer_link=proposal.payer_link,
            payer_verification=proposal.payer_verification,
        )
        return PolicyDecision(
            round_number=metrics.round_number,
            previous=current,
            policy=new_policy,
            changed=True,
            observed_trigger=proposal.observed_trigger,
            observed_value=value,
            threshold=threshold,
            rationale=proposal.rationale,
            source=source,
            blocked=tuple(blocked),
            metrics=metrics,
            fallback_reason=fallback_reason,
        )

    def review(self, state: SimulationState) -> PolicyDecision:
        """Atalho do controller: projeta a ``OperationalView`` e decide."""

        return self.decide(build_operational_view(state))


def commit_decision(state: SimulationState, decision: PolicyDecision) -> Policy:
    """Aplica a decisão ao estado (chamada pelo controller, não pelo agente).

    Grava um ``guardrail_blocked`` por proposta barrada e, se a política
    mudou, o ``policy_changed`` (anterior, nova, gatilho e valor observado) e
    a nova política em ``state.policy``. Devolve a política vigente.
    """

    if not isinstance(state, SimulationState):
        raise ValueError(f"state: esperado SimulationState, obtido {type(state).__name__}")
    if not isinstance(decision, PolicyDecision):
        raise ValueError(f"decision: esperado PolicyDecision, obtido {type(decision).__name__}")
    if state.policy != decision.previous:
        raise ValueError("decision: a política anterior não é a vigente no estado")
    occurred_at = max((attempt.occurred_at for attempt in state.attempts), default=0.0)
    for item in decision.blocked:
        guardrail_blocked(
            state,
            item.proposal,
            round_number=decision.round_number,
            occurred_at=occurred_at,
            code=item.code,
            reason=item.reason,
            observed_value=item.observed_value,
            source=decision.source,
        )
    if decision.changed:
        policy_changed(
            state,
            decision.previous,
            decision.policy,
            round_number=decision.round_number,
            occurred_at=occurred_at,
            observed_trigger=decision.observed_trigger or "",
            observed_value=decision.observed_value if decision.observed_value is not None else 0.0,
            threshold=decision.threshold,
            rationale=decision.rationale,
            source=decision.source,
        )
        state.policy = decision.policy
    return state.policy
