# Grill com Docs — trabalho restante do Left Undone

Status: entendimento consolidado confirmado pelo Vini; spec e tickets técnicos revisados preparados. Não é um dispatch de implementação.

## Escopo confirmado

Vini pediu planejar toda a lista do Left Undone desta conversa, incluindo todas as páginas, as pendências históricas T1–T6 e seus vínculos aos tickets LU01–LU14. O item selecionado não restringe o escopo. Preservar a história e evitar duplicar trabalho entre itens antigos e novos. As cinco políticas já decididas na spec e no ADR 0002 permanecem válidas.

## Rodada 1 — prioridade aprovada

Vini aprovou priorizar a separação entre entrega do worker e aprovação do Main, seguida de handoffs confiáveis que preservem tarefas, workers e relatórios. O catálogo das skills avança como dependência necessária. As demais ações, documentação, testes e retrospectiva continuam no escopo total.

Este acordo ordena as entregas; não remove dependências nem altera por si só o grafo aprovado. O planejamento detalhado deve demonstrar a cobertura de cada item da lista e revalidar os vínculos antes de novos dispatches.

## Próximas rodadas

Consultar o estado atual e as propostas existentes para formular somente decisões de produto ainda não resolvidas. Registrar respostas confirmadas e apresentar o entendimento completo para aceite ao final da entrevista.

## Rodada 2 — correções e decisões do Vini

- Q2: o usuário deve poder escolher Codex ou Claude como destino do handoff, inclusive entre provedores. A recomendação de restringir esta versão ao mesmo provedor foi rejeitada. Conta e destinatário continuam exigindo verificação. Detalhar seleção de conta e aceite dos caminhos cruzados.
- Q3: não criar entrada Método. Manter os atalhos existentes. Dispatch deve orquestrar com as instruções e recursos do Matt, além do transporte/lançamento. O mapeamento completo das rotinas pelos atalhos ainda será esclarecido; não presumir que o usuário aprovou qualquer mapeamento adicional.
- As mudanças desta rodada são de contrato/documentação. Sem alteração de runtime, lançamento de implementação ou mudança no plano original preservado.

## Rodada 3 — divisão Planejar/Dispatch aprovada

Q4: Vini confirmou que P prepara decisões, spec e tickets para aprovação. Dispatch orquestra a execução aprovada e esclarece lacunas. Uma tarefa já definida pode entrar diretamente pelo Dispatch, sem uma rodada obrigatória em P. O planejamento nativo do provedor deve atender a esse contrato, não substituí-lo.

A exploração de fatos encontrou proposta completa de procedência no summary do dispatch31 (b76d3b4e22e2a48f763dfd88ba5dd7dae39172cf). Ela ainda exige revisão/aceite; reconciliar P1/P2/P3 e W-compat com LU02 e os pins das execuções e handoffs, evitando dois catálogos paralelos. Não tratar o status como aceite nem refazer automaticamente o planejamento já entregue.

## Rodada 4 — botões e avisos aprovados

- Q5: Vini pediu botões específicos Arquitetura, Aprender e Retrospectiva junto aos controles atuais. A recomendação de acessar essas ações apenas pelo texto do pedido não foi adotada. Não criar Método. Atalhos adicionais e layout ainda são detalhes de desenho.
- Q6: quando um plano ficar pronto ou um worker entregar, avisar imediatamente o Main e atualizar o Left Undone pelo curador. Preservar a distinção entre plano para aprovação, entrega para revisão e conclusão pelo veredito válido do Main.
- Próxima escolha necessária: como entregar o aviso quando o Main já está executando uma etapa, sem presumir interrupção ou entrega confirmada.

## Rodada 5 — Main ocupado: comportamento aprovado

Q7: Vini confirmou que o painel é atualizado imediatamente; a mensagem fica pendente até o Main verificado poder recebê-la, preservando o trabalho em andamento. Exibir aviso pendente versus entregue. Incerteza de transporte não equivale a entrega nem autoriza reenvio automático.

## Cobertura integral da lista consultada

A lista tem 17 itens abertos nesta consulta, incluindo os dois itens criados pelo curador durante o Grill (397 e 398). Todos estão mapeados abaixo. A leitura foi feita com SQLite em modo somente leitura e o hash da conversa vinculada; esta consolidação não alterou tarefas, seleções, dispatches ou vereditos no painel.

| Item | Pedido | Frente proposta | Critério de cobertura |
|---|---|---|---|
| 346 | T2: pedido de dispatch | LU02, LU04, LU07 | Incorporar o método no Main via P/Dispatch; substituir fallback externo por recursos do app. |
| 347 | T3: brief e relato do worker | LU05, LU07 | Back brief, TDD pertinente, blockers e prova por critério; entrega sujeita ao Main. |
| 350 | T6: README e retrospectiva | LU13, LU14 | Documentar comportamento entregue e limites; manter a frente aberta até aceite. |
| 351 | T6: aviso de plano pronto | LU07 e fluxo de avisos | Mesmo resultado do item398; preservar vínculo histórico, evitar segunda implementação. |
| 352 | Veredito formal de T1 | Revisão documental administrativa | Conferir evidências e registro específico antes de fechar; aprovação do LU01 não substitui T1. |
| 354 | Continuidade do handoff | LU08–LU10 | Transferir tarefas, workers e relatórios, incluindo mudanças durante a passagem. |
| 355 | Suspender novos dispatches na passagem | LU08, LU09 | Suspender atribuições, continuar recebendo relatórios; cancelar/retomar com dono correto. |
| 356 | Entrega distinta de aprovação | LU05, LU06 | Prioridade inicial: relatório do worker não conclui objetivo; veredito válido do Main. |
| 357 | Síntese, dúvidas e confirmação | LU09, LU10 | Sucessor sintetiza, entendimento é validado, aceite antecede transferência; recuperação autorizada. |
| 359 | Testes de continuidade e falhas | LU08–LU10, LU14 | Cobrir mudanças durante H, reinícios, atrasos, identidade e provedores cruzados. |
| 362 | Origem e garantias das práticas | LU01 e rastreabilidade até LU14 | Conferir cobertura já documentada; distinguir texto aprovado de garantia implementada e comprovada. |
| 363 | Instruções e recursos incorporados | LU02 e procedência P1 | Catálogo único, recursos transitivos e instalação independente de plugin pessoal. |
| 364 | Entrega automática das instruções | LU02, LU03–LU07, LU11–LU13 | Resolver a rotina pertinente pelos controles aprovados e entregar material verificável ao agente. |
| 365 | Adaptações aos apps | LU02/LU07 e compatibilidade Watchdog | Adaptar tracker/execução ao LU; manter interface documentada para adoção independente no Watchdog. |
| 366 | Origem, versão e atualizações | Proposta P1–P3 integrada a LU02/LU07–LU10 | Revisar proposta existente; um catálogo, revisão explícita de atualização e pins em execuções/handoffs. |
| 397 | Botões solicitados | LU11, LU12, LU13 e integração de UI | Arquitetura, Aprender e Retrospectiva; preservar atalhos e evitar menu Método. |
| 398 | Aviso ao Main e atualização pelo curador | LU05/LU07 e integração de eventos | Evento de plano/entrega atualiza painel e curador; aviso imediato ou pendente ao Main ocupado, com estado visível. |

## Entendimento consolidado

1. Priorizar separação entrega/veredito e continuidade dos dois handoffs; catálogo incorporado avança como dependência. Revalidar o grafo para que essa prioridade não pule dependências.
2. P prepara decisões, spec e tickets para aprovação. Dispatch coordena execução aprovada com as instruções Matt; tarefa madura pode entrar diretamente nele. V e R continuam caminhos de revisão e consulta, sob a autoridade do Main.
3. Adicionar botões Arquitetura, Aprender e Retrospectiva. Não criar menu Método. Planejamento de layout e novas teclas deve preservar os atalhos existentes.
4. Handoff permite escolher Codex ou Claude como destino. Preservar identidade, responsável único e aceite, inclusive nas passagens cruzadas. As cinco políticas anteriores continuam válidas, incluindo recuperação com autorização do Vini.
5. Plano pronto/entrega aciona aviso ao Main e atualização pelo curador. Painel reflete o resultado imediatamente; mensagem fica pendente enquanto Main estiver ocupado. Plano aguarda aprovação e entrega aguarda revisão, sem conclusão pelo aviso.
6. Incorporar oito rotinas e recursos sem plugin externo. Reconciliar a proposta de procedência já entregue com LU02; um único catálogo, atualizações revisadas e versão preservada nos runs/handoffs. A parte Watchdog exige adoção independente, não alteração cruzada durante tickets LU.
7. Aprender reutiliza o destino de educação escolhido no NAS; implementação de persistência/leitura continua em LU12. Liberação completa exige aceite Codex/Claude, incluindo novos caminhos cruzados.
8. Preservar os itens históricos e as mudanças do worktree. Conferir pendências documentais já cobertas antes de qualquer fechamento; substituir escopo não é comprovar implementação. Sem commit/push neste planejamento.

## Próxima etapa de planejamento

Após Vini confirmar este entendimento consolidado, revisar a proposta de procedência e transformar o conjunto em uma revisão concreta da spec e dos tickets, com fatias, dependências, arquivos autorizados e critérios/testes. O plano original LU-NATIVE-PLAN permanece como fonte histórica. Não publicar novos tickets de execução nem iniciar workers de implementação apenas com este registro.

## Confirmação do entendimento e fechamento do planejamento

Vini confirmou o entendimento consolidado após a rodada 5. O resultado é a [spec v2](../specs/2026-11-23-left-undone-remaining-v2.md), o [plano técnico revisado](2026-11-23-left-undone-remaining-v2.md) e um arquivo por ticket em docs/tickets/remaining-v2/. Todos os 17 itens da consulta têm cobertura; LU15 atualizações, LU16 avisos/curador e LU17 reconciliação documental são fatias adicionais explicitadas para revisar. O plano original e as evidências de procedência permanecem preservados. A implementação não começou nesta revisão.
