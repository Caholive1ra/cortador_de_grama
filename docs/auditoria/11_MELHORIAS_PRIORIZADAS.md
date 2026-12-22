# Etapa 6 — melhorias priorizadas

Data: 2026-12-14. Plano derivado dos relatórios 01–10 e do contexto consolidado. Não houve nova varredura geral, alteração de código, regra editorial, configuração ou credencial. Prioridade expressa risco/ordem; esforço é qualitativo, não prazo estimado. Benefícios são esperados, não ganhos medidos.

## P0 — preservar trabalho e impedir corrupção de estado

### M01 — Propriedade verificável do worker e finalização protegida

- **Problema/evidência:** nova instância pode mudar qualquer job `running` para `interrupted` antes de conferir a lease; a observação histórica viu owner PID vivo. `_finish` atualiza só por job id. Duplicação/conclusão tardia é risco, ainda sem dano operacional reproduzido.
- **Causa:** recuperação executada no construtor antes do ownership; lease sem fencing token/geração no update.
- **Arquivos:** `backend/job_queue.py:27-92,200-281`; regressões em `backend/test_job_queue.py`.
- **Regra relacionada:** não repetir trabalho interrompido automaticamente; retry é explícito. Não mudar esse comportamento sem decisão.
- **Classe:** A — correção técnica, sem alterar a regra de retry.
- **Correção proposta:** adquirir lease/ownership transacional antes de recuperar; associar owner token/geração a claim, progresso e finish; recuperar somente quando ownership antigo for comprovadamente expirado/morto. Fechar/liberar worker no shutdown.
- **Benefício esperado:** evita estado falso, resultado sobrescrito e execução duplicada.
- **Complexidade:** alta.
- **Risco de regressão:** alto; concorrência, PID reutilizado e shutdown variam entre plataformas.
- **Testes necessários:** subprocessos Windows A/B com A executando e B iniciando; crash/PID morto; retry com conclusão tardia; exatamente um resultado/artefato; shutdown e cleanup SQLite.
- **Métrica de sucesso:** em testes concorrentes, nenhum job ativo muda de owner/status por instância não proprietária; cada tentativa só finaliza a própria geração; zero duplicação no conjunto de cenários.
- **Rollback:** feature flag para fencing/recuperação nova; retornar ao worker antigo somente após parar todos os processos, preservar DB e ter migração reversível. Não apagar nem reexecutar jobs automaticamente.

## P1 — confiabilidade e conclusão correta

### M02 — Representar conclusão parcial sem quebrar o status legado

- **Problema/evidência:** auditoria registra `partial_checks`, mas retorna `status=success`; a fila grava `succeeded` quando executor retorna. O teste atual cobre achados parciais, não o estado que o painel exibe.
- **Causa:** status da operação descreve execução do handler, não cobertura das verificações.
- **Arquivos:** `backend/quality_audit.py:80-137`, `backend/main.py:919-985`, `backend/job_queue.py:266-281`, `premiere_plugin/main.js`; testes backend e UXP.
- **Regra relacionada:** não afirmar auditoria integral quando verificação está indisponível; manter todos os achados válidos e revisão humana. Contrato existente de jobs permanece.
- **Classe:** A técnica; significado operacional do campo novo deve ser aprovado como C antes de expor como requisito.
- **Correção proposta:** adicionar metadados aditivos ao resultado: `completion_state=complete|partial`, `unavailable_checks`, motivo e contagens. Manter valores atuais de `status`; UXP exibe “Concluído parcialmente”. `failed`, `cancelled`, `interrupted` permanecem distintos. Tentativa agendada continua `queued` com metadados, não novo status.
- **Benefício esperado:** reduz interpretação equivocada sem migrar o enum legado.
- **Complexidade:** média.
- **Risco de regressão:** médio; consumidores UXP podem depender do shape atual.
- **Testes necessários:** contrato API antigo + campos novos, auditoria com cada verificação indisponível, leitura de jobs históricos e renderização UXP.
- **Métrica de sucesso:** toda saída parcial tem causa legível e é exibida como parcial; clientes antigos ainda aceitam o payload e os status históricos.
- **Rollback:** remover apenas campos/UI aditivos, conservando `checked.partial_checks` e resultados já persistidos.

### M03 — Envelope uniforme de resposta e validação antes do fallback

- **Problema/evidência:** conclusão incompleta é validada de forma desigual entre SDK, REST, Ollama e cloud; mocks aceitaram envelopes com término ausente/incompleto. JSON/schema editorial inválido depois do HTTP 200 pode falhar fora da cadeia de fallback.
- **Causa:** adaptadores diferentes retornam formatos diferentes; parser/editorial validator está fora de parte das tentativas.
- **Arquivos:** `backend/editorial_ai.py`, `backend/learning_agent.py`, `backend/quality_audit.py`; testes de resiliência, provider diagnostics e cloud.
- **Regra relacionada:** corte só é liberado por decisão validada; dúvida permanece para revisão. Nunca enfraquecer validação para aproveitar tokens.
- **Classe:** B — conformidade com salvaguardas existentes.
- **Correção proposta:** normalizar modelo/endpoint, HTTP, finish reason, usage e conteúdo final; executar parsing, schema, índices e validação própria da tarefa dentro da unidade que aciona fallback. Rejeitar truncado/vazio/índice inválido; registrar categoria de falha sem conteúdo bruto.
- **Benefício esperado:** resposta incompleta não é usada silenciosamente e fallback ocorre para falha recuperável.
- **Complexidade:** alta.
- **Risco de regressão:** alto; contratos por provedor e diferenças de significado do término.
- **Testes necessários:** mock por adaptador para HTTP 200 + length/MAX_TOKENS, finish ausente, recusa, vazio, JSON truncado, índice inválido, schema válido e falha editorial; confirmar que rejeição não aplica cortes.
- **Métrica de sucesso:** zero caso inválido marcado como decisão aceita na matriz de contrato; tentativas e razão de rejeição observáveis sem transcript/key.
- **Rollback:** feature flag por adapter/task; reverter para parser anterior sem mudar salvaguardas ou transformar respostas incompletas em válidas.

### M04 — Checkpoints de lotes válidos e orçamento com reserva

- **Problema/evidência:** falha tardia de lote pode descartar decisões anteriores válidas; tentativas consomem orçamento e podem bloquear modelos seguintes/aprovação. Logs e mocks confirmam esses mecanismos; dano editorial real não foi demonstrado.
- **Causa:** resultado agregado só é retornado no fim; budget conta chamadas mas não reserva tempo/chamadas para fallback.
- **Arquivos:** `backend/editorial_ai.py:178-198,474-525,695-741,963`; `backend/quality_audit.py`; testes mock da etapa 2.
- **Regra relacionada:** revisão parcial não pode ser anunciada como integral; não aplicar política nova de aceitar lotes/cortes parciais.
- **Classe:** A para persistir checkpoints e distinguir orçamento; aplicar decisões de lotes incompletos exige C/D aprovação editorial.
- **Correção proposta:** guardar lotes completos com assinatura de entrada/perfil/schema/prompt; ao falhar, enviar ao fallback somente itens pendentes. Planejar deadline e orçamento por job com reserva para fallback/aprovação; preservar a decisão atual de não aplicar resultado parcial até aprovação.
- **Benefício esperado:** reduz recomputação/tokens desperdiçados e mantém explícita a cobertura da revisão.
- **Complexidade:** alta.
- **Risco de regressão:** alto se assinatura ou restauração de lote for incorreta.
- **Testes necessários:** lote N falha depois de N-1 válido; reinício; perfil/schema alterado invalida checkpoint; orçamento esgotado antes/depois de reserva; prova de que parcial não autoriza corte.
- **Métrica de sucesso:** lotes concluídos não são chamados novamente em retry compatível; contagens de revisados/pendentes fecham e nenhum parcial aparece como completo.
- **Rollback:** desabilitar retomada e descartar checkpoints incompatíveis; manter resultados originais e fallback integral anterior.

### M05 — Circuit breaker, deadlines e motivo operacional por provedor

- **Problema/evidência:** cooldown de 503 existe, mas não é aplicado uniformemente; health sinaliza configuração, não disponibilidade. Há histórico de 503, 429, timeout, 410 e Ollama recusado; conectividade presente não foi testada nesta etapa.
- **Causa:** estado de indisponibilidade é consultado em alguns adaptadores e não cobre todos fluxos.
- **Arquivos:** `backend/editorial_ai.py`, endpoints de diagnóstico em `backend/main.py`, testes `backend/test_ai_resilience.py` e `backend/test_provider_diagnostics.py`.
- **Regra relacionada:** fallback continua sujeito às regras de perfil/aprovação; não trocar modelo só por velocidade.
- **Classe:** A.
- **Correção proposta:** separar cooldown por provedor/modelo/endpoint e classe: 429 com política de quota/Retry-After; 503/timeout transitório; 410 endpoint aposentado; 401/403 configuração. Aplicar deadline total do job, retries limitados e status requested versus executed. Sondas opt-in, pequenas, com orçamento isolado.
- **Benefício esperado:** evita repetir falha conhecida e torna indisponibilidade distinguível de resposta editorial rejeitada.
- **Complexidade:** média-alta.
- **Risco de regressão:** médio; cooldown longo pode ocultar recuperação do provedor.
- **Testes necessários:** relógio congelado, Retry-After, classes HTTP, falha de chave, circuito aberto/half-open e sonda não executada/sem rede.
- **Métrica de sucesso:** mocks demonstram que erro fatal não é repetido, erro transitório respeita deadline e cada tentativa apresenta motivo/modelo corretos.
- **Rollback:** flag por provider; manter deadlines e logging mesmo que a seleção volte à política anterior.

### M06 — Integridade de cache e separação de perfis editoriais

- **Problema/evidência:** cache de transcrição com raiz JSON-lista causa AttributeError; assinatura do cache editorial não inclui project_type e versão/conteúdo das regras. Cache cloud é escrito diretamente em JSON e pode ser lido durante atualização.
- **Causa:** validação de schema insuficiente e chave incompleta; gravação cloud sem substituição atômica.
- **Arquivos:** `backend/transcription_cache.py:32-54`, `backend/editorial_cache.py:15-69`, chave em `backend/main.py:515`, `backend/cloud_learning.py:145-160`.
- **Regra relacionada:** não misturar perfis (videoaula/videocast/MBA) nem versão de regra; cache inválido não pode derrubar o trabalho.
- **Classe:** B para chave editorial seguir os perfis/regras existentes; A para recuperação de cache malformado e gravação atômica.
- **Correção proposta:** validar raiz e schema de cada segmento; cache corrompido vira miss e regeneração segura; incluir tipo de projeto, versão/hash de regras, prompt/schema e configurações relevantes na assinatura. Gravar cache cloud em temporário e substituir atomicamente.
- **Benefício esperado:** impede uso cruzado de decisão e reduz falha por cache incompleto.
- **Complexidade:** média.
- **Risco de regressão:** médio; nova chave diminui hits antigos, mas resultado deve ser recalculado e não migrado cegamente.
- **Testes necessários:** JSON inválido/raiz/tipos/campos; perfil/regras diferentes produzem chaves diferentes; interrupção e duas gravações cloud concorrentes; conservar configuração aprovada anterior.
- **Métrica de sucesso:** cache fora do schema nunca lança exceção; configurações editoriais distintas nunca compartilham decisão; cache cloud sempre parseia antes/depois de interrupção simulada.
- **Rollback:** manter diretório legado read-only; voltar a versão anterior de chave somente para leitura com validação de perfil, sem aplicar entradas ambíguas.

### M07 — Gravação atômica e validação de artefatos de edição

- **Problema/evidência:** XML/diagnósticos/briefings são escritos diretamente no caminho final; falha de disco ou interrupção pode deixar saída parcial. Não foi reproduzido.
- **Causa:** abertura/truncamento do destino precede conclusão; não há round-trip final uniforme.
- **Arquivos:** `backend/xml_generator.py:178-183,231-233`, `backend/main.py:607,734,864,959`, `backend/motion_briefing.py:50`.
- **Regra relacionada:** XML deve preservar trilhas, offsets, FPS, áudio, markers e sincronismo; exclusão/aplicação final continua ação explícita do editor.
- **Classe:** A.
- **Correção proposta:** escrever temporário único no mesmo volume; flush/close; parse e validar estrutura/intervalos/caminhos; renomear atomicamente apenas após sucesso. Aplicar limites de tamanho/tempo a todos leitores XML; manter compatibilidade com DOCTYPE simples Premiere onde necessário.
- **Benefício esperado:** reduz risco de artefato truncado e de consumo descontrolado por XML grande.
- **Complexidade:** média-alta.
- **Risco de regressão:** médio-alto em diferenças Windows, arquivos abertos pelo Premiere e formato XML compatível.
- **Testes necessários:** falha antes/durante write/flush/rename; destino anterior preservado; XML malformado, DTD externo, aninhamento/tamanho; parse independente e smoke real do Premiere com relink/undo.
- **Métrica de sucesso:** nenhuma falha de escrita deixa destino final novo inválido; XML gerado passa parse/validação; Premiere smoke documenta versão e resultado.
- **Rollback:** conservar o artefato anterior; flag para gravador anterior apenas se gerar estrutura equivalente e validação reportar regressão.

### M08 — Corrigir classificação de papel na abertura

- **Problema/evidência:** comparação de speaker usa string de codificação diferente e, acima do limite de candidatos, pode priorizar host/perguntas; fallback marca todos os speakers como convidado. Reproduzido no relatório da etapa 3.
- **Causa:** normalização/identificador divergente; metadado constante no fallback.
- **Arquivos:** `backend/opening_highlights.py:25,143,151,162`; `backend/test_opening_highlights.py`.
- **Regra relacionada:** abertura deve priorizar falas memoráveis do convidado e preservar diversidade de voz/cronologia, conforme prompts e critérios existentes.
- **Classe:** B — corrigir implementação para cumprir regra explícita, sem redefinir seleção.
- **Correção proposta:** usar enum/identificador normalizado para papel; manter speaker verdadeiro em todos os caminhos. Preservar limites e validadores existentes.
- **Benefício esperado:** corrige viés de seleção já demonstrado no cenário de muitos candidatos e diagnóstico de speaker incorreto.
- **Complexidade:** baixa-média.
- **Risco de regressão:** médio em ordem de candidatos e saídas esperadas antigas.
- **Testes necessários:** 61+ candidatos de ambas as vozes, host-only, convidado-only, ordem temporal e fallback misto; snapshot dos limites atuais.
- **Métrica de sucesso:** casos do conjunto de regressão respeitam papel/diversidade existentes e metadados identificam a voz da fonte; não alterar duração/limites de takes.
- **Rollback:** reverter apenas ranking/metadado sob uma versão controlada; reter os casos de teste e logs da comparação.

### M09 — Lettering resiliente por bloco e contexto econômico sem perda de cobertura

- **Problema/evidência:** uma falha em bloco posterior descarta sugestões contextuais já obtidas e refaz cobertura local; mapa/contexto acumulados são reenviados por bloco, aumentando tokens/chamadas. Mecanismo confirmado, volume real e perda em produção não medidos.
- **Causa:** exceção cobre fluxo agregado e cada prompt transporta contexto repetido.
- **Arquivos:** `backend/lettering_ai.py:18-65`, `backend/lettering_context.py:197-250`; testes de lettering.
- **Regra relacionada:** sugestões devem ser textualmente ancoradas (até 4 palavras/60 caracteres, siglas com evidência); não inventar conceito nem remover negação.
- **Classe:** A — eficiência/robustez mantendo as mesmas sugestões e critérios.
- **Correção proposta:** checkpoints por bloco, estado explícito partial e retry apenas do bloco falho; compartilhar contexto imutável por referência/seleção mínima e evitar reenviar mapa completo se a tarefa não exigir. Preservar verificações de evidência.
- **Benefício esperado:** evita perda de resultado útil e diminui contexto/token redundante sem reduzir cobertura ou qualidade.
- **Complexidade:** média.
- **Risco de regressão:** médio; contexto reduzido pode mudar qualidade mesmo que schema passe.
- **Testes necessários:** falha somente no último bloco, prova de retenção dos anteriores, comparação de prompts/tokens com fixture; siglas, evidência literal, transcrição longa e regressão humana antes de reduzir contexto.
- **Métrica de sucesso:** mesmos resultados válidos nos casos congelados; blocos prévios não são reconsultados; registrar tokens/calls e duração sem alegar ganho antes do benchmark.
- **Rollback:** flag para montagem de contexto antiga; resultados em cache sempre separados pela versão do prompt.

### M10 — Reutilizar extrações e agrupar frames por passagem, com equivalência

- **Problema/evidência:** áudio pode ser extraído novamente entre sync, transcrição e auditoria; visual executa dois FFmpeg por corte e outra varredura integral. Fixture curta registrou 8 processos de frames em 4 cortes e 0,380 s, insuficiente para extrapolar. Mediana de logs históricos de auditoria foi 279 s em materiais heterogêneos, não benchmark controlado.
- **Causa:** fases não compartilham temporários e cada ponto visual decodifica isoladamente.
- **Arquivos:** `backend/main.py:440-579,932-939`, `backend/quality_audit.py:407-525`, `backend/media_utils.py`; testes de auditoria/sync.
- **Regra relacionada:** preservar timestamps, sample rate, tolerância de sync, frequência e critérios atuais de imagem/áudio; não reduzir modelo, precisão ou verificações.
- **Classe:** A.
- **Correção proposta:** primeiro instrumentar fase/subprocesso/cache/cold-load; depois reutilizar WAV dentro do mesmo job onde os parâmetros são idênticos e agrupar extração de frames em menor número de processos mantendo os mesmos instantes/filtros.
- **Benefício esperado:** menos decodificações, criação de processos e I/O temporário nos caminhos redundantes.
- **Complexidade:** alta para equivalência visual; média para reuso de WAV.
- **Risco de regressão:** alto em offset, canal/sample rate, quadro-chave long-GOP e timecode.
- **Testes necessários:** benchmark local representativo autorizado; execução diferencial com frames/achados/timecodes idênticos; cache hit/miss; codecs/offsets; erro e cleanup.
- **Métrica de sucesso:** redução comprovada de duração/processos/I/O em amostra comparável, com nenhum delta nos outputs/timestamps; sem alvo numérico antes da baseline.
- **Rollback:** flags separadas para reuso WAV e extração agrupada; voltar ao caminho antigo se equivalência ou qualidade divergir.

### M11 — Limites de entrada, erro acionável e cancelamento por fase

- **Problema/evidência:** caminho de arquivo pode mudar após enqueue; share indisponível pode travar I/O; FFmpeg tem timeout padrão de 3600 s e fila serial. Cancelamento não interrompe imediatamente análise FFmpeg/IA em andamento. SMB/disco cheio/permissão não foram testados.
- **Causa:** validação acontece durante execução; timeout genérico amplo; cancelamento só em checkpoints externos.
- **Arquivos:** requests/rotas em `backend/main.py`; `backend/media_utils.py:14-28`; `backend/quality_audit.py`; `backend/job_queue.py:289-321`.
- **Regra relacionada:** cancelar em fronteira segura sem descartar silenciosamente resultado completo; sincronismo permanece obrigatório conforme perfil atual.
- **Classe:** A para diagnóstico, deadlines/cancelamento seguro; C para qualquer quota nova de tamanho/concorrência.
- **Correção proposta:** validar existência/permissão antes de enqueue e novamente antes do uso; timeout por fase configurável e feedback de origem; propagar cancellation a processos filhos entre fases; limitar enqueues após definição e aprovação de política.
- **Benefício esperado:** falha mais rápida e específica; fila volta a atender outros trabalhos mais cedo; limpeza de temporários previsível.
- **Complexidade:** média-alta.
- **Risco de regressão:** médio-alto se timeout encerrar análise válida ou interromper gravação.
- **Testes necessários:** arquivo removido, denied, corrompido, disco cheio e timeout por mocks; FFmpeg child cleanup; cancelamento em cada fase; confirmar não perder artefato completo.
- **Métrica de sucesso:** erros categorizados sem traceback sensível, processos filhos encerrados e próximo job executa após cancelamento/falha; medir duração até cancelamento.
- **Rollback:** por fase configurar timeout amplo anterior e desligar cancelamento cooperativo sem remover checkpoints de segurança.

### M12 — Defender API local e formalizar limites de acesso/uso

- **Problema/evidência:** backend loopback não autentica rotas; CORS não autentica processos locais; create_job declara sem limite prático; payload de caminhos pode apontar arquivo local. Sem endpoint de upload observado.
- **Causa:** fronteira de confiança é “desktop local” e não há token/sessão nem política de consumo.
- **Arquivos:** `backend/main.py:92-98,1048-1090,1229`; `premiere_plugin/main.js`, `premiere_plugin/manifest.json`.
- **Regra relacionada:** não há regra de autenticação ou quota existente a corrigir. A autorização de clientes locais e limites são política operacional nova.
- **Classe:** C — proposta de política de acesso/uso; aprovar compatibilidade do handshake UXP antes de implementar.
- **Correção proposta:** escolher sessão local de curta duração/IPC; validar origem/Host; proteger leitura de resultados; tamanho/quantidade de jobs configuráveis; não permitir expor desktop backend em interface externa. Não restringir pastas sem decisão sobre UX de rede e mídia.
- **Benefício esperado:** reduz acesso casual de software/página local e negação de serviço por fila ilimitada.
- **Complexidade:** média-alta.
- **Risco de regressão:** alto para instalação, reconexão do Premiere e clientes legados; implementação requer plano de distribuição de credencial.
- **Testes necessários:** matriz de endpoints sem token/token inválido/origem UXP, versão nova e antiga, fila cheia, path permitido e rejeição, sem vazamento de secrets.
- **Métrica de sucesso:** clientes não autorizados não leem/alteram job; UXP suporta conexão em reinício; limites retornam erro recuperável sem perder jobs já enfileirados.
- **Rollback:** feature flag/versão compatível de handshake; não abrir auth parcialmente que bloqueie o painel nem desabilitar limites sem auditoria.

### M13 — Fechar testes de integração XML/Premiere e sincronismo exposto

- **Problema/evidência:** XML passa testes estruturais, mas sem import/relink/undo real; sync pode aceitar duas janelas coerentes entre cinco e avisa, sem validação de drift não observado. Sem medir precisão em mídia rotulada.
- **Causa:** suíte de unidade não cobre host Premiere nem intervalo não amostrado.
- **Arquivos:** `backend/xml_generator.py`, `backend/audio_sync.py`, `premiere_plugin/main.js`; testes XML/sync e CJS UXP.
- **Regra relacionada:** XML não destrutivo e sincronismo confiável; manter limiares atuais.
- **Classe:** A para visibilidade/testes; mudar quantidade mínima de janelas é D e fica fora sem aprovação.
- **Correção proposta:** teste diferencial de estrutura/timecodes, smoke test Premiere versionado, relink/markers/undo; apresentar alerta de sync parcial de forma visível no painel; só propor mudar aceitação depois de avaliação.
- **Benefício esperado:** cobre falhas de host/UX que teste sintético não demonstra e deixa incerteza de sync visível.
- **Complexidade:** média (A); alta se automatizar integração com Premiere.
- **Risco de regressão:** baixo para alerta; alto para qualquer alteração de critério.
- **Testes necessários:** fixture e Premiere mínimo/corrente, fontes com FPS misto, relink, áudio master, offsets, undo; sync em início/meio/fim e drift controlado.
- **Métrica de sucesso:** smoke documentado por versão sem falha de import/relink/undo; alertas de amostra parcial chegam à UI. Não exigir novo threshold antes da aprovação editorial.
- **Rollback:** ocultar campo/alerta novo se quebrar cliente antigo; limiar de sync nunca muda por rollback técnico.

### M14 — Versionamento reproduzível de dependências e atualização

- **Problema/evidência:** requirements fixa dependências diretas, mas não foi encontrado lockfile de Python nem matriz Windows/Python/Premiere; atualização parcial e drift não foram testados.
- **Causa:** transitive resolution pode variar apesar das versões diretas fixadas; contrato UXP/backend não é validado em toda matriz.
- **Arquivos:** `backend/requirements.txt`, `backend/requirements-cloud.txt`, `premiere_plugin/manifest.json`, fluxo de setup/CI.
- **Regra relacionada:** preservar compatibilidade de Premiere e executar processamento com ambiente local suportado.
- **Classe:** A.
- **Correção proposta:** lock com hashes, instalação limpa em CI Windows, matriz de Python/Premiere/CUDA e teste contract entre plugin/backend; atualizar pacote em entrega pequena com versão/health diagnostics.
- **Benefício esperado:** reduz diferenças entre computadores e regressões de instalação.
- **Complexidade:** média.
- **Risco de regressão:** médio por lock de CUDA/PyAV e diferenças entre desktop/cloud.
- **Testes necessários:** instalação limpa/repetível, updater interrompido, backend reiniciado, plugin mínimo e corrente, CUDA ausente/presente.
- **Métrica de sucesso:** mesma resolução de dependências em runner limpo e contrato API passando em cada matriz suportada.
- **Rollback:** reter lock e pacote anteriores; reinstalação do último conjunto conhecido, sem atualizar esquema persistente automaticamente.

## P2 — reduzir manutenção e custo com dados

### M15 — Instrumentação de desempenho sem conteúdo de mídia

- **Problema/evidência:** performance report mistura tempos cumulativos e não separa carga Whisper, I/O, subprocessos, cache, latência de rede e VRAM de pico.
- **Causa:** timestamps de fase são acumulados; auditoria e logs históricos heterogêneos.
- **Arquivos:** `backend/main.py`, `backend/transcriber.py`, `backend/quality_audit.py`, `backend/editorial_ai.py`.
- **Regra relacionada:** instrumentar sem armazenar conteúdo, transcript, prompt ou credencial.
- **Classe:** A.
- **Correção proposta:** IDs correlacionáveis de job/fase/tentativa; durações delta, runtime real, cache hits, tokens/término e categoria de erro; redigir dados sensíveis; percentis somente de amostras comparáveis.
- **Benefício esperado:** prioriza gargalos reais antes de investir em otimização.
- **Complexidade:** média.
- **Risco de regressão:** baixo se telemetria mínima e opt-in.
- **Testes necessários:** campos presentes em sucesso/fallback/falha, scrub de segredos/transcript, overhead com mocks.
- **Métrica de sucesso:** painel/log distingue duração por fase, cold load, espera provider, uso de cache e causa de fallback sem conteúdo sensível.
- **Rollback:** desligar emissor de métricas; não alterar caminho de processamento.

### M16 — Reduzir tokens por desenho, não por qualidade

- **Problema/evidência:** falhas de lote tardio descartam trabalho/tokens; orçamento não é global; lettering repete contexto; modelos podem consumir reasoning/output sem conclusão aproveitável. Tokens reais históricos existem, mas não isolam qualidade ou cobrança.
- **Causa:** prompts/limites sem perfil uniforme e decisões sem checkpoint/reserva de saída.
- **Arquivos:** `backend/editorial_ai.py`, `backend/lettering_context.py`, `backend/lettering_ai.py`, `backend/learning_agent.py`.
- **Regra relacionada:** preservar explicações, exemplos, negação, repetições didáticas, precisão/word timestamps e aprovação remota existente.
- **Classe:** A para evitar retransmitir contexto e repetir lotes compatíveis; C para metas de custo/job; qualquer corte de cobertura/modelo é D e não recomendado sem aprovação.
- **Correção proposta:** retomar apenas unidades pendentes; cache por perfil/regra/schema; separar reasoning de resposta final; perfis de limite por tarefa/modelo documentados; orçamento de tempo/tokens com reserva; comparar resultado com fixture humana antes de reduzir contexto. Não elevar output cap ou trocar modelo sem avaliação.
- **Benefício esperado:** menos chamadas/tokens desperdiçados em retries e contexto duplicado, mantendo cobertura.
- **Complexidade:** média-alta.
- **Risco de regressão:** alto se prompt perder contexto pedagógico ou se modelo alternativo tiver qualidade diferente.
- **Testes necessários:** contagem mock de tokens/calls, qualidade editorial cega em corpus revisado, igualdade de cobertura/checkpoints, teste de custo por job sem chamada paga.
- **Métrica de sucesso:** comparar tokens por tarefa concluída e revisão humana/recall de casos didáticos contra baseline; aceitar redução somente se critérios atuais não regredirem.
- **Rollback:** chavear versão de prompt/orquestração; invalidar cache da versão nova e voltar sem apagar decisões manuais.

## P3 — novas regras e evolução editorial

### M17 — Definir protocolo de qualidade FIAP e critérios de aceitação

- **Problema/evidência:** testes unitários representam exemplos construídos, mas precisão editorial em aulas reais não foi demonstrada. Falsos cortes/omissões, pausas, repetição pedagógica, continuidade, lettering e relevância de auditoria dependem de decisão humana.
- **Causa:** não há corpus anotado nem metas aprovadas para medir trade-offs de qualidade.
- **Arquivos:** novo conjunto de fixtures/dataset e testes; relatórios 02, 05 e 06.
- **Regra relacionada:** conteúdos FIAP devem preservar explicações, exemplos e repetições úteis; cortes duvidosos vão à revisão humana.
- **Classe:** C — nova metodologia/limiares precisam decisão de equipe editorial.
- **Correção proposta:** aprovar corpus desidentificado e rubrica de avaliação por modalidade; medir falsos cortes, conteúdo útil removido, timestamps, sync, falsos positivos de retake/pausa, utilidade de lettering e alertas. Nada passa automaticamente a regra de produção apenas por score do benchmark.
- **Benefício esperado:** base mensurável para selecionar modelo/otimização sem sacrificar qualidade.
- **Complexidade:** alta e contínua, depende de editores/corpus autorizado.
- **Risco de regressão:** alto se métricas substituírem julgamento ou houver viés no corpus.
- **Testes necessários:** anotação dupla, resolução de desacordo, teste fora da amostra e regressão de casos críticos; proteger mídia identificável.
- **Métrica de sucesso:** acordo editorial e métricas definidos pela equipe antes de adoção; cada alteração de modelo/prompt relata deltas e casos de regressão sem inventar percentuais.
- **Rollback:** benchmark não bloqueia versão por padrão; se regressão humana for detectada, voltar ao modelo/prompt e regra previamente aprovados.

## Regras propostas e alterações sujeitas a aprovação

- **C — propostas novas:** (1) semântica explícita de completude complete/partial no resultado; (2) política de autenticação local, quota/tamanho máximo de fila e acesso a paths; (3) prazo de retenção/apagamento de logs e diagnósticos; (4) budget operacional máximo por job, incluindo eventual política de custo; (5) protocolo/corpus e metas de qualidade editorial. Requerem definição do responsável; não foram implementadas.
- **D — mudança de regra existente:** alterar limiar de sincronismo atualmente aceito; reduzir/incrementar cobertura de IA, VAD, precisão/modelo Whisper; mudar mínimo de duração de corte (2,5 s), pausa (1 s), margem de fala (0,5 s), número/duração de takes, permitir aplicar lote parcial ou deixar seleção eliminar conteúdo hoje protegido. Não fazer sem aprovação editorial explícita.
- **A/B:** correções técnicas e conformidade com regra existente detalhadas em M01–M16; não autorizam relaxar os critérios acima.
