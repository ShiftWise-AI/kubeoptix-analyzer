Implemente com rigor a issue #<NUMERO_DA_ISSUE>.

# Diretrizes de Execução
1. **Leia antes de editar:** inspecione apenas os arquivos diretamente afetados pela issue e as specs referenciadas (`#SPEC_*.md` / `.github/copilot-instructions.md`). Ignore caches, `__pycache__`, `.venv` e strings Base64.
2. **Escopo estrito:** altere somente o necessário para cumprir 100% dos critérios de aceite da issue. Não refatore código não relacionado e não introduza regressões em outras seções ou módulos.
3. **Edições cirúrgicas:** retorne apenas os diffs/trechos modificados. Zero explicações longas, zero etiquetas sociais, zero boilerplate ou comentários óbvios.
4. **Restrições técnicas obrigatórias (se aplicável à issue):**
   - Markdown 100% puro (zero tags HTML e zero blocos `mermaid` ou ASCII).
   - Paridade estrita de i18n nos 4 idiomas (`pt`, `en`, `es`, `it`), sem strings hardcoded.
   - Gráficos/diagramas exclusivamente via `drawsvg` + `resvg-py` com fundo `#FFFFFF` e validação de coordenadas/altura dinâmica.
   - Python 3.9+, Bash seguro/portável, Podman rootless e boas práticas de segurança OpenShift.
5. **Validação obrigatória antes de encerrar:** execute os testes/checagens relevantes (ex.: `pytest`, validação de chaves i18n ou renderização sem HTML) e corrija qualquer falha encontrada.

# Formato de Saída Final
Apenas:
- Lista dos arquivos alterados (1 linha por arquivo)
- Comando(s) de validação executados + resultado (`PASS`/`FAIL`)
- Bloqueios ou pendências (apenas se existirem)