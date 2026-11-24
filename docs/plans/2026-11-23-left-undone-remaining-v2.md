# Left Undone restante v2 — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** incorporar as oito rotinas aos controles do Left Undone, separar entrega de veredito e garantir avisos e continuidade dos dois handoffs, incluindo escolha Codex/Claude.

**Architecture:** um gate transacional de responsabilidade/resultado/veredito e eventos serve às rotas existentes. Um catálogo local validado fornece instruções e pins; propostas, avisos e handoffs usam esses contratos, mantendo o transporte e o controlador nativos do LU.

**Tech Stack:** Python 3.10+, SQLite, curses, arquivos locais, Herdr 0.9.1+, CLIs Codex/Claude existentes e OpenSSH para o destino de aprendizagem configurado.

**Spec:** [revisão v2](../specs/2026-11-23-left-undone-remaining-v2.md), com [matrizes dos protocolos](../specs/orchestration-loop.md#proposed-handoff-protocols) e [decisões do Grill](2026-11-23-remaining-work-decisions.md).

**Estado:** execução autorizada pelo objetivo explícito do Vini em 2026-11-24; Main coordena workers novos e revisões. Registro anterior: plano técnico para revisão. O Vini confirmou o entendimento de produto. Este arquivo não publica tickets novos no painel e não inicia workers. Os arquivos de tickets abaixo são a divisão concreta para revisar antes da execução pelo método já escolhido: Main coordena/revisa e workers novos executam entregas delimitadas.

## Global Constraints

- Python 3.10 ou mais novo; Herdr 0.9.1 ou mais novo; plataforma Linux.
- Preservar os atalhos existentes; acrescentar botões Arquitetura, Aprender e Retrospectiva. Não criar entrada Método.
- P prepara decisões, spec e tickets para aprovação; Dispatch orquestra execução aprovada e permite entrada direta de tarefa madura.
- Um resultado não encerra objetivo despachado: veredito do Main vigente exige contrato, tentativa, resultado e provas atuais.
- Main revisa Spec/Padrões; identidade, dados, migrações e handoffs recebem revisão independente conforme o risco aprovado.
- Handoff permite escolher Codex ou Claude. Verificar conta/processo/conversa de destino; foco e cwd não elegem destinatário.
- Material inicial Matt declarado 1.3.1, licença MIT integral, copyright e créditos preservados; ref/commit desconhecidos continuam null.
- Atualização é explícita e revisada; nenhuma consulta/ativação de upstream durante uso normal. Bundle em uso permanece disponível e fixado.
- Migrações aditivas e versionadas preservam tarefas, histórico, cursores, seleções, pins e journals; formato desconhecido bloqueia continuação antes de envio.
- Sem reenvio automático de entrega incerta; fila nativa só quando suportada e comprovada. Main ocupado conserva seu turno.
- Destino NAS é configuração da instalação do Vini, não endereço pessoal embutido no app. Sem mudança de credenciais.
- Testes usam SQLite/estado temporários e sessões descartáveis; capturas brutas de máquina ficam em docs/evidence/, ignorado.
- Worktree atual feat/handoff-v2, base observada 7539c77. Preservar mudanças anteriores e manter escritores de arquivos sobrepostos serializados.
- Não editar Watchdog nesta execução; entregar contrato/fixture para adoção independente. Sem commit/push/merge/PR implícitos. Quando Vini pedir commit, seguir a regra local de commit e push no NAS.
- Suíte completa: `python3 -m unittest discover -s tests -q`. O baseline 216 OK é histórico de LU01; os testes propostos aqui ainda não foram executados.

## Review Focus

1. **Todos os caminhos de fechamento e escritor antigo:** relatório, curador, snapshot, V, importação ou SQL legado não podem encerrar objetivo sem revisão atual. LU05 testa a barreira, LU14 testa migração e instalação com escritor incompatível identificado.
2. **Envio aceito antes de crash:** retomar não duplica o aviso e não o marca entregue sem confirmação. LU16 testa pending/submitting/submitted/uncertain e troca de Main no intervalo.
3. **Troca de provedor com outra conta ou pane ocupado:** nunca usar o UUID/ambiente da origem no destino nem aceitar síntese de sessão errada. LU09/LU10 testam os quatro pares e mudança de identidade.
4. **Bundle, licença ou recurso perdido após atualizar checkout:** retomar usa o digest original ou bloqueia antes do transporte. LU02/LU15 e LU14 cobrem retenção, adulteração e reinstalação.
5. **Publicação interrompida ou concorrente, incluindo NAS:** preservar rascunho e alteração do usuário, sem progresso falsamente salvo ou ticket duplicado. LU03/LU04/LU12 exercitam essas condições.

## Fronteiras de arquivos

| Unidade | Responsabilidade | Dono inicial |
|---|---|---|
| `left_undone/work_state.py` novo | schema/autoridade, revisão do trabalho, eventos e gate de conclusão; depois checkpoint/troca | LU05; extensão LU08–LU10 |
| `left_undone/notifications.py` novo | outbox e entrega/reconciliação de avisos, independente do modelo do curador | LU16 |
| `left_undone/methods.py` e `methods_data/` novos | catálogo único, fechamento, validação e pacote/pin | LU02 |
| `left_undone/method_updates.py` novo | preparar/revisar/ativar/restaurar/rollback explícitos | LU15 |
| `left_undone/actions.py` novo | preparação, insumos, revisão e retorno de uma ação incorporada | LU03; consumo LU04/LU11–LU13 |
| `left_undone/documents.py` novo | publicação condicional e recuperável de artefatos aprovados | LU03/LU04 |
| `left_undone/worker_handoff.py` novo | checkpoint/síntese/aceite de sucessão da tentativa | LU10 |
| `left_undone/learning.py` novo | destino configurado, percurso e escrita/retomada de aprendizagem | LU12 |
| `dispatch.py`, `dispatch_plan.py`, `renewal.py`, `runtime.py` existentes | reaproveitar orquestração/transporte, ligando-os às garantias acima | tickets respectivos |
| `core.py`, `projects.py`, `curation.py`, `manual_review.py`, `turn_review.py`, `organization.py`, `exchange.py` existentes | ligar todos os escritores/fechamentos ao gate, mantendo a privacidade e sem duplicar catálogo | LU05; LU08–LU10 |
| `ui.py`, `ui_layout.py`, `agents.py`, `pt.json` existentes | projeções, botões/hitboxes, estados e tradução | escritores serializados por ticket |

Arquivos novos são propostas desta revisão, não módulos já disponíveis. Se a inspeção do worker comprovar uma seam existente equivalente, o Main aprova o ajuste de nomes/arquivos no contrato antes de a dependência consumir uma interface diferente. Evitar ampliar módulos por conveniência ou criar serviço compartilhado com Watchdog.

## Contratos produzidos para as dependências

### Tipos de trabalho e autoridade — LU05

Usar dataclasses imutáveis e serialização explícita/versionada:

```python
OwnerRef(scope_id: str, binding_key: str, generation: int, event_seq: int)
WorkRef(work_id: str, item_id: int, scope_id: str, owner_generation: int,
        contract_revision: int, attempt: int, result_revision: int | None)
ResultRef(work: WorkRef, result_revision: int)
Checkpoint(scope_id: str, owner: str, owner_generation: int,
           event_seq: int, transfer_id: str)
```

`binding_key`, `main` e `successor` nas assinaturas significam a chave do binding verificado, não UUID solto nem pane. `actor` identifica um emissor verificado persistido para a operação: sessão interativa ligada por binding, ou processo-filho gerenciado cujo PID/início/conta e canal de retorno pertencem ao wrapper verificado. Planejamento app-server não recebe binding/UUID Herdr inventado, e seu retorno não representa veredito do Main. A origem física do item permanece separada do dono atual do conjunto. `scope_id` identifica a operação transferível de uma conversa e não todas as conversas do mesmo projeto. `work_id` não muda na sucessão de worker; `attempt` muda. Reutilizar `ValueError`/`RuntimeError` nas fronteiras públicas e expor subclasses `StaleWork`, `AssignmentFrozen` e `InvalidGraph` em work_state para testes/callers distinguirem as causas.

Para callbacks interativos, o emissor deve coincidir com o binding do worker da tentativa. Para plano nativo, validar o filho criado pelo wrapper e o retorno no seu pipe/canal exclusivo; revalidar o pedido antes de persistir o resultado. Nunca aceitar um source_kind declarado pelo próprio texto do modelo como prova.

O schema de estado começa em versão 1 para estas extensões, com migração explícita do layout legado sem versão. Guardar compatibilidade mínima de leitor/escritor e recusar migração futura desconhecida. Para ativar garantias, inventariar coletores/painéis/renovações incompatíveis e não prosseguir enquanto ainda puderem produzir efeitos pelo código antigo. Não encerrar sessões alheias para satisfazer esse pré-requisito.

Pins ainda inexistentes antes da fatia de métodos continuam identificados como ausentes/legados. LU05 funciona com o dispatch atual sem inventar a procedência. Quando uma ação incorporada for usada, LU02 e seus consumidores exigem pin explícito; uma retomada que precisaria reconstruir material de origem desconhecida bloqueia ou inicia uma nova tentativa autorizada, ligada à anterior.

### Pacote do método — LU02

```python
MethodPin(pin_schema: int, app: str, app_version: str, action: str,
          upstream_version: str, adaptation_version: str,
          snapshot_sha256: str, bundle_sha256: str, packet_sha256: str)
ResourceRef(path: str, sha256: str, content: str)
ActionPacket(action: str, source_version: str, digest: str,
             instructions: str, resources: tuple[ResourceRef, ...], pin: MethodPin)
```

`pin_schema = 1`, `app = "left-undone"`, `digest = packet_sha256`. Cada distribuição registra `app_version`, schema do manifesto e bundle padrão, separadamente. `app_version` vem da distribuição efetiva, não da versão upstream. Recurso é nome relativo validado e conteúdo efetivo, suficiente para o provedor que não consegue ler um caminho local do app.

Manifesto v1 inclui upstream/evidência, lista original com hashes, licença/créditos, ações e suas referências classificadas, adaptações e seus diffs/razões. Snapshot S resume pares de caminho/hash ordenados; bundle B resume o manifesto canônico; pacote P resume ação, B e sequência exata de instruções/recursos efetivos. O documento de contrato e um vetor de digest conhecido pertencem a LU02. Não incluir dados privados do ticket, path da máquina, data de revisão ou aprovador no hash do bundle.

O preparador local de LU02 também produz `methods.prepare_candidate(source: Path, staging: Path, *, action_ids: tuple[str, ...]) -> dict`, com `bundle_sha256`, `snapshot_sha256` e manifesto validado. LU15 usa essa interface para a comparação com uma base ativa, sem implementar outro importador.

### Proposta e publicação — LU03

```python
DraftRef(draft_id: str, scope_id: str, owner_generation: int,
         revision: int, action: str, input_sha256: str, pin: MethodPin)
```

`input_sha256` fixa itens selecionados e os hashes dos documentos lidos. A publicação compara a revisão aprovada e os insumos correntes. O journal permite distinguir preparado, arquivo publicado e banco confirmado. Se interrompido, retomar reconhece o efeito já aplicado em vez de sobrescrever ou publicar outra vez. Saída do agente é dado a validar, não autorização de escrita irrestrita.

### Evento e aviso — LU16

`event_key` é estável por tipo/ticket/tentativa/revisão; `enqueue` usa a sequência persistida. O outbox distingue `pending`, `submitting`, `submitted` e `uncertain`, com destinatário pretendido e recibo quando existir. Primeiro persistir intenção; depois verificar e enviar fora da transação. Um restart em submitting sem prova do efeito converte para uncertain. A troca de dono retargeta apenas pendências comprovadamente não submetidas; submissões incertas exigem inspeção.

O painel lê o resultado persistido imediatamente; `Curator.review_event` consome o evento exato sem esperar uma nova fala do Main e conserva o gate de LU05. `notifications.drain` é usado pelo coletor existente e wake-up explícito. Se o coletor estiver ausente, a pendência permanece visível e recuperável; sua indisponibilidade não oculta resultado nem gera recibo falso.

## Tickets e ordem recomendada

Cada arquivo abaixo contém entrega vertical, arquivos autorizados, interfaces, critérios, nomes/asserções dos testes e passos red→green. O teste de uma seam nova acompanha a primeira entrega observável que a usa; não há ticket separado de scaffolding.

| Ordem | Ticket | Bloqueado por | Entrega verificável |
|---|---|---|---|
| 1 | [LU05](../tickets/remaining-v2/LU05.md) | LU01 aceito | Entrega permanece aberta até veredito válido; gate em todos os fechamentos |
| 2 | [LU16](../tickets/remaining-v2/LU16.md) | LU05 | Aviso ao Main e atualização pelo curador, incluindo ocupado/incerto |
| 3 | [LU08](../tickets/remaining-v2/LU08.md) | LU05 | Checkpoint, suspensão, mudanças e cancelamento recuperável |
| 4 | [LU02](../tickets/remaining-v2/LU02.md) | LU01 aceito | Catálogo único, pacote/pin e consulta de procedência offline |
| 5 | [LU09](../tickets/remaining-v2/LU09.md) | LU02, LU08, LU16 | Handoff completo de Main com escolha de provedor |
| 6 | [LU10](../tickets/remaining-v2/LU10.md) | LU09 | Mesmo ticket passa a worker novo com aceite e tentativa distinta |
| 7 | [LU06](../tickets/remaining-v2/LU06.md) | LU02, LU05 | Revisão Spec/Padrões com evidência e independência pelo risco |
| 8 | [LU03](../tickets/remaining-v2/LU03.md) | LU02, LU16 | P esclarece/prepara e publica a revisão exata da spec aprovada |
| 9 | [LU04](../tickets/remaining-v2/LU04.md) | LU03 | Grafo de tickets aprovado e publicado uma vez |
| 10 | [LU07](../tickets/remaining-v2/LU07.md) | LU04, LU06, LU16 | Dispatch coordena execução com método incorporado e plano nativo |
| 11 | [LU11](../tickets/remaining-v2/LU11.md) | LU03 | Botão Arquitetura, relatório offline e escolha de melhoria |
| 12 | [LU12](../tickets/remaining-v2/LU12.md) | LU03 | Botão Aprender e retomada/progresso no NAS configurado |
| 13 | [LU13](../tickets/remaining-v2/LU13.md) | LU03 | Botão Retrospectiva com proposta fundamentada e seleção |
| 14 | [LU15](../tickets/remaining-v2/LU15.md) | LU02 | Atualizações revisadas, ativação, restauração e rollback |
| 15 | [LU17](../tickets/remaining-v2/LU17.md) | LU01 aceito | Auditoria documental de T1 e item362, sem fechar runtime |
| 16 | [LU14](../tickets/remaining-v2/LU14.md) | LU07, LU09, LU10, LU11, LU12, LU13, LU15, LU16, LU17 | Aceite integrado nos dois provedores e documentação final |

A ordem recomendada atende à prioridade de continuidade, mas é distinta das arestas necessárias. LU02 poderia andar em paralelo com LU08 após comprovar arquivos sem sobreposição; a recomendação neste worktree é serializar escritores. LU17 pode ocorrer antes por leitura, sem retirar prioridade dos handoffs. Se faltar prova para fechar T1, LU17 pode entregar a auditoria e manter esse item antigo aberto; LU14 depende da reconciliação documentada, não de fabricar aprovação histórica.

As novas arestas LU03→LU04/LU11–LU13 existem pela seam de propostas/publicação entregue em LU03; não obrigam o usuário a executar P antes de cada ação. LU09→LU10 fornece o lançamento de sucessor entre provedores, evitando dois implementadores dessa interface. Se um prefactor eliminar essas dependências, revisar o grafo e os contratos antes dos dispatches.

## Conciliação com LU-PROVENANCE e plano original

| Fonte anterior | Dono nesta revisão | Limite |
|---|---|---|
| P1 catálogo/procedência | LU02 | Único fornecedor de manifesto, resolvedor e pacote |
| P2 candidato/ativação/rollback | LU15 | Consome validador/importador de LU02 |
| P3 pins de execução/revisão/handoff | LU02 fornece o pin; LU03/LU05–LU10 persistem/validam nas operações que usam método | Ausência histórica não vira bundle atual; P2 completo não é pré-requisito para fixar o bundle inicial |
| W-compat | Contrato/fixture em LU02, adoção independente pelo Watchdog | Sem biblioteca, controlador ou migração de estado compartilhados |
| Menu Método do original | P/Dispatch/V/R/H existentes e botões LU11–LU13 | Menu descartado pelo Vini |
| Perguntas originais de produto | Respondidas no Grill/spec/ADR 0002 | O texto do plano original permanece histórico |

## Cobertura dos itens reais do painel

Consulta original do Grill: 17 itens abertos na conversa vinculada; novos itens posteriores exigem atualizar a matriz antes do launch, sem expandir silenciosamente o escopo.

| Item | Cobertura |
|---|---|
| 346 — T2, pedido de dispatch | LU02/LU04/LU07 |
| 347 — T3, prompt do worker | LU05/LU07 |
| 350 — T6, README/retro | LU13/LU14 |
| 351 — T6, aviso de plano pronto | LU16/LU07; mesmo fluxo do item398 |
| 352 — veredito formal T1 | LU17; prova de T1 separada de LU01 |
| 354 — continuidade | LU08–LU10/LU14 |
| 355 — suspender envios | LU08/LU09 |
| 356 — entrega versus aprovação | LU05/LU06 |
| 357 — síntese e confirmação | LU09/LU10 |
| 359 — testes de handoff | LU08–LU10/LU14 |
| 362 — origem/finalidade/agente/código/teste | LU01 existente, conferência LU17 e prova de runtime nos tickets próprios |
| 363 — skills e recursos incorporados | LU02 |
| 364 — instruções pertinentes entregues automaticamente | LU03–LU07/LU11–LU13, catálogo LU02 |
| 365 — adaptações dos dois apps | Adaptação LU nos tickets acima; contrato de compatibilidade LU02 para adoção própria do Watchdog |
| 366 — origem/versão/atualizações | LU02/LU15 e pins nos consumidores |
| 397 — três botões | LU11/LU12/LU13 |
| 398 — aviso e curador | LU16; integração em LU07 e handoffs |

Esta matriz não é motivo de fechamento nem autorização para editar listas privadas de outra conversa. Itens abrangendo Watchdog mantêm a parcela irmã pendente até aceite próprio.

## Verificação do plano e condições de execução

- [ ] Main lê spec e ticket antes de escolher a fronteira executável; testa blockers aceitos e responsabilidade vigente.
- [ ] Brief do worker novo inclui caminhos, contrato/revisão, contexto suficiente, modelo/esforço, escopo e proibições, provas exigidas e português no relatório.
- [ ] Worker compara mudanças ao estado recebido, sem limpar o worktree, e executa apenas testes relevantes à sua alteração.
- [ ] Main revisa Spec/Padrões e usa contexto independente nas frentes de risco antes de aceitar e liberar dependências.
- [ ] Uma implementação reprovada não libera dependentes. Revisão do plano não equivale à implementação aceita.
- [ ] LU14 registra resultados separados Codex/Claude e passagens cruzadas em sessões descartáveis. Limite entre verificar/enviar do Herdr é documentado, sem prometer atomicidade que a API não oferece.
- [ ] Registrar atividade real uma vez por tarefa; mesmo UUID nas retomadas. Nenhum registro de histórico é evidência suficiente do comportamento entregue.

Planejamento não altera o banco de produção, instala bundles, cria agentes de implementação, muda links ou faz commits. O próximo passo é revisar esta divisão concreta; a execução preservará o método de Main e workers novos já escolhido pelo Vini.
