# Roteiro do vídeo — Trabalho 2

**Regra:** cada integrante grava a **própria parte**, mostra o **próprio código** e a **rodada** que evidencia o efeito
dela (a nota é individual nos 100 pontos). Gravação até **sex 04/12**; montagem e entrega no **sáb 05/12, até 18h**
(Ariessa + Maria Eduarda).

**Base de tudo:** uma única **execução de referência**, para as rodadas citadas baterem entre as falas. As rodadas
abaixo são as da execução no modo `rules` (`seed` 42, `run_id` `run_7adbd120cace`), descrita em
`ANALISE_RESULTADOS.md` §4, reproduzível com `uv run trabalho-2 --mode rules --seed 42`. O modo `llm` pode seguir
outra trajetória; por isso as rodadas citadas são as da execução em regras.

**Duração sugerida:** cerca de 10,5 minutos no total: 1,5 min para cada parte de implementação e 3 min para a
Ariessa, divididos entre abertura (30 s), análise (1,5 min) e fechamento (1 min).

> **A execução em uma linha:** R1 `sms_cpf`, 1 de 5 aprovada (aparelho repetido) → R2 emulador, 5 de 5 → analista
> liga a defesa do T1 → R3 emulador, 5 de 5, R$ 6 por aprovada (**o ponto do professor**) → analista liga o
> `payer_link` → R4 emulador, 0 de 5, "sem aprovação" → analista liga a `payer_verification` → R5 o bot recua.

## Sequência

| # | Quem | Tempo | O que fala | O que mostra na tela |
|---|---|---|---|---|
| 1 | **Ariessa** | 30 s | Abertura: o cupom `BEMVINDO`, o recorte AM2 → AM3 e a pergunta do professor: "o emulador custa ≈ R$ 5, o bot ainda lucra ≈ R$ 15; o que segura?" | README (resumo) e a tabela de alavancas da ADR-015 |
| 2 | **Eduardo** | 1,5 min | O `Workflow` + `Loop` do Agno: a ordem fixa da rodada (bot → executor → analista), mínimo 3 e máximo 5 rodadas, parada por estabilização, e o estado que passa de uma rodada para a outra | `controllers/rounds.py`; o terminal rodando `uv run trabalho-2 --mode llm` com o quadro por rodada |
| 3 | **Mirieli** | 1,5 min | O bot como agente: modelo + ferramentas (`get_round_result`, `record_decision`) + memória + guardrail. **Rodada 1:** 4 das 5 contas recusadas com "Este aparelho já foi usado em outra conta."; na **rodada 2** o bot troca para `sms_cpf_emulator`. **Rodada 5:** depois de "gasto R$ 30, 0 aprovações", recua (volume 0), porque o laranja (R$ 30) custa mais que o cupom | código do bot; trecho do `agno.log` com a chamada de `get_round_result` antes da decisão; eventos `tactic_chosen` #86 e #358 (com o `observation_used`) |
| 4 | **Maria Eduarda** | 1,5 min | O motor em regras: B2, mensagem detalhada × genérica, `device_limit`, `payer_link`. **Rodada 3:** a defesa do T1 está ligada e o bot com emulador aprova 5 de 5 (R$ 14 por conta); o limite por aparelho não dispara nenhuma vez, porque nenhum aparelho repete. **Rodada 4:** o `payer_link` recusa as 5 por pagador repetido, com a mensagem genérica | `agents/engine.py`; eventos `coupon_decided` das rodadas 3 e 4; linhas 3 e 4 na tabela de métricas |
| 5 | **Vitória** | 1,5 min | O analista: lê as métricas operacionais e muda **uma alavanca por rodada** (defesa do T1 → `payer_link` → `payer_verification`), com o guardrail. **Rodada 2:** sondagem = 5 (limiar 3) → defesa do T1. **Rodada 3:** 5 resgates no mesmo pagador (limiar 5) → `payer_link`. **Rodada 4:** 8 recusas por pagador e conversão legítima de 57 % → 33 % → `payer_verification`. Contar por que o limiar de contas por pagador é 5: com 4, uma família legítima disparava o `payer_link` na rodada 1 | código do analista; eventos `policy_changed` #178, #273 e #356; trecho do `agno.log` |
| 6 | **Guilherme** | 1,5 min | Evidência e governança: `events.jsonl`, `agno.log`, o gráfico por rodada e a `ReliabilityEval`, que prova que o bot consulta o resultado antes de decidir (não é roteiro) | `saidas/runs/<run_id>/`; o teste `tests/test_agent_reliability.py` passando; o gráfico |
| 7 | **Ariessa** | 1,5 min | Análise: a tabela por rodada (gerada pelo `metrics.py`): R$ 6 por aprovada na rodada 3 com a defesa do T1 ligada; "sem aprovação" na rodada 4 com o `payer_link`; o recuo na rodada 5. Depois, a execução com o laranja a R$ 15: na rodada 5 o bot troca para o laranja e volta a lucrar R$ 5 por conta | `ANALISE_RESULTADOS.md` §4 e §5; `evaluation/metrics.py` |
| 8 | **Ariessa** | 1 min | Fechamento (texto abaixo) e limitações | `ANALISE_RESULTADOS.md` §6 e §7 |

## Fechamento (fala da Ariessa)

> **Pergunta central — como as decisões de um agente mudam o comportamento do outro?** Na nossa execução, cada mudança
> foi causada pelo que o outro lado fez e foi observado: a mensagem detalhada ensinou o bot a trocar só o aparelho; a
> sondagem levou o analista à defesa do T1; a defesa do T1 não mudou a conta do bot, e as contas novas pagas pelo
> mesmo operador levaram o analista ao vínculo por pagador; o "sem aprovação" levou o bot a recuar; e as famílias
> recusadas por pagador levaram o analista a suavizar com verificação.
>
> **Pergunta do professor — o que segura o bot com emulador?** O limite por dispositivo, não: o simulador mostrou o bot
> lucrando ≈ R$ 14 por conta com ele ligado. Segura ligar as contas por quem paga, porque o emulador multiplica
> aparelhos, mas não multiplica titulares de pagamento. A defesa só vale enquanto um pagador real custar mais que o
> cupom: com o laranja a R$ 15, o bot volta a lucrar.

As rodadas e os números acima são os da execução de referência em regras; se alguém mostrar uma execução no modo
`llm`, deve dizer que ela pode seguir outra trajetória.

## Checklist antes de gravar

- [ ] Execução de referência gravada (modo `llm`, I-08) e `run_id` anotado acima; se a trajetória mudou, rodadas atualizadas.
- [ ] Tabela da análise gerada a partir do `events.jsonl` dessa execução.
- [ ] Cada integrante sabe qual rodada e qual evento abre.
- [ ] Ninguém mostra o front React (adiado, dados sintéticos).
- [ ] Nenhuma tela mostra chave de API (`.env`).
