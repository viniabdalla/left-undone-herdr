# Manifesto de métodos v1

Esta é a interface de dados do Left Undone para integrar métodos incorporados. O formato, os preimages e o vetor podem ser implementados por outro aplicativo. Cada instalação controla seus próprios dados e aprovações.

## Consulta e uso

`left-undone methods show teach --state DIR` imprime JSON com o pin, a origem, o caminho da entrada, hashes dos originais, referências classificadas, avisos legais e os diffs com suas justificativas. O comando lê o acervo instalado, inclusive quando o cache Matt está ausente. O consultante não precisa de Herdr, banco de tarefas, credenciais ou rede.

```python
from left_undone import methods

manifest = methods.catalog(root)
public_actions = manifest["actions"]
bundle = methods.default_bundle(root)  # Ler uma vez na abertura do trabalho.
note = methods.packet(root, "handoff", bundle_sha256=bundle)
```

As oito chaves públicas são os nomes upstream das rotinas. Para as passagens de Main e worker, a entrada interna é `manifest["internal"]["handoff"]`. Cada consumidor entrega `instructions` e os conteúdos de `resources` com seus nomes relativos. A seleção de ator, o contexto privado, o envio, a aprovação e a persistência do pin pertencem ao consumidor. Para retomar uma etapa, o consumidor reconstitui `MethodPin(**registro)` de seu registro verificado e chama `methods.packet_for_pin(root, pin)`. A resolução verifica a identidade histórica da distribuição, recalcula S/B/P e compara todos os campos do pin antes de devolver o material. Para uma etapa nova que herda B do trabalho, usa `packet(root, acao, bundle_sha256=B)` e persiste o novo pin. Falta de pin legado exige tratamento explícito.

## Proveniência e fechamento

A distribuição de entrada em `left_undone/methods_data` contém:

- `original/` com os bytes nos caminhos upstream, incluindo a licença e os dois metadados originais. O pacote e o plugin declaram Matt Pocock, MIT, versão 1.3.1 e o repositório público. A evidência é o conteúdo local desses arquivos. `ref` e `verified_commit` são JSON `null`.
- `effective/` com o texto completo de cada adaptação, no mesmo caminho relativo. Textos idênticos usam o original.
- `review.json` com as entradas, a revisão das adaptações, os digests revisados de origem e texto efetivo, o motivo de cada alteração e as referências por arquivo. O mapa liga o nome ou condição na fonte ao tipo e ao destino. `required` e `conditional` apontam para arquivos incorporados. Ambos entram no pacote para o provedor poder escolher o ramo em tempo de execução. `project`, `controller`, `example`, `citation`, `anchor` e `concept` registram usos sem leitura de arquivo externo. Só os dois primeiros tipos de aresta percorrem o grafo. A visita por caminho integral elimina repetições e distingue os dois formatos de glossário.
- `distribution.json` com `app`, `app_version`, `manifest_schema` e `default_bundle_sha256`. A versão inicial do LU é 0.2.0 e está declarada em `herdr-plugin.toml`. A versão do aplicativo fica fora de B.

O preparador e o leitor conferem as obrigações de cada arquivo no original e no efetivo. Um link relativo de recurso exige uma aresta para o mesmo caminho junto ao arquivo que o usa. Um exemplo em bloco de código e um link identificado no texto como pertencente ao projeto ou workspace podem manter seus destinos externos ao pacote. Os nomes nas chamadas upstream e nos trechos que indicam recursos incorporados ou fixados são resolvidos pelo índice de caminhos declarado nos metadados do plugin. Cada destino deve ser alcançado a partir de quem o cita. Teach inclui seus quatro formatos, inclusive o glossário descrito em prosa.

A verificação offline lê o texto efetivo mesmo quando ele vem diretamente do original. Inspeciona marcação HTML, imagens Markdown, cargas e importações literais de scripts, estilos e fontes, e instruções de renderização por CDN. Um link de citação pode apontar para a web. Essa verificação é estática. O contrato de renderização do consumidor continua aplicável ao HTML que o provedor vier a gerar.

O preparador importa apenas arquivos enumerados. Por exemplo, a referência de PR em Implementar só entra quando o texto efetivo prevê a redação explicitamente solicitada de um PR. Esse ramo carrega o texto de PR e o arquivo integral de crédito a Dex Horthy / Humanlayer. A licença integral com o copyright de Matt Pocock acompanha todos os pacotes. Metadados de invocação do plugin são evidência. O leitor carrega texto e não executa plugins, exemplos, comandos ou links.

## Preparação e instalação

`prepare_candidate(source, staging, *, action_ids)` recebe a raiz local do pacote original e um destino separado. O resultado contém `manifest`, `snapshot_sha256` e `bundle_sha256`. O diretório staging vira um acervo completo somente após a validação. Uma preparação idêntica pode reutilizar o destino. Um conteúdo diferente pede outro staging. O conjunto público pode ser limitado na preparação. O handoff interno acompanha o fechamento. A instalação exige o mapa público exato. Grill-with-docs, to-spec, to-tickets, implement-spec, code-review, retro e improve-codebase-architecture usam `skills/engineering/<id>/SKILL.md`, com IDs em minúsculas. Teach usa `skills/productivity/teach/SKILL.md` e a entrada interna usa `skills/productivity/handoff/SKILL.md`. A preparação de subconjuntos admite somente pares públicos desse mapa e conserva o handoff interno.

Por padrão o preparador usa a revisão distribuída. Para bytes Markdown alterados, o mantenedor revê os ponteiros em prosa, os links, os formatos e as adaptações contra a nova fonte. Passa a revisão local pelo argumento opcional `review=DIR`, que contém `review.json` e os arquivos em `effective/`. Assim, nenhuma alteração em prosa herda silenciosamente a classificação semântica da versão anterior. Atualize a revisão da adaptação ao mudar seu conteúdo. A preparação não publica padrão nem concede aprovação de ativação. Alterar licença ou crédito conhecido requer revisar também a validação legal da distribuição.

`install_initial(root, distribution)` usa apenas a distribuição explícita. Verifica o inventário exato e o B declarado, prepara em diretório privado, sincroniza os arquivos e diretórios e publica por rename no mesmo filesystem sob flock no diretório `methods/`. A árvore persistida é:

```text
methods/
  active.json                        {"schema_version":1,"bundle_sha256":"…"}
  distributions/<B>.json             declaração da primeira distribuição que forneceu B
  releases/<app_version>/<B-padrão-da-distribuição>.json
  bundles/<B>/
    manifest.json
    original/<caminho>
    effective/<caminho alterado>
    changes/<caminho alterado>.diff
```

O recibo em `distributions/<B>.json` registra a primeira distribuição que forneceu os bytes. A instalação explícita também guarda a declaração de cada distribuição em `releases/`. Duas versões que distribuem o mesmo B têm dois recibos de emissão e compartilham uma árvore de conteúdo. Uma versão que fornece mais de um B também conserva as duas declarações. Os recibos são aditivos e cada cópia existente é conferida antes da reutilização.

Ao carregar o módulo de métodos, cada instância do executável lê seu próprio `distribution.json` e retém a identidade dessa distribuição. Para trabalho novo, `packet` e a consulta `show` conferem essa identidade contra o recibo instalado e emitem `app_version` da instância que está rodando. Essa seleção também vale quando o consumidor pede material de outro B. Em estado v1 anterior ao diretório `releases/`, a declaração idêntica em `distributions/<B-padrão-da-distribuição>.json` comprova o emissor legado. A consulta apenas lê o estado.

Para `packet_for_pin`, o schema 1 gravou o aplicativo e a versão emissora. A origem registrada para B ou um recibo histórico válido dessa versão comprova a presença da distribuição. O controlador fornece o pin persistido no trabalho e continua responsável pela autoridade desse registro. A leitura reproduz a versão histórica. Alterações no material, discordância de pin, versão sem recibo ou schema incompatível bloqueiam a operação. LU15 deve preservar essas árvores e recibos ao restaurar ou trocar o padrão. A identidade do emissor e a escolha de B são independentes.

A API conserva cada árvore endereçada por B. Uma reinstalação verifica a cópia existente e preserva o padrão já publicado. Apenas o primeiro padrão é criado por esta operação. O leitor detecta adulteração por escrita direta no filesystem. Abrir painel, consultar o catálogo e desinstalar links não publicam nem removem bundles. O armazenamento permanece disponível depois de mudar o checkout.

## Representação e digests

H é SHA-256 em hexadecimal minúsculo de 64 caracteres. J é JSON UTF-8 sem BOM, compacto, sem espaços fora de strings nem LF no fim. Chaves são strings únicas, ordenadas pelo valor dos pontos de código Unicode. Preservar Unicode, quebras de linha e os escapes obrigatórios de JSON. Não normalizar Unicode, CRLF ou o LF final dos arquivos. Números do schema são inteiros. Rejeitar duplicatas, floats e valores não finitos. Mapas representam conjuntos indexados por nome ou caminho. Arrays que representam conjuntos são ordenados antes de J. Arrays de sequência mantêm a ordem de entrega.

| Identidade | Entrada exata de H |
| --- | --- |
| Arquivo | Bytes completos do arquivo. |
| S | J da lista `[[caminho_original, H(arquivo)], ...]`, ordenada por caminho. Inclui licença, créditos e metadados. |
| B | J do manifesto completo abaixo. B fica no nome do diretório e no descritor de distribuição. |
| P | J do objeto `{"action":ID,"bundle_sha256":B,"instructions":T,"resources":[{"path":p,"sha256":H(utf8(t)),"content":t},...]}`. T é o texto efetivo integral da entrada. Os recursos do fechamento incluem LICENSE, excluem a própria entrada e são entregues em ordem crescente de caminho. |

O manifesto contém exatamente `schema_version` (inteiro 1), `upstream`, `snapshot_sha256`, `originals` (mapa caminho → H), `license`, `credits`, `actions`, `internal`, `references` e `adaptation`. A origem guarda package, repository, version, ref, verified_commit, evidence_kind e evidence_files. O aviso de licença guarda id, path e copyright. O mapa credits associa o caminho do aviso à atribuição. Os dois mapas de entrada associam ID a caminho. Cada referência é `{"kind": tipo, "target": destino}`. Cada adaptação tem `app`, `version` e `changes`. Cada mudança é indexada pelo caminho original e guarda `sha256` do efetivo, `diff_sha256` e `reason`.

O diff unificado tem três linhas de contexto, cabeçalhos `original/<p>` e `effective/<p>`, nenhuma data e a convenção `\\ No newline at end of file` para linhas sem LF final. A implementação v1 usa a seleção de hunks de `difflib.unified_diff` de Python. O verificador regenera o diff dos pares de bytes e exige igualdade integral. A verificação da árvore inteira antecede a entrega mesmo para uma ação pequena. Entradas desconhecidas, symlinks em componentes, arquivos especiais, arquivos faltantes ou adicionais e referências sem resolução interrompem a leitura.

O pin contém `pin_schema=1`, `app`, `app_version`, `action`, `upstream_version`, `adaptation_version`, `snapshot_sha256`, `bundle_sha256` e `packet_sha256`. `ActionPacket.digest` é P. Trabalho privado, datas e aprovadores pertencem ao controlador.

## Conformidade

O vetor contém exemplos sintéticos curtos para reproduzir a codificação de S, B e P, incluindo acentos e LF. O exemplo sintético de B exercita a codificação com um objeto abreviado. A seção `initial` fornece também S, B e P da ação real Teach da distribuição completa. Um consumidor externo pode recalcular esses três valores a partir dos mesmos recursos ou aplicar a mesma codificação às suas adaptações. Compatibilidade requer verificar o vetor, o schema e os bytes. [Vetor v1](../../tests/fixtures/methods/v1.json)
