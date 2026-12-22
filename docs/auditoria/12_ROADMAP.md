# Etapa 6 — roadmap de implementação

Este roadmap converte os relatórios 01–10 e `11_MELHORIAS_PRIORIZADAS.md` em entregas pequenas. É um plano para execução futura, não autorização para implementar nesta etapa. Nenhum patch funcional foi feito. Cada lote deve ter PR próprio, teste de aceitação, release reversível e registro da decisão editorial quando marcado C/D.

## Sequência recomendada

| Ordem | Entrega | Escopo / dependências | Gate para avançar |
|---|---|---|---|
| 0 | Baseline e contrato atual | Congelar os casos conhecidos de status, fila, cache, XML, seleção de abertura e parâmetros editoriais; registrar commit/ambiente. Não atualizar modelos/deps junto. | Testes existentes reproduzíveis; confirmar quais mudanças locais estão no baseline e não são parte da auditoria. |
| 1 | Corrigir papel/diversidade da abertura (M08, classe B) | Mudança pequena e comprovada: normalizar speaker e corrigir metadado no fallback; não alterar limites nem prompts. | Casos >60 candidatos, host/convidado e fallback passam; comparação das saídas mostra apenas a correção prevista. |
| 2 | Fechar concorrência da fila (M01, P0/A) | Primeiro escrever teste de dois processos com worker ativo; depois ownership/fencing e recuperação. Depende do baseline e deve preceder qualquer retry automático. | Não ocorre transição por processo não proprietário; tentativa antiga não sobrescreve geração nova; recuperação após crash e cleanup Windows passam. Se falhar, não ampliar retry/cancelamento. |
| 3 | Expor completude sem quebrar jobs (M02, A + aprovação C do significado) | Campo aditivo em resultado e UI; não adicionar novo valor persistido de status. Depende de acordo sobre significados complete/partial. | Contrato legado é lido por UXP atual; parcial sempre explica verificações ausentes; histórico continua visível. |
| 4 | Contrato uniforme de IA (M03, B) | Envelope por provider, finish reason, parsing/schema/índice/editorial dentro de tentativa; sem rede real. Deve anteceder retries adicionais/checkpoints. | Matriz de mocks por transporte passa; truncado/finish ausente/índice inválido nunca é decisão aceita; fallbacks e orçamento observáveis. |
| 5 | Checkpoints, budget/deadline e circuit breaker (M04/M05, A) | Fatiar em 5a: checkpoints/retomada somente de unidades pendentes; 5b: budget reserva, deadlines e cooldown por erro. Depende do M03 e da semântica de parcial. Não aplicar resultado parcial sem aprovação. | Testes provam que lote válido não é repetido com mesma assinatura, pendente é retomado e deadline/budget não declara revisão integral incompleta. |
| 6 | Cache e integridade de configuração (M06, A/B) | Primeiro schema/malformed-cache como miss; depois chave editorial completa e gravação cloud atômica. Depende da versão de regras/prompts definida nos contratos. Invalidar ou isolar cache antigo, sem migração ambígua. | Perfil/regra/schema distintos nunca colidem; corrupção não derruba job; gravação interrompida preserva versão aprovada anterior. |
| 7 | Artefatos atômicos e leitores XML (M07, A) | Writer temporário/validação/rename por formato, em lotes separados de XML principal, abertura e diagnósticos. Uniformizar limites/DTD nos leitores sem rejeitar fixture Premiere válida. | Testes de escrita com falha e conjunto XML malicioso passam; XML de fixture ainda preserva FPS, offsets, áudio, tracks e marcadores. |
| 8 | Erros de filesystem e cancelamento seguro (M11, A; limites C) | Diagnóstico de path/permissão/mídia corrompida, timeout por fase e finalização de processo filho. Limites de tamanho/concorrência aguardam decisão C. | Mock de mídia movida, denied, timeout, disco cheio e cancelamento deixa fila utilizável, cleanup correto e erro acionável. Teste SMB real só com ambiente autorizado. |
| 9 | Política de acesso local (M12, C, depende de aprovação) | Antes do código, decidir modelo de confiança, handshake UXP, paths permitidos, tamanho/quantidade da fila e compatibilidade de cliente. Implementar auth/quota em etapas independentes. | Aprovação explícita do contrato e plano de atualização; UXP antigo não fica bloqueado silenciosamente; testes de negação e reconexão passam. |
| 10 | Observabilidade de fase/privacidade (M15, A) | Registrar duração delta, cache, subprocessos, provider/fallback e erro categorizado; sem transcript, prompt, chaves ou caminhos desnecessários. Deve anteceder otimização de frames/WAV. | Logs têm correlação e duração por fase; testes de scrub; nenhuma chamada/provedor adicional ou conteúdo sensível. |
| 11 | Otimizar decodificação e contexto (M09/M10/M16, A; sequência diferencial) | Primeiro reduzir contexto duplicado por bloco com teste de saída; depois reusar WAV; depois agrupar frames. Um switch/PR por otimização, mantendo modelo, precisão, resolução, timestamps e cobertura. | Benchmark comparável antes/depois e diff de outputs/timecodes sem regressão editorial; ganhos reportados só após medição. Reverter o switch que divergir. |
| 12 | Dependências e atualização reproduzíveis (M14, A) | Lock com hashes e CI Windows/Python; teste de contrato UXP/backend; matriz Premiere/CUDA. Não combinar com mudança de modelo. | Instalação limpa e atualização interrompida/rollback documentados; versão compatível identificável via health/diagnóstico. |
| 13 | Rubrica/corpus FIAP (M17, P3/C) | Equipe editorial autoriza amostras, anonimização, dupla anotação, critérios de erro e tolerâncias. Executar offline; somente depois avaliar modelos/prompts/thresholds. | Aprovação dos responsáveis por dados/editorial e critérios de aceite escritos antes de escolher ganho de velocidade/custo. |
| 14 | Decisões de regras D (fora do caminho crítico) | Rever individualmente limiar de sincronismo, cortes, pausas, takes, cobertura/modelo ou aplicação de lote parcial. Não agrupar com correções técnicas. | Aprovação explícita da equipe FIAP e atualização do documento de regras; caso contrário, conservar comportamento atual. |

## Forma de trabalhar cada entrega

1. Abrir branch/PR só para um lote, registrar arquivos e problema do relatório, sem reformatar módulos não relacionados.
2. Criar/ajustar primeiro a regressão que falha no estado anterior; usar fixtures e mocks locais. Para a fila/XML/performance, adicionar testes de integração apenas no ambiente Windows apropriado.
3. Fixar explicitamente a regra atual que não pode regredir; revisar mudança com diffs de resultados, timecodes, schema e status.
4. Rodar testes específicos, depois suíte backend/UXP relevante; não considerar evidência histórica como validação da versão nova.
5. Fazer release gradual/flag para mudanças de fila, providers, cache, output XML ou handshake; observar métricas sem conteúdo e manter rollback.
6. A equipe editorial aprova qualquer item C/D antes de mudar configuração de produção ou corpus de treinamento/teste.

## Dependências e caminho crítico

M01 precede recuperação/retry segura. M03 precede nova lógica de fallback e checkpoints. M02 deve ser acordado antes de divulgar status parcial no painel; os protocolos de IA e auditoria podem então usar o mesmo campo. M06 fornece assinatura segura para checkpoints/cache. M07 protege o artefato final antes de o fluxo depender de retomada. M15 estabelece baseline antes de M09/M10/M16. M12, limites/quota, retenção e M17 dependem de decisão C; qualquer D permanece bloqueado por aprovação editorial.

## Critérios gerais de rollback

- Nunca apagar jobs, caches antigos ou artefatos válidos como ação de rollback.
- Em mudança de fila: parar concorrência, manter DB em backup e reverter binário/flag; não reclassificar/reprocessar jobs sem revisão.
- Em mudança de modelo/prompt/cache: identificar versão em cada resultado, invalidar somente cache incompatível e manter fallback anterior.
- Em XML: nunca sobrescrever saída anterior com arquivo temporário não validado; manter nome/versão para retorno do editor.
- Em política de API/update: suportar transição do plugin ou retornar à versão anterior de handshake; não abrir backend na rede para destravar instalação.
- Se alteração afeta preservação didática, sincronismo ou decisão de corte, rollback inclui restaurar regra/modelo anterior e suspender promoção até revisão humana.
