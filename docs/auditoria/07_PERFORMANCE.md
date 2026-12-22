# Etapa 4 — desempenho e otimização

Data: 2026-12-14. Escopo direcionado; etapas anteriores foram usadas como contexto. Não alterei código funcional nem regras editoriais. Não usei chamadas pagas, benchmark pesado ou mídia de aula. Medições abaixo são identificadas como log histórico, medição sintética local ou limite não medido.

## Resumo executivo

Gargalos comprováveis: a auditoria visual invoca FFmpeg duas vezes por corte e depois decodifica novamente o render inteiro; a auditoria também extrai o áudio para Whisper e volta a decodificar áudio para a verificação de clipping/nível. Em videocast, certos WAVs são extraídos uma vez para sincronismo e novamente para direção. Chamadas remotas continuam sendo fonte de cauda longa conforme etapa 2. Há ainda risco de trabalho caro desperdiçado quando se pede cancelamento durante auditoria ou quando a fila marca como interrompido um job cujo worker está vivo.

O runtime CUDA foi confirmado operacional em teste offline atual: GPU RTX 3060, DLLs da venv carregáveis, CTranslate2 detectou uma GPU e uma inferência curta usou `cuda/float16`. O histórico `cublas64_12.dll` não representa o estado atual: houve falhas em logs de novembro, mas houve transcrições CUDA bem-sucedidas entre 2026-12-02 e 2026-12-11 e o probe de hoje também concluiu em CUDA.

## Ambiente observado

- Windows/WDDM; `nvidia-smi`: GeForce RTX 3060 12 GB, driver indicado como 621.40, CUDA UMD 13.5. Snapshot anterior à inferência sintética mostrava 1.975 MiB usados e 11% de utilização; os processos listados incluíam Premiere e processos de desktop, portanto não atribuir esse consumo ao backend.
- Venv: `faster-whisper 1.2.1`, `ctranslate2 4.8.2`; `get_cuda_device_count()` retornou **1** e a consulta CUDA mostrou suporte a `float16` e `int8_float16`. `cublas64_12.dll`, `cudnn64_9.dll` e `cudart64_12.dll` encontrados na venv carregaram com `ctypes.WinDLL`.
- Faster-Whisper efetivamente carregou e processou um WAV sintético de 8 s no modo `cuda/float16`, sem rede (`HF_HUB_OFFLINE=1`); duração de parede da chamada (inclui carga fria do modelo em processo novo + transcrição) **0,856 s**, 0 segmentos (tom puro/VAD), modelo `base`. Isso prova caminho de inferência CUDA no ambiente e versões atuais, não qualidade, WER, tempo real de fala nem desempenho em vídeo.
- FFmpeg/FFprobe 9.0.2 estão no PATH. CPU/RAM: consulta WMI retornou acesso negado; `Environment.ProcessorCount` informou 20 processadores lógicos, sem uso/RAM disponíveis. Não foi possível medir pico de VRAM durante inferência.
- Cache Whisper presente: 138 JSON, total 10.843.846 bytes (~10,3 MiB). Contagem/tamanho não são hit rate nem comprovam validade das entradas.

## Medições disponíveis

### Microbenchmark sintético local

Fixture gerada localmente pelo FFmpeg: vídeo de 4 s, 160×90, 12 fps, MPEG-4/AAC, áudio senoidal. Uma execução, sem aquecimento repetido; valores mostram apenas ordem de grandeza e custo fixo nesta máquina. Não extrapolar para aula/render de alta resolução.

| Operação | Duração | Condições |
|---|---:|---|
| `ffprobe` (`obter_metadados`) | 0,034 s | fixture 4 s |
| Extração mono/16 kHz (`extrair_audio_temporario`) | 0,033 s | fixture 4 s |
| Auditoria de áudio | 0,033 s | extração + ler/analisar WAV 4 s |
| Auditoria visual de 4 cortes | 0,380 s | 8 comandos FFmpeg, 2 por corte |
| Varredura completa `blackdetect`/`freezedetect`/`silencedetect` | 0,046 s | uma decodificação da fixture |
| Geração XML | 0,010 s | 200 segmentos sintéticos, saída 218.840 bytes |
| Cache transcription miss/hit | 0,00084 / 0,00029 s | stub de transcrição; apenas cache e JSON, sem Whisper |

As oito chamadas FFmpeg da rotina visual equivalem a ~47 ms por processo neste caso. O tempo é principalmente um diagnóstico do custo de inicialização repetida e não um fator de aceleração previsto para arquivos reais.

### Logs existentes (não controlados)

- `backend/logs/backend.log.1`: 33 conclusões de auditoria com duração registrada, intervalo **39,1–1.287,9 s**, mediana **279 s**. As execuções variam em mídia, revisão remota, cache e estado dos provedores; a distribuição não estima uma única causa nem representa o desempenho atual controlado.
- Em execuções de 2026-11-26, depois do log de áudio concluído, o log que fecha a auditoria chegou 35,1 s e 77,5 s depois (`backend.log.1:15542-15544`, `:15452-15454`). Esse intervalo inclui a rotina por corte e a varredura integral; logs não as separam. São casos históricos, não benchmark comparável.
- Auditoria sem revisão de IA foi registrada em 67,8 s (`backend.log.1:15746-15748`) e uma revisão parcial em 847,8 s (`:15725-15727`). A diferença é compatível com espera remota acumulada, mas mídia/cortes diferem; não atribuir a IA todo o delta.
- `backend/logs/backend.log`: 39 inícios `cuda/float16` e 5 `cpu/int8` no intervalo registrado; duração entre início/finalização: CUDA **4,4–144,3 s**, mediana observada **13,8 s**; CPU **22,3–150 s**, mediana **43,3 s**. Durações de aula/modelos/cache e conteúdo variam, logo estes números não são comparação de velocidade CPU/GPU.
- A duração calculada de início/fim começa depois de `_carregar_modelo()` (`transcriber.py:178+`), portanto não inclui cold load; o evento com fallback CUDA→CPU mantém a etiqueta/runtime CUDA do início e inclui o tempo de repetição em CPU. Não comparar por runtime sem separar esse evento.
- Um aviso de `cublas64_12.dll is not found or cannot be loaded` no log atual (evento de 2026-11-26) fez a transcrição repetir em CPU; `backend.log.1` contém 26 avisos históricos. Mais tarde há transcrições CUDA, incluindo 2026-12-11. O erro foi real historicamente; a causa não está presente no probe atual.
- Falha lenta de provedores/lettering permanece documentada na etapa 2; logs históricos já registraram operações em centenas de segundos. Não refiz chamadas de modelo nem tentei separar custo externo nesta etapa.

## Gargalos por componente

| Componente | Evidência e impacto | Otimização que preserva resultado | Impacto / risco |
|---|---|---|---|
| **Whisper/CT2/CUDA** | Um modelo global é carregado uma vez por processo (`transcriber.py:69-140`). Em falha CUDA durante inferência, a tarefa corrente é repetida inteira em CPU/int8 e o modelo global fica em CPU no resto do processo (`:129-186`). Historicamente houve esse fallback; atualmente o teste local usou CUDA. A inicialização do modelo e o runtime escolhido não são métricas separadas em todos os logs. | **Alta / baixo-médio:** manter modelo/precisão, instrumentar carga, primeiro chunk, inferência, fallback e runtime real; check local periódico de DLL/device; opção controlada de warm-up após startup. Fallback CPU continua como contingência. Evitar descartar timestamps/word timing ou reduzir o modelo.
| **Extração de áudio** | `main.py:440-502` mantém áudio do PGM e sincroniza fontes sequencialmente. No videocast, fontes de áudio associadas são extraídas para sincronismo e recriadas em `main.py:567-579` para direção de câmera. FFmpeg decode e gravação temporária repetidos. | **Alta / médio:** reutilizar WAVs temporários durante o job em escopo `ExitStack`, mantendo offset/sample rate/parâmetros iguais e limpeza garantida; medir I/O e espaço. Não compartilhar temporário fora do job sem chave/versionamento.
| **Auditoria de áudio** | A rota extrai áudio para transcrição (`main.py:932-939`); `quality_audit._auditar_audio` extrai novamente o render e lê todas as amostras para RAM (`quality_audit.py:407-419,508-525`); a varredura completa lê áudio de novo. | **Médio-alto / médio:** reutilizar extração mono equivalente dentro da auditoria ou fazer análise em blocos streaming com mesma taxa/limiar de clipping e mesmas janelas de corte. Comparar achados/timecodes exatamente no corpus antes de trocar implementação.
| **Decodificação visual** | `_auditar_imagem` chama `_frame` antes e depois de cada corte (`quality_audit.py:445-455`); cada `_frame` inicia processo FFmpeg e seek/decode separado (`:500-505`), então **2× cortes**. O frame anterior só é usado como condição de ambos existirem; a detecção reportada verifica média do frame posterior. Depois disso, o render inteiro é decodificado outra vez com filters na mesma função (`:459-470`). | **Alto / médio-alto:** extrair frames de todos os cortes com poucos processos ou integrar amostras à passagem integral, mantendo os mesmos frames, escala e gate before/after. Fazer teste diferencial que prove achados/timecodes idênticos. Não reduzir resolução, frequência de verificação nem limiar editorial sem aprovação.
| **Sincronismo multicâmera** | Extrações e correlação das fontes ocorrem uma após outra no loop de `main.py:440-499`; direção reabre WAVs de participantes. | **Médio / médio:** reusar WAVs primeiro; só então medir paralelismo limitado. Correlacionar várias fontes paralelamente pode saturar disco/CPU e não é recomendado sem profile real.
| **Análise editorial local** | Microsegmentação, classificação e direção percorrem listas de segmentos; a complexidade esperada é linear ou por comparação de pares em alguns detectores. Logs de fase acumulados indicam análise editorial longa em alguns jobs, mas a etapa 2 atribui parte da espera a provedores. | **Baixo-médio / baixo:** perfilar CPU por função com transcrição congelada e mocks; separar duração local, espera de rede e serialização antes de otimizar algoritmos. Não reduzir cobertura ou trocar modelo.
| **Geração XML** | Em log recente, fase XML chegou a milissegundos depois de câmeras/decupagem; microbenchmark 200 segmentos: 0,010 s. Não é gargalo evidenciado frente a decode, Whisper ou IA. | **Baixo / baixo:** nenhuma otimização necessária; apenas manter teste de round-trip e medição quando timeline real for grande.
| **Cache** | Transcription cache hit evita Whisper, mas `extrair_audio_temporario` é executado antes da chamada de `get_or_transcribe` nas rotas de corte/auditoria (`main.py:440,501; 932-938`). Assim, hit ainda paga extração FFmpeg. Para auditoria, caminho cache hit não usa áudio após retorno; para corte, full review e sync ainda podem precisar dele. | **Médio-alto / médio:** consultar cache antes da extração somente em ramos que não precisam do WAV; manter extração quando análise áudio/sincronismo exigir. Usar chave/validação existentes, invalidar corretamente e medir `cache_hit` por operação.
| **Fila/concorrência** | Fila de worker é serial, mas chama `__init__` e recupera `running` antes de adquirir lease; ver relatório 08. Longas fases remotas/FFmpeg ocupam o worker e podem desperdiçar execução cancelada. Endpoints síncronos diretos não são necessariamente serializados pela fila. | **Alto para confiabilidade / risco de mudança médio:** corrigir propriedade/recuperação e cancelar entre etapas seguras; não paralelizar pesado sem limites de recursos e prova de não competição com Premiere.
| **Polling UXP** | `/jobs/{id}` é consultado em loop com intervalo fixo 1,2 s; central da fila também consulta `/jobs?active_only=true` a cada 2 s (`premiere_plugin/main.js:448-454,516-537,1408-1409`). Cada `list()` lê IDs e chama `get()` por ID (`job_queue.py:126-142`), portanto até 50 jobs geram consultas N+1/novas conexões SQLite por atualização. | **Médio em fila grande / baixo-médio:** reduzir intervalo adaptativamente, backoff sem progresso, limitar payload e buscar lista em uma consulta; SSE/long-poll opcional se infraestrutura justificar. Não prejudicar visibilidade de status/cancelamento.

## Instrumentação e concorrência

- `process_media.marcar_etapa()` grava `perf_counter() - inicio_processamento` para cada etapa (`main.py:366-370`); `performance_seconds` contém **tempos cumulativos desde o início**, não duração isolada. Subtrair checkpoints consecutivos estima duração por fase, mas as métricas não explicitam isso e não cobrem subetapas FFmpeg/cache/model load.
- Auditoria registra duração acumulada após transcrição e após a auditoria completa; `quality_audit` registra ordem/contagens, não elapsed time por rotina. O log `imagem concluída` só é emitido depois da extração por corte **e** da varredura integral, não separa os dois custos.
- Logs do transcriber começam depois do carregamento de modelo; queda CUDA não gera evento de início CPU separado. Provedores têm telemetria na etapa 2, mas não se misturou latência externa ao benchmark sintético.
- A fila serializa tarefas enfileiradas, mas não garante exclusividade global para endpoints síncronos; inferências/análises chamadas fora de `/jobs` podem disputar CPU, GPU e disco. Não há medição de contenção simultânea Premiere/backend.
- Paralelizar extração/sincronismo pode reduzir latência de parede, mas também concorrer por decoder CPU, banda de disco, VRAM e Premiere; só avaliar depois de medir uso por job e impor limite explícito.

## Limitações

Não havia arquivo de aula aprovado para teste; não fiz inferência real de linguagem, comparação de transcrição, audit de mídia real ou chamadas de IA. A medição sintética não representa codecs/long-GOP, alta resolução, aulas longas ou disco de rede. WMI negou CPU/RAM em uso e não havia ferramenta/integração disponível para série temporal de VRAM. Duração de logs históricos pode incluir provedores e mídia distinta. Nenhum ganho projetado foi apresentado como medição.
