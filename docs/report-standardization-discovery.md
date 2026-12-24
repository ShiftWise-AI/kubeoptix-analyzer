# Padronização dos relatórios do Analyzer — descoberta

## Escopo e conclusão

Esta issue define o contrato e a proposta; não altera os geradores.

O código atual diverge da descrição inicial em dois pontos importantes:

- O Core AI gera um único `ml-<namespace>.md`; o apêndice técnico é a seção 9 do mesmo arquivo, ligada às seções principais nos dois sentidos. Também gera uma pasta de assets por relatório.
- O ZIP do Core AI chama-se `reports.zip` e contém somente arquivos `.md`, não as pastas de imagens. A API do Analyzer não oferece download ZIP: grava `<namespace>.md`, lista arquivos de topo em `/reports` e limpa o diretório inteiro em `DELETE /reports`.

Referências: [Core AI markdown.py](https://github.com/ShiftWise-AI/kubeoptix-core-ai/blob/main/src/kubeoptix_core_ai/report/markdown.py), [Core AI api.py](https://github.com/ShiftWise-AI/kubeoptix-core-ai/blob/main/api.py), [Analyzer api.py](../api.py), [Analyzer local_analyze.py](../agent/local_analyze.py).

## Matriz comparativa

| Item | Core AI | Analyzer atual | Proposta para o relatório LLM |
| --- | --- | --- | --- |
| Metadados e escopo | Namespace, data, contagens, estado ML e nota de evidência | Título, data e diretório de artefatos; resumo de namespaces, workload, findings e recursos | Manter namespace, data, escopo e origem disponíveis; não inferir métricas, provider ou evidência ausentes |
| Sumário e ações | Sumário executivo e plano de ação ligado a findings | Resumo executivo e plano de ação por namespace | Manter no relatório principal, com severidade e links para evidências detalhadas |
| Arquitetura e inventário | Arquitetura/redistribuição, workloads, placement, Services, Routes e fontes | Inventário de manifests, apps, operators, workloads, Services, Routes e topologia | Expor resumo e visualização no principal; deixar listagens extensas e fontes no apêndice. Não afirmar redistribuição sugerida sem evidência do Analyzer |
| Recursos | Totais e comparativo request/limit/uso quando coletado, sugestões e HPA | Análise CPU/memória e visualizações produzidas a partir dos artefatos coletados | Preservar unidades e proveniência; só exibir usage quando houver dado de runtime |
| Segurança | ConfigMaps, referências a Secrets e avaliação de certificados | Análise de ConfigMaps e findings correspondentes | Refletir somente verificações implementadas no Analyzer; nunca copiar valores de Secrets nem alegar classificação de certificados sem suporte |
| Observabilidade | Métricas, Events, logs e findings | Análise de logs/observabilidade e referências às fontes | Resumir achados no principal; mover amostras e referências detalhadas ao apêndice |
| Evidências e referências | Seção de referências e fontes técnicas em apêndices internos | Referências e caminhos de artefatos nas seções geradas | Reusar evidências do Analyzer, sem duplicá-las; cada detalhe deve apontar de volta para a seção principal correspondente |
| Visualizações | PNGs referenciados/embutidos no Markdown e pasta de assets | PNGs gerados durante a análise e pós-processamento do Markdown | Tratar imagens como arquivos pertencentes ao relatório; usar links relativos e incluí-las no pacote |
| Saída e pacote | `ml-<namespace>.md`, pasta de assets, exportação PDF opcional; ZIP atual inclui apenas `.md` | `<namespace>.md`; API lista arquivos e apaga todas as entradas, sem ZIP | Adotar os nomes abaixo; o ZIP agregado deve conter relatórios, apêndices e assets |

## Estrutura proposta

### Relatório principal

`llm-<namespace>.md` será a entrada de leitura. Deve conter metadados disponíveis, escopo e limitações, sumário executivo, findings priorizados, plano de ação, resumos de inventário/recursos/segurança/observabilidade e visualizações relevantes. Cada item detalhado terá link relativo para sua evidência no apêndice. O conteúdo deve permanecer Markdown puro.

### Apêndice

`llm-<namespace>_appendix.md` conterá fontes e caminhos, inventário extenso, tabelas técnicas e evidências detalhadas já produzidas pelo Analyzer. Cada subseção terá link de retorno para a seção do relatório principal. Não repetir findings completos nem acrescentar dados que não existam no bundle de análise.

### Assets e pacote

- Diretório: `llm-<namespace>_assets/`; manter os nomes de PNG gerados, sem compartilhar arquivos entre relatórios.
- Imagens e links internos nos dois Markdown devem ser relativos, funcionar no diretório e depois da extração do ZIP.
- ZIP agregado: `llm-reports.zip`, com cada par `.md`/`_appendix.md` e respectiva pasta `_assets/`. Não incluir arquivos temporários, dados de entrada ou arquivos ocultos de progresso.
- Não propor PDF nesta issue: não é requisito do Analyzer atual nem necessário ao contrato Markdown.

## Contrato de nomes

1. `<namespace>` é o nome original do namespace, sem remover ou acrescentar prefixos nele; `llm-` é prefixo do produto. Assim, namespace `llm-prod` vira `llm-llm-prod.md`, sem colisão com `prod`.
2. Usar o mesmo namespace literal nos nomes do relatório, apêndice e assets. Validar que ele é um componente de caminho seguro e rejeitar entradas inválidas em vez de aplicar sanitização lossy que possa colidir.
3. Os nomes de namespace válidos devem ser únicos na execução. A geração sequencial de múltiplos namespaces não pode sobrescrever saída de outro namespace.
4. O nome estável do ZIP agregado é `llm-reports.zip`; seus membros mantêm a estrutura por namespace indicada acima.
5. Relatórios legados `<namespace>.md` permanecem legíveis/listáveis/excluíveis durante a migração. Não renomear nem sobrescrever arquivos existentes automaticamente.

## Impacto, compatibilidade e migração

| Área | Impacto previsto |
| --- | --- |
| Geração e montagem | `agent/local_analyze.py`, `agent/report.py`, `agent/agent.py`; separar seções sem mudar os dados ou o comportamento analítico |
| Assets e pós-processamento | `agent/visualization/`, incluindo `pregenerate.py`, `report_assets.py`, `markdown.py` e `report_postprocess.py`; criar caminho de assets por namespace e preservar referências |
| API | `api.py`: nome esperado em `missing_markdown_reports`, execução, pós-processamento, listagem e conclusão de status. Manter `/reports` e `/reports/files`, e o contrato atual de `files` na primeira migração; adicionar agrupamento de relatório/apêndice sem retirar os campos atuais |
| Exclusão e download | Preservar `DELETE /reports` como limpeza completa. Se for adicionada exclusão individual, remover o par e a pasta de assets como unidade. Criar download ZIP somente como endpoint aditivo; incluir os assets, ao contrário do ZIP atual do Core AI |
| Testes e documentação | Atualizar `tests/test_api_namespaces.py`, `tests/test_api_status.py`, `tests/test_markdown_embed.py`, `tests/test_visualization_placement.py`, `tests/test_report_i18n.py` e a documentação de API em `README.md`, conforme as áreas alteradas |

Migração sugerida: primeiro introduzir geração atômica do par e da pasta de assets; depois mudar a verificação de conclusão para exigir todos os componentes do relatório novo; então atualizar listagem/download e documentar o contrato. Manter relatórios legados intactos. Em caso de falha parcial, não publicar o relatório como concluído nem servir um par incompleto.

## Riscos e decisões pendentes

- **Validação de namespace:** `is_namespace_directory_name` apenas exclui nomes reservados/ocultos; não valida formato DNS. Definir se a API rejeitará nomes inválidos antes de construir paths e aplicar a mesma regra à geração e aos testes.
- **Listagem compatível:** decidir se a lista existente continuará retornando cada arquivo ou se acrescentará um campo de relatórios agrupados; não remover `files`, `count` nem `name` sem versionamento.
- **Semântica do ZIP:** o Analyzer não tem endpoint de download hoje. Aprovar endpoint aditivo e limite/estratégia de arquivo antes da implementação; evitar copiar a omissão de assets do ZIP do Core AI.
- **Falha parcial/atomicidade:** definir staging e publicação dos arquivos para que polling de status não sinalize sucesso entre a escrita do relatório principal e a do apêndice/assets.
- **Renderizadores:** o Analyzer atual usa KubeDiagrams/Graphviz com fallback Matplotlib; esta issue não deve regenerar gráficos. Qualquer alteração futura no renderizador precisa seguir o requisito de `drawsvg` + `resvg-py`, fundo `#FFFFFF` e validação de coordenadas/altura dinâmica.
- **Internacionalização:** preservar paridade de strings `pt`, `en`, `es` e `it`; não introduzir texto localizado hardcoded nos geradores.

## Plano de implementação e testes

1. Definir/compartilhar a validação de namespace e o modelo lógico de bundle: relatório, apêndice e assets.
2. Extrair o apêndice das seções técnicas já existentes, mantendo links Markdown bidirecionais e sem alterar findings ou cálculos.
3. Publicar os arquivos como unidade e atualizar status, listagem e eventual ZIP de forma aditiva; manter a leitura dos relatórios legados.
4. Testar nomes simples, namespace iniciado por `llm-`, múltiplos namespaces, path inválido e ausência de colisão; verificar links/âncoras e imagens após extração do ZIP.
5. Validar geração em `pt`, `en`, `es` e `it`, paridade de chaves, Markdown sem HTML/mermaid, endpoints legados de listagem/limpeza e que status não conclui com artefatos ausentes.
