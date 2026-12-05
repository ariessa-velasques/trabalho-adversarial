# ADR-016: Agentes Agno conforme as aulas — modelo + harness, `Workflow` + `Loop`

## Status

Aceita — 03/12/2026 — nova. **Substitui a ADR-002** e emenda a ADR-003 (modos e ferramentas), a ADR-011 (orquestração
e número de rodadas) e a ADR-014 (adiada).

## Contexto

O enunciado pede que a implementação siga "os conceitos e práticas das aulas do professor Paulo", e o critério de
**implementação e funcionamento dos agentes vale 30 pontos**. As aulas 10–12 definem um agente como **modelo (o
"cérebro") + harness**: prompt de sistema, ferramentas, memória, skills, hooks e guardrails. Agência é decidir a próxima
ação, executar, observar o resultado e decidir de novo.

O plano anterior (ADR-002/003) tinha o LLM como opcional, o motor como um `Agent` com um modelo determinístico falso
(`PolicyModel`) e o laço de rodadas em Python puro. Isso deixava a camada Agno decorativa e não usava os conceitos que
a aula cobra (memória, hooks, `Workflow`, avaliação). As aulas também recomendam o contrário de "LLM em tudo": **"se
tenho opções A, B, C, um script é melhor que gastar token"**, e alertam contra multiagente "só por usar".

## Decisão

1. **Dois lados, três peças.**

   | | Bot caçador de cupons | Motor antifraude |
   |---|---|---|
   | Objetivo | maximizar `20 × resgates − gasto` | um cupom por pessoa real, sem afastar legítimos |
   | Quem decide cada tentativa | executor determinístico aplica a tática a N contas | **regras explícitas** em `agents/engine.py`: `decide(attempt, operational_view, policy)` |
   | Quem decide a estratégia | **`Agent` do Agno** (I-04): tática e volume da rodada | **`Agent` analista** (I-06): a `Policy` da próxima rodada |
   | Ferramentas | `get_round_result`, `record_decision` | `get_operational_metrics`, `propose_policy` |
   | Memória | histórico + memória entre rodadas (`SqliteDb`, `add_history_to_context`) | histórico do analista entre rodadas |
   | Decisão estruturada | esquema fechado (`output_schema` ou a ferramenta `record_decision`) | idem, com `propose_policy` |
   | Guardrails (hooks) | bloqueia tática fora do catálogo e gasto acima do orçamento | resposta pública nunca revela o motivo; não desliga `payer_link` com resgate suspeito alto; uma alavanca por rodada |
   | Vê | só a `PublicView` (próprias tentativas, respostas públicas, próprio gasto) | `OperationalView` (sinais, decisões, agregados); **nunca** rótulos, tática ou custo do bot |

2. **A decisão de cada tentativa do motor é determinística.** É uma escolha entre opções fixas (aceitar, recusar, pedir
   verificação, limitar), precisa ser auditável e testável nas bordas. É exatamente o caso em que a aula recomenda
   código. O LLM entra onde há julgamento: **interpretar a rodada e escolher a próxima política**.
3. **O motor recebe a projeção, não o estado.** A interface é `decide(attempt, operational_view, policy)` (1ª revisão,
   ponto 5): o motor nunca recebe o `SimulationState` inteiro (ADR-006). Quem grava contas, eventos e janelas de limite
   é o checkout.
4. **Modos `llm` e `rules`** (`modes.run`; enum `Mode`): no modo `llm` o bot e o analista usam o modelo da função
   `get_model()` da aula (Anthropic ou Groq, chave no `.env`); no modo `rules` cada agente tem uma política em regras
   equivalente, usada pela suíte offline e como plano B sem chave. Substitui `deterministic` /
   `adversarial_validation` da ADR-003.
5. **Ferramentas devolvem só contagens** (3ª revisão, ponto 13): nada de CPF, `payer_id` ou `account_id` no retorno.
   O `PIIDetectionGuardrail` com padrão de CPF fica nos agentes, como no exemplo da aula; a I-09 testa a saída das
   ferramentas com o mesmo regex.
6. **Rodadas como `Workflow` + `Loop` do Agno** (I-07), com **mínimo 3 e máximo 5 rodadas** (`rounds.min`,
   `rounds.count`). A parada antecipada (nenhum lado mudou nada) só vale a partir da 3ª rodada; como a `end_condition`
   do Agno recebe só as saídas dos passos, a rodada corrente é lida do `SimulationState`. A parada também é evidência.
7. **Não usamos `Team`.** No `Team` um líder LLM decide quem age e enxerga os dois lados, o que quebra a separação de
   informação (ADR-006) e traz os problemas de coordenação de sistemas multiagente vistos na aula. No `Workflow` a ordem
   é fixada em código e cada passo pode ser função ou agente: é o protocolo da rodada da ADR-011.
8. **Evidência e governança das aulas** (I-08/I-09): `events.jsonl` + log do Agno (`configure_agno_logging`,
   `debug_mode`) em `saidas/runs/<run_id>/`; `ReliabilityEval` com `allow_additional_tool_calls=True` e verificação da
   ordem em `run_output.tools`, provando que o bot chama `get_round_result` **antes** de decidir — ou seja, que não
   segue roteiro.
9. **Código em inglês; documentação, docstrings e prompts dos agentes em português** (`AGENTS.md` §5).

```mermaid
flowchart LR
    subgraph WF["Workflow do Agno — Loop de 3 a 5 rodadas"]
        direction LR
        B["Agent bot<br/>(LLM + ferramentas + memória)"] -->|tática e volume| X["Executor determinístico<br/>PE1 → motor → PE2 → PE3"]
        X --> M["Motor: regras por tentativa"]
        M --> X
        X --> E[("events.jsonl")]
        E -->|OperationalView| A["Agent analista<br/>(LLM + ferramentas)"]
        A -->|nova Policy| M
        E -->|PublicView| B
    end
    E --> AV["evaluation/metrics.py<br/>(EvaluationView)"]
```

### O que não usamos, e por quê

| Recurso das aulas | Decisão | Motivo |
|---|---|---|
| RAG | não usamos | não há base de documentos que um agente precise consultar |
| `Team` | não usamos | item 7 |
| AgentOS | opcional | só se alguém quiser mostrar os traces no vídeo |
| Skills | opcional | o cálculo de ROI já é função; uma skill `taticas-de-ataque` é melhoria |
| Aprovação humana (`requires_confirmation`) | não usamos | o canal de contestação completo ficou fora do recorte |
| Front React (ADR-014) | **removido** | dados mockados podiam parecer roteiro; a demonstração é terminal + gráfico (plano §9.1) |

## Consequências

### Positivas

- Os dois agentes estratégicos são agentes no sentido da aula (modelo + harness), e cada conceito usado tem um arquivo
  e um teste.
- A adaptação é dita nos termos da aula: memória entre rodadas + ferramentas que devolvem o resultado observado.
- O motor continua auditável e testável nas bordas; o LLM não decide tentativa por tentativa.
- O modo `rules` mantém a suíte offline e garante uma demonstração sem chave de API.

### Negativas

- O modo `llm` não é bit a bit reproduzível; a reprodutibilidade vem da seed do simulador, do log do Agno e da execução
  registrada usada na análise.
- Acopla o projeto ao Agno 3.1.7 (`Workflow`, `Loop`, hooks, `ReliabilityEval`).
- Groq + ferramentas + `output_schema` precisa ser testado cedo; a alternativa é a decisão virar chamada de ferramenta
  (`record_decision` / `propose_policy`).

### Neutras

- A ADR-002 fica como histórico: a ideia de "harness real" continua, mas o motor deixa de ser `Agent` e a memória do
  Agno passa a ser usada (no bot e no analista), sem ser fonte de verdade do estado de domínio.
- O catálogo fechado de táticas da ADR-003 continua valendo (`TacticId`, ADR-015 §4).

## Alternativas consideradas

- **Motor também com LLM por tentativa.** Rejeitada: não determinístico, caro e contra a recomendação da aula.
- **Motor como `Agent` com modelo falso (ADR-002).** Rejeitada: é Agno decorativo; o julgamento real do motor é
  escolher a política, e isso o analista faz.
- **Laço de rodadas em Python puro.** Rejeitada: o `Workflow` com `Loop` é o conceito da aula 12 e já traz
  `max_iterations` e `end_condition`.
- **`Team` com líder LLM.** Rejeitada pelo item 7.

## Referências

- `docs/Enunciado.md`, requisitos e critérios de avaliação.
- `docs/Aula 10+11+12.pdf`: agentes (modelo + harness), ferramentas, memória, hooks e guardrails, `Workflow` × `Team`,
  observabilidade e avaliação.
- Plano revisado (#25) §4, §6 e §9; decisões das revisões de 24 e 25/11 (comentários da #25).
- ADR-002 (substituída), ADR-003, ADR-006, ADR-011, ADR-014, ADR-015.
