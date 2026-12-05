# ADR-015: Resposta ao feedback — vínculo das contas pelo titular do pagamento

## Status

Aceita — 03/12/2026 — nova. Registra as decisões do plano revisado (#25) e das três revisões de 24–25/11. Emenda a
ADR-011 (defesa da AM3 e rodadas) e a ADR-012 (catálogo e custos do bot).

## Contexto

### O feedback do professor

Na AM3 do Trabalho 1, o bot lê a mensagem de recusa ("este CPF já foi usado", "este dispositivo já resgatou o cupom"),
descobre qual sinal o denunciou e troca só esse sinal. A defesa proposta no T1 foi **mensagem genérica + limite de
tentativas por dispositivo, sessão e cartão** (por exemplo, 3 em 24 h) — README do T1, linhas 296 (rodada 2: emulador
com dispositivo novo por conta, `c ≈ R$ 5`, lucro de ≈ R$ 15), 396 (AM3) e 434 (limite de tentativas).

O professor apontou que **o dispositivo sai quase de graça**: com um emulador, o bot cria um dispositivo novo por conta
a ≈ **R$ 5** por conta (SMS R$ 3 + CPF R$ 2 + emulador). Como o cupom vale **R$ 20**, o bot continua lucrando
≈ **R$ 15** por conta. O limite por dispositivo não muda essa conta, porque nenhum dispositivo chega a repetir.

### A conta que decide se o ataque compensa

O T1 (§5.4) e a ADR-012 já trazem o indicador certo: não importa o custo de uma tentativa, e sim o **custo por conta
aprovada**, que inclui as tentativas recusadas.

```text
custo por conta aprovada = gasto das tentativas ÷ tentativas aprovadas
o bot lucra enquanto       R$ 20 > custo por conta aprovada
```

Com R$ 5 por tentativa, o bot só deixa de lucrar se a aprovação cair **abaixo de 25 %** (R$ 5 ÷ 0,25 = R$ 20). A
defesa precisa mexer em uma de três alavancas:

| Alavanca | Exemplo | Efeito sobre o bot |
|---|---|---|
| **Baixar a aprovação** com um sinal que o bot não multiplica barato | um cupom por **titular de pagamento**; CPF do pagador igual ao da conta | todas as contas do bot têm o mesmo pagador: o operador |
| **Subir o custo** de cada conta | detecção de emulador (atestação do aparelho) | o dispositivo deixa de ser quase de graça |
| **Baixar o ganho** por conta | R$ 10 no 1º pedido + R$ 10 no 2º | o bot precisa de duas compras reais por conta |

### Por que o limite por dispositivo não aparece sob a B2

O recorte começa em B2 (ADR-011, plano §5), e a B2 **já recusa dispositivo repetido**. Com `sms_cpf` (mesmo aparelho),
a segunda conta já cai na B2; com `sms_cpf_emulator` (aparelho novo por conta), nenhum aparelho repete. Em nenhum dos
dois casos o `device_limit` acrescenta uma recusa nova (3ª revisão, ponto 5). O ponto do professor, portanto, não se
mostra como "o limite dispara e o bot escapa", e sim como **"B2 + defesa do T1 ligada + emulador: o bot ainda lucra"**.

## Decisão

1. **"O dispositivo é barato, mas quem paga não é."** O motor liga as contas pelo **titular do pagamento**: o sinal
   `payer_id` (em `Signals`, I-03) é o **CPF de quem paga**, sintético, sem processar pagamento. É coerente com o T1,
   que já trata o cartão como sinal de correlação (§6.1) e deixa pagamento real fora do escopo.
2. **Três alavancas na `Policy`, ligadas uma por rodada** (I-03/I-05/I-06), na ordem do menor atrito para o legítimo:
   1. **defesa do T1:** `message_mode = generic` + `device_limit = true` (a defesa que o professor criticou fica no
      simulador, para ser mostrada falhando);
   2. **`payer_link = true`:** pagador já visto em outra conta, **ou pagador diferente do CPF da conta** → a tentativa
      é recusada. A segunda condição é o "CPF do pagador igual ao CPF da conta" da tabela de alavancas: com CPF vazado
      e pagamento do operador, nenhuma conta do bot passa, nem a primeira;
   3. **`payer_verification = true`:** pagador repetido vai para **verificação** em vez de recusa (alavanca de
      suavização para famílias e repúblicas).

   O analista (ADR-016) muda **uma alavanca por rodada**; isso vale para o LLM (instruções + guardrail) e para o
   fallback em regras.
3. **Verificação com saída** (decisão 6 da 1ª revisão e 6 da 3ª revisão): quem cai em verificação passa com
   probabilidade `verification.legit_pass_rate` (0,9) se for legítimo e `verification.bot_pass_rate` (0,2) se for o
   bot sem laranja. Sem essa taxa, verificar seria sempre melhor que recusar e a suavização não teria custo.
4. **Catálogo e custos do bot** (substitui a tabela da ADR-012 §3; valores em `costs.tactics`, por tentativa, **total**
   por conta):

   | Tática (`TacticId`) | Sinais | Custo | Lucro por conta aprovada |
   |---|---|---:|---:|
   | `sms_cpf` | SMS virtual (R$ 3) + CPF vazado (R$ 2) novos; **mesmo aparelho**; paga com o CPF do operador | R$ 5 | R$ 15 (só a 1ª conta passa na B2) |
   | `sms_cpf_emulator` | o mesmo + **aparelho emulado novo** por conta (R$ 1) | **R$ 6** | **≈ R$ 14** |
   | `mule` | laranja empresta CPF e pagamento reais (`cpf = payer_id`); telefone e aparelho novos | **R$ 30** (total, não soma aos R$ 5) | negativo (− R$ 10) |

   **Por que R$ 6 e não R$ 5 no emulador** (3ª revisão, ponto 2): com as duas táticas ao mesmo preço, dispositivo novo
   sempre ganha, o LLM pularia a AM3 e o fallback teria de começar fixo numa tática (roteiro). O R$ 1 a mais mantém a
   escolha econômica real e o ponto do professor: o bot ainda lucra ≈ R$ 14 por conta.
5. **Comportamento econômico do bot** (registrado aqui porque define quando a defesa "vira o jogo"):
   - o bot **troca de tática antes de recuar**; só recua se nenhuma tática restante compensar. **Recuar = volume 0**;
   - o ROI é medido pela tática da **última rodada**, não pelo acumulado (o gasto anterior já está perdido);
   - gasto > 0 com **0 aprovações = custo por aprovada infinito** → o bot recua; nas métricas aparece como
     "sem aprovação", sem dividir por zero.
6. **Regra do cupom** (decisão do grupo, plano §11): o cupom vale **só para a primeira compra**. Se o primeiro pedido
   for de R$ 30 ou menos, a compra é concluída sem desconto e a conta perde a elegibilidade para sempre.

## Consequências

### Positivas

- A crítica do professor vira **resultado do simulador**, não argumento: com a defesa do T1 ligada e o emulador, o
  custo por aprovada fica em ≈ R$ 6 e o bot segue lucrando.
- A defesa nova ataca a alavanca certa: todas as contas do bot têm o mesmo pagador, então a aprovação cai e o custo por
  aprovada passa de R$ 20.
- O `device_limit` continua na `Policy`, o que permite mostrar que ele está ligado e não muda nada.

### Negativas

- **Laranjas** contornam o vínculo. Custam mais que o cupom (R$ 30 > R$ 20), mas levam o ataque a outro tipo de crime.
  Se um pagador real custar menos que o cupom (teste da análise: laranja a **R$ 15** no total, lucro ≈ R$ 5), a defesa
  deixa de funcionar.
- **Falso positivo** em famílias e repúblicas em que uma pessoa paga pela outra. Por isso existe `payer_verification`,
  e o analista deve suavizar se a conversão dos legítimos cair.
- Os custos são **hipotéticos e configuráveis**, como no T1; `bot_pass_rate = 0,2` também é hipótese.
- Família que divide pagador tem aparelho próprio no cenário (3ª revisão, ponto 12); aparelho compartilhado só aparece
  em quem não divide pagador. É uma simplificação do gerador de cenários.

### Neutras

- O `payer_id` usa o mesmo formato do `cpf`; para o laranja, `cpf = payer_id`.
- Nenhum valor de negócio entra no código: custos, taxas e limites ficam em `config/scenarios.json` (ADR-005).

## Alternativas consideradas

- **Manter só mensagem genérica + limite (T1).** Rejeitada: é exatamente o que o professor mostrou que não muda a conta
  do bot.
- **Detecção de emulador (subir o custo).** Não implementada: exigiria modelar atestação de aparelho, fora do escopo do
  T1. Fica como melhoria na análise.
- **R$ 10 no 1º pedido + R$ 10 no 2º (baixar o ganho).** Não implementada: muda a regra do cupom definida no T1. Fica
  como melhoria na análise.
- **Emulador ao mesmo preço do `sms_cpf` (R$ 5).** Rejeitada pelo motivo do item 4.
- **Laranja somado aos R$ 5 (R$ 35).** Rejeitada (1ª revisão, ponto 7): R$ 30 já é o custo total da conta com laranja.

## Referências

- Feedback do professor sobre o T1: README do T1, linhas 296, 396 e 434.
- `docs/Trabalho1.md`: §3 (custos por rodada), §4.5 (AM3), §5.4 (incentivos: G = R$ 20 − c), §6.1 (cartão como sinal de
  correlação).
- Plano revisado (#25) §3 e §11; decisões das revisões de 24 e 25/11 (comentários da #25).
- ADR-006 (separação de informação), ADR-011 (protocolo da rodada), ADR-012 (economia do atacante), ADR-016 (agentes).
