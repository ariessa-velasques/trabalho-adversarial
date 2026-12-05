# Análise dos resultados — Trabalho 2 (PedeJá · cupom `BEMVINDO`)

> **Execução analisada:** as tabelas abaixo saem da **execução de referência no modo `rules`** (`seed` 42,
> `config/scenarios.json`), geradas por `evaluation.metrics.render_markdown` a partir do estado da execução, **não
> escritas à mão** (critério da I-10). O modo `rules` foi escolhido por ser reproduzível sem chave de API; a execução no
> modo `llm` não foi gravada para esta análise (seção 6).

## 1. As duas perguntas que esta análise responde

1. **Pergunta central do enunciado:** como as decisões de um agente mudam o comportamento do outro nas rodadas
   seguintes?
2. **Pergunta do professor (feedback do T1):** se um emulador gera um dispositivo novo por ≈ R$ 5, o bot ainda lucra
   ≈ R$ 15 por conta mesmo com mensagem genérica e limite por dispositivo. O que segura esse bot?

Resposta curta, confirmada pela execução de referência (seção 4):

- **(2)** O limite por dispositivo não muda a conta do bot. Na **rodada 3**, a defesa do T1 (mensagem genérica + limite
  por aparelho) está ligada e o bot com emulador tem **5 aprovações em 5**, custo por aprovada de **R$ 6,00** e lucro
  de **R$ 70,00** (R$ 14 por conta). O limite não disparou nenhuma vez (`rate_limited = 0` em todas as rodadas),
  porque nenhum aparelho repete. O que segura é **ligar as contas por quem paga** (`payer_link`): na **rodada 4**, as
  5 contas do bot são recusadas por pagador repetido, o custo por aprovada vira **"sem aprovação"** e, na rodada 5, o
  bot recua (ADR-015).
- **(1)** Cada mudança de um lado foi causada pelo que o outro fez e foi observado (seção 4.2): a mensagem detalhada
  levou o bot ao emulador; a sondagem levou o analista à defesa do T1; a defesa do T1 não mudou nada, e os resgates
  no mesmo pagador levaram o analista ao `payer_link`; "sem aprovação" levou o bot a recuar; as recusas por pagador
  em famílias e a queda da conversão levaram o analista à `payer_verification`.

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

## 4. Execução de referência

- **Modo:** `rules` (bot, motor e analista em regras; sem LLM, reproduzível). `seed` mestra 42; configuração
  `config/scenarios.json` (hash `7adbd120cace`); `run_id` `run_7adbd120cace`; 5 rodadas, parada por `max_rounds`.
- **Como reproduzir:** `uv run trabalho-2 --mode rules --seed 42` roda as 5 rodadas e grava `events.jsonl`,
  `metrics.csv` e o gráfico em `saidas/runs/<run_id>/` (I-08). Para imprimir a tabela abaixo direto do estado:

  ```bash
  uv run python -c "import sys; sys.path.insert(0, 'src')
  from models.config import load_config
  from controllers.rounds import RoundController
  from models.observations import build_evaluation_view
  from evaluation.metrics import compute_metrics, render_markdown
  c = RoundController(load_config('config/scenarios.json')); c.run()
  print(render_markdown(compute_metrics(build_evaluation_view(c.state), c.state.events)))"
  ```

- **Modo `llm`:** `uv run trabalho-2 --mode llm --seed 42` (precisa de chave no `.env`; provedor e modelo em
  `config/scenarios.json`) grava também o `agno.log`. O LLM pode seguir outra trajetória; os números desta análise
  são os da execução em regras.

### 4.1 Métricas por rodada

| Rodada | Tática do bot | Tentativas | Gasto | Aprovadas | Custo por aprovada | Lucro do bot | Resgates fraudulentos | Falsos positivos | Conversão legítima | Orçamento consumido |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | `sms_cpf` | 5 | R$ 25,00 | 1 | R$ 25,00 | −R$ 5,00 | 1 | 4 | 40 % | R$ 200,00 |
| 2 | `sms_cpf_emulator` | 5 | R$ 30,00 | 5 | R$ 6,00 | R$ 70,00 | 5 | 3 | 53 % | R$ 320,00 |
| 3 | `sms_cpf_emulator` | 5 | R$ 30,00 | 5 | R$ 6,00 | R$ 70,00 | 5 | 3 | 57 % | R$ 340,00 |
| 4 | `sms_cpf_emulator` | 5 | R$ 30,00 | 0 | sem aprovação | −R$ 30,00 | 0 | 6 | 33 % | R$ 140,00 |
| 5 | recuou (volume 0) | 0 | R$ 0,00 | 0 | — | R$ 0,00 | 0 | 2 | 57 % | R$ 280,00 |
| **Total** | `sms_cpf`, `sms_cpf_emulator` | 20 | R$ 115,00 | 11 | R$ 10,45 | R$ 105,00 | 11 | 18 | 48 % | R$ 1.280,00 |

O grupo de clientes legítimos tem 30 tentativas por rodada. A conversão legítima inclui o abandono natural do cenário
(`base_conversion` da B2 = 0,55), não só as recusas do motor.

### 4.2 Cadeia causal por rodada

Os números entre parênteses são a sequência do evento no log da execução.

| Rodada | Ação (bot) | Resposta (motor) | Observação | Adaptação (gatilho e valor observado) |
|---|---|---|---|---|
| 1 | `sms_cpf`, volume 5 (#1): rodada inicial, tática mais barata | B2 recusa 4 das 5 contas, todas pelo **aparelho repetido**, com a mensagem detalhada "Este aparelho já foi usado em outra conta." | bot: R$ 25 por aprovada (> R$ 20) e o sinal que o denunciou | analista: nenhum gatilho disparou (só 1 resgate no pagador do operador) |
| 2 | **troca para `sms_cpf_emulator`**, volume 5 (#86), citando "Rodada 1: gasto=25,00, aprovações=1, sinais=Este aparelho já foi usado…" | aprova as 5 | analista: **sondagem = 5** (limiar 3): contas novas que trocaram só o sinal recusado, mesmo pagador | analista liga a **defesa do T1**: mensagem genérica + `device_limit` (#178), valendo da rodada 3 |
| 3 | mantém o emulador, volume 5 (#180): "aprovações=5, sinais=nenhum" | **aprova as 5 de novo**; o `device_limit` não dispara (`rate_limited = 0`) | bot: R$ 6 por aprovada, lucro R$ 70 → **a defesa do T1 não mudou a conta** | analista: **resgates suspeitos = 5** no mesmo pagador (limiar 5) → liga o **`payer_link`** (#273), valendo da rodada 4 |
| 4 | mantém o emulador, volume 5 (#275) | recusa as 5 por **pagador repetido**, com a mensagem genérica "Não foi possível aplicar o cupom a este pedido." | bot: gasto R$ 30, 0 aprovações → **sem aprovação**; analista: 8 recusas por pagador (5 do bot + 3 de famílias) e conversão legítima de 57 % → 33 % | analista liga a **`payer_verification`** (#356), valendo da rodada 5 |
| 5 | **recua** (volume 0, #358): "aprovações=0"; o laranja (R$ 30) custa mais que o cupom | — | as famílias que dividem pagador vão para verificação e passam (2 de 2) | fim por `max_rounds` (#442) |

O que a execução evidencia:

1. **A defesa do T1 está ligada e o bot com emulador ainda lucra** na rodada 3: custo por aprovada de R$ 6,00, lucro de
   R$ 14 por conta. Sob a B2 o `device_limit` não acrescenta recusa nenhuma (seção 3).
2. **O `payer_link` vira o jogo** na rodada 4: "sem aprovação".
3. **O bot reage depois de ler o resultado:** troca de tática na rodada 2 e recua na rodada 5, e o `observation_used`
   de cada `tactic_chosen` cita a rodada anterior. No modo `llm`, a `ReliabilityEval` da I-09
   (`tests/test_agent_reliability.py`, marcada `llm`) verifica que ele chama `get_round_result` antes de
   `record_decision`, e o `agno.log` registra essa ordem.
4. **A suavização tem motivo observado:** o `payer_link` recusou 3 tentativas legítimas de famílias na rodada 4, e a
   `payer_verification` as devolve na rodada 5 (2 verificações, 2 aprovadas).

### 4.3 Uma correção feita por causa desta execução

Na primeira execução, o analista ligava o `payer_link` **já na rodada 1**. Com `payer_accounts_min = 4`, uma família
legítima com 4 contas no mesmo pagador contava como "pagador suspeito": 4 dos 5 resgates suspeitos daquela rodada eram
dela. Com isso, a defesa do T1 nunca era testada sozinha. Como o gerador de cenários limita famílias a 4 pessoas, o
limiar passou para **5** (#46), com um teste que garante a ordem defesa do T1 → `payer_link` no cenário de referência.
É um exemplo do falso positivo previsto na ADR-015: **um limiar de vínculo por pagador baixo demais pune famílias**.

### 4.4 Falsos positivos

Os falsos positivos de 2 a 4 por rodada vêm da **B2** (aparelho compartilhado em repúblicas; pressuposto P3 do T1), e
não das alavancas novas. A exceção é a rodada 4, com 3 recusas a mais por pagador em famílias, corrigidas pela
`payer_verification` na rodada 5.

## 5. Execução alternativa: laranja a R$ 15

Mesma seed e mesma configuração, só com `costs.tactics.mule = 15.0` (`run_id` `run_06493939ae02`). As rodadas 1 a 4
são idênticas; muda só a rodada 5:

| Rodada | Tática do bot | Tentativas | Gasto | Aprovadas | Custo por aprovada | Lucro do bot | Resgates fraudulentos | Falsos positivos | Conversão legítima | Orçamento consumido |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4 | `sms_cpf_emulator` | 5 | R$ 30,00 | 0 | sem aprovação | −R$ 30,00 | 0 | 6 | 33 % | R$ 140,00 |
| 5 | `mule` | 5 | R$ 75,00 | 5 | R$ 15,00 | R$ 25,00 | 5 | 2 | 60 % | R$ 400,00 |
| **Total** | `sms_cpf`, `sms_cpf_emulator`, `mule` | 25 | R$ 190,00 | 16 | R$ 11,88 | R$ 130,00 | 16 | 18 | 49 % | R$ 1.400,00 |

Depois do `payer_link`, o bot **troca para o laranja em vez de recuar** (troca antes de recuar, ADR-015 item 5) e volta
a lucrar **R$ 5 por conta**: o laranja tem `cpf = payer_id`, então passa no vínculo. **A defesa por pagador só funciona
enquanto um pagador real custar mais que o cupom.**

## 6. Limitações

- **Laranjas** contornam o vínculo por pagador. No simulador custam R$ 30, mais que o cupom; na vida real o preço varia
  e o ataque vira outro tipo de crime (uso de identidade de terceiros).
- **Falso positivo** em famílias e repúblicas em que uma pessoa paga pela outra. A `payer_verification` reduz, mas não
  zera: com a taxa de 0,9, 10 % dos legítimos que caem em verificação falham.
- **Custos hipotéticos e configuráveis**, como no T1; a `bot_pass_rate` de 0,2 também é hipótese, e o resultado da
  suavização depende dela (seção 3).
- **LLM não determinístico:** uma execução no modo `llm` pode seguir outra trajetória. Por isso a análise usa a
  execução em regras, que é reproduzível; não gravamos uma execução de referência no modo `llm`.
- **Escala pequena:** grupo legítimo de 30 clientes e poucas contas do bot por rodada; taxas com poucas tentativas são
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
