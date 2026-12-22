# Etapa 4 — fila, cache e GPU

Data: 2026-12-14. Análise incremental; problemas de arquitetura previamente registrados foram conferidos onde necessários e não repetidos em profundidade. Nenhum código funcional ou regra foi alterado.

## Fila, worker e recuperação

### Evidência confirmada: recuperação antes da posse do worker

`PriorityJobQueue.__init__` chama `_initialize_database()` (`backend/job_queue.py:27-35`). Durante inicialização, a transação altera **todos** os `status='running'` para `interrupted` (`:84-92`). A lease do worker só é solicitada depois, em `start()` (`:200-209`) e validada em `_acquire_worker_lease()` (`:211-245`). Portanto, uma segunda instância pode reescrever o estado da primeira antes de saber se outro processo é proprietário. Esse é o mesmo cenário observado no probe registrado na etapa 1: owner PID ainda vivo, job mudou de `running` para `interrupted`. A execução anômala é confirmada; impacto ao operador/execução em instalação real segue sem reprodução controlada.

Os testes atuais não fecham essa combinação: `test_interrompida_nao_volta_a_fila_sem_confirmacao` força o status `running` e cria outra fila, mas não mantém worker ativo; `test_segundo_processo_nao_adquire_worker_da_mesma_fila` testa `_acquire_worker_lease` diretamente, sem instanciar segunda fila. Nesta etapa ambos foram executados e passaram (2 passed); isso confirma os ramos isolados e revela a lacuna de interação, não a ausência do defeito.

**Risco:** alta prioridade de confiabilidade — UI pode declarar uma tarefa ativa como interrompida e oferecer retry enquanto execução original continua. A tarefa antiga pode concluir depois e sobrescrever estado/resultado, ou o operador pode criar trabalho duplicado. Essa concorrência de conclusão ainda é hipótese, pois depende da sequência operacional.

**Recomendação:** efetuar recuperação apenas após adquirir ownership transacional exclusivo e confirmar que lease antiga expirou e processo não está ativo; `UPDATE` condicional incluindo proprietário/geração do job. Adicionar heartbeat com owner token e timestamp/identidade do processo; verificar criação do PID para evitar PID reutilizado. Não assumir tarefa interrompida automaticamente retomável: retry deve continuar explícito enquanto não houver idempotência e checkpoint.

### Reinício, retry, idempotência e cancelamento

- Inicialização marca `running` como interrompido e **não** reexecuta automaticamente; retry humano muda status a queued e limpa resultado/erro (`job_queue.py:84-92,171-183`). `attempts` incrementa na reivindicação; progresso anterior não é limpo explicitamente no retry. Isso evita duplicar efeitos silenciosamente, mas reinício deixa trabalho para ação manual.
- Não há chave idempotente na criação `POST /jobs` (`main.py:1048-1062`): reenvio do mesmo payload cria outro UUID/job e executa novamente. Outputs recebem identificadores aleatórios; cache pode evitar transcrição/revisão, mas não garante evitar todo efeito/arquivo duplicado.
- Cancelar queued é imediato; running recebe `cancel_requested`. Worker consulta nos checkpoints; a função de auditoria verifica cancelamento antes da auditoria longa, mas não injeta callback dentro das etapas FFmpeg/áudio/visual/IA (`job_queue.py:144-169,289-313`; `main.py:919-963`). Assim um pedido durante a auditoria pode aguardar até o fim do trabalho pesado, que pode então ser descartado como cancelado. É desperdício confirmado pelo desenho; tempo efetivo até parar não foi medido.
- `progress.updated_at` é atualizado ao publicar checkpoints, não por heartbeat (`job_queue.py:163-169`). Etapas remotas/Whisper/FFmpeg longas podem deixar painel sem atualização sem significar worker travado. A lease guarda PID/`acquired_at`, mas não tem heartbeat; recuperação depende de `os.kill(pid, 0)` (`:211-245`). PID reutilizado e encerramento ordenado não foram testados.
- Não há método visível de `stop`/`join`/liberação de lease para o thread worker em `job_queue.py`; thread é daemon e aguarda em ciclos de 1 s (`:289-295`). Shutdown limpo não tem teste de ciclo de vida.
- SQLite usa conexão com `timeout=30` e contexto `with self._connect()` (`:41-45` e demais métodos), mas contexto da conexão faz commit/rollback; não é fechamento explícito via `close()`. Isso, conexões mantidas por variáveis/threads de teste, WAL/journal e limpeza concorrente são causas plausíveis do antigo `WinError 32`, mas **causa raiz continua não confirmada**. A limpeza bloqueada do temporário registrada na etapa 1 não foi repetida nesta etapa para evitar novo artefato/lock órfão.
- Não há evidência de `PRAGMA journal_mode=WAL`; permanece comportamento SQLite padrão. Alterar journal, timeout ou conexão compartilhada sem teste de concorrência Windows pode introduzir outra forma de bloqueio.

### Regressões mínimas recomendadas

1. Processo A adquire lease e bloqueia executor; processo B instancia API na mesma DB; verificar que status não muda e B não começa outro worker.
2. Encerramento/crash de A, PID morto versus PID reutilizado; somente owner morto/lease expirada pode recuperar, uma vez, com transação concorrente.
3. `running` finalizado por A após qualquer mudança de geração deve ser condicional e não sobrescrever estado reatribuído.
4. Retry limpa/recria progresso e outputs sem colidir; POST repetido com/sem idempotency key precisa política explicitada antes de mudar comportamento.
5. Cancelar durante transcrição, chamada remota e FFmpeg: registrar tempo até parada e garantir arquivos temporários liberados; não interromper silenciosamente validação editorial já concluída.
6. Fixture Windows com thread encerrado, conexões explicitamente fechadas e temporário removível; investigar `WinError 32` isolando variável por vez sem remover arquivos fora do diretório temporário.

## Cache e reprocessamento

- Cache de transcrição contém 138 JSON (~10,3 MiB) no snapshot atual. TTL de 30 dias e chave de versão/caminho/tamanho/mtime/duração/start/modelo/device, conforme `transcription_cache.py:10-29`; não foi possível calcular hit rate dos jobs dos logs com precisão.
- **Ineficiência confirmada:** corte e auditoria extraem WAV antes de consultar cache (`main.py:440-502`, `932-939`). Em auditoria com cache hit, o WAV extraído não alimenta modelo e é descartado; cache economiza inferência, mas não o decode de áudio usado para gerar WAV. Benchmark sintético: extração 0,033 s para 4 s, sem extrapolar para mídia real.
- Decupagem completa pode precisar do WAV ainda que transcrição venha do cache: sincronismo e revisão de áudio continuam dependendo do sinal. A otimização deve ser condicional, não pular análise áudio para garantir velocidade.
- Cache editorial e chave incompleta por perfil/configuração foram documentados na etapa 1; não reabri. Na etapa 4, conta como tradeoff de desempenho versus correção: um hit mais agressivo não deve atravessar perfis/regras.
- Fallback de transcrição após falha GPU repete o arquivo inteiro. Não há checkpoint parcial de Whisper; desenho reduz complexidade e preserva resultado, mas pode duplicar tempo. Manter até haver mecanismo confiável de retomada por trechos sem sobreposição/perda de timestamps.
- Lettering/auditoria usam caches e fallbacks descritos nas etapas 2/3; sem chamadas externas nesta etapa. Não confundir cache hit local sintético com redução de rede demonstrada.

## GPU/CUDA e fallback

### Estado atual testado

- RTX 3060 12 GB visível via `nvidia-smi`; `ctranslate2 4.8.2` informa uma GPU CUDA e `float16` suportado.
- DLLs da venv (`cublas64_12.dll`, `cudnn64_9.dll`, `cudart64_12.dll`) foram encontradas e carregadas no processo de teste.
- Chamada offline Faster-Whisper `base`, WAV senoidal sintético de 8 s, em processo novo (carga fria + transcrição): **0,856 s**, runtime final `('cuda','float16')`; sem saída linguística (0 segmentos), de modo que só comprova inicialização/kernel e não reconhecimento.
- Logs recentes disponíveis: 39 inícios CUDA e 5 CPU; a única falha `cublas64_12.dll` no `backend.log` é de 2026-11-26, com 26 mensagens antigas no log rotacionado. Há sucessos CUDA posteriores, inclusive até 2026-12-11.

### Caminho e pontos de risco

- `transcriber.py:22-61` registra diretórios de CUDA Runtime, cuBLAS e cuDNN da venv antes de importar CTranslate2 e mantém os handles; evita depender de cópia em System32.
- `WHISPER_DEVICE=auto` escolhe CUDA/float16 se tipo compatível aparece, com CPU/int8 como fallback de inicialização (`:69-121`). Com `WHISPER_DEVICE=cuda`, `_opcoes_de_runtime()` devolve somente CUDA; falha durante criação do modelo pode impedir a alternativa CPU, embora fallback de inferência esteja implementado. Esse comportamento de configuração forçada merece teste, não foi usado pelo ambiente atual (`auto`).
- Se a inicialização CUDA passa mas inferência levanta `RuntimeError` contendo `cublas/cudnn/cuda/cudart`, refaz transcrição toda em CPU int8 e mantém o modelo CPU global (`:129-186`). Exceções de tipo diferente ou erros CUDA sem essas strings não entram nesse fallback. Não há telemetria agregada de tempo perdido/quantidade por tipo de erro além dos logs.
- Modelo é global por processo, então não inicializa a cada job; reinício do backend paga cold load novamente. Inicialização é logada, mas duração de carregar pesos não é claramente separada da inferência nos campos de desempenho.
- GPU está compartilhada com Premiere e aplicações do desktop. Snapshot isolado não mede pico de VRAM do processo e não justifica concorrência maior. Fila serial dos jobs é proteção útil; não aumentar workers antes de medir simultaneamente decode, CTranslate2, Premiere e RAM.

**Recomendação:** manter base/precisão atual e word timestamps; registrar por job versão/model/device/compute type, carga fria, duração de inferência, tempo de fallback, peak VRAM se disponível e erro categorizado. Validar DLL/device no health diagnostic sem carregar um áudio do cliente. Teste de smoke de reconhecimento com fixture local e texto de referência aprovado pode acompanhar versão, mas não foi criado/executado aqui.

## Impacto e risco de otimizações

| Prioridade | Proposta | Impacto esperado (qualitativo) | Risco / condição |
|---|---|---|---|
| P0 — confiabilidade | Recuperar `running` somente sob posse/lease verificada; proteger conclusões com owner token. | Evita estado falso e retry concorrente, reduz reprocessamento e custo. | Alto impacto; mudança em ciclo de vida requer testes em processos Windows e recuperação/crash.
| P1 — alta | Agrupar extração de frames de cortes e/ou integrar passagem visual numa decodificação comum. | Remove até um processo por corte no mínimo; potencialmente evita segunda decodificação completa. | Médio-alto: prova de frames/timecodes/achados idênticos obrigatória.
| P1 — alta | Reusar áudio temporário entre sincronismo e direção; evitar WAV de auditoria quando cache hit realmente dispensa transcrição. | Reduz decode e escrita temporária em pipelines apropriados. | Médio: requer mapear onde áudio continua necessário; não fazer skip de sync/revisão.
| P1 — alta | Medir fase local e latência externa separadamente; métrica por duração/resolução/cortes/tokens/cache. | Permite atacar causa dominante e evita otimização especulativa. | Baixo risco se não registrar conteúdo/transcrição ou credenciais.
| P2 — média | Backoff do polling e lista de jobs em consulta agregada; atualizar somente quando status/progresso muda. | Reduz conexões, leituras N+1 e ruído local em jobs longos. | Baixo-médio; preservar responsividade de cancelamento.
| P2 — média | Streaming/vectorização para clipping e janelas de volume, com mesmos parâmetros e igualdade diferencial. | Menor pico RAM e overhead Python em renders longos. | Médio: arredondamento/saturação devem retornar mesmos timecodes.
| P3 — não comprovada como gargalo | Otimizar XML/threads GPU/CPU ou paralelizar fontes. | Não há evidência suficiente; XML sintético foi 0,010 s/200 segmentos e worker serial previne competição. | Alto risco para ganhos incertos; medir antes.

## Testes e medições desta etapa

- `pytest backend/test_job_queue.py -k "interrompida_nao_volta or segundo_processo_nao_adquire_worker"`: **2 passed, 6 deselected**. Cobertura dos ramos isolados; não é prova do caso simultâneo owner ativo + segunda instância.
- CUDA smoke offline com Faster-Whisper base e 8 s tom puro: runtime CUDA/float16, 0 segmentos, 0,856 s.
- Microbenchmark sintético FFmpeg/FFprobe/áudio/visual/full scan/XML/cache: valores da tabela em `07_PERFORMANCE.md`; quatro cortes implicaram oito processos FFmpeg.
- `nvidia-smi`, DLL load via `ctypes.WinDLL`, versões de pacotes/cache local; WMI CPU/RAM negado.
- Logs locais/rotacionados consultados para runtimes, falha cuBLAS e duração de auditorias. Sem chamadas a provedores, rede, aulas reais ou benchmark de modelo com fala.
