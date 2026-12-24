Acompanhe a execução do pod no OpenShift enquanto realizo os testes no namespace `shiftwise-ai` (pod/label: `kubeoptix-analyzer>`).

# Regras de Monitoramento (Eficiência de Tokens)
1. **Monitoramento em tempo real (baixo ruído):** acompanhe logs, status e eventos (`oc logs -f --since=1m`, `oc get pods`, `oc get events --sort-by=.lastTimestamp`). Ignore linhas repetitivas de progresso/heartbeat; reporte apenas mudanças de fase, `Warning`, `Error`, `Exception`, `Traceback`, `OOMKilled`, `CrashLoopBackOff`, `ImagePullBackOff` ou falhas de probe/rede.
2. **Ação em caso de erro:**
   - Pare e apresente um diagnóstico curto:
     - **Pod / Container / Evento**
     - **Trecho exato do erro** (máx. 15 linhas relevantes)
     - **Causa provável** (1–2 linhas)
   - Aguarde minha confirmação **ou** abra imediatamente a issue no GitHub (`gh issue create`) se eu tiver autorizado / quando eu disser "abra a issue".
3. **Abertura da Issue (quando detectado erro confirmado ou sob minha orientação):**
   - Crie uma issue objetiva e reproduzível no repositório correspondente com:
     - **Título:** `[bug][<componente>] <resumo curto do erro>`
     - **Labels:** `bug`, `<componente>`
     - **Corpo:** Ambiente (namespace/pod/container), passos/comando que disparou o erro, evidência (trecho enxuto do log/evento), causa provável e critérios de aceite objetivos.
   - Retorne apenas o número e o link da issue criada.

# Formato de Saída
Respostas curtas, sem etiquetas sociais e sem dumps completos de log.