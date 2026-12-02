"""Testes das populações sintéticas das rodadas (models/scenarios.py; ADR-011 §2.3).

Critérios de aceite da coorte: mesma seed → mesma coorte; seeds diferentes →
coortes diferentes; P3 presente (dispositivo e endereço compartilhados na
coorte legítima); rótulos e mapa pessoa↔conta confinados ao avaliador
(ADR-006 §4).
"""

from __future__ import annotations

import ast
import dataclasses
import json
import random
from collections.abc import Iterator
from pathlib import Path
from types import MappingProxyType

import pytest

from models.config import SimulationConfig
from models.entities import Account, Signals
from models.enums import TacticId, VerificationLevel
from models.scenarios import (
    FRAUD_PERSON_ID,
    BotPlan,
    CohortProfile,
    GroundTruth,
    Label,
    LegitPlan,
    RoundPopulation,
    RoundScenario,
    base_conversion_from_config,
    bot_operator,
    completes_first_purchase,
    generate_round_scenario,
    scenarios_rng,
)

MODELS_DIR = Path(__file__).resolve().parents[1] / "src" / "models"

TACTIC = TacticId.SMS_CPF


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _scenario(config: SimulationConfig, round_number: int = 1, bot_count: int = 50) -> RoundScenario:
    """Cenário de referência para os testes."""

    return generate_round_scenario(
        config, tactic=TACTIC, volume=bot_count, round_number=round_number
    )


@pytest.fixture()
def large_config(scenarios_path: Path, write_config) -> SimulationConfig:
    """Configuração do repositório com coorte de 100 pessoas.

    A coorte de referência é pequena (~30); os testes estatísticos de P3 usam
    100 pessoas para que todas as variações apareçam com folga.
    """

    raw = json.loads(scenarios_path.read_text(encoding="utf-8"))
    raw["rounds"]["legit_customers"] = 100
    loaded, _ = write_config(raw)
    return loaded


def _signals(**overrides: str) -> Signals:
    fields = {
        "email": "a1b2c3@mail.test",
        "phone": "+55 55 900000001",
        "cpf": "111.222.333-44",
        "device_id": "dev-000000000001",
        "address": "addr-0000000001",
        "payer_id": "111.222.333-44",
    }
    fields.update(overrides)
    return Signals(**fields)


def _all_plans(population: RoundPopulation) -> tuple[BotPlan | LegitPlan, ...]:
    return (*population.bot, *population.legit)


def _shared_signal_groups(
    plans: tuple[LegitPlan, ...], prefix: str
) -> dict[str, set[str]]:
    """Agrupa contas legítimas pelo valor do sinal do tipo dado (device_id/address)."""

    groups: dict[str, set[str]] = {}
    for plan in plans:
        value = getattr(plan.account.signals, prefix)
        groups.setdefault(value, set()).add(plan.account.account_id)
    return groups


def _customers_sharing(plans: tuple[LegitPlan, ...], prefix: str) -> int:
    """Quantas pessoas legítimas dividem ao menos um sinal do prefixo dado."""

    groups = _shared_signal_groups(plans, prefix)
    return sum(len(accounts) for accounts in groups.values() if len(accounts) >= 2)


def _iter_leaves(value: object) -> Iterator[object]:
    """Percorre recursivamente dataclasses, tuplas, conjuntos e mapeamentos."""

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        for field in dataclasses.fields(value):
            yield from _iter_leaves(getattr(value, field.name))
    elif isinstance(value, MappingProxyType) or isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _iter_leaves(item)
    elif isinstance(value, (tuple, frozenset, list, set)):
        for item in value:
            yield from _iter_leaves(item)
    else:
        yield value


# ---------------------------------------------------------------------------
# Determinismo (critério de aceite: mesma seed → mesmas contas, sinais, rótulos)
# ---------------------------------------------------------------------------


def test_same_seed_reproduces_accounts_signals_and_labels(config: SimulationConfig) -> None:
    """Duas execuções com a mesma seed geram exatamente o mesmo cenário."""

    first = _scenario(config)
    second = _scenario(config)

    assert first == second
    assert first.population.bot == second.population.bot
    assert first.population.legit == second.population.legit
    assert [plan.account.signals for plan in first.population.legit] == [
        plan.account.signals for plan in second.population.legit
    ]
    assert first.ground_truth.labels == second.ground_truth.labels
    assert first.ground_truth.accounts_by_person == second.ground_truth.accounts_by_person


def test_different_seeds_generate_different_cohorts(
    write_config,
) -> None:
    """Seeds diferentes produzem coortes diferentes (mesma configuração)."""

    config_a, _ = write_config(overrides={"seeds": {"master": 42}})
    config_b, _ = write_config(overrides={"seeds": {"master": 43}})

    scenario_a = _scenario(config_a)
    scenario_b = _scenario(config_b)

    assert scenario_a.population != scenario_b.population
    assert scenario_a.ground_truth != scenario_b.ground_truth
    assert [plan.account.signals for plan in scenario_a.population.legit] != [
        plan.account.signals for plan in scenario_b.population.legit
    ]
    assert [plan.order_value for plan in scenario_a.population.legit] != [
        plan.order_value for plan in scenario_b.population.legit
    ]


def test_round_substreams_are_independent(config: SimulationConfig) -> None:
    """Gerar a rodada 2 não depende de gerar (ou não) a rodada 1 (ADR-007 §1)."""

    baseline = _scenario(config, round_number=2)
    _scenario(config, round_number=1)
    after = _scenario(config, round_number=2)

    assert baseline == after


def test_scenarios_rng_is_derived_from_the_stream_name() -> None:
    """O fluxo segue o formato seed:stream (ADR-007 §1) e varia por rodada."""

    first = scenarios_rng(42, 1)
    same = scenarios_rng(42, 1)
    other_round = scenarios_rng(42, 2)
    other_seed = scenarios_rng(43, 1)

    assert first.random() == same.random()
    assert first.random() != other_round.random()
    assert first.random() != other_seed.random()


# ---------------------------------------------------------------------------
# P3: dispositivo e endereço compartilhados na coorte legítima
# ---------------------------------------------------------------------------


def test_p3_shared_device_and_address_exist(large_config: SimulationConfig) -> None:
    """Critério de aceite: ao menos um caso de cada na coorte legítima."""

    scenario = _scenario(large_config)
    legit = scenario.population.legit

    device_groups = _shared_signal_groups(legit, "device_id")
    address_groups = _shared_signal_groups(legit, "address")

    assert any(len(accounts) >= 2 for accounts in device_groups.values()), (
        "esperado ao menos um dispositivo compartilhado na coorte legítima"
    )
    assert any(len(accounts) >= 2 for accounts in address_groups.values()), (
        "esperado ao menos um endereço compartilhado na coorte legítima"
    )


def test_sharing_reflects_the_configured_percentages(large_config: SimulationConfig) -> None:
    """Os percentuais configurados calibram o compartilhamento (12% e 18%)."""

    scenario = _scenario(large_config)
    legit = scenario.population.legit

    # Metas de 18% (endereço) e 12% (aparelho) com folga para o arredondamento
    # e para o tamanho atômico dos grupos (domicílio entra inteiro).
    assert 12 <= _customers_sharing(legit, "address") <= 26
    assert 10 <= _customers_sharing(legit, "device_id") <= 25


def test_all_three_p3_variations_occur(large_config: SimulationConfig) -> None:
    """Há quem divida só endereço, quem divida só aparelho e quem divida ambos."""

    scenario = _scenario(large_config)
    legit = scenario.population.legit

    device_groups = _shared_signal_groups(legit, "device_id")
    address_groups = _shared_signal_groups(legit, "address")
    shared_devices = {signal for signal, accounts in device_groups.items() if len(accounts) >= 2}
    shared_addresses = {signal for signal, accounts in address_groups.items() if len(accounts) >= 2}

    device_only = address_only = both = False
    for plan in legit:
        shares_device = plan.account.signals.device_id in shared_devices
        shares_address = plan.account.signals.address in shared_addresses
        device_only = device_only or (shares_device and not shares_address)
        address_only = address_only or (shares_address and not shares_device)
        both = both or (shares_device and shares_address)

    assert device_only, "esperado colegas de trabalho dividindo só o aparelho"
    assert address_only, "esperado domicílio dividindo só o endereço"
    assert both, "esperado família/república dividindo aparelho e endereço"


# ---------------------------------------------------------------------------
# Perfis e pedidos da coorte
# ---------------------------------------------------------------------------


def test_cohort_mixes_all_profiles(large_config: SimulationConfig) -> None:
    """Pessoa única, família e república aparecem na coorte."""

    scenario = _scenario(large_config)
    profiles = set(scenario.ground_truth.profile_of_person.values())

    assert {
        CohortProfile.SINGLE,
        CohortProfile.FAMILY,
        CohortProfile.SHARED_HOUSE,
    } <= profiles


def test_cohort_mixes_orders_above_and_below_the_minimum(config: SimulationConfig) -> None:
    """Parte da coorte compra acima de R$ 30 e parte abaixo (até a borda exata)."""

    scenario = _scenario(config)
    legit = scenario.population.legit
    values = [plan.order_value for plan in legit]

    assert any(value > 30 for value in values)
    assert any(value < 30 for value in values)


def test_bot_orders_are_always_above_the_minimum(config: SimulationConfig) -> None:
    """Conta do bot que pedisse abaixo de R$ 30 não resgataria nada."""

    scenario = _scenario(config)

    assert all(plan.order_value > 30 for plan in scenario.population.bot)


def _bot_signals(config: SimulationConfig, tactic: TacticId, volume: int = 5) -> list[Signals]:
    scenario = generate_round_scenario(config, tactic=tactic, volume=volume, round_number=1)
    return [plan.account.signals for plan in scenario.population.bot]


def test_sms_cpf_reuses_the_device_and_pays_with_the_operator(config: SimulationConfig) -> None:
    """``sms_cpf``: telefone e CPF novos, mesmo aparelho, pagador = operador."""

    operator = bot_operator(config.seeds.master)
    signals = _bot_signals(config, TacticId.SMS_CPF)

    assert {s.device_id for s in signals} == {operator.device_id}
    assert {s.payer_id for s in signals} == {operator.payer_id}
    assert len({s.phone for s in signals}) == len({s.cpf for s in signals}) == len(signals)
    assert all(s.cpf != s.payer_id for s in signals)


def test_sms_cpf_emulator_gets_a_new_device_per_account(config: SimulationConfig) -> None:
    """``sms_cpf_emulator``: o mesmo, com aparelho novo por conta."""

    operator = bot_operator(config.seeds.master)
    signals = _bot_signals(config, TacticId.SMS_CPF_EMULATOR)

    assert len({s.device_id for s in signals}) == len(signals)
    assert operator.device_id not in {s.device_id for s in signals}
    assert {s.payer_id for s in signals} == {operator.payer_id}


def test_mule_pays_with_its_own_cpf(config: SimulationConfig) -> None:
    """``mule``: ``cpf == payer_id`` (o do laranja), telefone e aparelho novos."""

    operator = bot_operator(config.seeds.master)
    signals = _bot_signals(config, TacticId.MULE)

    assert all(s.cpf == s.payer_id for s in signals)
    assert len({s.payer_id for s in signals}) == len(signals)
    assert operator.payer_id not in {s.payer_id for s in signals}
    assert len({s.device_id for s in signals}) == len(signals)


def test_operator_is_the_same_in_every_round(config: SimulationConfig) -> None:
    """O operador vem da seed mestra: o motor pode ligar rodadas diferentes."""

    payers = {
        plan.account.signals.payer_id
        for round_number in (1, 2, 3)
        for plan in generate_round_scenario(
            config, tactic=TacticId.SMS_CPF, volume=2, round_number=round_number
        ).population.bot
    }
    assert payers == {bot_operator(config.seeds.master).payer_id}


def test_bot_signals_never_name_the_tactic(config: SimulationConfig) -> None:
    """Nenhum sinal de conta do bot contém o nome da tática (I-03)."""

    for tactic in TacticId:
        for signals in _bot_signals(config, tactic):
            for value in signals.as_dict().values():
                for name in TacticId:
                    assert name.value not in value.lower()
                assert "bot" not in value.lower()


def test_every_bot_account_has_order_value_and_label(config: SimulationConfig) -> None:
    """Cada conta do bot sai com valor do pedido e rótulo ``fraudulent``."""

    for tactic in TacticId:
        scenario = generate_round_scenario(config, tactic=tactic, volume=4, round_number=1)
        for plan in scenario.population.bot:
            assert plan.order_value > config.coupon.min_order
            assert scenario.ground_truth.labels[plan.account.account_id] is Label.FRAUDULENT


def test_legit_cohort_does_not_depend_on_the_bot_decision(config: SimulationConfig) -> None:
    """Mesma seed, mesmos clientes legítimos, seja qual for a tática ou o volume."""

    def legit_signals(tactic: TacticId, volume: int) -> list[Signals]:
        scenario = generate_round_scenario(config, tactic=tactic, volume=volume, round_number=1)
        return sorted(
            (plan.account.signals for plan in scenario.population.legit), key=lambda s: s.cpf
        )

    assert legit_signals(TacticId.SMS_CPF, 0) == legit_signals(TacticId.MULE, 20)


def test_explicit_rng_is_used_when_given(config: SimulationConfig) -> None:
    """``rng`` explícito substitui o fluxo padrão e é determinístico."""

    def make() -> RoundScenario:
        return generate_round_scenario(
            config, tactic=TacticId.SMS_CPF, volume=3, round_number=1, rng=random.Random(99)
        )

    assert make() == make()
    assert make() != _scenario(config, bot_count=3)


# ---------------------------------------------------------------------------
# Pagador (P3) e B2
# ---------------------------------------------------------------------------


def test_single_person_pays_for_itself_child_in_family_does_not(config: SimulationConfig) -> None:
    """Pessoa sozinha: ``payer_id == cpf``; filho em família que divide: não."""

    scenario = _scenario(config)
    profile = scenario.ground_truth.profile_of_person
    person = scenario.ground_truth.person_of_account
    plans = scenario.population.legit

    singles = [p for p in plans if profile[person[p.account.account_id]] is CohortProfile.SINGLE]
    assert singles and all(p.account.signals.payer_id == p.account.signals.cpf for p in singles)

    children = [
        p for p in plans
        if profile[person[p.account.account_id]] is CohortProfile.FAMILY
        and p.account.signals.payer_id != p.account.signals.cpf
    ]
    assert children, "esperado ao menos um filho pago pelo responsável"


@pytest.mark.parametrize("seed", [1, 7, 42, 2026])
def test_some_family_member_pays_for_another(write_config, scenarios_path: Path, seed: int) -> None:
    """Critério de aceite: existe família em que um membro paga a conta de outro."""

    raw = json.loads(scenarios_path.read_text(encoding="utf-8"))
    raw["seeds"]["master"] = seed
    seeded, _ = write_config(raw)
    scenario = generate_round_scenario(seeded, tactic=TacticId.SMS_CPF, volume=0, round_number=1)

    cpfs = {plan.account.signals.cpf for plan in scenario.population.legit}
    paid_by_other = [
        plan for plan in scenario.population.legit
        if plan.account.signals.payer_id != plan.account.signals.cpf
        and plan.account.signals.payer_id in cpfs
    ]
    assert paid_by_other


@pytest.mark.parametrize("seed", [1, 7, 42, 2026])
def test_family_sharing_payer_never_shares_device(
    write_config, scenarios_path: Path, seed: int
) -> None:
    """Quem divide pagador não divide aparelho: separa o FP do pagador do FP da B2."""

    raw = json.loads(scenarios_path.read_text(encoding="utf-8"))
    raw["seeds"]["master"] = seed
    raw["rounds"]["legit_customers"] = 100
    seeded, _ = write_config(raw)
    scenario = generate_round_scenario(seeded, tactic=TacticId.SMS_CPF, volume=0, round_number=1)

    by_payer: dict[str, list[Signals]] = {}
    for plan in scenario.population.legit:
        by_payer.setdefault(plan.account.signals.payer_id, []).append(plan.account.signals)
    for group in by_payer.values():
        if len(group) >= 2:
            devices = [s.device_id for s in group]
            assert len(devices) == len(set(devices))


def test_b2_can_compare_phone_and_cpf_across_accounts(config: SimulationConfig) -> None:
    """Critério de aceite: telefone e CPF são campos próprios, comparáveis entre contas."""

    scenario = _scenario(config)
    signals = [plan.account.signals for plan in _all_plans(scenario.population)]

    phones = [s.phone for s in signals]
    cpfs = [s.cpf for s in signals]
    assert len(phones) == len(set(phones))
    assert len(cpfs) == len(set(cpfs))


def test_account_ids_do_not_repeat_and_are_neutral(config: SimulationConfig) -> None:
    """Ids são únicos na rodada e não revelam a que população a conta pertence."""

    scenario = _scenario(config)
    ids = [plan.account.account_id for plan in _all_plans(scenario.population)]

    assert len(ids) == len(set(ids))
    assert all(not account_id.startswith("bot") for account_id in ids)


# ---------------------------------------------------------------------------
# Conversão base e atrito (70% em B1 → 55% em B2)
# ---------------------------------------------------------------------------


def test_base_conversion_comes_from_the_configuration(config: SimulationConfig) -> None:
    """Conversão base vem da config: 70% em B1 e 55% em B2 (I-01; T1 §3)."""

    table = base_conversion_from_config(config)
    assert table[VerificationLevel.B1] == pytest.approx(0.70)
    assert table[VerificationLevel.B2] == pytest.approx(0.55)


def test_base_conversion_reflects_configured_values(write_config) -> None:
    """A tabela acompanha os valores configurados, não constantes (I-01)."""

    config, _ = write_config(overrides={"rounds": {"base_conversion": {"b1": 0.9, "b2": 0.4}}})
    table = base_conversion_from_config(config)
    assert table[VerificationLevel.B1] == pytest.approx(0.90)
    assert table[VerificationLevel.B2] == pytest.approx(0.40)


def test_b2_friction_drops_conversion_monotonically(config: SimulationConfig) -> None:
    """B2 converte ~55%, B1 ~70%, e ninguém compra sob B2 sem comprar sob B1."""

    scenario = _scenario(config)
    legit = scenario.population.legit
    total = len(legit)
    table = base_conversion_from_config(config)

    completes_b1 = [completes_first_purchase(plan, VerificationLevel.B1, base_conversion=table) for plan in legit]
    completes_b2 = [completes_first_purchase(plan, VerificationLevel.B2, base_conversion=table) for plan in legit]

    assert total > 0
    assert sum(completes_b1) / total == pytest.approx(0.70, abs=0.10)
    assert sum(completes_b2) / total == pytest.approx(0.55, abs=0.10)
    assert all(b2 <= b1 for b1, b2 in zip(completes_b1, completes_b2, strict=True))


def test_conversion_override_is_configurable(config: SimulationConfig) -> None:
    """A tabela de conversão é um parâmetro — o motor pode calibrar o redesenho."""

    scenario = _scenario(config)
    plan = scenario.population.legit[0]

    custom = {VerificationLevel.B1: 0.0, VerificationLevel.B2: 1.0}
    assert completes_first_purchase(plan, VerificationLevel.B1, base_conversion=custom) is False
    assert completes_first_purchase(plan, VerificationLevel.B2, base_conversion=custom) is True


def test_conversion_function_validates_inputs(config: SimulationConfig) -> None:
    """A função rejeita plano, nível e tabela inválidos."""

    scenario = _scenario(config)
    plan = scenario.population.legit[0]
    table = base_conversion_from_config(config)

    with pytest.raises(ValueError, match="plan"):
        completes_first_purchase("not_a_plan", VerificationLevel.B1, base_conversion=table)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="verification_level"):
        completes_first_purchase(plan, "b1", base_conversion=table)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="base_conversion"):
        completes_first_purchase(plan, VerificationLevel.B1, base_conversion={})


# ---------------------------------------------------------------------------
# Separação de informação (ADR-006 §4; critério de aceite)
# ---------------------------------------------------------------------------


def test_labels_and_person_map_cover_exactly_the_population(config: SimulationConfig) -> None:
    """Toda conta tem um rótulo; todo rótulo aponta para conta da população."""

    scenario = _scenario(config)
    population_ids = {plan.account.account_id for plan in _all_plans(scenario.population)}

    assert set(scenario.ground_truth.labels) == population_ids
    mapped = {
        account
        for accounts in scenario.ground_truth.accounts_by_person.values()
        for account in accounts
    }
    assert mapped == population_ids
    assert set(scenario.ground_truth.person_of_account) == population_ids


def test_bot_accounts_share_one_fraud_person_legit_ones_are_one_to_one(
    config: SimulationConfig,
) -> None:
    """O fraudador é uma pessoa só; cada legítimo tem conta única."""

    scenario = _scenario(config)
    truth = scenario.ground_truth

    bot_ids = {plan.account.account_id for plan in scenario.population.bot}
    legit_ids = {plan.account.account_id for plan in scenario.population.legit}

    assert all(truth.labels[account_id] is Label.FRAUDULENT for account_id in bot_ids)
    assert all(truth.labels[account_id] is Label.LEGITIMATE for account_id in legit_ids)
    assert set(truth.accounts_by_person[FRAUD_PERSON_ID]) == bot_ids
    assert truth.accounts_by_person[FRAUD_PERSON_ID] == tuple(sorted(bot_ids))

    legit_persons = [
        person for person, accounts in truth.accounts_by_person.items() if person != FRAUD_PERSON_ID
    ]
    assert len(legit_persons) == len(legit_ids)
    assert all(len(truth.accounts_by_person[person]) == 1 for person in legit_persons)


def test_labels_never_appear_in_the_public_population(config: SimulationConfig) -> None:
    """Nenhum rótulo é alcançável a partir da população pública."""

    scenario = _scenario(config)

    assert "ground_truth" not in {field.name for field in dataclasses.fields(RoundPopulation)}
    assert "ground_truth" not in {field.name for field in dataclasses.fields(BotPlan)}
    assert "ground_truth" not in {field.name for field in dataclasses.fields(LegitPlan)}

    leaves = list(_iter_leaves(scenario.population))
    assert not any(isinstance(leaf, (Label, GroundTruth)) for leaf in leaves)
    strings = {leaf for leaf in leaves if isinstance(leaf, str)}
    assert not strings & {label.value for label in Label}


def test_profiles_are_ground_truth_only(config: SimulationConfig) -> None:
    """O perfil demográfico (por que se divide um aparelho) é do avaliador."""

    scenario = _scenario(config)

    assert "profile" not in {field.name for field in dataclasses.fields(RoundPopulation)}
    assert "profile" not in {field.name for field in dataclasses.fields(LegitPlan)}
    leaves = list(_iter_leaves(scenario.population))
    assert not any(isinstance(leaf, CohortProfile) for leaf in leaves)


# ---------------------------------------------------------------------------
# Validação estrutural
# ---------------------------------------------------------------------------


def test_round_population_rejects_duplicate_account_ids() -> None:
    """População com conta repetida é rejeitada na construção."""

    account = Account(account_id="acc_r01_0001", signals=_signals())

    with pytest.raises(ValueError, match="repetidas"):
        RoundPopulation(
            round_number=1,
            bot=(BotPlan(account=account, order_value=41.9),),
            legit=(
                LegitPlan(account=account, order_value=41.9, conversion_draw=0.5),
            ),
        )


def test_ground_truth_rejects_inconsistent_person_map() -> None:
    """O mapa pessoa↔conta valida inverso, cobertura e perfil conhecido."""

    with pytest.raises(ValueError, match="conjuntos de contas distintos"):
        GroundTruth(
            labels={"acc_1": Label.LEGITIMATE},
            accounts_by_person={"p1": ("acc_1",), "p2": ("acc_2",)},
            person_of_account={"acc_1": "p1", "acc_2": "p2"},
            profile_of_person={},
        )

    with pytest.raises(ValueError, match="diverge do inverso"):
        GroundTruth(
            labels={"acc_1": Label.LEGITIMATE},
            accounts_by_person={"p1": ("acc_1",)},
            person_of_account={"acc_1": "p2"},
            profile_of_person={},
        )

    with pytest.raises(ValueError, match="pessoa sem conta no mapa"):
        GroundTruth(
            labels={"acc_1": Label.LEGITIMATE},
            accounts_by_person={"p1": ("acc_1",)},
            person_of_account={"acc_1": "p1"},
            profile_of_person={"p2": CohortProfile.FAMILY},
        )

    with pytest.raises(ValueError, match="pessoa sem conta no mapa"):
        GroundTruth(
            labels={"acc_1": Label.LEGITIMATE},
            accounts_by_person={"p1": ()},
            person_of_account={"acc_1": "p1"},
            profile_of_person={},
        )


def test_round_scenario_rejects_mismatched_parts(config: SimulationConfig) -> None:
    """Cenário exige população e verdade de campo da mesma rodada e cobertura."""

    scenario = _scenario(config)
    other = _scenario(config, round_number=2)

    with pytest.raises(ValueError, match="diverge da população"):
        RoundScenario(
            round_number=2,
            population=scenario.population,
            ground_truth=scenario.ground_truth,
        )

    with pytest.raises(ValueError, match="não cobrem exatamente a população"):
        RoundScenario(
            round_number=1,
            population=scenario.population,
            ground_truth=other.ground_truth,
        )


def test_generate_round_scenario_validates_parameters(config: SimulationConfig) -> None:
    """Parâmetros inválidos falham com ValueError nomeando o parâmetro."""

    with pytest.raises(ValueError, match="round_number"):
        generate_round_scenario(config, tactic=TACTIC, volume=1, round_number=0)
    with pytest.raises(ValueError, match="volume"):
        generate_round_scenario(config, tactic=TACTIC, volume=-1, round_number=1)
    with pytest.raises(ValueError, match="tactic"):
        generate_round_scenario(config, tactic="sms_cpf", volume=1, round_number=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="rng"):
        generate_round_scenario(config, tactic=TACTIC, volume=1, round_number=1, rng=42)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="config"):
        generate_round_scenario("not_a_config", tactic=TACTIC, volume=1, round_number=1)  # type: ignore[arg-type]


def test_empty_cohort_and_zero_bot_volume(write_config) -> None:
    """Rodada vazia é válida: população e verdade de campo vazias."""

    config, _ = write_config(overrides={"rounds": {"legit_customers": 0}})
    scenario = generate_round_scenario(config, tactic=TACTIC, volume=0, round_number=1)

    assert scenario.population.bot == ()
    assert scenario.population.legit == ()
    assert scenario.ground_truth.labels == {}
    assert scenario.ground_truth.accounts_by_person == {}


def test_single_customer_cohort_degenerates_gracefully(write_config) -> None:
    """Coorte de 1 pessoa: nenhum grupo compartilhado é obrigatório."""

    config, _ = write_config(overrides={"rounds": {"legit_customers": 1}})
    scenario = generate_round_scenario(config, tactic=TACTIC, volume=0, round_number=1)

    assert len(scenario.population.legit) == 1
    assert scenario.ground_truth.profile_of_person == {
        next(iter(scenario.ground_truth.person_of_account.values())): CohortProfile.SINGLE
    }


# ---------------------------------------------------------------------------
# Fronteira de imports (ADR-006 §6; ADR-010; AGENTS.md §5–§6)
# ---------------------------------------------------------------------------

FORBIDDEN_IMPORT_ROOTS = {"agents", "controllers", "evaluation", "views"}


def test_models_package_never_imports_evaluation_or_upward_layers() -> None:
    """Nenhum módulo de models importa evaluation (nem agentes, view, controller)."""

    for source in sorted(MODELS_DIR.rglob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                roots.add(node.module.split(".")[0])
        assert not roots & FORBIDDEN_IMPORT_ROOTS, (
            f"{source.name}: import proibido em models/ ({sorted(roots & FORBIDDEN_IMPORT_ROOTS)})"
        )
