# Roteiro do vídeo — Trabalho 2

**Regra:** cada integrante grava a **própria parte**, mostra o **próprio código** e a **rodada** que evidencia o efeito
dela (a nota é individual nos 100 pontos). Gravação até **sex 04/12**; montagem e entrega no **sáb 05/12, até 18h**
(Ariessa + Maria Eduarda).

**Base de tudo:** uma única **execução de referência** no modo `llm`, gravada em `saidas/runs/<run_id>/` (⏳ `run_id`
a definir depois da I-07/I-08). Todo mundo mostra a mesma execução, para as rodadas citadas baterem entre as falas.
Se a chave falhar no dia, usar a execução já gravada ou o modo `rules`.

**Duração sugerida:** cerca de 10,5 minutos no total: 1,5 min para cada parte de implementação e 3 min para a
Ariessa, divididos entre abertura (30 s), análise (1,5 min) e fechamento (1 min).

> ⏳ As rodadas abaixo seguem a hipótese do plano (§7). Depois da execução de referência, trocar o número de cada
> rodada pelo que de fato aconteceu. **Não forçar a hipótese:** se um gatilho não disparou, a fala diz isso.

## Sequência

| # | Quem | Tempo | O que fala | O que mostra na tela |
|---|---|---|---|---|
| 1 | **Ariessa** | 30 s | Abertura: o cupom `BEMVINDO`, o recorte AM2 → AM3 e a pergunta do professor: "o emulador custa ≈ R$ 5, o bot ainda lucra ≈ R$ 15; o que segura?" | README (resumo) e a tabela de alavancas da ADR-015 |
| 2 | **Eduardo** | 1,5 min | O `Workflow` + `Loop` do Agno: a ordem fixa da rodada (bot → executor → analista), mínimo 3 e máximo 5 rodadas, parada por estabilização, e o estado que passa de uma rodada para a outra | `controllers/rounds.py`; o terminal rodando `uv run trabalho-2 --mode llm` com o quadro por rodada |
| 3 | **Mirieli** | 1,5 min | O bot como agente: modelo + ferramentas (`get_round_result`, `record_decision`) + memória + guardrail. **Rodada 1:** lê a recusa "este aparelho já foi usado" e, na rodada 2, troca para `sms_cpf_emulator` | código do bot; trecho do `agno.log` com a chamada de `get_round_result` antes da decisão; evento `tactic_chosen` |
| 4 | **Maria Eduarda** | 1,5 min | O motor em regras: B2, mensagem detalhada × genérica, `device_limit`, `payer_link`. **Rodada 3:** a defesa do T1 está ligada e o bot com emulador ainda lucra ≈ R$ 14 por conta, porque nenhum aparelho repete | `agents/engine.py`; eventos `coupon_decided` da rodada 3 (resposta genérica); linha da rodada 3 na tabela de métricas |
| 5 | **Vitória** | 1,5 min | O analista: lê as métricas operacionais e muda **uma alavanca por rodada** (defesa do T1 → `payer_link` → `payer_verification`), com o guardrail. **Rodadas 2–4:** qual gatilho disparou e com que valor | código do analista; eventos `policy_changed` com o gatilho e o valor; trecho do `agno.log` |
| 6 | **Guilherme** | 1,5 min | Evidência e governança: `events.jsonl`, `agno.log`, o gráfico por rodada e a `ReliabilityEval`, que prova que o bot consulta o resultado antes de decidir (não é roteiro) | `saidas/runs/<run_id>/`; o teste `tests/test_agent_reliability.py` passando; o gráfico |
| 7 | **Ariessa** | 1,5 min | Análise: a tabela por rodada (gerada pelo `metrics.py`), a rodada em que o `payer_link` vira o jogo (custo por aprovada acima de R$ 20 ou "sem aprovação"), a reação do bot e a execução com o laranja a R$ 15 | `ANALISE_RESULTADOS.md` §4 e §5; `evaluation/metrics.py` |
| 8 | **Ariessa** | 1 min | Fechamento (texto abaixo) e limitações | `ANALISE_RESULTADOS.md` §6 e §7 |

## Fechamento (fala da Ariessa)

> **Pergunta central — como as decisões de um agente mudam o comportamento do outro?** Na nossa execução, cada mudança
> foi causada pelo que o outro lado fez e foi observado: a mensagem detalhada ensinou o bot a trocar só o aparelho; a
> aprovação alta levou o analista à defesa do T1; a defesa do T1 não mudou a conta do bot, e o padrão de contas novas
> pagas pelo mesmo operador levou o analista ao vínculo por pagador; o custo por aprovada acima de R$ 20 levou o bot a
> trocar de tática ou recuar.
>
> **Pergunta do professor — o que segura o bot com emulador?** O limite por dispositivo, não: o simulador mostrou o bot
> lucrando ≈ R$ 14 por conta com ele ligado. Segura ligar as contas por quem paga, porque o emulador multiplica
> aparelhos, mas não multiplica titulares de pagamento. A defesa só vale enquanto um pagador real custar mais que o
> cupom: com o laranja a R$ 15, o bot volta a lucrar.

⏳ Trocar os números e as rodadas pelos da execução de referência antes de gravar.

## Checklist antes de gravar

- [ ] Execução de referência gravada e `run_id` anotado acima.
- [ ] Tabela da análise gerada a partir do `events.jsonl` dessa execução.
- [ ] Cada integrante sabe qual rodada e qual evento abre.
- [ ] Ninguém mostra o front React (adiado, dados sintéticos).
- [ ] Nenhuma tela mostra chave de API (`.env`).
