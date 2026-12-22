# Contexto acumulado da auditoria

## Estado e decisões

Etapas 1 e 2 concluídas em 2026-12-14 sobre `37ac5af017acb7b0f9f0fa566a6896eba82e49b2` com alterações locais pré-existentes. A etapa 2 foi explicitamente solicitada após a etapa 1. Na retomada inicial após desconexão, `docs/auditoria/` ainda não existia; os três documentos da etapa 1 foram criados e foram usados como contexto na etapa 2. Nenhum código funcional ou regra de negócio foi alterado. Não iniciar a etapa seguinte sem solicitação. Preservar a qualidade editorial das aulas FIAP, sobretudo explicações, exemplos, repetições didáticas e trechos duvidosos a revisar.

## Arquitetura resumida

Painel UXP do Premiere (`premiere_plugin/main.js`) → API FastAPI local (`backend/main.py`) → fila SQLite (`backend/job_queue.py`) → mídia/sincronização, transcrição Whisper com cache, classificação editorial, direção de câmeras e FCP XML. Fluxos separados tratam abertura, lettering, auditoria técnica e briefing de motion. A edição humana alimenta comparação de XML e banco local; outbox opcional envia métricas agregadas ao serviço cloud, que usa Supabase e NVIDIA para propostas sujeitas a avaliação. Detalhes em `01_ARQUITETURA.md`.

## Regras de negócio identificadas

PGM obrigatório; `auto` usa revisão completa; aula acima de uma hora exige escolha explícita do modo econômico para revisão por IA; V1 marca descarte e V2 preservação; pausa curta, fala útil e repetição didática permanecem; cortes inferiores a 2,5 s são bloqueados; dúvida vai para revisão humana. Sincronização deve ser confiável; a API rejeita fonte opcional sem sincronismo por padrão, mas o painel envia `skip_unsynced_sources=true` (`premiere_plugin/main.js:150`, `premiere_plugin/main.js:167`). Exclusão na timeline exige ação separada. Aprendizado não mistura referência e benchmark nem publica configuração sem reexecução. `02_REGRAS_DE_NEGOCIO.md` liga cada regra aos testes existentes e indica lacunas.

## Evidências confirmadas

- `backend/job_queue.py:84` executa `UPDATE ... WHERE status = 'running'` na inicialização; a lease só é conferida em `backend/job_queue.py:200`. Em experimento isolado da sessão anterior, a primeira instância possuía lease e o job passou de `running` a `interrupted` quando a segunda foi construída. O experimento terminou com falha de limpeza. A transição foi observada, mas a consequência operacional entre processos ainda precisa de reprodução controlada.
- A assinatura do cache editorial contém fonte, transcrição e configuração passada (`backend/editorial_cache.py:15`, `backend/editorial_cache.py:36`). A configuração em `backend/main.py:515` inclui modo/modelos/notas, mas não `project_type` nem versão/conteúdo das regras lidas por `backend/editorial_config.py:7`. A ausência na chave é confirmada; decisão editorial incorreta em aula real ainda não foi demonstrada.
- Serviço cloud aceita métricas agregadas e rejeita compartilhamento de conteúdo (`backend/cloud_learning.py:55`, `backend/cloud_worker.py:67`). Aprovação requer reexecução e amostras mínimas (`backend/learning_agent.py:118`).

## Hipóteses pendentes e problemas identificados

1. **Concorrência da fila (alta):** segunda instância pode marcar trabalho ativo como interrompido e apresentar status enganoso. Validar em dois processos, inclusive sob Uvicorn com supervisor, antes de afirmar impacto em produção.
2. **Cache editorial (alta):** mesma fonte/transcrição pode reaproveitar decisões de outro perfil ou versão de regras cloud. Reproduzir com mocks e perfis distintos.
3. **Limpeza SQLite no Windows (pendente):** a reprodução anterior imprimiu `{'before_second_instance': 'running', 'after_second_instance': 'interrupted', 'worker_owner_still_alive': True}` e terminou com `PermissionError [WinError 32]` ao remover o banco temporário. Conexão aberta, comportamento do Windows ou desenho do experimento são explicações possíveis; nenhuma causa raiz está estabelecida. Não há evidência de impacto em arquivos de produção. A remoção do diretório temporário não foi confirmada.
4. **Cache cloud (média, hipótese):** gravação direta do JSON pode expor leitura parcial em concorrência ou queda (`backend/cloud_learning.py:157`).
5. **Limites de cobertura:** não houve validação com Premiere real, mídias longas FIAP, provedores ou cloud; não foi calculado percentual de cobertura. Auditoria técnica existente admite verificações parciais e não checa fatos externos (`backend/quality_audit.py:77`, `backend/quality_audit.py:134`).
6. **Omissão de fonte opcional (comportamento confirmado):** o painel sempre opta por ignorar fonte opcional que não sincronize. O alerta ao operador e a cobertura desse ramo ainda precisam ser verificados; nenhuma regra foi mudada (`backend/main.py:447`, `premiere_plugin/main.js:150`, `premiere_plugin/main.js:167`).

## Testes executados

Na sessão anterior, 26 testes Python e 6 UXP passaram, e a retomada repetiu essa seleção. Nesta conclusão ampliada da etapa 1, foram executados 104 casos Python em três seleções não sobrepostas e seis casos UXP:

- `.\.venv\Scripts\python.exe -m pytest backend/test_job_queue.py backend/test_editorial_cache.py backend/test_transcription_cache.py backend/test_xml_generator.py backend/test_logic_engine.py backend/test_audio_sync.py backend/test_camera_director.py backend/test_retake_review.py backend/test_opening_highlights.py -q -o addopts= --basetemp=backend/.pytest-auditoria-etapa1-atual -p no:cacheprovider` → **90 passed in 1.67s**.
- `.\.venv\Scripts\python.exe -m pytest backend/test_editorial_ai.py -q -k "preserva or remove_explicacao_errada or remove_tentativa_abandonada" -o addopts= --basetemp=backend/.pytest-auditoria-editorial -p no:cacheprovider` → **9 passed, 32 deselected**. O arquivo bloqueia chamadas reais a provedores com fixture e mocks (`backend/test_editorial_ai.py:29`).
- `.\.venv\Scripts\python.exe -m pytest backend/test_main.py -q -k "process_exige_pgm or aula_longa_com_revisao_completa or modo_auto_prioriza_audio or videocast_repassa_direcao_editorial or sync_insegura_interrompe_antes_da_transcricao" -o addopts= --basetemp=backend/.pytest-auditoria-main -p no:cacheprovider` → **5 passed, 19 deselected**; dois avisos de depreciação em `fastapi/starlette.testclient`, sem falha no teste.
- `node --test premiere_plugin/test_panel_structure.cjs premiere_plugin/test_learning_panel.cjs premiere_plugin/test_markers.cjs premiere_plugin/test_ripple_delete.cjs` → **6 passed, 0 failed**.

Foram testes locais com dados construídos/mocks; não houve chamadas externas pagas. A reprodução exploratória da fila não é contada como teste aprovado porque sua limpeza falhou. Busca estática encontrou 22 arquivos Python de teste, 232 funções `test_*` e quatro arquivos UXP; isso não mede cobertura.

## Pendências herdadas da etapa 1, não reinvestigadas na etapa 2

Investigar fila em dois processos e bloqueio SQLite temporário; testar separação do cache editorial por perfil/configuração e `skip_unsynced_sources=true` no painel; avaliar fallback, validação de caminhos, isolamento da API local e qualidade dos resultados com casos locais, sem chamadas pagas. Não repetir o mapeamento desta etapa sem evidência de mudança relevante.

## Etapa 2 — modelos e integrações

Retomada incremental em 2026-12-14: entregáveis recuperados; comparação SHA-256 confirmou igualdade dos seis módulos registrados na evidência de testes. Configuração local de modelos/endpoints/thinking/orçamento e versões google-genai/httpx reconferidas e inalteradas. Nenhuma inferência, nova consulta documental ou reexecução de testes; os números abaixo pertencem à execução anterior. Essa conferência não valida todos os arquivos transitivos nem o estado dos serviços. Atualizados apenas os três documentos da etapa 2; nenhuma alteração funcional. Não refazer a etapa 2 por repetição do pedido sem verificar primeiro o estado salvo.

Relatórios: `03_MODELOS_IA.md` (configuração, parâmetros/documentação oficial, evidências por modelo e testes) e `04_INTEGRACOES_E_FALLBACK.md` (cadeias, causas, latência e propostas). Não repetir sua análise sem mudança relevante; hashes dos módulos centrais estão em `evidencias_modelos_mock.json`.

### Configuração e arquitetura de IA

Processo novo local carregou Gemini áudio Hydrogen → 3 Flash Preview → 3.1 Flash Lite; texto 3.5 Flash Lite → 3.1 Flash Lite → 2.5 Flash Lite; abertura Hydrogen → 3 Flash Preview → 3.5 Flash Lite. NVIDIA editorial: GLM-5.3-Flash → Nemotron 3.5 Lightning. Gemma 4 31B/minimal, Ollama qwen2.5:3b local. Ultra 550B é default do aprendizado cloud separado, cujo ambiente implantado não foi inspecionado. Mistral Large4 e KimiK3 são históricos, não estão na lista editorial atual. Presença de credenciais não comprova validade/conectividade. Nenhuma chamada real de inferência executada.

Revisão completa: Gemini áudio → NVIDIA textual → Gemma → Laya → Ollama com aprovação remota. Abertura rápida usa apenas sua lista Gemini antes da reserva local. Auditoria de repetições admite partial com evidências locais. Não mudar isso para aproveitar tokens ou contornar indisponibilidade.

### Evidências confirmadas

- **E2-01:** falha tardia de lote elimina a decisão agregada retornada, fazendo próximo provedor recomeçar (`editorial_ai.py:695`). Mock confirmou; logs Gemma mostram tokens em lote anterior e falha posterior429/503, sem provar invalidez da primeira resposta.
- **E2-02:** limite local10 chamadas, exemplo de configuração4; retries consomem reserva e bloqueiam fallback. Logs `backend.log:2898`, `:2901` e mock confirmam. Orçamento não cobre todos os fluxos nem representa limite de tokens/tempo/custo.
- **E2-03:** Gemini SDK não verifica finish_reason antes de parsed; Ollama ignora done/done_reason; parser cloud ignora length. Mocks aceitaram JSON íntegro em envelopes incompletos. REST Google/NVIDIA rejeitam truncamento explícito, mas aceitam término ausente. Não foi demonstrado dano numa aula real.
- **E2-04:** cooldown503 de600 s é registrado para vários modelos, mas consultado apenas por Gemini áudio/REST. Gemma/NVIDIA ignoram o estado na entrada; reproduzido localmente.
- **E2-05:** JSON válido não implica schema/editorial válido; validação posterior pode encerrar o fluxo sem acionar o próximo modelo. Rejeitar HTTP200 inválido é proteção necessária.
- **E2-06:** sonda Gemini default Hydrogen fica fora da allowlist textual e pode declarar executed=true sem executar; sonda Gemma usa256 tokens e omite thinkingConfig, diferente de produção.
- Histórico: Gemini503/alta demanda, Mistral/GLM timeout, Ollama WinError10061 e KimiK3 HTTP410/fim de vida estão nos logs. Não atribuir410 a Mistral nem pressupor que todos continuam ativos.

### Hipóteses e limitações

GLM consumir todo o orçamento de saída em raciocínio é hipótese não comprovada pelos logs disponíveis; conteúdo vazio com tokens é reproduzido somente em mocks. Gemma31B falhar após consumir tokens não prova que seu HTTP200 tenha sido inválido. Compatibilidade hosted de response_format e temperatura0 do Lightning precisa confirmação; documentação hosted e NIM local não são intercambiáveis. Gemini2.5 thinkingLevel tem divergência de documentação entre interfaces. Não foram medidos latência real atual, custo faturado ou qualidade comparativa. A API Google de áudio não define deadline na aplicação; não há evidência de retries ocultos adicionais no SDK instalado com opções default.

### Testes da etapa 2

- Suíte existente: **69 passed, 1 deselected, 1 aviso de depreciação**, 5,08 s; editorial_ai, ai_resilience, provider_diagnostics (sem endpoint que importa main), cloud_learning. Sockets bloqueados; não substitui validação de serviço real.
- Harness `test_model_contracts.py`: **91 registros de contrato e 7 verificações de lacunas**, todos com mocks; `evidencias_modelos_mock.json` registra campos pedidos e hashes. Contém casos que passam por confirmar defeitos conhecidos, não testes de correção desses defeitos. Latência de provedor é nula; tokens e HTTP são sintéticos. O tempo local não é benchmark de modelo.
- Resultados da etapa1 permanecem históricos; não foram reapresentados como reexecução nesta etapa. Não houve alteração de produção, regras, credenciais ou instalação de dependências.

### Próximos passos sujeitos a autorização

Priorizar validação uniforme de término, checkpoints de lotes sem aceitar revisão parcial como integral, deadline/orçamento com reserva para fallback e aprovação, circuit breaker consistente, perfis de parâmetros por endpoint e telemetria por tentativa. Corrigir cache incorporando perfil/regras quando autorizado. Antes de trocar prioridades, avaliar corpus FIAP com revisão humana e contratos hosted estritamente limitados e autorizados. Manter pendências SQLite/concorrência da etapa1 separadas. Etapa2 encerrada; não iniciar outra etapa automaticamente.

## Etapa 3 — funcionalidades e qualidade editorial

Etapa concluída em 2026-12-14. Relatórios `05_FUNCIONALIDADES.md` e `06_QUALIDADE_EDITORIAL.md` contêm inventário por fluxo, entradas/saídas, regras, dependências, testes, lacunas, evidências e propostas classificadas A/B/C/D. Nenhum código funcional ou regra foi alterado. A análise reaproveitou etapas 1 e 2; não houve chamadas externas, modelos reais ou benchmarking.

### Descobertas confirmadas da etapa 3

- **Abertura:** `opening_highlights.py:162` compara `speaker_hint` com string corrompida diferente da produzida em `:25`; probe com mais de 60 candidatos demonstrou prioridade indevida de perguntas do apresentador e perda de diversidade antes da curadoria. Fallback em `:143,151` marca todos os takes como `speaker="convidado"`, inclusive apresentador. Correções propostas como **B** (cumprir regra de papel/diversidade existente), sem alteração feita.
- **Cache Whisper:** JSON com raiz-lista (`[]`) causa `AttributeError` em `transcription_cache.py:42`; reproduzido em diretório temporário. Captura atual não trata o tipo da raiz como cache inválido. Impacto em cache de usuário não observado. Recuperação/schema proposta como **A**.
- **Lettering:** `lettering_context.py:197-250` faz ao menos duas chamadas sequenciais por bloco e reenvia mapa/contexto acumulados no pedido de sugestão; `economico` não muda número de chamadas ou tamanho de bloco nesse módulo. `lettering_ai.py:24-34` descarta a lista contextual inteira quando qualquer bloco gera exceção e refaz cobertura local. Custo real não medido; falha de bloco tardio confirmada estruturalmente, não reproduzida com provedor. Robustez/eficiência proposta **A**.
- **Sincronismo/câmera:** algoritmo aceita resultado com somente duas janelas coerentes em certas condições e emite aviso; possível drift entre regiões não medidas é hipótese. Expor/validar alerta é **A**; mudar limiar de aceitação é **D**, não implementar sem aprovação.
- **XML, auditoria, aprendizado e motion:** testes verificam estruturas, contratos e resultados sintéticos; import no Premiere, qualidade de mídia real, relevância editorial e desempenho em corpus FIAP permanecem não demonstrados. Metas/corpus humano são proposta **C**.

### Testes da etapa 3

- Sete suites focadas: **63 passed** (quality audit, lettering, learning bank/feedback, transcriber, cache e motion).
- `test_main.py` selecionado: **4 passed, 20 deselected**, dois avisos de depreciação da pilha TestClient/Starlette.
- Probe de cache foi diagnóstico e reproduziu exceção; não contado como teste aprovado. Execução inicial com socket global bloqueado interferiu no socketpair interno de TestClient; rerun limpo passou. Nenhuma chamada de rede/provedor ou mídia real.
- A evidência de 90 testes Python/6 UXP da etapa 1 e 69 testes/91 contratos mock da etapa 2 segue histórica, não reexecutada na etapa 4.

### Pendências para etapa posterior (sem iniciá-la)

Adicionar regressões de abertura >60 candidates e speaker fallback; validar cache corrompido/segment schema e fallback CUDA; simular falha tardia de bloco de lettering e medir contexto/calls com mocks; smoke test Premiere real para XML/markers/relink/undo; corpus anotado por editores para cortes, pausas, repetições, sync, lettering, abertura e achados de auditoria. Nenhuma meta ou mudança de regra editorial deve ser presumida: acordar com equipe FIAP. Etapa 3 encerrada; aguardar solicitação explícita antes da etapa seguinte.

## Etapa 4 — desempenho, GPU, cache e fila

Etapa concluída em 2026-12-14. Relatórios `07_PERFORMANCE.md` e `08_FILAS_CACHE_GPU.md` registram medições, logs, gargalos, risco e propostas. Nenhum código funcional ou regra foi alterado. Não houve chamada externa paga, operação com mídia FIAP ou benchmark pesado.

### Evidências e medições confirmadas

- **CUDA atual funcional no probe:** RTX 3060 12 GB visível; CTranslate2 4.8.2 detectou uma GPU, bibliotecas `cublas64_12.dll`, `cudnn64_9.dll`, `cudart64_12.dll` carregáveis. Faster-Whisper 1.2.1/base processou WAV senoidal de 8 s offline em **0,856 s**, runtime CUDA/float16, zero segmentos (não mede qualidade/transcrição útil). Logs antigos mostram fallback real cublas: uma ocorrência em `backend.log` e 26 mensagens rotacionadas; logs recentes e o probe de hoje completaram em CUDA. CPU/RAM WMI negado; VRAM medida apenas como snapshot, não pico do processo.
- **Fixture sintética 4 s:** ffprobe 0,034 s; extração áudio 0,033 s; auditoria áudio 0,033 s; visual com quatro cortes e oito FFmpeg 0,380 s; varredura integral 0,046 s; XML 200 segmentos 0,010 s. Medição única em 160×90, não extrapolar para aula real.
- **Logs históricos:** 33 auditorias no log rotacionado, duração 39,1–1.287,9 s, mediana 279 s; incluem espera de IA e mídias diferentes. Em dois exemplos, do fechamento da rotina de áudio ao fechamento de imagem+varredura integral foram ~35 s e ~77 s. Históricos de transcrição no log atual incluem 39 inícios CUDA e cinco CPU, mas não formam comparação controlada.
- **Auditoria repetida:** duas chamadas FFmpeg por corte para frames, mais uma passagem integral do render; áudio é extraído para transcrição, extraído de novo por `quality_audit` e decodificado mais uma vez na varredura. Em videocast, alguns áudios são extraídos para sync e reextraídos para câmera. Esses caminhos são sequenciais no código.
- **Cache:** 138 JSON (~10,3 MiB). Transcription cache é consultado só depois da extração de áudio; hit evita Whisper, mas não essa extração. Cache hit rate não medido.
- **Fila:** evidência da etapa 1 confirmada estruturalmente: construtor atualiza todo job running para interrupted em `_initialize_database` antes de `start()` conferir a lease. O teste de restart cobre apenas dono inativo; o teste de lease separa a aquisição da construção. Os dois testes direcionados passaram nesta etapa, sem reproduzir a corrida multiprocesso. Falha WinError 32 na limpeza temporária segue sem causa raiz confirmada.
- **UXP/instrumentação:** polling de job a cada 1,2 s mais central da fila a cada 2 s; listagem chama `get()` por ID. `performance_seconds` de `/process` são tempos cumulativos desde início, não duração isolada por estágio; logs de auditoria não cronometraram cada subprocesso. O tempo início/fim do transcriber exclui load do modelo e o fallback pode estar marcado pelo runtime inicial.

### Testes/limitações da etapa 4

- `test_job_queue.py` selecionado: **2 passed, 6 deselected**.
- Inferência CUDA offline curta, medições de mídia/XML/cache sintéticas, inspeção read-only de logs/DLLs/FFmpeg. Sem rede de modelos, mídia de usuário, teste de WER, estresse, pico VRAM ou Premiere concorrente.
- CPU/RAM por WMI foi negado; chamadas a modelos remotos e latências atuais não foram medidas.

### Prioridades para trabalho autorizado futuro

1. Corrigir propriedade/recuperação da fila e provar multi-processo, cancelamento e shutdown Windows; não iniciar retry automático sem idempotência.
2. Agrupar extração de frames e reduzir decodificações repetidas; equivalência de timecodes/achados é critério de aceitação.
3. Reusar WAVs dentro do job e evitar extração em cache-hit somente quando o áudio não for necessário para sincronismo/revisão.
4. Separar métricas de cold load, transcrição, AI wait, FFmpeg, cache, fila, disco/CPU/RAM/VRAM e tratar fallback em telemetria; não acelerar reduzindo modelo/cobertura ou alterando regras editoriais.
5. Polling adaptativo/consulta agregada e medir uso sob Premiere antes de paralelizar. Manter questão do bloqueio SQLite Windows como hipótese. Etapa 4 encerrada; aguardar solicitação explícita antes da etapa 5.

## Etapa 5 — segurança, resiliência e testes

Concluída em 2026-12-14. Relatórios: `09_SEGURANCA_RESILIENCIA.md` e `10_TESTES_E_RISCOS.md`. Nenhum código funcional ou regra editorial alterado. Não houve chamadas a provedores, Supabase ou mídia confidencial. Worktree já continha modificações funcionais e estas foram preservadas.

### Evidências confirmadas e riscos

- Backend desktop inicia em `127.0.0.1:8000`; UXP declara acesso a `localhost:8000`. Rotas de jobs não exigem autenticação e CORS não substitui autorização. `create_job` documenta fila sem limite prático; endpoints síncronos de processamento também continuam expostos. Acesso remoto é limitado por loopback, mas clientes locais não ficam autenticados.
- `.env` existe no repositório local e é ignorado por `.gitignore`; não é arquivo rastreado, e seu conteúdo não foi lido nem impresso. `SUPABASE_SERVICE_ROLE_KEY` está no worker cloud, não deve ser distribuída no plugin/desktop; exemplo e configuração Render mantêm essa separação. Outbox cloud desabilitada por padrão e transmite métricas/categorias agregadas, sem transcrição/XML/caminhos/nota.
- Recuperação global de jobs `running` no construtor antes de conferir lease continua defeito estrutural de alta prioridade. `_finish` grava apenas por job id, sem geração/owner no update. A corrida pode causar duplicação/conclusão tardia, mas dano operacional continua hipótese; `WinError 32` ao remover DB temporário segue sem causa raiz.
- Auditoria parcial inclui `partial_checks` e achados, mas endpoint retorna `success` e fila persiste `succeeded` quando função retorna normalmente. Problema de representação confirmado, não ausência total de sinalização. Proposta aditiva: `completion_state=complete|partial` e lista de verificações indisponíveis, mantendo status de job e contrato atual.
- Leitor de motion limita XML a 50 MiB e bloqueia DTD/entidades; leitores de auditoria/aprendizado não apresentam limite explícito semelhante. XML e diagnósticos são gravados diretamente nos destinos; risco de artefato parcial em falha/disco cheio é inferido, sem reprodução. Cache de configuração cloud também grava JSON sem atomicidade; corrida ainda hipotética.
- Timeout FFmpeg padrão de 3600 s pode reter o worker serial em cenário de share indisponível; não foi testado em SMB. Logs/resultados locais incluem caminhos, e diagnósticos podem reter transcrições; retenção e permissões do host não foram validadas. Prompt injection em material transcrito/importado é risco potencial, sem bypass confirmado.
- Requirements fixam dependências diretas, mas não há lockfile Python observado; matriz real entre computadores não foi testada. Health reporta configuração de provedor, não disponibilidade atual.

### Testes da etapa 5

- 37 testes passaram: fila, XML gerado, cloud/outbox/worker e caches, com rede mockada.
- Mais 6 direcionados passaram: DTD/entidade externa e DOCTYPE Premiere, auditoria parcial, health sem token, CORS do plugin e rota de auditoria.
- Total: 43 passed; dois avisos de depreciação Starlette TestClient/httpx por execução. Sem chamadas externas/pagas. Testes antigos das etapas 1–4 continuam evidência histórica, não foram revalidados por esta execução nem em relação a todas as alterações locais.

### Próximos passos sugeridos — não executados

Prioridade P0: teste multiprocesso com worker A ativo, construção de fila B, retry e conclusão tardia; corrigir com ownership/generation após autorização. Adicionar regressões de worker morto/lease expirada e causa do lock SQLite Windows. Tornar completude parcial explícita sem mudar valores legados do status: `succeeded` + campo aditivo `completion_state=partial`; `failed`, `cancelled`, `interrupted` permanecem distintos; retry agendada segue `queued` com metadados.

Prioridade P1: autorização/limites da API local; escrita atômica e falhas de disco; limites/validação de todos leitores XML; cache de configuração concorrente; arquivo movido/corrompido/permissão/SMB com mocks de timeout; falhas 401/410/429/503 e offline por mocks; privacidade de logs/dumps; prompt injection sintético. Prioridade P2: lockfile com hashes, matriz de instalação/versões Python, CUDA, Premiere e update/reconexão. Etapa 5 encerrada; não iniciar outra sem solicitação explícita.

## Etapa 6 — consolidação e plano de melhorias

Concluída em 2026-12-14 por consolidação das evidências das etapas 1–5; sem nova auditoria ampla, alteração de código funcional, regra, dependência ou configuração. Entregáveis: `11_MELHORIAS_PRIORIZADAS.md` detalha 17 melhorias com evidência/certeza, classe A/B/C/D, benefícios esperados, esforço qualitativo, risco, testes, medição e rollback; `12_ROADMAP.md` ordena lotes independentes e gates; `13_RESUMO_EXECUTIVO.md` registra os dez problemas principais, cinco prioridades, limitações, dependências e decisões.

### Síntese consolidada

- **P0:** ownership/fencing da fila: construtor recupera jobs `running` antes da lease; observação anterior com PID vivo. Regressão multiprocesso e efeito real ainda precisam validação.
- **P1:** sucesso de handler/job não diferencia conclusão integral de auditoria parcial; resposta incompleta de IA e fallback têm validação desigual; lotes concluídos podem ser descartados e budget bloqueia fallback; cache inválido/profile incompleto; abertura tem defeito comprovado de speaker/diversidade; API local sem auth e fila sem limite declarado; escrita XML/JSON não atômica.
- **P2:** medições indicam repetição de FFmpeg/WAV e falta de duração isolada por fase, mas não há benchmark controlado de produção para ganhos; dependências transitivas/matriz de instalação carecem lock e cobertura.
- **P3/C:** rubrica/corpus FIAP, metas de qualidade, autenticação/quota e retenção são decisões novas; não virar regra de produção sem aprovação.
- Alterações de limiares de sincronismo, cortes, pausas/takes, modelo/precisão/cobertura ou uso de lotes parciais ficam **D — aprovação obrigatória**.

### Sequência proposta

Baseline → corrigir papel da abertura (B) → reproduzir/corrigir ownership da fila (P0) → estado parcial aditivo (C para semântica) → contrato de resposta IA → checkpoints/budget/circuit breaker → cache e escrita XML atômica → filesystem/cancelamento → política API local (C) → observabilidade → otimizações diferenciais → lockfile/matriz → corpus editorial aprovado → decisões D se solicitadas. Ver `12_ROADMAP.md` para dependências e gates.

Os totais de testes das etapas anteriores são históricos e não se somam como casos únicos. Não foi executada suíte nesta etapa de consolidação. Ganhos listados são qualitativos; toda redução de tempo/tokens depende de benchmark comparável e nenhuma proposta está implementada ou considerada resolvida.

## Implementação 01 — M08 (2026-12-14)

- Baseline antes das edições: branch `develop`, HEAD `37ac5af017acb7b0f9f0fa566a6896eba82e49b2`. `backend/opening_highlights.py` e `backend/test_opening_highlights.py` estavam limpos; `docs/auditoria/` já existia como não rastreado. Demais alterações locais preexistentes preservadas; nenhum commit/reset/stash/push realizado.
- Defeito confirmado e corrigido, classe **B**: comparação com string corrompida no limite de candidatos; speaker fixo como convidado nos dois retornos da reserva. Identificador textual do apresentador centralizado, mantendo o contrato; fallback deriva o papel da pista existente. Arquivos alterados: os dois acima e este contexto.
- Regressões locais: 72 candidatos mistos/só apresentador/só convidado; fallback com uma, quatro e sete falas em cada composição. Comparação integral dos dicionários protege texto, limites temporais, quantidade, cronologia e metadados. Mantidos filtros de repetição/sobreposição, janelas, duração e exceção de mídia curta.
- Comando: `.\.venv\Scripts\python.exe -m pytest backend/test_opening_highlights.py -q -o addopts= -p no:cacheprovider --basetemp=backend/.pytest-m08-after --tb=short`. Antes da correção, com basetemp `backend/.pytest-m08-before`: **7 falhas esperadas e 18 aprovações em 0,08 s**. Depois: **25 aprovados em 0,07 s**, incluindo os 13 testes existentes e XML. Nenhuma inferência externa.
- Primeira execução exploratória: 9 falhas, 15 aprovações e 1 erro em 0,31 s; corrigida a expectativa da fixture para respeitar desempate por duração/respiro e usado temporário isolado para contornar erro no diretório padrão do pytest. Não houve alteração da regra para aprovar testes.
- Comparação diferencial em memória contra HEAD: **13 cenários aprovados em 0,041 s**. Nos 72 candidatos mistos, convidados enviados passaram de 0 para 12, mantendo 60 candidatos/12 janelas. Casos de papel único idênticos; nove fallbacks diferem exclusivamente em speaker; prompt idêntico para a mesma entrada; seleção IA simulada fora de ordem cronológica permanece idêntica (ordem narrativa não foi forçada). Uma tentativa inicial do probe foi descartada por codificação de literais no pipe PowerShell, repetida com entrada ASCII.
- Limitação: speaker continua sendo uma **estimativa textual**, não diarização nem comprovação da voz real. Não houve validação com mídia/IA/Premiere reais. Prompts, modelos, parâmetros e regras editoriais não alterados; demais melhorias continuam pendentes. M08 encerrada, sem início de M01.

## Implementação 02 — M01 interrompida por escopo arquitetural (2026-12-14)

- Baseline confirmado: branch `develop`, HEAD `37ac5af017acb7b0f9f0fa566a6896eba82e49b2`. As alterações locais anteriores, inclusive M08, foram preservadas. `backend/job_queue.py` e `backend/test_job_queue.py` foram restaurados ao estado anterior à tentativa; nenhum código funcional de M01 ficou aplicado.
- Reprodução controlada em SQLite temporário: a instância A adquiriu a lease e manteve um job `running`; a construção da instância B mudou o mesmo job para `interrupted`, apesar de A ainda ser o proprietário. A causa imediata confirmada é o `UPDATE ... WHERE status='running'` executado em `_initialize_database()` antes de `_acquire_worker_lease()`.
- A mesma reprodução no Windows terminou com `PermissionError [WinError 32]` ao limpar o diretório temporário. A causa observável é que `_connect()` devolve conexões abertas aos testes/chamadores; a limpeza do arquivo SQLite não pôde ser atribuída a um único processo sem alterar esse contrato. Nenhum banco de produção foi usado.
- A fila existente e seus oito testes locais continuam aprovados: `\.venv\Scripts\python.exe -m pytest backend/test_job_queue.py -q -o addopts= -p no:cacheprovider --basetemp=backend/.pytest-m01-restored --tb=short` → **8 passed em 0,19 s**. A suíte não cobre propriedade entre processos, finalização tardia nem fencing.
- A menor correção segura não é apenas um `WHERE`: exige alterar o ciclo de vida da lease, fechar conexões com garantia, adicionar geração/token de tentativa ao schema e proteger claim/progresso/finalização pelo proprietário. Isso é mudança arquitetural com risco de compatibilidade para jobs históricos e não foi implementado nesta execução, conforme o limite solicitado.
- Pendência para uma próxima execução autorizada: desenhar e testar fencing/migração compatível, subprocessos Windows com sincronização explícita, recuperação após PID morto/lease expirada, retry com conclusão tardia e shutdown que libere o SQLite. Não declarar M01 concluída.

## Implementação M15 — instrumentação aditiva (2026-12-14)

- Baseline: branch `develop`, HEAD `37ac5af017acb7b0f9f0fa566a6896eba82e49b2`; alterações locais preexistentes preservadas. M08 não foi reaberta e M01 não foi retomada.
- `backend/main.py` mantém `performance_seconds` acumulado e acrescenta `performance_durations` com deltas reais por etapa no corte. Lettering e auditoria passam a expor durações aditivas em `operation_summary.performance`; campos de cache e `queue_wait_seconds` distinguem `False`/`None` de zero.
- `backend/transcriber.py` registra carga fria do Faster-Whisper, duração da transcrição e runtime/dispositivo efetivamente usado, inclusive após fallback CUDA→CPU. `backend/transcription_cache.py` registra hit, miss, gravação e chave truncada.
- `backend/media_utils.py` e `backend/quality_audit.py` registram duração e resultado de ffprobe/ffmpeg, extração de áudio, frames e varredura integral, sem prompt, transcrição ou credencial. `backend/job_queue.py` registra `queue_wait_seconds` no claim sem alterar a política de fila.
- `backend/editorial_ai.py` registra por requisição provedor, modelo, HTTP, latência, tokens disponíveis e falha categorizada; o corpo do prompt e a resposta não são registrados. Diagnósticos existentes continuam válidos.
- Teste adicionado para garantir que telemetria de requisição inclui modelo/uso sem expor prompt. Seleção direcionada: `.\.venv\Scripts\python.exe -m pytest backend/test_main.py backend/test_provider_diagnostics.py backend/test_transcriber.py backend/test_transcription_cache.py backend/test_media_utils.py backend/test_quality_audit.py backend/test_editorial_ai.py backend/test_ai_resilience.py backend/test_job_queue.py -q -o addopts= -p no:cacheprovider --basetemp=backend/.pytest-m15-final2 --tb=short` → **121 passed, 3 warnings em 5,76 s**. `compileall` também passou.
- VRAM de pico permanece `None`/não medida: não foi introduzido polling pesado nem dependência nova. A espera de fila ainda é logada, não incorporada ao payload do job, para não alterar o contrato da fila enquanto M01 aguarda decisão arquitetural.

## Auditoria incremental — compatibilidade `leo-version` (2026-12-15)

- Planejamento em `14_COMPATIBILIDADE_LEO_VERSION.md`. `develop` está em `37ac5af`; `leo-version` local e tracking `origin/leo-version` em `2d2bcc4`, um commit adiante do ancestral comum `37ac5af`; remoto não foi atualizado/consultado ao vivo. M08 e M15 permanecem no worktree, não no commit Leo. Alterações locais anteriores foram preservadas.
- O commit Leo altera seis arquivos: fila/testes, pin NumPy, setup Windows e novos diagnóstico GPU/guia. Conflito de conteúdo com o worktree em `backend/job_queue.py` (logs M15). Demais módulos prioritários e UXP não mudam no commit Leo, apesar de edições locais.
- Leo adia recuperação de `running` até aquisição da lease e verifica identidade de PID no Windows, cobrindo parcialmente o defeito M01. Não há fencing por tentativa, proteção de conclusão tardia, heartbeat/expiração, fechamento explícito ou health do worker; **M01 continua pendente**. WinError 32 não foi reinvestigado por execução.
- Instalação Leo exige Python 3.11, Node, FFmpeg e GPU CUDA; o transcritor atual admite CPU/auto. NumPy diverge (`2.5.3` atual versus `2.4.6` Leo). Diagnóstico GPU deve ser opcional para a equipe; confirmar matriz de versões, máquinas e possíveis alterações ainda não publicadas no computador Leo antes da integração.
- Apenas Git, buscas e leitura estática nesta etapa; nenhum teste, chamada externa ou integração executados. Próximo passo, somente mediante solicitação: integrar seletivamente com preservação de M08/M15, validar fila multiprocesso/rollback e instalar primeiro em estação piloto.

## Funcionalidade — Nivelamento Inteligente de Áudio (2026-12-15)

- Implementado fluxo independente `audio_leveling` na fila/API e aba UXP: análise, `loudnorm` isolado ou ganho adaptativo orientado por Silero VAD + `loudnorm` em duas passagens. Sem IA externa, mudança no corte ou alteração dos critérios de auditoria. WAV PCM 24 bits novo, canais/taxa/amostras verificados, cache aditivo e métricas M15. Instruções e limites em `docs/NIVELAMENTO_AUDIO.md`.
- A aplicação na timeline é **manual**; o painel oferece somente importação opcional no bin, sem prometer reconstrução de edição multiclipe ou desativação automática do original. Presets são candidatos não homologados. O VAD não separa fala e ruído simultâneos; o ganho adaptativo é limitado e não é denoiser. M01 permanece aberta, sem merge com Leo.
- Seleção final local com fixtures/mocks: `backend/test_audio_leveling.py`, `backend/test_main.py`, `backend/test_quality_audit.py`, `backend/test_job_queue.py` → **67 passed, 2 warnings em 7,18 s**; sintaxe UXP válida e **7 testes Node aprovados**. Não houve mídia real FIAP, Premiere real, escuta humana ou chamada paga.

- Ajuste de localização (2026-12-15): o WAV gerado e seu `.json` de cache passam a ser publicados na pasta da mídia selecionada, com sufixo `_nivelado_<hash>`; o original é preservado. Arquivos gerados anteriormente em `backend/audio_leveling_output/` não foram movidos ou apagados. O modo apenas analisar continua sem publicar WAV. Regressão local: 18 testes Python aprovados em 6,87 s e 1 teste UXP/Node aprovado.
