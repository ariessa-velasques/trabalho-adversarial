# PedeJá — simulador adversarial do cupom `BEMVINDO` (Trabalho 2)

Protótipo com **dois agentes de objetivos opostos** que jogam de **3 a 5 rodadas conectadas** sobre o resgate do cupom
`BEMVINDO` (R$ 20 no primeiro pedido acima de R$ 30) do PedeJá:

- o **bot caçador de cupons** quer maximizar `20 × resgates − gasto` criando contas com sinais comprados;
- o **motor antifraude** quer um cupom por pessoa real, sem afastar clientes legítimos.

O recorte é o trecho **AM2 → AM3** do Trabalho 1: o motor já está em verificação rígida (B2), o bot compra sinais (SMS,
CPF, aparelho emulado) e lê as mensagens de recusa. A cada rodada o ciclo é **ação → resposta → observação →
adaptação**: o bot escolhe a tática olhando o resultado da rodada anterior, e o analista do motor escolhe a política da
rodada seguinte olhando as métricas operacionais. Nada é roteirizado: se um gatilho não dispara, a mudança não acontece.

O simulador responde ao **feedback do professor** sobre o T1: o limite por dispositivo não segura um bot que gera um
aparelho novo por ≈ R$ 5 (ele ainda lucra ≈ R$ 14 por conta); o que segura é **ligar as contas pelo titular do
pagamento**, porque o emulador multiplica aparelhos, mas não multiplica quem paga
([ADR-015](docs/adr/ADR-015-vinculo-por-titular-de-pagamento.md)).

> **Estado em 04/12/2026:** `models/`, o motor (`agents/engine.py`), o bot (`agents/bot.py`) e o analista
> (`agents/analyst.py`) estão na `dev`; as rodadas (`controllers/rounds.py`, #45) e as métricas
> (`evaluation/metrics.py`, #41) têm PR. Os itens marcados com ⏳ dependem da evidência e do comando único (I-08).

## Requisitos

- [`uv`](https://docs.astral.sh/uv/getting-started/installation/) (ele instala o Python 3.12 sozinho).
- Para o modo `llm`: uma chave da **Anthropic** ou da **Groq** (a Groq tem plano gratuito). Sem chave, use o modo
  `rules`.

Não use `pip`, `virtualenv` nem `requirements.txt`: o ambiente é do `uv`.

## Instalar

```bash
git clone https://github.com/ariessa-velasques/trabalho-adversarial.git
cd trabalho-adversarial/trabalho-2
uv sync
cp .env.example .env    # só para o modo llm: preencha ANTHROPIC_API_KEY ou GROQ_API_KEY
```

O `.env` fica fora do git. A suíte de testes nunca precisa dele.

## Rodar a simulação ⏳

```bash
uv run trabalho-2 --mode rules    # sem chave: políticas em regras, reproduzível
uv run trabalho-2 --mode llm      # bot e analista com LLM (precisa do .env)
```

⏳ O console script `trabalho-2` volta na I-08 (`controllers.cli:main`). Opções previstas: `--mode llm|rules`,
`--seed` e `--config` (padrão `config/scenarios.json`).

O terminal mostra, por rodada, o quadro **Ação → Resposta → Observação → Adaptação**, com o gatilho que disparou e o
valor observado.

## Onde estão as evidências ⏳

Cada execução grava em `saidas/runs/<run_id>/` (pasta fora do git):

| Arquivo | Conteúdo |
|---|---|
| `events.jsonl` | um evento por linha (tentativa, decisão, resgate, tática escolhida, política mudada, guardrail), com `run_id`, rodada e seed |
| `agno.log` | log do Agno: prompts, ferramentas chamadas e tokens de cada decisão dos agentes |
| `metrics.csv` | métricas por rodada (`evaluation.metrics.metrics_rows`) |
| gráfico | custo por conta aprovada e aprovação do bot por rodada |

A análise dos resultados, com a resposta à pergunta central e ao professor, está em
[`ANALISE_RESULTADOS.md`](ANALISE_RESULTADOS.md).

## Testes

```bash
uv run pytest
```

A suíte roda **offline**, sem rede e sem chave de LLM (modo `rules`). Testes que usam o LLM são marcados com
`@pytest.mark.llm` e pulados sem chave (ADR-009). Não há linter nem CI configurados.

## Configuração

`config/scenarios.json` é a única fonte de parâmetros (ADR-005): rodadas (`rounds.min = 3`, `rounds.count = 5`),
grupo de clientes legítimos, cupom, custos das táticas (`sms_cpf` R$ 5, `sms_cpf_emulator` R$ 6, `mule` R$ 30), taxas da
verificação (`verification.legit_pass_rate`, `verification.bot_pass_rate`), sementes e modos. Mudar um custo muda a
trajetória: por exemplo, com o laranja a R$ 15 o bot volta a lucrar depois do vínculo por pagador (análise, seção 5).

## Arquitetura

Resumo; o detalhe está em [`docs/arquitetura-agentes.md`](docs/arquitetura-agentes.md).

| | Bot caçador de cupons | Motor antifraude |
|---|---|---|
| Decide a estratégia | `Agent` do Agno (LLM + ferramentas + memória) | `Agent` **analista** (LLM + ferramentas) |
| Decide cada tentativa | executor determinístico aplica a tática | regras explícitas (`agents/engine.py`) |
| Vê | só a `PublicView`: próprias tentativas, respostas públicas e gasto | a `OperationalView`: sinais, decisões e agregados, sem rótulos |

As rodadas são um `Workflow` + `Loop` do Agno (`controllers/rounds.py`). As métricas (`evaluation/metrics.py`) são o
único código que lê os rótulos de verdade.

```text
trabalho-2/
├── config/scenarios.json      # parâmetros (ADR-005)
├── src/
│   ├── models/                # entidades, regra do cupom, cenários, checkout, eventos e projeções
│   ├── agents/                # bot, analista e motor (regras)
│   ├── controllers/           # Workflow de rodadas, execução e CLI
│   ├── evaluation/            # métricas (único leitor dos rótulos)
│   └── views/                 # front React adiado (ADR-014), fora da demonstração
├── tests/                     # pytest offline
├── docs/
│   ├── adr/                   # decisões (ADR-001..016)
│   ├── arquitetura-agentes.md
│   └── roteiro-video.md
└── ANALISE_RESULTADOS.md
```

## Decisões e documentação

- [`docs/Enunciado.md`](docs/Enunciado.md): requisitos e critérios.
- [`docs/adr/ADRs.md`](docs/adr/ADRs.md): índice das decisões. As principais deste trabalho são a
  [ADR-015](docs/adr/ADR-015-vinculo-por-titular-de-pagamento.md) (resposta ao feedback) e a
  [ADR-016](docs/adr/ADR-016-agentes-agno-conforme-as-aulas.md) (agentes conforme as aulas).
- [`docs/roteiro-video.md`](docs/roteiro-video.md): roteiro da apresentação.
- [`AGENTS.md`](AGENTS.md): regras de arquitetura e domínio.

O front React em `src/views/web/` continua versionado, mas está **adiado** (ADR-014): hoje ele mostra dados sintéticos
fixos e não faz parte da demonstração.

## Contribuições individuais

Cada parte tem um PR próprio, revisado por outra pessoa antes do merge em `dev`.

| Integrante | Parte | Issues | PRs |
|---|---|---|---|
| Eduardo (`ed-dferreira`) | Base do simulador e rodadas (`Workflow` + `Loop`) | I-01 (#26), I-07 (#32) | [#24](https://github.com/ariessa-velasques/trabalho-adversarial/pull/24), [#45](https://github.com/ariessa-velasques/trabalho-adversarial/pull/45) |
| Mirieli (`mirielii`) | Agente bot caçador de cupons | I-04 (#29) | [#37](https://github.com/ariessa-velasques/trabalho-adversarial/pull/37) |
| Maria Eduarda (`mariasanchez0`) | Sinais, projeções e motor antifraude | I-03 (#28), I-05 (#30) | [#38](https://github.com/ariessa-velasques/trabalho-adversarial/pull/38), [#39](https://github.com/ariessa-velasques/trabalho-adversarial/pull/39) / [#43](https://github.com/ariessa-velasques/trabalho-adversarial/pull/43) |
| Vitória (`vitoriapgarcia7`) | Agente analista do motor | I-06 (#31) | [#44](https://github.com/ariessa-velasques/trabalho-adversarial/pull/44) |
| Guilherme (`Novato320`) | Evidência, CLI e avaliação dos agentes | I-08 (#33), I-09 (#34) | ⏳ |
| Ariessa (`ariessa-velasques`) | Decisões (ADR-015/016), métricas e análise, README e roteiro | I-02 (#27), I-10 (#35), I-11 (#36) | [#40](https://github.com/ariessa-velasques/trabalho-adversarial/pull/40), [#41](https://github.com/ariessa-velasques/trabalho-adversarial/pull/41), [#42](https://github.com/ariessa-velasques/trabalho-adversarial/pull/42), [#46](https://github.com/ariessa-velasques/trabalho-adversarial/pull/46) |
