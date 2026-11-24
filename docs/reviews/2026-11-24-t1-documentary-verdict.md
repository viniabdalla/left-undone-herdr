# T1 — novo veredito documental do Main

**Data:** 24/11/2026. **Spec: aprovado, 3/3. Qualidade documental: aprovada.**

Esta é uma revisão nova do Main sobre a entrega original de T1. Não representa um callback histórico recuperado nem afirma que o antigo registro em dispatch_reviews existia. O Main conferiu os critérios e os artefatos dos commits `5c9c83e` e `1e4a07a`, com auditoria documental independente nesta sessão.

| Critério original | Evidência | Veredito |
|---|---|---|
| Glossário de Main, orquestrador, worker, ticket, dispatch, binding, painel, handoff e veredito, sem detalhes de implementação | GLOSSARY.md no commit 1e4a07a define os papéis, o trabalho e o vínculo verificado em linguagem de domínio. | Aprovado |
| ADR 0001 registra decisão e trade-off | O ADR no mesmo commit compara três opções, registra a escolha histórica e explicita custo/dependência/fallback. O ADR 0002 preserva essa história e registra a decisão sucessora. | Aprovado |
| Framework distingue skills substitutas e protocolos preservados | Seção 0 e marcações das seções no commit 1e4a07a relacionam as skills aos formatos; preservam back brief, change order, SBAR, handoff do orquestrador e verify-before-send. | Aprovado |

A restrição histórica de mesmo provedor/conta era parte da proposta de T1. A decisão posterior de escolher Codex ou Claude no handoff foi incorporada ao glossário atual nesta revisão. Isso não converte os novos handoffs em implementação entregue.

O pedido documental de registrar origem, finalidade, responsável agente/código e verificação encontra prova nas matrizes da [spec de protocolos](../specs/orchestration-loop.md#proposed-handoff-protocols) e nos §§7–8 e na bibliografia do [framework](../agent-orchestration-framework.md). Seu registro anterior de conclusão no painel não comprova runtime: as garantias operacionais continuam em LU08–LU10 e LU14.

**Decisão:** registrar este veredito novo na pendência de formalização de T1. Conservar o histórico, a aprovação anterior e os IDs; não criar um dispatch ou token fictício. Não fechar tarefas de implementação com esta evidência documental.
