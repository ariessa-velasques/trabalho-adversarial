"""Motor antifraude determinístico — fallback da I-05 (ADR-006; ADR-011).

O motor decide uma tentativa por vez a partir da ``OperationalView`` e da
``Policy`` vigente: aceitar, recusar, pedir verificação ou limitar. Ele não
usa RNG nem LLM (aula 11: determinístico sempre que possível) e não escreve
contas, eventos, orçamento nem decisões — o checkout aplica o resultado.

Regras do fallback, na ordem:

1. **B2:** telefone, CPF ou aparelho já visto em outra conta → recusa;
2. **vínculo por pagador:** pagador repetido em outra conta ou diferente do
   CPF da conta → recusa, ou pedido de verificação com ``payer_verification``;
3. **limite por aparelho:** ``attempt_limit`` tentativas na janela de
   ``attempt_window_hours`` horas simuladas → ``rate_limited``.

O motor mantém a própria janela de limite em ``state.limit_windows`` (contrato
do ``DecisionEngine``). O sorteio da verificação fica no executor, com o RNG
do ator, em ``draw_verification`` (I-05).
"""

from __future__ import annotations

import math
import random

from models.config import Am3Thresholds, SimulationConfig
from models.entities import Attempt, Decision, Policy, SimulationState
from models.enums import MessageMode, Outcome, VerificationLevel
from models.observations import OperationalView, build_operational_view

__all__ = [
    "B2_SIGNALS",
    "DETAILED_MESSAGES",
    "GENERIC_MESSAGES",
    "RuleEngine",
    "device_window_key",
    "draw_verification",
]


#: Sinais comparados pela B2 entre contas. Endereço fica de fora (P3:
#: famílias e repúblicas dividem endereço — Trabalho 1 §1.3).
B2_SIGNALS: tuple[str, ...] = ("phone", "cpf", "device_id")


DETAILED_MESSAGES: dict[str, str] = {
    "accepted": "Cupom aplicado.",
    "phone": "Este telefone já foi usado em outra conta.",
    "cpf": "Este CPF já foi usado em outra conta.",
    "device_id": "Este aparelho já foi usado em outra conta.",
    "payer_repeated": "Este pagador já foi usado em outra conta.",
    "payer_differs": "O pagamento precisa sair do CPF titular da conta.",
    "payer_verification": "Precisamos confirmar quem paga o pedido para liberar o cupom.",
    "device_limit": "Muitas tentativas neste aparelho. Tente novamente mais tarde.",
}


GENERIC_MESSAGES: dict[Outcome, str] = {
    Outcome.ACCEPTED: "Cupom aplicado.",
    Outcome.COUPON_ALREADY_USED: "Não foi possível aplicar o cupom a este pedido.",
    Outcome.VERIFICATION_REQUIRED: "Precisamos confirmar alguns dados para liberar o cupom.",
    Outcome.RATE_LIMITED: "Cupom temporariamente indisponível. Tente novamente mais tarde.",
}


def device_window_key(device_id: str) -> str:
    """Chave da janela de limite de um aparelho (ADR-011 §7; I-05)."""

    if not isinstance(device_id, str) or not device_id.strip():
        raise ValueError("device_id: esperado texto não vazio")
    return f"device_id:{device_id}"


def draw_verification(rng: random.Random, pass_rate: float) -> bool:
    """Sorteia se o cliente passa na verificação pedida (lado do ator, I-05).

    Quem chama é o executor, com o RNG do ator: clientes legítimos (e o
    laranja, que é uma pessoa real) usam ``verification.legit_pass_rate``; a
    conta do bot sem laranja usa ``verification.bot_pass_rate``. O motor não
    sorteia nada.
    """

    if not isinstance(rng, random.Random):
        raise ValueError("rng: esperado random.Random")
    if (
        not isinstance(pass_rate, (int, float))
        or isinstance(pass_rate, bool)
        or not math.isfinite(pass_rate)
        or not 0 <= pass_rate <= 1
    ):
        raise ValueError("pass_rate: esperado fração entre 0 e 1")
    return rng.random() < pass_rate


class RuleEngine:
    """Motor determinístico que implementa ``models.checkout.DecisionEngine``.

    Aceita tanto ``decide(attempt, state)`` (contrato atual do checkout)
    quanto ``decide(attempt, view, policy)`` (forma que a I-05 usará). Isso
    mantém a base funcional antes do merge da I-05 sem acoplar o controller a
    um dos dois formatos.
    """

    def __init__(self, thresholds: Am3Thresholds) -> None:
        self.thresholds = thresholds

    @classmethod
    def from_config(cls, config: SimulationConfig) -> RuleEngine:
        if not isinstance(config, SimulationConfig):
            raise ValueError(f"config: esperado SimulationConfig, obtido {type(config).__name__}")
        return cls(thresholds=config.thresholds.am3)

    def decide(
        self,
        attempt: Attempt,
        state_or_view: SimulationState | OperationalView,
        policy: Policy | None = None,
    ) -> Decision:
        """Decide a tentativa; o estado inteiro nunca chega às regras."""

        if not isinstance(attempt, Attempt):
            raise ValueError(f"attempt: esperado Attempt, obtido {type(attempt).__name__}")

        state: SimulationState | None
        if isinstance(state_or_view, SimulationState):
            state = state_or_view
            view = build_operational_view(state)
            if policy is None:
                policy = state.policy
        elif isinstance(state_or_view, OperationalView):
            state = None
            view = state_or_view
            if policy is None:
                policy = view.policy
        else:
            raise ValueError(
                "state_or_view: esperado SimulationState ou OperationalView, "
                f"obtido {type(state_or_view).__name__}"
            )
        if not isinstance(policy, Policy):
            raise ValueError(f"policy: esperado Policy, obtido {type(policy).__name__}")

        if state is not None:
            # A janela entra antes da decisão para a próxima tentativa do
            # mesmo aparelho; o instante corrente fica fora da contagem
            # (comparação estritamente menor em ``_device_limit_reached``).
            self._remember_attempt(state, attempt)

        if policy.verification is VerificationLevel.B2:
            for kind in B2_SIGNALS:
                if self._used_by_other_account(
                    view, kind, getattr(attempt.signals, kind), attempt
                ):
                    return self._decision(
                        attempt,
                        policy,
                        Outcome.COUPON_ALREADY_USED,
                        kind,
                        f"b2:{kind}_repeated",
                    )

        if policy.payer_link:
            signals = attempt.signals
            if self._used_by_other_account(view, "payer_id", signals.payer_id, attempt):
                reason = "payer_repeated"
            elif signals.payer_id != signals.cpf:
                reason = "payer_differs"
            else:
                reason = None
            if reason is not None:
                if policy.payer_verification:
                    return self._decision(
                        attempt,
                        policy,
                        Outcome.VERIFICATION_REQUIRED,
                        "payer_verification",
                        f"payer_link:{reason}:verification",
                    )
                return self._decision(
                    attempt,
                    policy,
                    Outcome.COUPON_ALREADY_USED,
                    reason,
                    f"payer_link:{reason}",
                )

        if policy.device_limit and self._device_limit_reached(view, attempt):
            return self._decision(
                attempt,
                policy,
                Outcome.RATE_LIMITED,
                "device_limit",
                "device_limit:reached",
            )
        return self._decision(
            attempt, policy, Outcome.ACCEPTED, "accepted", "accepted"
        )

    # -- regras -------------------------------------------------------------

    @staticmethod
    def _used_by_other_account(
        view: OperationalView, kind: str, value: str, attempt: Attempt
    ) -> bool:
        accounts = view.seen_signals.get(kind, {}).get(value, ())
        return any(account_id != attempt.account_id for account_id in accounts)

    def _device_limit_reached(self, view: OperationalView, attempt: Attempt) -> bool:
        window = view.limit_windows.get(
            device_window_key(attempt.signals.device_id), ()
        )
        start = attempt.occurred_at - self.thresholds.attempt_window_hours
        recent = [instant for instant in window if start < instant < attempt.occurred_at]
        return len(recent) >= self.thresholds.attempt_limit

    @staticmethod
    def _remember_attempt(state: SimulationState, attempt: Attempt) -> None:
        """Grava a janela do aparelho (contrato do motor no checkout atual)."""

        key = device_window_key(attempt.signals.device_id)
        window = state.limit_windows.get(key, ())
        if attempt.occurred_at not in window:
            state.limit_windows[key] = (*window, attempt.occurred_at)

    # -- resposta -----------------------------------------------------------

    @staticmethod
    def _decision(
        attempt: Attempt,
        policy: Policy,
        outcome: Outcome,
        message_key: str,
        internal_reason: str,
    ) -> Decision:
        message = (
            GENERIC_MESSAGES[outcome]
            if policy.message_mode is MessageMode.GENERIC
            else DETAILED_MESSAGES[message_key]
        )
        return Decision(
            attempt_id=attempt.attempt_id,
            outcome=outcome,
            public_message=message,
            internal_reason=internal_reason,
            policy_version=policy.version,
        )
