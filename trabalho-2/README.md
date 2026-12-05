# PedeJá — laboratório adversarial do cupom `BEMVINDO`

Simulador local do resgate do cupom de primeiro pedido do PedeJá, com dois agentes adversariais:

- **bot caçador de cupons** — A1 (conta única) ou A2 (multicontas), com táticas AM1–AM3;
- **motor antifraude** — B1 (verificação leve), B2 (verificação rígida) ou o redesenho com os quatro controles da AM3.

A execução headless registra o ciclo **ação → resposta → observação → adaptação** em pelo menos três rodadas
conectadas. As evidências ficam em `saidas/runs/<run_id>/`.

## Stack

| Camada | Tecnologia | Gerenciador |
|---|---|---|
| Simulação | Python 3.12 | `uv` |

`uv` cuida do ambiente Python. Não há dependências JavaScript no projeto: o frontend React foi removido e a
demonstração é headless (ADR-013).

## Executar a demonstração

Instale o projeto com `uv sync`. O modo `rules` roda sem chave de API; o modo `llm` usa o provedor e modelo definidos
em `config/scenarios.json` e exige a chave correspondente no `.env` (`ANTHROPIC_API_KEY` ou `GROQ_API_KEY`).

```bash
uv run trabalho-2 --rounds 3 --mode rules
uv run trabalho-2 --rounds 5 --seed 42 --config config/scenarios.json --mode llm
```

Opções: `--rounds` (mínimo 3), `--seed`, `--config` e `--mode llm|rules`. Sem opções, são usadas a configuração
`config/scenarios.json` e o modo `rules`. Configuração inválida encerra com código 2.

Cada execução cria uma pasta exclusiva em `saidas/runs/<run_id>/` contendo `events.jsonl` (registro canônico),
`metrics.csv`, `attempts.csv`, `redemptions.csv` e `metrics.png`. No modo `llm`, também grava `agno.log` com logs
dos agentes e do workflow. O terminal apresenta ação, resposta, observação e adaptação de cada rodada. Esses artefatos
são ignorados pelo Git. Para usar uma execução no vídeo, copie a execução de referência para um local versionado
dedicado e revise o conteúdo antes de incluí-la.

### Testes

```bash
uv run pytest
```

A suíte padrão roda **offline** — 250 testes, sem chamada de rede nem chave de LLM. Testes que usam o LLM externo são
marcados com `@pytest.mark.llm` e pulados sem chave no ambiente (ADR-009). Não há linter nem CI configurados: não afirme
que lint ou CI passam.

## Configuração

`config/scenarios.json` é a única fonte de parâmetros (ADR-005): rodadas e coorte (`rounds`, com `min = 3` e
`count = 5` e a conversão base por nível em `base_conversion`), orçamentos separados de plataforma e atacante
(`budget`), cupom (`coupon`, com desconto e mínimo — não há valores de negócio fixos em `models/`), limiares do bot
e da AM3 (`thresholds`), custo por tática cobrado por tentativa (`costs`), sementes e fluxos (`seeds`), modos
(`modes`), catálogo fechado de táticas (`tactics`), taxas da verificação de pagador (`verification`), LLM opcional (`llm`) e arquivos de saída (`outputs`). Nenhum
segredo entra no JSON — a chave do LLM vai no `.env` (modelo em `.env.example`, com `ANTHROPIC_API_KEY` e
`GROQ_API_KEY`; a suíte de testes nunca exige as chaves).

O carregamento é validado em `src/models/config.py`; configuração inválida levanta `ConfigError` nomeando a chave e o
valor esperado:

```bash
uv run python -c "from models.config import load_config; load_config('config/scenarios.json')"
```

## Estrutura

```text
trabalho-2/
├── src/
│   ├── models/               # M — regras, entidades, checkout, cenários
│   ├── agents/               # bot, motor, revisão, Agno
│   ├── controllers/          # orquestração das rodadas
│   └── evaluation/           # avaliador isolado (rótulos e métricas)
├── config/
│   └── scenarios.json        # única fonte de parâmetros (ADR-005)
├── tests/                    # suíte pytest offline (ADR-009)
└── docs/
    └── adr/                   # decisões de arquitetura (ADR-001..016)
```

## Decisões de arquitetura

As decisões estão em [`docs/adr/ADRs.md`](docs/adr/ADRs.md), com mapa de rastreabilidade: ADR-001 (Python/uv/layout),
ADR-005 (configuração em JSON), ADR-007 (reprodutibilidade), ADR-009 (testes), ADR-012 (economia do atacante) e
ADR-013 (execução headless).

## Documentação

- [`docs/Enunciado.md`](docs/Enunciado.md) — requisitos e critérios.
- [`docs/adr/ADRs.md`](docs/adr/ADRs.md) — índice das decisões.
- [`AGENTS.md`](AGENTS.md) — regras de arquitetura, domínio e execução.
