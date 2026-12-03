# Análise dos resultados — Trabalho 2 (PedeJá · cupom `BEMVINDO`)

> **Estado deste documento (03/12/2026):** a estrutura, as definições e a conta esperada (a partir da configuração)
> estão prontas. As tabelas marcadas com **⏳ execução de referência** só podem ser preenchidas depois que o `Workflow`
> de rodadas (I-07) e a gravação do `events.jsonl` (I-08) estiverem na `dev`. Elas são geradas por
> `evaluation.metrics.render_markdown` a partir do `events.jsonl` da execução, **não escritas à mão** (critério da I-10).

## 1. As duas perguntas que esta análise responde

1. **Pergunta central do enunciado:** como as decisões de um agente mudam o comportamento do outro nas rodadas
   seguintes?
2. **Pergunta do professor (feedback do T1):** se um emulador gera um dispositivo novo por ≈ R$ 5, o bot ainda lucra
   ≈ R$ 15 por conta mesmo com mensagem genérica e limite por dispositivo. O que segura esse bot?

Resposta curta, que a execução de referência precisa confirmar com números:

- **(2)** O limite por dispositivo não muda a conta do bot: com o emulador, nenhum aparelho repete e o custo por conta
  aprovada fica em ≈ R$ 6, bem abaixo dos R$ 20 do cupom. O que segura é **ligar as contas por quem paga**
  (`payer_link`): o emulador multiplica dispositivos, mas não multiplica titulares de pagamento. Todas as contas do bot
  são pagas pelo operador, que não é o dono do CPF vazado da conta; a aprovação cai a zero e o custo por aprovada vira
  "sem aprovação" (ADR-015).
- **(1)** Cada mudança de um lado é causada pelo que o outro fez e foi observado: a mensagem detalhada leva o bot ao
  emulador; a sondagem e a aprovação alta levam o analista à defesa do T1; a defesa do T1 não muda nada, e o padrão
  "contas novas, mesmo pagador" leva o analista ao `payer_link`; o custo por aprovada acima de R$ 20 leva o bot a
  trocar de tática ou recuar; o falso positivo em famílias leva o analista à `payer_verification`.

## 2. Como os números são calculados

Fonte: `src/evaluation/metrics.py`, o único módulo que lê rótulos (ADR-006). Entrada: a `EvaluationView` e o
`events.jsonl` da execução. Teste com a conta feita à mão: `tests/test_metrics.py`.

| Métrica | Definição |
|---|---|
| Gasto do bot | soma do custo das tentativas no `AttackLedger` (cobrado por tentativa, ADR-012 §2) |
| Aprovada | tentativa cuja decisão corrente é `accepted` |
| **Custo por conta aprovada** | gasto ÷ aprovadas; com gasto e 0 aprovadas aparece **"sem aprovação"** (custo infinito) |
| Lucro do bot | descontos recebidos (`redemption_completed`) − gasto |
| ROI | lucro ÷ gasto |
| Falso positivo | tentativa legítima com decisão corrente diferente de `accepted` por decisão do motor |
| Conversão legítima | tentativas legítimas com pedido concluído ÷ tentativas legítimas |
| Perda da plataforma pela fraude | desconto − comissão dos resgates fraudulentos (R$ 20 − R$ 6 = R$ 14 num pedido de R$ 30) |

Desconto e comissão são lidos uma única vez, do evento de resgate; o gasto, uma única vez, do registro de custo (sem
dupla contagem, ADR-012 §7).

## 3. A conta esperada (hipótese, a partir da configuração)

Valores de `config/scenarios.json`: cupom R$ 20; `sms_cpf` R$ 5, `sms_cpf_emulator` R$ 6, `mule` R$ 30;
`verification.bot_pass_rate` 0,2; `verification.legit_pass_rate` 0,9. O bot lucra enquanto **R$ 20 > custo por conta
aprovada = custo por tentativa ÷ taxa de aprovação**.

| Situação | Aprovação do bot | Custo por aprovada | O bot lucra? |
|---|---:|---:|---|
| `sms_cpf` sob B2 (mesmo aparelho), volume N | 1 de N | R$ 5 × N | só com N ≤ 3 |
| `sms_cpf_emulator` sob B2 + defesa do T1 (genérica + limite) | ≈ 100 % | **R$ 6** | **sim, ≈ R$ 14 por conta** ← ponto do professor |
| `sms_cpf_emulator` sob `payer_link` | 0 (o pagador é o operador, diferente do CPF vazado da conta) | **sem aprovação** | não (perde R$ 6 por tentativa) |
| `sms_cpf_emulator` sob `payer_verification` | ≈ 20 % (`bot_pass_rate`) | R$ 6 ÷ 0,2 = **R$ 30** | não |
| `mule` (R$ 30) sob `payer_link` | ≈ 100 % | R$ 30 | não (− R$ 10 por conta) |
| `mule` a **R$ 15** (execução alternativa) | ≈ 100 % | R$ 15 | **sim, ≈ R$ 5 por conta** |

Duas observações que a execução precisa mostrar, e não esconder:

- **Sob a B2, o `device_limit` não acrescenta recusa nova.** A B2 já recusa aparelho repetido; com o emulador nenhum
  aparelho repete. A defesa do T1 fica ligada e não muda a conta do bot: é isso que a rodada correspondente mostra
  (ADR-015, "Por que o limite por dispositivo não aparece sob a B2").
- **A suavização (`payer_verification`) não reabre o ataque**: com a taxa de 0,2 o custo por aprovada do bot vai a
  R$ 30, enquanto o legítimo passa com 0,9. Se a `bot_pass_rate` fosse maior que 0,3 (R$ 6 ÷ 0,3 = R$ 20), a
  suavização devolveria o lucro ao bot.

## 4. Execução de referência ⏳

- Comando: `uv run trabalho-2 --mode llm --seed 42` (e `--mode rules` para a versão sem chave). ⏳ confirmar flags na I-08.
- Evidência: `saidas/runs/<run_id>/events.jsonl` e `saidas/runs/<run_id>/agno.log`. ⏳ `run_id`: _preencher_.
- Modelo usado no modo `llm`: ⏳ _preencher_ (provedor e `model_id` da `get_model()`).

### 4.1 Métricas por rodada ⏳

> Colar aqui a saída de `render_markdown(compute_metrics(view, load_events_jsonl(path)))` da execução de referência.

### 4.2 Cadeia causal por rodada ⏳

Uma linha por rodada, citando o evento do `events.jsonl` (número de sequência) que comprova cada passo.

| Rodada | Ação (bot) | Resposta (motor) | Observação | Adaptação (gatilho e valor observado) |
|---|---|---|---|---|
| 1 | ⏳ | ⏳ | ⏳ | ⏳ |
| 2 | ⏳ | ⏳ | ⏳ | ⏳ |
| 3 | ⏳ | ⏳ | ⏳ | ⏳ |
| 4 (se houver) | ⏳ | ⏳ | ⏳ | ⏳ |
| 5 (se houver) | ⏳ | ⏳ | ⏳ | ⏳ |

O que esta tabela precisa evidenciar:

1. a rodada em que a **defesa do T1 está ligada e o bot com emulador ainda lucra** (custo por aprovada ≈ R$ 6, lucro
   ≈ R$ 14 por conta);
2. a rodada em que o **`payer_link` vira o jogo** (custo por aprovada acima de R$ 20 ou "sem aprovação");
3. a reação do bot (troca de tática ou recuo = volume 0) **depois** de ler o resultado — o `agno.log` e a
   `ReliabilityEval` (I-09) mostram que ele chamou `get_round_result` antes de decidir;
4. se algum gatilho **não** disparou, isso também é resultado e deve aparecer aqui.

## 5. Execução alternativa: laranja a R$ 15 ⏳

Mesma seed e mesma configuração, só com `costs.tactics.mule = 15.0`.

> Colar aqui a tabela da execução alternativa (`run_id`: ⏳).

Leitura esperada: depois do `payer_link`, o bot passa ao laranja e volta a lucrar ≈ R$ 5 por conta. **A defesa por
pagador só funciona enquanto conseguir um pagador real custar mais que o cupom.**

## 6. Limitações

- **Laranjas** contornam o vínculo por pagador. No simulador custam R$ 30, mais que o cupom; na vida real o preço varia
  e o ataque vira outro tipo de crime (uso de identidade de terceiros).
- **Falso positivo** em famílias e repúblicas em que uma pessoa paga pela outra. A `payer_verification` reduz, mas não
  zera: com a taxa de 0,9, 10 % dos legítimos que caem em verificação falham.
- **Custos hipotéticos e configuráveis**, como no T1; a `bot_pass_rate` de 0,2 também é hipótese, e o resultado da
  suavização depende dela (seção 3).
- **LLM não determinístico:** outra execução no modo `llm` pode seguir outra trajetória. A análise usa a execução
  registrada; a seed fixa e o `agno.log` permitem auditá-la. O modo `rules` é reproduzível.
- **Escala pequena:** coorte legítima de 30 clientes e poucas contas do bot por rodada; taxas com poucas tentativas são
  ruidosas.
- O cenário simplifica famílias: quem divide pagador tem aparelho próprio (ADR-015).

## 7. Melhorias possíveis

- **R$ 10 no 1º pedido + R$ 10 no 2º** (baixar o ganho): o bot precisa de duas compras reais por conta, e o custo por
  aprovada passa a competir com R$ 10 por compra.
- **Detecção de emulador** (atestação do aparelho; subir o custo): o dispositivo deixa de ser quase de graça.
- Ligar o front React ao `events.jsonl` real (ADR-014, adiada).

## 8. Referências

- `docs/Enunciado.md` §3–§4; feedback do professor (README do T1, linhas 296, 396 e 434).
- `docs/Trabalho1.md` §5.4–§5.5.
- ADR-012 (economia do atacante), ADR-015 (vínculo por pagador), ADR-016 (agentes Agno).
