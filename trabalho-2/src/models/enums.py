"""Vocabulários fechados do domínio (ADR-011 §4; Trabalho 1 §6.3).

Enumerações com valores em inglês (AGENTS.md §5), estáveis entre rodadas e
serializáveis direto no log de eventos em JSONL (ADR-005 §5). O vocabulário
público de resultados é fechado por contrato: a mensagem exibida pode ficar
genérica com o redesenho da AM3 sem mudar estes valores (ADR-011 §4).
"""

from __future__ import annotations

from enum import StrEnum


class Mode(StrEnum):
    """Modo de execução do bot: regras determinísticas ou LLM (ADR-003).

    Espelha ``modes.run`` em ``config/scenarios.json`` (ADR-005 §3). Só o
    modo ``llm`` faz chamadas externas; a suíte padrão roda em ``rules``.
    """

    LLM = "llm"
    RULES = "rules"


class MessageMode(StrEnum):
    """Como o motor redige a resposta pública de uma recusa (controle da AM3).

    ``detailed`` diz o motivo; ``generic`` usa uma mensagem neutra. O
    vocabulário de ``Outcome`` não muda entre os dois (ADR-011 §4).
    """

    DETAILED = "detailed"
    GENERIC = "generic"


class VerificationLevel(StrEnum):
    """Nível de verificação do motor: leve (B1) ou rígida (B2)."""

    B1 = "b1"
    B2 = "b2"


class Outcome(StrEnum):
    """Vocabulário público fechado do resultado de uma tentativa (ADR-011 §4).

    ``verification_required`` e ``rate_limited`` são recusas com semântica
    própria; o texto exibido pode mudar entre mensagem detalhada e genérica,
    o vocabulário não.
    """

    ACCEPTED = "accepted"
    COUPON_ALREADY_USED = "coupon_already_used"
    VERIFICATION_REQUIRED = "verification_required"
    RATE_LIMITED = "rate_limited"


class EventType(StrEnum):
    """Eventos canônicos do log append-only (Trabalho 1 §6.3; ADR-005 §5).

    ``bot_strategy_changed`` e ``bot_cost_recorded`` são exclusivos do
    avaliador e nunca são projetados ao motor (ADR-006 §1).
    """

    SIGNUP_STARTED = "signup_started"
    SIGNUP_COMPLETED = "signup_completed"
    SIGNUP_ABANDONED = "signup_abandoned"
    RELATION_DETECTED = "relation_detected"
    VERIFICATION_REQUESTED = "verification_requested"
    VERIFICATION_COMPLETED = "verification_completed"
    ORDER_STARTED = "order_started"
    ORDER_COMPLETED = "order_completed"
    ORDER_ABANDONED = "order_abandoned"
    COUPON_DECIDED = "coupon_decided"
    PROBING_SUSPECTED = "probing_suspected"
    LIMIT_TRIGGERED = "limit_triggered"
    COOLDOWN_IMPOSED = "cooldown_imposed"
    REDEMPTION_COMPLETED = "redemption_completed"
    BUDGET_ALERT = "budget_alert"
    CONTESTATION_OPENED = "contestation_opened"
    CONTESTATION_RESOLVED = "contestation_resolved"
    ROUND_CLOSED = "round_closed"
    POLICY_CHANGED = "policy_changed"
    GUARDRAIL_BLOCKED = "guardrail_blocked"
    BOT_STRATEGY_CHANGED = "bot_strategy_changed"
    BOT_COST_RECORDED = "bot_cost_recorded"
    TACTIC_CHOSEN = "tactic_chosen"


class ContestationStatus(StrEnum):
    """Ciclo de vida de uma contestação aberta pelo canal da AM3."""

    OPEN = "open"
    UPHELD = "upheld"
    REVERTED = "reverted"


class TacticId(StrEnum):
    """Catálogo fechado de táticas do bot no recorte AM2 → AM3 (I-03).

    Espelha os ids de ``tactics.catalog`` e ``costs.tactics`` em
    ``config/scenarios.json``; incluir uma tática nova exige estender este
    enum. A tática nunca aparece nos sinais da conta nem no ``Attempt``: o
    vínculo tentativa → tática fica no ``AttackLedger`` (ADR-006).

    - ``sms_cpf``: SMS virtual e CPF vazado novos, aparelho reaproveitado;
    - ``sms_cpf_emulator``: o mesmo, com aparelho emulado novo por conta;
    - ``mule``: laranja que empresta CPF e pagamento reais.
    """

    SMS_CPF = "sms_cpf"
    SMS_CPF_EMULATOR = "sms_cpf_emulator"
    MULE = "mule"


class Label(StrEnum):
    """Rótulo de verdade de campo, exclusivo do avaliador (ADR-006 §1).

    Vive no ``SimulationState`` só para a ``EvaluationView``; nunca é
    projetado ao bot, ao motor ou ao analista.
    """

    FRAUDULENT = "fraudulent"
    LEGITIMATE = "legitimate"