# Left Undone — restante da lista, revisão v2

**Estado:** entendimento de produto confirmado pelo Vini após o Grill. Esta revisão especifica o trabalho futuro; o plano técnico e a divisão dos tickets seguem para revisão. LU01 foi entregue e aprovado como documentação. Não há declaração de implementação das funções abaixo.

## Problem Statement

O Left Undone acompanha tarefas de uma conversa e abre workers, mas ainda permite que uma entrega encerre tarefas sem o veredito do Main. A passagem do Main exporta uma seleção inicial e não transfere consistentemente o trabalho vivo: mudanças posteriores, dispatches e relatórios podem ficar para trás. As rotinas do Matt ainda dependem de orientação externa em partes do fluxo. Plano pronto e resultado de worker precisam chegar ao Main e ao curador sem depender de abrir os relatórios.

Vini quer planejar toda a lista, incluindo todas as páginas e os itens históricos T1–T6. A prioridade aprovada é separar entrega de aprovação e garantir continuidade dos dois handoffs. O catálogo incorporado avança como dependência; todas as demais ações permanecem no escopo.

## Solution

Preservar os controles atuais e incorporar as instruções e recursos do Matt à distribuição do app. P prepara decisões, spec e tickets para aprovação. Dispatch orquestra a execução aprovada, escolhe a etapa pertinente e esclarece lacunas; uma tarefa madura entra diretamente nele. Acrescentar botões Arquitetura, Aprender e Retrospectiva junto aos controles atuais. V continua revisão e R consulta de relatórios. Não criar uma entrada Método.

O Main coordena workers novos e decide o aceite. As instruções orientam o raciocínio; o controlador verifica identidade, dono, revisão, tentativa, dependências, persistência e efeitos. Avisos e o curador refletem o estado observado, sem transformar entrega em aprovação.

No handoff, Vini pode escolher Codex ou Claude, inclusive trocar de provedor. O sucessor assume a operação completa da conversa, com tarefas, workers, relatórios e histórico. O processo preserva entendimento validado, aceite explícito e um único responsável. A recuperação sem o antecessor requer mostrar evidências e lacunas, autorização do Vini e aceite do sucessor.

## User Stories

1. Como Vini, quero planejar todos os itens da lista para que nenhuma página fique esquecida.
2. Como Vini, quero conservar o histórico T1–T6 e seu vínculo aos tickets atuais para evitar retrabalho.
3. Como Vini, quero usar as oito rotinas sem instalar o plugin Matt nem digitar slash commands.
4. Como Vini, quero P esclarecendo decisões e preparando spec e tickets para aprovação.
5. Como Vini, quero que Dispatch orquestre o trabalho com os documentos do Matt.
6. Como Vini, quero entrar pelo Dispatch com uma tarefa já definida.
7. Como Vini, quero aprovar a revisão exata de uma spec antes de ela substituir meu arquivo.
8. Como Vini, quero aprovar a divisão em tickets e suas dependências antes de publicá-las.
9. Como Main, quero despachar apenas tickets liberados e dar um brief autônomo a cada worker.
10. Como Main, quero receber back brief, blocker e evidência por critério na mesma tentativa.
11. Como Main, quero revisar Spec e Padrões e usar contextos independentes conforme o risco.
12. Como Vini, quero que uma entrega permaneça aberta até o veredito válido do Main.
13. Como Vini, quero aceite parcial por objetivo quando um dispatch Together contém várias entregas.
14. Como Main, quero ser avisado assim que um plano ficar pronto ou um worker entregar.
15. Como Vini, quero ver a atualização do curador e distinguir plano para aprovação de entrega para revisão.
16. Como Main ocupado, quero conservar meu trabalho e receber o aviso pendente na próxima oportunidade.
17. Como Vini, quero distinguir aviso pendente, entregue e de entrega incerta no painel.
18. Como Vini, quero escolher Codex ou Claude para o sucessor do Main ou de um worker.
19. Como sucessor, quero ler, perguntar e sintetizar antes de aceitar a responsabilidade.
20. Como Main, quero suspender novos envios durante minha passagem e continuar recebendo relatórios.
21. Como sucessor do Main, quero receber as mudanças ocorridas desde o checkpoint, inclusive tarefas e relatórios novos.
22. Como Vini, quero autorizar uma recuperação fundamentada quando o Main antigo estiver indisponível.
23. Como Main, quero passar um ticket a outro worker sem criar um novo ticket lógico.
24. Como Main, quero que um relatório antigo continue histórico e não encerre a tentativa nova.
25. Como Vini, quero um botão Arquitetura para escolher uma melhoria após ver os candidatos.
26. Como Vini, quero um botão Aprender e continuar aulas, exercícios e progresso no NAS.
27. Como Vini, quero um botão Retrospectiva e escolher quais sugestões viram trabalho.
28. Como mantenedor, quero saber origem, versão, adaptações e integridade do material enviado.
29. Como mantenedor, quero revisar candidatos de atualização e poder rejeitar, ativar, restaurar ou reverter uma versão.
30. Como Main, quero continuar um plano e seu handoff com a mesma versão do método, mesmo após uma atualização.
31. Como Vini, quero instalar ou remover os links do app preservando tarefas e versões necessárias à retomada.
32. Como Vini, quero a liberação completa validada em Codex e Claude, incluindo passagens entre eles.

## Implementation Decisions

### Responsabilidade e veredito

Separar identidade da conversa física, conjunto de trabalho sob responsabilidade do Main e identidade lógica do ticket. Fixar revisão do contrato, tentativa e revisão do resultado. O veredito aceita exatamente essa combinação e os objetivos comprovados; mudança posterior invalida uma revisão em andamento. A ausência de veredito impede fechar um objetivo despachado por callback, fechamento manual, V, curador, snapshot, consolidação ou coleta. Tarefas comuns mantêm seu comportamento. Uma entrega legada sem veredito é identificada como histórica, sem fabricar aprovação nem reabrir o passado em massa.

Validar provedor, conta, processo e conversa antes de enviar ou registrar um callback. O token de callback não prova sozinho a identidade do worker. A seleção de provedor no handoff não implica copiar credenciais nem adivinhar uma conta pelo foco. O preview mostra a conta de destino configurada e verificada; se houver ambiguidade, Vini escolhe antes de qualquer envio.

### Controles e documentos

P reúne esclarecimento, spec e tickets conforme os artefatos existentes; não exige repetir etapas já satisfeitas. Planejamento nativo de Codex ou Claude continua disponível dentro desse contrato. Dispatch executa tickets aprovados e liberados, preservando as escolhas Separate/Together. Revalidar itens, arquivos, responsável e dependências no lançamento.

Cada proposta fixa seus insumos e a revisão apresentada ao Vini. Uma edição concorrente conserva arquivo do usuário e rascunho e invalida a aprovação antiga. Repetir uma aprovação válida publica uma vez. Arquitetura, Aprender e Retrospectiva têm botões próprios. Layout e eventuais teclas novas devem preservar os atalhos atuais; não foi aprovada nenhuma tecla adicional específica.

### Avisos e curador

Persistir o evento de plano pronto ou entrega junto com o resultado. Atualizar sua projeção no painel e solicitar a atualização pelo curador sem depender de abrir R ou aguardar a cadência normal de análise. O processamento do curador é assíncrono; demora ou falha nele fica visível e não bloqueia o registro fiel do resultado.

O aviso é dirigido ao Main verificado que detém a operação naquele momento. Se ocupado, o painel é atualizado e a mensagem permanece pendente até uma oportunidade verificada. Usar a fila nativa somente quando suportada e comprovada. Claude ocupado requer espera persistida até estar apto a receber; não simular fila nativa. Não cancelar a etapa em andamento. Diferenciar persistido/pendente, entregue ao transporte e incerto; entrega ao transporte não significa leitura nem aceite humano.

Deduplicar pelo evento, ticket, tentativa e revisão. Uma falha antes de submissão pode ser retomada com identidade revalidada. Um envio de resultado incerto exige inspeção e não é reenviado automaticamente. Se o Main mudar durante a espera, transferir a pendência com a responsabilidade e revalidar o novo destinatário, sem enviar duas vezes. O curador não fecha objetivos sem o veredito correspondente.

### Dois handoffs e recuperação

Main: suspender novas atribuições, checkpoint com posição dos eventos, preview do conjunto completo, perguntas/respostas, síntese validada, liberação e aceite explícitos, reconciliação das mudanças e troca consistente da responsabilidade, anúncio e conferência final. Cobrir também lançamentos já preparados, relatórios em trânsito e alterações do curador. Antes da troca, cancelar restaura as atribuições do dono anterior; depois, a retomada pertence ao novo dono. A passagem da terceira conversa do mesmo projeto não é autorizada por proximidade.

Worker: parar no checkpoint seguro, vincular nota e evidências ao ticket/tentativa, selecionar sucessor Codex ou Claude e conta verificada, ler/sintetizar/perguntar, Main validar e sucessor aceitar, ativar a próxima tentativa. Até aceitar, o candidato apenas consulta e pergunta. Retirar a autoridade da tentativa antiga sem apagar seus relatórios.

Recuperação sem Main antigo: mostrar checkpoint, eventos e lacunas ao Vini, colher autorização para essa recuperação e síntese/aceite do sucessor; registrar confirmações indisponíveis como ausentes. O processo não elimina a verificação de identidade.

As origens, garantias do agente e do código e falhas evitadas de cada etapa continuam nas matrizes da [spec de protocolos](orchestration-loop.md#proposed-handoff-protocols) e nos §§7–8 do [framework](../agent-orchestration-framework.md). Essas matrizes são referência complementar; as escolhas atuais desta revisão prevalecem sobre a proposta histórica de menu e sobre restrições antigas de plugin externo.

### Catálogo, procedência e atualização

Um único catálogo incorporado atende às oito rotinas, aos handoffs e aos seus recursos transitivos. Preservar os originais, licença MIT integral, copyright, créditos auxiliares, metadados disponíveis, adaptações identificáveis e justificativas. A versão local inicial declarada é 1.3.1; ref e commit upstream permanecem desconhecidos enquanto não verificados. Hash prova integridade de conteúdo, não autentica sozinho a origem.

Adotar o contrato da proposta LU-PROVENANCE após sua conciliação técnica: schema do manifesto separado das versões de estado e app; snapshot de originais; bundle com adaptações e grafo; pacote efetivo por ação. Canonicalizar JSON em UTF-8 compacto, chaves ordenadas, sem floats, chaves duplicadas ou newline final. Normalizar listas que representam conjuntos e preservar a ordem das instruções. O digest do bundle fica fora do manifesto que resume. Rejeitar schema desconhecido, escape de raiz, symlink em qualquer componente, arquivos especiais, referência operacional sem resolução e bytes adulterados antes de entregar material ao agente.

Preparar candidato separado; comparar originais, adaptações e instruções efetivas; revisar efeitos, licença, dependências e testes; aprovar a combinação exata de base e candidato; instalar cópia imutável; ativar explicitamente sob controle de concorrência. A rejeição mantém o ativo intacto. Retenção inicial sem coleta automática preserva bundles usados. Rollback muda o padrão para trabalhos novos; planos, tickets, tentativas, revisões e handoffs conservam sua versão. Se a requerida faltar, bloquear com motivo e permitir restaurar os mesmos bytes. Abrir um painel ou retomar uma conversa não ativa atualização.

LU02 será o único fornecedor de catálogo e pacote de ação, absorvendo P1. LU15 incorpora as operações de atualização de P2. Os pins de P3 são produzidos pelo catálogo e persistidos nos tickets de execução/revisão/handoff que os usam. Remover a dependência artificial de concluir toda a interface de atualização antes de poder fixar o bundle inicial aprovado. Essa alteração de dependência é uma recomendação técnica desta revisão, não uma resposta anterior do Vini.

Watchdog pode adotar o formato e os vetores de compatibilidade separadamente. Cada app mantém suas adaptações, instalação, ativação, controlador, estado e autoridade. Nenhum handshake permite acessar tarefas privadas do outro.

### Aprendizagem e compatibilidade

Para a instalação do Vini, o destino escolhido é a área de educação do NAS, organizada por projeto e percurso. A pasta do Left Undone foi preparada; integração de Teach continua futura. A configuração por instalação conserva o destino autorizado. Um erro de acesso preserva a lição pendente e não registra progresso como salvo. Compartilhar a pasta não autoriza importar tarefas privadas de outras conversas. HTML e diagramas funcionam localmente sem CDN obrigatória.

Migrações são aditivas, versionadas, idempotentes e ensaiadas em cópias. Preservar IDs, origem física, seleções, datas, chaves de intercâmbio, callbacks ativos, relatos, revisões e journals interrompidos. Pin ausente é legado de procedência desconhecida; não preencher com o bundle atual. Uma retomada cujo formato ou material não pode ser validado é bloqueada antes de envio. Drenar ou impedir escritores antigos incompatíveis antes de habilitar as garantias novas.

## Testing Decisions

Testar comportamento observável nas fronteiras existentes: comandos/callbacks, estado SQLite temporário, coletor, layout/hitboxes e transporte simulado. Exercitar os dois provedores por fixtures e depois por sessões descartáveis verificadas. Reservar testes com PTY para foco, preservação do turno e interação real que um mock não prova.

As verificações obrigatórias incluem:

1. Relatório, plano, recebimento e curador não encerram objetivos despachados; veredito válido encerra apenas os comprovados e atuais.
2. Todas as entradas de fechamento passam pela mesma garantia, inclusive escrita legada e Together parcial.
3. Plano pronto e entrega geram evento e aviso uma vez; Main ocupado, reinício, curador indisponível, handoff e envio incerto preservam estado e destinatário.
4. Mudança concorrente de spec, ticket ou resultado invalida aprovação antiga e preserva arquivos/rascunhos.
5. Durante H, A fechada, B nova, relatório em trânsito e lançamentos preparados chegam ao sucessor correto; a terceira conversa fica intacta.
6. Sucessão de worker, callback antigo, síntese corrigida e aceite repetido preservam uma tentativa vigente.
7. Exercitar Codex→Codex, Codex→Claude, Claude→Codex e Claude→Claude para ambos os handoffs, com conta de destino explícita, ocupado e identidade alterada.
8. Instalação sem skills pessoais, fechamento transitivo, determinismo e rejeição de arquivo/licença/crédito ausente, hash alterado, caminho ou schema inválido.
9. Atualização rejeitada, aprovação obsoleta, crash ao instalar/ativar, retenção, restauração e rollback mantêm o trabalho fixado à versão correta.
10. Migração repetida e uninstall/reinstall preservam dados e bundles em uso; leitor antigo não retoma estado novo ignorando suas garantias.
11. Os três botões continuam acessíveis em terminal estreito, preservam atalhos/seleção/página e não criam menu Método.
12. Aula retomada em outra sessão usa o destino NAS configurado e os mesmos registros; falha de acesso conserva pendências.

O baseline anteriormente observado pelo Main foi 216 testes OK. Isso é evidência histórica de LU01, não validação desta implementação futura. Cada ticket executará seu subconjunto relevante e o aceite integrado executará a suíte completa.

## Out of Scope

Publicação em remotes, merge/PR, commits sem pedido, implementação no repositório irmão, instalação de plugin Matt no usuário final, alteração de credenciais e rede automática de atualização. Automação de criação de worktrees por ticket, agendamento de trabalhos e aprendizagem que modifica tickets de implementação também ficam fora desta revisão.

## Further Notes

- O [registro do Grill](../plans/2026-11-23-remaining-work-decisions.md) contém todas as respostas e a matriz dos 17 itens consultados.
- O [plano original](../plans/2026-11-23-lu-native-plan.md) é histórico; seu dispatch 27 stopped não é veredito de implementação.
- A proposta LU-PROVENANCE está no summary persistido do dispatch 31. A [cópia local opcional](../evidence/lu-provenance-plan-original.txt) é evidência ignorada; os requisitos necessários foram incorporados acima para que o checkout não dependa dessa cópia.
- Os tickets desta revisão são artefatos locais para revisão. Sua existência não publica objetivos novos no painel, não conclui itens antigos e não inicia execução.
