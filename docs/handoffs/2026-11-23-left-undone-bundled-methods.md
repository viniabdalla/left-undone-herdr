# HANDOFF — Left Undone · método incorporado e dois handoffs

## I — Situação: estável, mudança de escopo exige novo planejamento

Vini pediu para continuar em uma sessão nova do Left Undone. O checkout atual já
é um worktree separado; não criar outro por reflexo. Nenhum worker está executando
esta nova frente. Assumir a coordenação, resumir e aguardar Vini antes de implementar.

## P — Estado verificável e referências

- Máquina: **Trópico**. Worktree `/home/tropico/Projects/left-undone-herdr-handoff-v2`.
- Branch `feat/handoff-v2`; HEAD observado `7539c77`.
- Git comum `/home/tropico/Projects/left-undone-herdr/.git`. Main original preservada.
- T1 entregue em `5c9c83e`, corrigido em `1e4a07a`, TODO atualizado em `7539c77`.
- T1 tem aprovação na conversa anterior; registro de veredito formal não existe
  na tabela dispatch_reviews. Não confundir entrega, tarefa fechada e veredito.
- Baseline observado nesta sessão: `python3 -m unittest discover -s tests -q`,
  216 testes OK. Rodar novamente antes de afirmar resultado de alterações futuras.
- Mudança prévia não commitada: `.left-undone/tasks.md` atualizado por exportação.
  Este handoff e a atualização de TODO são documentos novos desta passagem.

Ler:

1. Este handoff e `git status --short --branch`.
2. `docs/specs/orchestration-loop.md`, `docs/agent-orchestration-framework.md`,
   `docs/adr/0001-adopt-matt-pocock-skills.md`, `GLOSSARY.md`, `TODO.md`.
3. `docs/evidence/agent-orchestration-framework-oma-office.md` — original real lido
   via SSH no Oma Office e copiado para cá; não depender do arquivo remoto para continuar.
4. `docs/evidence/auditoria-handoff-2026-11-23.json` — reprodução em SQLite temporário.
5. `docs/evidence/left-undone-native-methods-transfer.json` — binding original,
   IDs exportados e snapshot das tarefas da passagem. Não é prova de identidade ao vivo.

O plano antigo T2–T6 ainda está aberto, mas não é contrato suficiente para o pedido
atual. Não continuar automaticamente “planejar T2 e T5”: antes revisar spec, ADR e
decomposição à luz das decisões abaixo. Não marcar tickets históricos como feitos
só porque deixaram de representar o escopo novo.

## Decisões do Vini

**Incorporar as próprias instruções das skills do Matt e seus recursos à distribuição
dos aplicativos.** O usuário não deve instalar plugin Matt nem digitar slash commands.
Não basta mandar o agente procurar uma skill externa. O app fornece o material e
adapta suas chamadas ao controlador, tracker e contexto reais.

Skills principais: grill-with-docs, to-spec, to-tickets, implement-spec, code-review,
retro, improve-codebase-architecture e teach; incluir dependências e formatos.
Fonte instalada encontrada: pacote 1.3.1 em
`/home/tropico/.claude/plugins/cache/claude-plugins-official/mattpocock-skills/1.3.1`.
A licença local é MIT; preservar origem, copyright, licença e versão/hash. Investigar
fechamento de recursos sem copiar node_modules/configurações/credenciais do plugin.

Left Undone acompanha pendências e handoffs dentro da conversa de um projeto.
Watchdog acompanha trabalho de projeto e execução. O método pode começar no meio
de um projeto: não obrigar toda tarefa a passar por todas as etapas.
O usuário quer os dois handoffs fundamentados nas práticas reais citadas na proposta
original: engenharia, FAA/ICS, I-PASS/SBAR e procedimentos militares. Não descartar
transferência de responsabilidade como mero “ritual”. Skills não substituem controles.

## Auditoria já feita

O T5 antigo muda apenas prompts e preserva journal/estados. Isso não entrega o
protocolo completo que o framework diz manter: Q&A, síntese validada, liberação e
aceite explícitos, transferência dos workers, reconciliação e revisão final.

Reprodução com funções reais do LU em banco temporário demonstrou:

- Exportar A, concluir A e criar B durante a passagem: sucessor importa A aberta e
  não recebe B; falta reconciliação das alterações posteriores ao checkpoint.
- Dispatches são filtrados por `parent`; importar tarefas não transfere relatórios
  nem quem acompanha os workers. Os registros não são apagados, mas ficam no Main antigo.
- `dispatch.report(..., done, ...)` fecha a tarefa sem um veredito do Main registrado.

Fontes: `left_undone/renewal.py`, `exchange.py`, `dispatch.py`, `ui.py`, `app.py`.
Essa demonstração não prova que o Watchdog tem os mesmos defeitos: é outro controlador.

Recomendação do auditor: manter a qualidade de documentação das skills e restaurar
as garantias operacionais do original; revisar o limite “engine untouched” onde
ele impedir cumprir o objetivo. Isso ainda precisa virar spec/tickets aprovados.

## A — Ordens de continuação

1. Ler, verificar branch/arquivos e dizer em português: missão, estado, decisões
   tomadas e próximo passo. Declarar que assumiu a coordenação desta frente.
2. Preparar o primeiro desenho/plano específico do **Left Undone** para o escopo
   incorporado. Não copiar cegamente a implementação ou o plano do Watchdog.
3. Mostrar ao Vini o que muda no comportamento/UI, com exemplos concretos, e obter
   seu aceite antes de implementar. Distinguir decisões dele de sugestões do agente.
4. Resolver escolhas técnicas a partir do código; levar decisões de produto/escopo
   em perguntas numeradas com recomendação. Main coordena/revisa, workers implementam.
5. Tickets devem definir origem prática, falha evitada, garantia de código ou do
   agente, critério de aceite e verificação. Não reduzir requisitos a nomes de skills.
6. Depois do plano aprovado, usar dispatches verificados, executor novo por ticket e
   revisão contra padrões/spec antes do veredito. Não executar código de produto agora.
7. Preservar isolamento das listas privadas, dados persistidos, UUID/conta/processo
   verificados e regra de nunca reenviar entrega incerta automaticamente.
8. Sem push, merge ou reinstalação sem a autorização correspondente. Não modificar
   o repositório/estado do Watchdog a partir desta frente.

## Watchdog: frente paralela já entregue para continuação

Worktree `/home/tropico/Projects/herdr-watchdog/.worktrees/bundled-matt-workflow`,
branch `feat/bundled-matt-workflow`, sessão de coordenação criada no workspace wW.
Plano: `docs/superpowers/plans/2026-11-23-bundled-matt-workflow.md`; desenho na pasta
specs correspondente. A sessão assumiu e recebeu os painéis e ponteiros.
Esse plano é proposta em revisão e não autorização automática para implementar LU.
Três decisões ficaram para Vini: alcance dos runs na transferência do Main, revisão
econômica nos dois eixos e cobertura obrigatória Codex/Claude. Não presumir as respostas.

## S — Cuidados desta passagem

- O usuário confirmou: trabalhar no Trópico. Oma Office foi usado para ler o original,
  não é o local dos worktrees desta implementação.
- Não reutilizar UUID inferido do diretório ou do foco. A nova sessão será registrada
  nativamente por Codex --no-daemon e o painel aberto após a verificação.
- As tarefas abertas serão importadas explicitamente no painel do sucessor. A origem
  fica preservada e só deve ser fechada após o novo vínculo e as tarefas serem conferidos.
- A transferência manual atual não é demonstração de que o novo handoff de produto
  foi implementado. Registrá-la como preparação/continuidade, não como ticket concluído.
- Raw captures e evidências pertencem a `docs/evidence/` ignorado. Arquivos de plano
  e handoff duráveis pertencem a docs; não depender só de `/tmp`.
- Há uma modificação de `.left-undone/tasks.md` não commitada anterior à passagem.
  Não descartar nem fazer stage de arquivos alheios por reflexo.
- Toda tarefa real concluída deve ser registrada pelo activity_client da máquina e
  verificada pelo mesmo task_id; perguntas simples não exigem registro.

## S — Síntese pelo sucessor

Leia os pointers e confirme com suas palavras o escopo novo, a situação do plano
antigo e o primeiro passo. Assuma explicitamente a coordenação e aguarde Vini.
