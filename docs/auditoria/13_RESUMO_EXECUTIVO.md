# Etapa 6 — resumo executivo

**Escopo:** consolidação das etapas 1–5 em um plano futuro. A etapa 6 não alterou código funcional, dependências, configurações, segredos nem regras editoriais. Não repetiu a auditoria inteira, não fez chamadas externas e não declara nenhum achado resolvido.

## 1. Dez problemas prioritários

| # | Problema | Prioridade | Situação da evidência |
|---:|---|---|---|
| 1 | Construtor da fila marca jobs em execução como interrompidos antes de verificar a lease; a conclusão da tentativa não é protegida por owner/generation. | P0 | Defeito de ordem confirmado e transição observada anteriormente com PID vivo; duplicação/perda de resultado em produção ainda não reproduzida. |
| 2 | Resposta de auditoria pode ser success/job succeeded com checagens de áudio, imagem, render ou revisão sem cobertura. | P1 | Caminho confirmado; detalhes parciais existem, mas contrato/UI não unifica a interpretação. |
| 3 | API local loopback não autentica rotas e a fila não tem limite prático declarado; chamadas síncronas continuam expostas além da fila. | P1 | Código confirma superfície; exploração local não foi simulada. Loopback reduz exposição à rede, não autoriza clientes locais. |
| 4 | Modelos podem consumir tokens e ter resposta descartada; término/schema/editorial são validados de forma desigual e o fallback não cobre toda rejeição pós-HTTP 200. | P1 | Vários comportamentos foram reproduzidos com mocks/logs na etapa 2; dano editorial real e qualidade comparativa não foram medidos. |
| 5 | Lote válido pode ser perdido após falha posterior; budget de chamadas pode bloquear fallbacks/aprovação e não é global entre fluxos. | P1 | Confirmado em código, logs e mocks; não há custo/latência atual controlados. |
| 6 | Cache de transcrição inválido pode derrubar job; cache editorial não distingue tipo de projeto/versão de regras em sua assinatura. | P1 | Exceção de cache reproduzida com fixture; risco de decisão cruzada confirmado pela chave ausente, mas uso incorreto em aula real não demonstrado. |
| 7 | Lettering repete contexto em blocos e falha tardia descarta sugestões contextuais anteriores; chamada/custo em produção não medidos. | P1 | Estrutura do fluxo confirmada; perda por falha tardia não foi simulada com provedor. |
| 8 | Seleção de abertura tem comparação de speaker com string divergente sob cap alto; fallback rotula speaker incorretamente. | P1 | Defeito e cenário >60 candidatos reproduzidos na etapa 3; corrigir a regra existente, não redefini-la. |
| 9 | Auditoria visual/áudio repete FFmpeg e decode; logs históricos mostram duração elevada, mas não isolam gargalo de forma comparável. | P2 | Chamadas repetidas confirmadas; fixture sintética curta e logs heterogêneos não autorizam declarar ganho de otimização. |
| 10 | Artefatos gravados diretamente, limites de XML não uniformes, cache cloud não atômico e retenção de diagnósticos/logs indefinida. | P1 | Padrões confirmados; corrupção/disco cheio/corrida em produção são riscos plausíveis não reproduzidos. |

## 2. Cinco melhorias mais importantes

1. **Fencing/ownership da fila e regressão multiprocesso (P0/A):** impedir que instância não proprietária mude ou finalize job e provar crash/retry em Windows.
2. **Completude parcial aditiva (P1/A + decisão C):** manter enum/status legado e acrescentar cobertura/checagens ausentes, mostrando conclusão parcial no painel.
3. **Contrato IA + checkpoint + orçamento (P1/B/A):** validar finish/schema/índice antes de aceitar; preservar lotes válidos; retry só do pendente, com deadline e reserva. Nenhum enfraquecimento de salvaguarda.
4. **Cache correto, artefato atômico e abertura (P1/B/A):** corrigir speaker da abertura conforme regra existente, tratar cache inválido como miss, separar perfil/regra e proteger XML/resultados contra escrita interrompida.
5. **Medir antes de otimizar (P2/A):** instrumentar fases sem conteúdo; só então reusar WAV/agrupar frames/reduzir contexto, comparando timecodes e qualidade contra baseline.

## 3. Falhas urgentes

- Corrida de estado/propriedade da fila é a urgência de confiabilidade: o teste de dois processos com worker ativo deve anteceder qualquer retry automático ou aumento de concorrência.
- Sucesso parcial não deve ser apresentado como revisão integral: manter avisos atuais e planejar metadados/UI compatíveis antes de ampliar cobertura/fallback.
- Resposta de modelo incompleta ou editorialmente inválida nunca deve autorizar corte: corrigir envelope/fallback mantendo as regras FIAP.
- Corrigir defeito confirmado de speaker da abertura em entrega isolada e com regressão.
- API local não autenticada exige decisão de política e compatibilidade UXP; não expor a porta em interface de rede como workaround.

## 4. Ganhos potenciais, sem números inventados

- **Confiabilidade:** evitar estado falso e repetição do trabalho de jobs/lotes; melhorar recuperação pós-crash.
- **Tokens/serviços:** reutilizar lotes completos, não retransmitir contexto repetido, reservar tentativa útil de fallback e medir tokens por resultado aproveitável.
- **Tempo:** compartilhar WAV temporário e reduzir processos/decode repetidos de frames somente após prova diferencial.
- **Privacidade:** limitar conteúdo sensível em logs/diagnósticos e manter service-role no worker cloud.
- **Manutenção:** installs e contratos mais reproduzíveis entre computadores; erros mais localizáveis por fase.

Esses são vetores esperados. Os relatórios anteriores mediram apenas fixtures sintéticas e históricos heterogêneos; não há percentuais/ganhos de produção demonstrados. Não reduzir Faster-Whisper, precisão, número de verificações, cobertura de modelos ou critério editorial para atingir velocidade.

## 5. Regras de negócio novas propostas

**A — técnica:** não cria regra editorial. Inclui ownership/fencing, schema robusto, checkpoint não aplicado como integral, escrita atômica, métricas sem conteúdo e compatibilidade de dependências.

**B — conformidade existente:** correção do papel/diversidade da abertura; isolamento de cache por perfil/regra; validação de respostas para não cortar conteúdo sem decisão válida; preservar explicações didáticas, exemplos, negação, repetições úteis e revisão humana.

**C — novas decisões a aprovar:** semântica e apresentação de complete/partial; autenticação e clientes confiáveis da API local; limites de tamanho/fila e orçamento por job; retenção de diagnósticos/logs; corpus FIAP e métricas/limiares de aceitação editorial.

**D — alteração de regra que requer aprovação:** mudar aceitação de sincronismo atualmente tolerada; alterar duração mínima de corte, pausa candidata, margem de fala, takes/duração; reduzir cobertura/modelo/precisão; aplicar resultado parcial; autorizar seleção automática a descartar conteúdo hoje protegido. Nenhum item C ou D foi implementado.

## 6. Testes realmente realizados

Os totais abaixo são evidência histórica por etapa e **não devem ser somados como casos únicos nem tratados como suíte do estado atual**:

- **Etapa 1:** 104 testes Python selecionados e 6 UXP; dados construídos/mocks.
- **Etapa 2:** 69 testes Python selecionados; 91 registros de contrato e 7 verificações de lacuna em harness mock (não são latência/token reais).
- **Etapa 3:** 63 testes backend e 4 casos API selecionados; probe isolado reproduziu cache inválido.
- **Etapa 4:** 2 testes selecionados de fila, fixtures/medidas sintéticas e smoke offline CUDA com WAV sem fala útil; sem mídia FIAP/benchmark real.
- **Etapa 5:** 43 testes direcionados passaram: fila/XML/cloud/cache e seis casos de DTD/partial/API local. Sem serviços externos; avisos de depreciação TestClient/httpx.

Não foi executada suíte completa nesta etapa 6. O worktree contém alterações funcionais locais preexistentes; testes históricos não revalidam automaticamente essa versão. Não houve prova de import Premiere, WER, qualidade editorial de material real, carga, SMB, disco cheio ou cloud implantada.

## 7. Limitações

- Causas internas de falhas de provedores, estado implantado de credenciais/cloud, cobrança e qualidade comparativa dos modelos não foram verificados.
- Lock WinError 32 ao limpar SQLite temporário permanece sem causa raiz; corrida da fila é observada/estrutural, mas impacto de produção e overwrite ainda exigem reprodução controlada.
- Dispositivo CUDA funcionou em probe sintético no ambiente descrito pela etapa 4; isso não representa outros computadores, arquivos ou pico de VRAM.
- Premiere real, fontes FIAP longas, shares SMB, disco cheio, atualização interrompida e teste de intrusão não foram executados.
- Segurança local foi inferida por configuração/rotas; não houve pentest ou varredura de histórico Git para segredos já removidos. Nenhum conteúdo de .env foi exibido.
- Ganhos esperados são hipóteses até benchmark comparável e revisão editorial humana.

## 8. O que depende de você/equipe

- Aprovar ou rejeitar política de token/sessão local, limite de fila/tamanho, origem confiável e caminhos autorizados.
- Definir se complete/partial é nomenclatura aceitável no contrato/UI e quais consumidores precisam de compatibilidade.
- Disponibilizar, com autorização, corpus FIAP desidentificado e editores para rubricar preservação didática, fala/retake, pausa, sync, lettering e auditoria.
- Decidir retenção e compartilhamento de diagnósticos; confirmar que service-role não está no desktop e se deve rotacionar qualquer chave previamente distribuída.
- Aprovar qualquer D: limiares de sincronismo/cortes/pausas/takes, cobertura de IA e aplicação de lotes parciais.
- Disponibilizar estação/versões de Premiere para smoke de XML/UXP e ambiente Windows para reproduzir WinError 32 e concorrência.

## 9. Sequência recomendada

1. Fixar baseline e testes atuais (sem absorver alterações não revisadas).
2. Corrigir classificação de speaker da abertura (B, entrega pequena).
3. Reproduzir e resolver ownership/fencing de fila (P0).
4. Acrescentar indicador de parcial sem mudar valores de status legados (acordo C).
5. Normalizar resposta IA, fallback e validação; depois implementar checkpoints/deadline/budget.
6. Corrigir cache/schema e separação de perfil; proteger writes/XML.
7. Tratar filesystem/cancelamento; decidir política de API local antes de auth/quota.
8. Instrumentar sem conteúdo e só então medir otimizações de frames, áudio e tokens.
9. Fixar dependências e matriz de versões; em paralelo, obter aprovação/editorial para corpus FIAP.
10. Avaliar regras D individualmente e apenas com aprovação explícita.

## Tabela final de prioridades

| Prioridade | Entregas | Classe | Primeiro gate |
|---|---|---|---|
| P0 | Fila: ownership, recovery, finish e testes multiprocesso | A | Reproduzir A ativo + B inicializando; prevenir duplicação e rollback seguro. |
| P1 | Status parcial, envelope/model fallback, checkpoints/cache, abertura, XML/artefatos, segurança local/filesystem | A/B; C para política de status/autenticação/quotas | Contratos e regressões locais antes de qualquer patch de produção. |
| P2 | Instrumentação, redução de decode/calls/contexto, lockfile/compatibilidade | A | Baseline comparável e equivalência de timestamps/resultado. |
| P3 | Rubrica/corpus editorial, score e novas políticas de retenção/custo | C | Aprovação de equipe, privacidade e critérios escritos. |
| Bloqueado por aprovação | Novos limiares de sync/cortes/pausas/takes, menor cobertura/precisão ou uso de lote parcial | D | Aprovação explícita FIAP; não implementar como otimização técnica. |
