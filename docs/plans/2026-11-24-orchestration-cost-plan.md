# Plano: orquestrar os tickets restantes com menos tokens e menos rodadas

Data: 2026-11-24. Destinatário: o Main (Codex) que orquestra o objetivo Left Undone v2 em `feat/handoff-v2`.
Escopo: muda **como** o Main conduz os tickets que faltam. Não muda a spec, os tickets nem os critérios de aceite.

## 1. Situação medida (24/11, 22:44 de 23/11 até 09:18)

Fonte: rollouts do Codex em `~/.codex/sessions/2026/11/` (Main: `23/rollout-2026-11-23T10-24-19-01a20894-…jsonl`).

| Quem | Tokens de entrada | Parte |
|---|---|---|
| Main | 214M | 57% |
| Workers (10 sessões) | 137M | 36% |
| Revisores (11 subagentes) | 25M | 7% |

- Cerca de 98% da entrada é contexto reenviado (cache). O custo vem de **quantas chamadas** são feitas **com quanto contexto**.
- O Main fez cerca de 1.000 chamadas. Umas 600 foram só para acompanhar os workers: 205 `sleep` de 20–50 s, 174 `herdr pane read`, 44 consultas de status e 162 chamadas ao CLI do Left Undone.
- O contexto médio do Main por chamada ficou entre 130k e 350k tokens. A sessão está aberta desde 23/11 às 10:24, com 4 compactações.
- Os workers rodaram com 120k–170k de contexto médio e 100–150 chamadas cada. As rodadas de correção ficaram no mesmo worker, e o contexto só cresceu.
- Nenhum ticket passou na primeira revisão. LU01, LU16 e LU09 tiveram 1 rodada; LU05, LU08, LU02, LU10 e LU06 tiveram 2; LU03 já está em 4+.
- Paradas por escopo: o contrato não listava arquivos ou rotas necessários em LU05, LU16, LU09, LU06 e LU03.
- Cota: resta 6% da cota semanal do Codex (renova em 25/11 às 11:51). O Watchdog usou 242M de entrada no mesmo dia, na mesma conta.

## 2. Regras de operação do Main (valem a partir de agora)

### R1. Sem polling
- Proibido fazer laços de `sleep`, `pane read` e `agent get`.
- Depois de enviar o brief, faça **uma** chamada bloqueante:
  `herdr agent wait <pane> --until idle --until blocked --until done --timeout 1800000`
  Se o aviso da LU16 já chegar ao Main, use o aviso no lugar do wait.
- Ao acordar: se o estado for `blocked`, leia só as últimas 60 linhas (`herdr pane read <pane> --source recent --lines 60`). Se for `idle`/`done`, leia o relatório (R2), não a tela.
- Se o wait estourar o tempo, faça uma única leitura curta e volte ao wait.
- Meta: **até 15 chamadas do Main por ticket** para acompanhar o worker (hoje foram 50–236).

### R2. O relatório do worker é um arquivo
- Todo brief exige que o worker termine escrevendo `docs/evidence/<LU>-implementation/report.md` com:
  - arquivos alterados;
  - testes rodados, com o comando e o resumo da saída;
  - desvios do contrato;
  - dúvidas abertas.
- A última linha do relatório deve ser `REPORT-READY <LU> <rodada>`.
- O Main lê o relatório e o `git diff --stat`, não a tela. Diff completo só nos arquivos citados nos achados.

### R3. Renovar o Main
- Logo depois de aceitar a LU03, faça o handoff do Main para uma sessão nova. Use o próprio fluxo da LU09 (`H`), que também serve de teste real.
- Depois disso, renove o Main a cada 3 tickets aceitos, ou quando o contexto passar de 150k, o que vier primeiro.
- O sucessor recebe só: este plano, o estado dos tickets e os achados em aberto.

### R4. Contrato completo antes de abrir a aba
- Antes de despachar, o Main procura com `rg` os pontos de chamada das interfaces que o ticket consome ou produz e completa a lista de arquivos autorizados.
- O brief já autoriza "seams mínimas" nos módulos dependentes listados (`work_state`, `notifications`, `curation`, `dispatch`), com a obrigação de registrar cada uma no relatório. Só pare o worker por escopo se for preciso mexer fora dessa lista.
- Abra a aba do Herdr só quando o brief estiver pronto. Hoje a aba da LU04 está aberta e parada; feche ou reutilize.

### R5. Revisão por risco (decisão 3 já aprovada)
| Risco | Tickets | Revisão |
|---|---|---|
| Alto (dados, journal, identidade, publicação) | LU03 (resto), LU04, LU07, LU15, LU14 | Revisor independente, `gpt-6.2-astra` / high na 1ª revisão |
| Baixo/médio (botões, documentos) | LU11, LU12, LU13, LU17 | Autorrevisão do Main com o checklist Spec + Padrões; revisor só se o Main achar risco |

- A re-revisão de uma correção confere **só o delta e os achados**. Use o mesmo revisor (`followup`), com esforço medium.

### R6. Testes
- Nas rodadas de correção: o worker roda só os testes do ticket e os relacionados listados no contrato.
- A suíte completa roda **duas vezes por ticket**: uma pelo worker antes da entrega final e uma pelo Main no aceite.
- Exceção: se a correção mexer em `work_state.py`, `dispatch.py` ou `core.py`, rode a suíte completa também.
- Sempre `-q`, com a saída reduzida a `tail -5`. Não traga a saída inteira para o contexto.

### R7. Limite de rodadas
- No máximo **2 rodadas de correção por ticket**.
- Se a 3ª revisão encontrar só casos novos de borda, sem perda de dados nem quebra de identidade ou autoridade: aceite o ticket e crie um item de follow-up no Left Undone com a prova do achado.
- Achados de perda de dados, identidade ou autoridade continuam bloqueando o aceite.
- Aplique já à LU03: se o "recibo no handoff" (worker em `wV:p12`) passar, aceite. Qualquer achado novo de borda vira follow-up.

### R8. Quem corrige
- Se o contexto do worker estiver abaixo de 150k, ele mesmo corrige.
- Acima disso, abra um worker novo com brief curto: achados, arquivos e testes. Na LU03, o worker novo custou 1,7M contra 21,6M do original.

### R9. Modelos
- Worker de risco alto: `gpt-6.2-astra` / high.
- Worker de risco baixo/médio: `gpt-6.2-sol` / medium.
- Revisor de delta: medium.

### R10. Paralelismo seguro
Arquivos conferidos no índice dos tickets:
- **LU15** (`method_updates.py`, `methods.py`, `app.py`, `install.py`, `uninstall.py`, `README.md`) e **LU17** (só documentos) não compartilham arquivos com a LU04. Podem rodar **em paralelo com a LU04**, cada um em sua aba.
- **LU11, LU12 e LU13** compartilham `actions.py`, `ui.py`, `ui_layout.py` e `pt.json`. Rodam em sequência, num **único worker** com três entregas e um relatório por entrega, para não recarregar o mesmo código três vezes.
- Nunca dois workers ao mesmo tempo no mesmo arquivo.

## 3. Ordem dos tickets restantes

1. **LU03**: fechar com R7. Depois, handoff do Main (R3).
2. **LU04** (publicar tickets), em paralelo com **LU15** (atualização do bundle) e **LU17** (reconciliação documental).
3. **LU11 → LU12 → LU13** (botões Arquitetura, Aprender e Retrospectiva): um worker, autorrevisão do Main.
4. **LU07** (Dispatch orquestra), depois de LU04, LU06 e LU16.
5. **LU14** (aceite integrado em Codex e Claude, README e retrospectiva): por último.

## 4. Decisões que são do Vini (perguntar antes de seguir)

- **Cota:** com 6% da cota semanal e o Watchdog na mesma conta, qual dos dois para até 25/11 às 11:51? Ou o Left Undone troca de conta?
- **LU14:** o aceite integrado precisa de sessões reais de Codex e Claude. Pode ficar para depois da renovação da cota?

## 5. Como saber se funcionou

Medir nos rollouts ao fim de cada ticket e registrar no relatório do Main:
- Chamadas de acompanhamento do Main por ticket: ≤ 15, com zero `sleep` em laço.
- Contexto médio do Main por chamada: ≤ 150k.
- Rodadas de correção por ticket: ≤ 2.
- Tokens de entrada por ticket (Main + worker + revisor): meta abaixo de 25M. Hoje a média foi cerca de 45M.
