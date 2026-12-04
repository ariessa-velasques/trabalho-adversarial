"""Entidades de domínio do simulador (ADR-005 §1).

Dataclasses tipadas compartilhadas por bot, motor, controller e avaliador —
sem negociação de dicionários crus (ADR-006 §2). O ``SimulationState`` é o
agregado mutável possuído pelo ``controllers/rounds.py`` e passado
explicitamente aos componentes; não existe singleton nem estado global
(ADR-005 §2). As transições de conta são imutáveis: cada método devolve uma
nova instância, e a inelegibilidade após a primeira compra é permanente,
verificada em ``__post_init__`` (ADR-011 §6).

Separação de informação (ADR-006): nenhuma entidade carrega rótulo
("fraudulento"/"legítimo"), o mapa pessoa↔conta ou o custo do bot. O mapa
pertence a ``models/scenarios.py`` e o custo do bot entra como payload do
evento ``bot_cost_recorded``; ambos chegam somente ao avaliador, pelas
projeções. A tática não aparece em ``Attempt``: o vínculo tentativa → tática
e o custo ficam no ``AttackLedger``, visto só pelo próprio bot (as próprias
linhas) e pelo avaliador (ADR-006; ADR-012 §8; I-03).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Mapping

from models.enums import EventType, Label, MessageMode, Outcome, TacticId, VerificationLevel


# ---------------------------------------------------------------------------
# Primitivas de validação estrutural
# ---------------------------------------------------------------------------


def _require_text(value: str, name: str) -> None:
    """Falha se o texto for vazio ou só espaços."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name}: esperado texto não vazio")


def _require_number(value: float, name: str) -> None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{name}: esperado número")
    if not math.isfinite(value):
        raise ValueError(f"{name}: esperado número finito")


def _require_positive(value: float, name: str) -> None:
    """Falha se o valor não for número finito estritamente positivo."""

    _require_number(value, name)
    if value <= 0:
        raise ValueError(f"{name}: esperado número finito maior que zero")


def _require_non_negative(value: float, name: str) -> None:
    """Falha se o valor não for número finito maior ou igual a zero."""

    _require_number(value, name)
    if value < 0:
        raise ValueError(f"{name}: esperado número finito maior ou igual a zero")


def _require_positive_int(value: int, name: str) -> None:
    """Falha se o valor não for inteiro maior ou igual a 1."""

    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(f"{name}: esperado inteiro maior ou igual a 1")


def _require_enum(value: object, enum_type: type, name: str) -> None:
    """Falha se o valor não for instância do enum tipado esperado."""

    if not isinstance(value, enum_type):
        raise ValueError(f"{name}: esperado {enum_type.__name__}, obtido {value!r}")


# ---------------------------------------------------------------------------
# Entidades compartilhadas (ADR-005 §1)
# ---------------------------------------------------------------------------


#: Tipos de sinal de uma tentativa, na ordem canônica do log (I-03).
SIGNAL_KINDS: tuple[str, ...] = ("email", "phone", "cpf", "device_id", "address", "payer_id")


@dataclass(frozen=True)
class Signals:
    """Sinais tipados de um cadastro: o que o motor consegue comparar (I-03).

    ``payer_id`` é o CPF de quem paga o pedido. Pessoa sozinha paga a própria
    conta (``payer_id == cpf``); numa família que divide o pagamento, o filho
    tem o ``payer_id`` do responsável; o bot sem laranja paga com o CPF do
    operador, diferente do CPF vazado da conta; o laranja usa o próprio CPF
    nos dois campos. Nenhum valor carrega o nome da tática nem o rótulo.
    """

    email: str
    phone: str
    cpf: str
    device_id: str
    address: str
    payer_id: str

    def __post_init__(self) -> None:
        for kind in SIGNAL_KINDS:
            _require_text(getattr(self, kind), f"signals.{kind}")

    def as_dict(self) -> dict[str, str]:
        """Sinais na ordem canônica, prontos para log e projeções."""

        return {kind: getattr(self, kind) for kind in SIGNAL_KINDS}


@dataclass(frozen=True)
class Account:
    """Conta do PedeJá e sua elegibilidade permanente ao cupom (ADR-011 §6).

    ``signals`` são os sinais apresentados no cadastro (``None`` só em contas
    montadas à mão nos testes). ``is_eligible`` só vai de ``True`` para
    ``False``: depois que ``first_purchase_completed`` é ``True``, nenhuma
    instância válida volta a ser elegível — o ``__post_init__`` rejeita a
    combinação, inclusive via ``dataclasses.replace``.
    """

    account_id: str
    signals: Signals | None = None
    is_eligible: bool = True
    first_purchase_completed: bool = False

    def __post_init__(self) -> None:
        _require_text(self.account_id, "account_id")
        if self.signals is not None and not isinstance(self.signals, Signals):
            raise ValueError(f"signals: esperado Signals, obtido {self.signals!r}")
        if self.first_purchase_completed and self.is_eligible:
            raise ValueError(
                f"account {self.account_id}: conta com primeira compra concluída "
                "não pode ser elegível (ADR-011 §6)"
            )

    def complete_first_purchase(self) -> Account:
        """Fecha a elegibilidade da conta de forma permanente (débito único).

        Levanta ``ValueError`` se a primeira compra já foi concluída: o
        desconto é debitado uma única vez, na conclusão do pedido
        (AGENTS.md §6).
        """

        if self.first_purchase_completed:
            raise ValueError(
                f"account {self.account_id}: primeira compra já concluída"
            )
        return replace(self, is_eligible=False, first_purchase_completed=True)


@dataclass(frozen=True)
class Order:
    """Pedido e o valor que alimenta a regra do cupom (elegibilidade R$ 30)."""

    order_id: str
    account_id: str
    value: float
    coupon_applied: bool = False

    def __post_init__(self) -> None:
        _require_text(self.order_id, "order_id")
        _require_text(self.account_id, "account_id")
        _require_positive(self.value, "value")


@dataclass(frozen=True)
class Attempt:
    """Tentativa de cadastro e resgate em uma rodada, como o motor a recebe.

    Vai inteira para o motor: só sinais e instante, sem tática nem rótulo
    (ADR-011 §5). O vínculo com a tática fica no ``AttackLedger``.
    ``occurred_at`` é o instante simulado, em horas desde o início da
    execução.
    """

    attempt_id: str
    account_id: str
    round_number: int
    signals: Signals
    occurred_at: float

    def __post_init__(self) -> None:
        _require_text(self.attempt_id, "attempt_id")
        _require_text(self.account_id, "account_id")
        _require_positive_int(self.round_number, "round_number")
        _require_enum(self.signals, Signals, "signals")
        _require_non_negative(self.occurred_at, "occurred_at")


@dataclass(frozen=True)
class Decision:
    """Decisão imutável do motor sobre uma tentativa (ADR-006 §5).

    O motivo interno fica separado do resultado público; as projeções expõem
    só ``outcome`` e ``public_message`` (ADR-006 §1). A mensagem pode virar
    genérica com o redesenho da AM3 sem mudar o vocabulário de ``Outcome``
    (ADR-011 §4).
    """

    attempt_id: str
    outcome: Outcome
    public_message: str
    internal_reason: str
    policy_version: str

    def __post_init__(self) -> None:
        _require_text(self.attempt_id, "attempt_id")
        _require_enum(self.outcome, Outcome, "outcome")
        _require_text(self.public_message, "public_message")
        _require_text(self.internal_reason, "internal_reason")
        _require_text(self.policy_version, "policy_version")


@dataclass(frozen=True)
class Redemption:
    """Resgate concluído: desconto debitado do orçamento uma única vez.

    O débito ocorre somente na conclusão do pedido (AGENTS.md §6). A rodada é
    mantida para atribuição de métricas sem dupla contagem (ADR-012 §7).
    """

    redemption_id: str
    account_id: str
    order_id: str
    discount: float
    round_number: int

    def __post_init__(self) -> None:
        _require_text(self.redemption_id, "redemption_id")
        _require_text(self.account_id, "account_id")
        _require_text(self.order_id, "order_id")
        _require_positive(self.discount, "discount")
        _require_positive_int(self.round_number, "round_number")


@dataclass(frozen=True)
class Policy:
    """Política de defesa vigente do motor, versionada (ADR-011 §9; I-03).

    Usada pelo motor (I-05) e decidida pelo analista (I-06). Os defaults são
    a linha de base antes do redesenho: mensagem detalhada e os controles do
    recorte desligados. ``verification`` fica fixa em B2 no recorte AM2 →
    AM3; os limites numéricos continuam em ``thresholds.am3`` da
    configuração. Cada mudança cria uma nova instância com outra versão, e o
    evento ``policy_changed`` registra o gatilho (ADR-011 §7).
    """

    version: str
    verification: VerificationLevel = VerificationLevel.B2
    message_mode: MessageMode = MessageMode.DETAILED
    device_limit: bool = False
    payer_link: bool = False
    payer_verification: bool = False

    def __post_init__(self) -> None:
        _require_text(self.version, "version")
        _require_enum(self.verification, VerificationLevel, "verification")
        _require_enum(self.message_mode, MessageMode, "message_mode")
        for name in ("device_limit", "payer_link", "payer_verification"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"policy.{name}: esperado booleano")


@dataclass(frozen=True)
class AttackEntry:
    """Linha do registro de custo do ataque: tentativa, tática e custo (I-03)."""

    attempt_id: str
    tactic: TacticId
    cost: float

    def __post_init__(self) -> None:
        _require_text(self.attempt_id, "attempt_id")
        _require_enum(self.tactic, TacticId, "tactic")
        _require_non_negative(self.cost, "cost")


@dataclass
class AttackLedger:
    """Registro de custo do ataque, preenchido pelo executor (I-07).

    Única ligação entre tentativa e tática (ADR-012 §8). O bot vê só as
    próprias linhas pela ``PublicView``; o avaliador vê o registro inteiro
    pela ``EvaluationView``; o motor e o analista nunca o veem. Cliente
    legítimo não tem linha aqui.
    """

    entries: list[AttackEntry] = field(default_factory=list)

    def record(self, entry: AttackEntry) -> AttackEntry:
        """Anexa a linha; levanta ``ValueError`` em tentativa já registrada."""

        _require_enum(entry, AttackEntry, "entry")
        if entry.attempt_id in self.attempt_ids():
            raise ValueError(f"attack ledger: tentativa {entry.attempt_id!r} já registrada")
        self.entries.append(entry)
        return entry

    def attempt_ids(self) -> frozenset[str]:
        """Ids das tentativas do bot registradas até agora."""

        return frozenset(entry.attempt_id for entry in self.entries)

    def total_cost(self) -> float:
        """Gasto acumulado do bot, somado em centavos para não acumular erro."""

        return sum(round(entry.cost * 100) for entry in self.entries) / 100


@dataclass(frozen=True)
class Event:
    """Evento canônico do log append-only (ADR-005 §5; Trabalho 1 §6.3).

    ``payload`` é opaco e somente leitura; cada projeção decide, por
    whitelist, o que expõe a bot, motor e revisão (ADR-006 §1–§2).
    ``occurred_at`` é o instante simulado em horas; a sequência começa em 1 e
    é estritamente crescente dentro da execução (ADR-007). Todo evento
    carrega o ``run_id`` da execução, a rodada e, quando aplicável, a conta.
    """

    sequence: int
    round_number: int
    occurred_at: float
    event_type: EventType
    run_id: str
    account_id: str | None = None
    payload: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Validação estrutural (ADR-005 §5; ADR-007).

        ``run_id`` é obrigatório: todo evento canônico referencia a execução
        que o produziu, junto de ``round_number`` e ``account_id`` — critério
        de aceite da issue de checkout.
        """

        _require_positive_int(self.sequence, "sequence")
        _require_positive_int(self.round_number, "round_number")
        _require_non_negative(self.occurred_at, "occurred_at")
        _require_enum(self.event_type, EventType, "event_type")
        _require_text(self.run_id, "run_id")
        if self.account_id is not None:
            _require_text(self.account_id, "account_id")
        if not isinstance(self.payload, Mapping):
            raise ValueError("payload: esperado mapeamento de dados do evento")
        object.__setattr__(self, "payload", MappingProxyType(dict(self.payload)))


@dataclass
class SimulationState:
    """Estado de domínio da execução, possuído pelo controller (ADR-005 §2).

    Criado por ``controllers/rounds.py`` e passado explicitamente aos
    componentes — não há singleton nem estado global. Guarda tudo o que
    persiste entre rodadas (ADR-011 §6): rodada atual, contas e
    elegibilidade, tentativas e decisões (com o motivo interno), janelas de
    limite por escopo, política vigente, orçamento consumido da plataforma,
    o histórico de eventos, o registro de custo do ataque e os rótulos e o
    mapa pessoa↔conta acumulados das rodadas.

    Ninguém lê este estado direto: bot, motor, analista e avaliador recebem
    as projeções de ``models/observations.py``, que filtram o que cada um
    pode ver (ADR-006). ``labels``, ``person_of_account`` e
    ``attack_ledger`` só chegam ao avaliador (o bot vê as próprias linhas do
    registro).
    """

    run_id: str
    policy: Policy
    round_number: int = 1
    accounts: dict[str, Account] = field(default_factory=dict)
    attempts: list[Attempt] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)
    limit_windows: dict[str, tuple[float, ...]] = field(default_factory=dict)
    budget_consumed: float = 0.0
    events: list[Event] = field(default_factory=list)
    attack_ledger: AttackLedger = field(default_factory=AttackLedger)
    labels: dict[str, Label] = field(default_factory=dict)
    person_of_account: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_text(self.run_id, "run_id")
        _require_enum(self.policy, Policy, "policy")
        _require_positive_int(self.round_number, "round_number")
        _require_non_negative(self.budget_consumed, "budget_consumed")
        _require_enum(self.attack_ledger, AttackLedger, "attack_ledger")

    @property
    def current_round(self) -> int:
        """Alias de leitura de ``round_number`` usado pelos agentes (I-04/I-06)."""

        return self.round_number

    def has_attempt(self, attempt_id: str) -> bool:
        """A tentativa já está no histórico?"""

        return any(seen.attempt_id == attempt_id for seen in self.attempts)

    def record_attempt(self, attempt: Attempt) -> Attempt:
        """Anexa a tentativa ao histórico; levanta ``ValueError`` se repetida."""

        _require_enum(attempt, Attempt, "attempt")
        if self.has_attempt(attempt.attempt_id):
            raise ValueError(f"attempt {attempt.attempt_id!r}: tentativa já registrada")
        self.attempts.append(attempt)
        return attempt

    def record_decision(self, decision: Decision) -> Decision:
        """Anexa a decisão ao histórico (com o motivo interno).

        A mesma tentativa pode ter mais de uma decisão (por exemplo, a recusa
        na conclusão do pedido); a última vale como resposta corrente.
        Levanta ``ValueError`` se a tentativa não foi registrada.
        """

        _require_enum(decision, Decision, "decision")
        if not self.has_attempt(decision.attempt_id):
            raise ValueError(
                f"decision {decision.attempt_id!r}: tentativa não registrada no estado"
            )
        self.decisions.append(decision)
        return decision

    def record_labels(
        self,
        labels: Mapping[str, Label],
        person_of_account: Mapping[str, str],
    ) -> None:
        """Acumula os rótulos e o mapa pessoa↔conta de uma rodada.

        Vem do ``GroundTruth`` do cenário e só é lido pela ``EvaluationView``.
        Levanta ``ValueError`` se uma conta já tiver outro rótulo ou outra
        pessoa.
        """

        for account_id, label in labels.items():
            _require_text(account_id, "labels chave (account_id)")
            _require_enum(label, Label, f"labels[{account_id!r}]")
            known = self.labels.get(account_id)
            if known is not None and known is not label:
                raise ValueError(f"labels[{account_id!r}]: rótulo diverge do já registrado")
        for account_id, person_id in person_of_account.items():
            _require_text(account_id, "person_of_account chave (account_id)")
            _require_text(person_id, "person_of_account valor (person_id)")
            known_person = self.person_of_account.get(account_id)
            if known_person is not None and known_person != person_id:
                raise ValueError(
                    f"person_of_account[{account_id!r}]: pessoa diverge da já registrada"
                )
        self.labels.update(labels)
        self.person_of_account.update(person_of_account)

    def record_event(self, event: Event) -> Event:
        """Anexa o evento ao histórico com sequência estritamente crescente.

        Única forma sancionada de acrescentar eventos; a ordem preserva o
        replay (ADR-007). Levanta ``ValueError`` em sequência fora de ordem
        ou em evento de outra execução (``run_id`` divergente).
        """

        if self.events and event.sequence <= self.events[-1].sequence:
            raise ValueError(
                f"event {event.sequence}: sequência deve ser estritamente "
                f"crescente (último evento: {self.events[-1].sequence})"
            )
        if event.run_id != self.run_id:
            raise ValueError(
                f"event {event.sequence}: run_id diverge da execução "
                f"(esperado {self.run_id!r}; obtido {event.run_id!r})"
            )
        self.events.append(event)
        return event
