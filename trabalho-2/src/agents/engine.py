<<<<<<< HEAD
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
=======
"""Motor antifraude: regras determinísticas por tentativa (I-05; ADR-015).

Cada tentativa é decidida entre opções fixas — aceitar, recusar, pedir
verificação ou limitar —, então o motor é código determinístico, sem RNG e
sem LLM (aula 11: determinístico quando possível). A política aplicada vem do
analista (I-06) pela ``Policy``; os limites numéricos vêm de
``thresholds.am3`` da configuração.

O motor só enxerga a ``OperationalView`` (ADR-006): sinais e histórico, sem
rótulos, tática nem custo do bot. Ele não escreve nada — nem contas, nem
eventos, nem janelas de limite; quem aplica a decisão é o checkout.

Regras, na ordem em que são avaliadas:

1. **B2 (fixa):** telefone, CPF ou aparelho já usado **em outra conta** →
   recusa. Os sinais da própria conta, gravados no cadastro antes da
   decisão, não contam.
2. **``payer_link``:** pagador já usado em outra conta, ou pagador diferente
   do CPF da conta → recusa; com ``payer_verification`` ligado, vira pedido de
   verificação (é a chave que o analista usa para suavizar a defesa).
3. **``device_limit``:** no máximo ``attempt_limit`` tentativas por aparelho
   em ``attempt_window_hours`` horas simuladas → limita. Sob a B2, que já
   recusa aparelho repetido em outra conta, ele não acrescenta recusa nova;
   fica porque é a defesa do T1 que o professor criticou (ADR-015).

``message_mode`` decide a resposta pública: ``detailed`` diz o motivo;
``generic`` nunca diz. O motivo real fica sempre em ``internal_reason``. A
função de guarda ``check_public_message`` garante que uma mensagem genérica
não cite CPF, telefone, aparelho, endereço ou pagador.

A sondagem não é regra por tentativa (cada conta do bot muda vários sinais):
vira métrica entre rodadas do analista (I-06).
>>>>>>> origin/dev
"""

from __future__ import annotations

import math
import random
<<<<<<< HEAD

from models.config import Am3Thresholds, SimulationConfig
from models.entities import Attempt, Decision, Policy, SimulationState
from models.enums import MessageMode, Outcome, VerificationLevel
from models.observations import OperationalView, build_operational_view

__all__ = [
    "B2_SIGNALS",
    "DETAILED_MESSAGES",
    "GENERIC_MESSAGES",
    "RuleEngine",
=======
import unicodedata
from dataclasses import dataclass

from models.checkout import device_window_key
from models.config import Am3Thresholds, SimulationConfig
from models.entities import Attempt, Decision, Policy
from models.enums import MessageMode, Outcome
from models.observations import OperationalView

__all__ = [
    "B2_SIGNALS",
    "GENERIC_MESSAGES",
    "RuleEngine",
    "check_public_message",
>>>>>>> origin/dev
    "device_window_key",
    "draw_verification",
]

<<<<<<< HEAD

#: Sinais comparados pela B2 entre contas. Endereço fica de fora (P3:
#: famílias e repúblicas dividem endereço — Trabalho 1 §1.3).
B2_SIGNALS: tuple[str, ...] = ("phone", "cpf", "device_id")


=======
#: Sinais que a B2 compara entre contas (o endereço fica de fora: famílias e
#: repúblicas dividem endereço — P3).
B2_SIGNALS: tuple[str, ...] = ("phone", "cpf", "device_id")

#: Respostas públicas com o motivo (``message_mode = detailed``).
>>>>>>> origin/dev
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

<<<<<<< HEAD

=======
#: Respostas públicas sem o motivo (``message_mode = generic``): uma por
#: resultado, iguais para qualquer sinal.
>>>>>>> origin/dev
GENERIC_MESSAGES: dict[Outcome, str] = {
    Outcome.ACCEPTED: "Cupom aplicado.",
    Outcome.COUPON_ALREADY_USED: "Não foi possível aplicar o cupom a este pedido.",
    Outcome.VERIFICATION_REQUIRED: "Precisamos confirmar alguns dados para liberar o cupom.",
    Outcome.RATE_LIMITED: "Cupom temporariamente indisponível. Tente novamente mais tarde.",
}

<<<<<<< HEAD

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
=======
#: Termos que uma mensagem genérica não pode conter (comparação sem acento).
_REVEALING_TERMS: tuple[str, ...] = (
    "cpf",
    "telefone",
    "celular",
    "sms",
    "aparelho",
    "dispositivo",
    "device",
    "endereco",
    "pagador",
    "pagamento",
    "paga",
    "titular",
)


def _fold(text: str) -> str:
    """Minúsculas sem acento, para comparar termos."""

    normalized = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def check_public_message(message: str, policy: Policy) -> str:
    """Função de guarda: mensagem genérica não pode revelar o sinal.

    Devolve a mensagem quando está ok; levanta ``ValueError`` se, com
    ``message_mode = generic``, ela citar CPF, telefone, aparelho, endereço ou
    pagador.
    """

    if policy.message_mode is MessageMode.GENERIC:
        folded = _fold(message)
        words = set("".join(c if c.isalnum() else " " for c in folded).split())
        leaked = [term for term in _REVEALING_TERMS if term in words]
        if leaked:
            raise ValueError(
                f"public_message: mensagem genérica revela o sinal ({leaked[0]!r})"
            )
    return message


def draw_verification(rng: random.Random, pass_rate: float) -> bool:
    """Sorteia se o cliente passa na verificação (lado do cliente, I-05).

    Quem chama é o executor, com o RNG do ator: o legítimo (e o laranja, que
    é uma pessoa real) usa ``verification.legit_pass_rate``; a conta do bot
    sem laranja usa ``verification.bot_pass_rate``. O motor não sorteia nada.
>>>>>>> origin/dev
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


<<<<<<< HEAD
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
=======
@dataclass(frozen=True)
class RuleEngine:
    """Motor determinístico que implementa ``models.checkout.DecisionEngine``."""

    thresholds: Am3Thresholds

    @classmethod
    def from_config(cls, config: SimulationConfig) -> RuleEngine:
        """Motor com os limites de ``thresholds.am3`` da configuração."""

>>>>>>> origin/dev
        if not isinstance(config, SimulationConfig):
            raise ValueError(f"config: esperado SimulationConfig, obtido {type(config).__name__}")
        return cls(thresholds=config.thresholds.am3)

<<<<<<< HEAD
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
=======
    # -- decisão ------------------------------------------------------------

    def decide(self, attempt: Attempt, view: OperationalView, policy: Policy) -> Decision:
        """Decide a tentativa só com a ``OperationalView`` e a política."""

        if not isinstance(attempt, Attempt):
            raise ValueError(f"attempt: esperado Attempt, obtido {type(attempt).__name__}")
        if not isinstance(view, OperationalView):
            raise ValueError(
                f"view: esperado OperationalView, obtido {type(view).__name__} "
                "(o motor nunca recebe o SimulationState inteiro)"
>>>>>>> origin/dev
            )
        if not isinstance(policy, Policy):
            raise ValueError(f"policy: esperado Policy, obtido {type(policy).__name__}")

<<<<<<< HEAD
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

=======
        # 1. B2: telefone, CPF ou aparelho repetido em outra conta.
        for kind in B2_SIGNALS:
            if self._used_by_other_account(view, kind, getattr(attempt.signals, kind), attempt):
                return self._decision(
                    attempt, policy, Outcome.COUPON_ALREADY_USED, kind, f"b2:{kind}_repeated"
                )

        # 2. Vínculo por pagador.
>>>>>>> origin/dev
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
<<<<<<< HEAD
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
=======
                    attempt, policy, Outcome.COUPON_ALREADY_USED, reason, f"payer_link:{reason}"
                )

        # 3. Limite por aparelho na janela (só leitura de limit_windows).
        if policy.device_limit and self._device_limit_reached(view, attempt):
            return self._decision(
                attempt, policy, Outcome.RATE_LIMITED, "device_limit", "device_limit:reached"
            )

        return self._decision(attempt, policy, Outcome.ACCEPTED, "accepted", "accepted")
>>>>>>> origin/dev

    # -- regras -------------------------------------------------------------

    @staticmethod
    def _used_by_other_account(
        view: OperationalView, kind: str, value: str, attempt: Attempt
    ) -> bool:
        accounts = view.seen_signals.get(kind, {}).get(value, ())
        return any(account_id != attempt.account_id for account_id in accounts)

    def _device_limit_reached(self, view: OperationalView, attempt: Attempt) -> bool:
<<<<<<< HEAD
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

=======
        window = view.limit_windows.get(device_window_key(attempt.signals.device_id), ())
        start = attempt.occurred_at - self.thresholds.attempt_window_hours
        recent = [instant for instant in window if start < instant <= attempt.occurred_at]
        return len(recent) >= self.thresholds.attempt_limit

>>>>>>> origin/dev
    # -- resposta -----------------------------------------------------------

    @staticmethod
    def _decision(
        attempt: Attempt,
        policy: Policy,
        outcome: Outcome,
        message_key: str,
        internal_reason: str,
    ) -> Decision:
<<<<<<< HEAD
        message = (
            GENERIC_MESSAGES[outcome]
            if policy.message_mode is MessageMode.GENERIC
            else DETAILED_MESSAGES[message_key]
        )
        return Decision(
            attempt_id=attempt.attempt_id,
            outcome=outcome,
            public_message=message,
=======
        if policy.message_mode is MessageMode.GENERIC:
            message = GENERIC_MESSAGES[outcome]
        else:
            message = DETAILED_MESSAGES[message_key]
        return Decision(
            attempt_id=attempt.attempt_id,
            outcome=outcome,
            public_message=check_public_message(message, policy),
>>>>>>> origin/dev
            internal_reason=internal_reason,
            policy_version=policy.version,
        )
