# Arquitetura dos agentes

Descrição dos agentes nos termos das aulas 10–12 do professor Paulo: **agente = modelo (o "cérebro") + harness**
(prompt de sistema, ferramentas, memória, hooks e guardrails). As decisões estão nas
[ADR-015](adr/ADR-015-vinculo-por-titular-de-pagamento.md) e [ADR-016](adr/ADR-016-agentes-agno-conforme-as-aulas.md).

> ⏳ Os nomes de arquivo do bot, do analista e das rodadas seguem as issues I-04, I-06 e I-07. Conferir quando os PRs
> entrarem na `dev`.

## 1. Uma rodada

```mermaid
flowchart LR
    subgraph WF["Workflow do Agno — Loop de 3 a 5 rodadas (controllers/rounds.py)"]
        direction LR
        B["Agent bot<br/>LLM + get_round_result + record_decision<br/>+ memória"] -->|tática e volume| X["Executor determinístico<br/>cadastro (PE1) → motor → pedido (PE2) → resposta (PE3)"]
        X <--> M["Motor antifraude<br/>regras por tentativa<br/>agents/engine.py"]
        X --> E[("estado + events.jsonl")]
        E -->|OperationalView| A["Agent analista do motor<br/>LLM + get_operational_metrics + propose_policy"]
        A -->|nova Policy| M
        E -->|PublicView| B
    end
    E -->|EvaluationView| AV["evaluation/metrics.py<br/>(único leitor dos rótulos)"]
```

Ordem fixa de cada rodada (o `Workflow` fixa a ordem; os agentes decidem o conteúdo):

1. **Bot decide:** chama `get_round_result` (o que aconteceu na rodada anterior) e registra tática e volume com
   `record_decision`.
2. **Executor joga:** gera as contas do bot pela tática e as do grupo de clientes legítimos; cada tentativa passa por cadastro →
   `decide(attempt, operational_view, policy)` → pedido → resposta pública.
3. **Analista decide:** chama `get_operational_metrics` e, se um gatilho disparou, muda **uma** alavanca da `Policy` com
   `propose_policy`.
4. **Fim da rodada:** evento `round_closed`; o `Loop` para no máximo de rodadas ou, a partir da 3ª, se nenhum lado
   mudou nada.

## 2. Bot caçador de cupons

| Parte do harness | No projeto |
|---|---|
| **Objetivo** | maximizar o lucro `20 × resgates − gasto` |
| **Modelo** | `get_model()` da aula (Anthropic ou Groq) no modo `llm`; política em regras equivalente no modo `rules` |
| **Prompt de sistema** | objetivo, catálogo de táticas com custos, regra de recuo (trocar de tática antes de recuar; recuar = volume 0) |
| **Prompt de usuário** | o resumo da rodada anterior |
| **Ferramentas** | `get_round_result` (tentativas, aprovações, gasto e custo por aprovada **da última rodada**), `record_decision` (tática + volume, esquema fechado) |
| **Memória** | histórico e memória entre rodadas (`SqliteDb`, `add_history_to_context`): lembra o que já tentou e o resultado |
| **Guardrails** | bloqueia tática fora do catálogo e gasto acima do orçamento de ataque (`guardrail_blocked`); `PIIDetectionGuardrail` com padrão de CPF |
| **Vê** | só a `PublicView`: as próprias tentativas com a resposta pública, o próprio gasto e as aprovações |
| **Não vê** | a política do motor, sinais de outras contas, o motivo interno das recusas, rótulos |

Catálogo (custo total por tentativa): `sms_cpf` R$ 5 (mesmo aparelho), `sms_cpf_emulator` R$ 6 (aparelho emulado novo
por conta) e `mule` R$ 30 (laranja: CPF e pagamento reais de outra pessoa).

## 3. Motor antifraude

O motor tem duas peças, porque decide em dois níveis.

### 3.1 Regras por tentativa (`agents/engine.py`) — sem LLM

Decidir uma tentativa é escolher entre opções fixas (aceitar, recusar, pedir verificação, limitar). Precisa ser
auditável e testável nas bordas: é o caso em que a aula recomenda código em vez de token.

- **B2:** recusa telefone, CPF ou aparelho já vistos em outra conta.
- **Alavancas da `Policy`** (ligadas pelo analista, uma por rodada): `message_mode` detalhada → genérica, `device_limit`
  (3 tentativas por 24 h), `payer_link` (pagador já visto em outra conta ou diferente do CPF da conta → recusa),
  `payer_verification` (os mesmos casos → verificação).
- **Verificação com saída:** o legítimo passa com `legit_pass_rate` (0,9); o bot sem laranja com `bot_pass_rate` (0,2).
- Recebe a `OperationalView`, nunca o estado inteiro; a resposta pública nunca revela o motivo quando a mensagem é
  genérica.

### 3.2 Agente analista

| Parte do harness | No projeto |
|---|---|
| **Objetivo** | escolher a política da próxima rodada: menos fraude com o menor atrito para o legítimo |
| **Modelo** | `get_model()` no modo `llm`; gatilhos em regras equivalentes no modo `rules` |
| **Ferramentas** | `get_operational_metrics` (só contagens: aprovações, recusas por sinal, pagadores repetidos, conversão, sondagem), `propose_policy` (esquema fechado) |
| **Memória** | histórico do analista entre rodadas |
| **Guardrails** | **uma alavanca por rodada**, na ordem defesa do T1 → `payer_link` → `payer_verification`; não desliga o `payer_link` com resgate suspeito alto; CPF não vai ao LLM |
| **Vê** | a `OperationalView`: sinais, decisões e agregados |
| **Não vê** | rótulos, a tática e o custo do bot |

## 4. Separação de informação

| Projeção | Quem recebe | O que tem |
|---|---|---|
| `PublicView` | bot | só o que é do bot |
| `OperationalView` | motor e analista | política, tentativas com sinais, decisões, agregados; sem rótulos, tática ou custo do bot |
| `EvaluationView` | `evaluation/metrics.py` | a operacional + rótulos, mapa pessoa↔conta e registro de custo |

As ferramentas devolvem só contagens: nenhum CPF, `payer_id` ou `account_id` chega ao LLM. `agents/` e
`models/checkout.py` nunca importam `evaluation/` (há teste para isso).

## 5. Por que `Workflow` e não `Team`

- No `Team` um líder LLM decide quem age e enxerga os dois lados. Isso quebra a separação de informação: o "chefe"
  veria a tática do bot e a política do motor ao mesmo tempo.
- No `Workflow` a ordem da rodada é fixada em código e cada passo pode ser função ou agente: é exatamente o protocolo
  ação → resposta → observação → adaptação.
- O `Loop` do Agno já traz `max_iterations` e `end_condition`; a parada por estabilização também vira evidência.

Não usamos RAG (não há base de documentos a consultar) nem AgentOS (opcional, só para mostrar traces).

## 6. Por que não é roteiro

- A ordem das alavancas e o catálogo são fixos; **quando** cada mudança acontece não é. Ela só acontece se o gatilho
  disparar com o que foi observado.
- A `ReliabilityEval` do Agno (I-09) verifica que o bot chama `get_round_result` **antes** de `record_decision`.
- Mudar a seed ou um custo na configuração muda a trajetória (ex.: laranja a R$ 15; análise, seção 5).
