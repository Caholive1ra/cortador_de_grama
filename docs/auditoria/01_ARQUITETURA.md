# Etapa 1 — arquitetura e fluxos

Estado examinado em 2026-12-14: commit `37ac5af017acb7b0f9f0fa566a6896eba82e49b2` mais alterações locais não commitadas. Descreve-se a árvore de trabalho observada. Nenhum código funcional foi alterado.

## Mapa de módulos

| Camada | Papel e dependências | Evidência |
| --- | --- | --- |
| Painel UXP | Seleciona mídia, chama API local, importa XML, acompanha jobs e altera a sequência Premiere. | `premiere_plugin/manifest.json:1`, `premiere_plugin/main.js:5`, `premiere_plugin/main.js:86`, `premiere_plugin/main.js:492`, `premiere_plugin/main.js:814` |
| API local | Orquestra corte, abertura, lettering, auditoria, motion, diagnóstico, aprendizado e fila. | `backend/main.py:19`, `backend/main.py:106`, `backend/main.py:349`, `backend/main.py:1005` |
| Mídia/transcrição | FFmpeg/FFprobe, sincronização por áudio, Faster-Whisper e cache. | `backend/media_utils.py:17`, `backend/audio_sync.py:102`, `backend/transcriber.py:99`, `backend/transcription_cache.py:31` |
| Decisão editorial | Regras determinísticas, IA/fallback, regras aprovadas em cache, revisão de retakes. | `backend/logic_engine.py:37`, `backend/editorial_ai.py:249`, `backend/editorial_config.py:7`, `backend/retake_review.py:124` |
| Saída | Direção de câmera para videocast e geração de FCP XML multicâmera. | `backend/camera_director.py:69`, `backend/xml_generator.py:23` |
| Fluxos auxiliares | Abertura, lettering, auditoria técnica do render e briefing de motion. | `backend/opening_highlights.py:242`, `backend/lettering_ai.py:18`, `backend/quality_audit.py:50`, `backend/motion_briefing.py:20` |
| Dados/aprendizado | Fila SQLite, caches, comparação de XML, banco local, outbox cloud. | `backend/job_queue.py:32`, `backend/editorial_cache.py:15`, `backend/learning_feedback.py:23`, `backend/learning_bank.py:100`, `backend/cloud_learning.py:22` |
| Serviço cloud | Recebe métricas agregadas, usa Supabase e NVIDIA para propostas avaliadas antes da publicação. | `backend/cloud_worker.py:23`, `backend/cloud_worker.py:67`, `backend/cloud_worker.py:96`, `backend/learning_agent.py:118` |

Módulos de apoio: `backend/lettering_context.py:197` filtra e ancora sugestões de lettering; `backend/mba_direction.py:26` sugere direção visual para auditoria MBA; `backend/validate_opening.py:12` valida abertura por script; `backend/diagnose_gemini.py:10` e `backend/diagnose_nvidia.py:8` são utilitários de diagnóstico; `backend/migrations/001_cloud_learning.sql:2` define o esquema Supabase; `backend/editorial_cache.py:15` e `backend/transcription_cache.py:15` isolam as chaves de cache. `backend/fixtures/retake_abertura_real.json` contém caso de teste para retakes, consumido por `backend/test_retake_review.py:15`.

## Fluxos e integrações

1. Painel envia uma das cinco tarefas pesadas a `/jobs`; o worker executa a função correspondente e o painel consulta o progresso (`premiere_plugin/main.js:492`, `backend/main.py:1009`).
2. No corte, a API lê metadados, sincroniza fontes, transcreve com cache, classifica segmentos, escolhe câmera para videocast, grava XML e diagnóstico ao lado do PGM (`backend/main.py:407`, `backend/main.py:439`, `backend/main.py:501`, `backend/main.py:541`, `backend/main.py:578`, `backend/main.py:588`). Embora o valor padrão da API rejeite fonte opcional sem sincronismo, o painel envia `skip_unsynced_sources=true` em ambos os perfis (`premiere_plugin/main.js:150`, `premiere_plugin/main.js:167`).
3. O painel importa o XML. A exclusão de clipes desativados da timeline é uma ação posterior, confirmada pelo editor e reversível no Premiere (`premiere_plugin/main.js:86`, `premiere_plugin/main.js:814`). A descrição histórica em `PROJECT_CONTEXT.md` de que a máquina não deleta mídia refere-se aos arquivos brutos; o fluxo atual remove itens da sequência.
4. A edição humana alimenta comparação de XML e feedback local. A outbox opcional envia métricas agregadas; configurações aprovadas são baixadas entre jobs e lidas do cache durante o corte (`backend/main.py:1095`, `backend/cloud_learning.py:55`, `backend/cloud_learning.py:137`, `backend/editorial_config.py:7`).

Integrações: Premiere UXP e API local em `http://localhost:8000` (`premiere_plugin/main.js:5`); FFmpeg/FFprobe e Whisper locais (`backend/media_utils.py:17`, `backend/transcriber.py:99`); Ollama/Laya locais e Gemini/Gemma/NVIDIA remotos opcionais (`backend/editorial_ai.py:39`, `backend/editorial_ai.py:43`, `backend/editorial_ai.py:249`); serviço cloud, Supabase e GitHub Actions (`backend/cloud_worker.py:58`, `.github/workflows/cloud-learning-worker.yml:3`, `render.yaml:1`). Gemini pode receber upload temporário de áudio (`backend/editorial_ai.py:793`). Nenhuma integração remota foi chamada nesta auditoria.

## Comunicação e execução dos workers

O manifesto UXP libera rede somente para `http://localhost:8000` (`premiere_plugin/manifest.json:36`). O painel faz `GET /health`, envia JSON por `POST /jobs`, recebe o ID, consulta `GET /jobs/{id}` em intervalos de 1,2 s e oferece cancelamento/repetição pelos endpoints da fila (`premiere_plugin/main.js:30`, `premiere_plugin/main.js:492`, `premiere_plugin/main.js:516`, `premiere_plugin/main.js:443`, `backend/main.py:1070`). A API local permite origens de loopback e origem `null` do painel UXP (`backend/main.py:90`). Há também endpoints diretos de operação; o painel usa a fila para as tarefas pesadas (`backend/main.py:349`, `backend/main.py:686`, `backend/main.py:812`, `backend/main.py:919`, `premiere_plugin/main.js:183`, `premiere_plugin/main.js:569`).

`main.py` instancia a fila SQLite e inicia o worker em thread ao carregar o módulo (`backend/main.py:1005`, `backend/main.py:1026`). Ele executa um job por vez, com prioridade numérica menor primeiro, e persiste status/progresso/resultado (`backend/job_queue.py:32`, `backend/job_queue.py:163`, `backend/job_queue.py:246`). O worker cloud é outro processo/aplicação: Render expõe a API (`render.yaml:1`), e GitHub Actions agenda `run_once` a cada 15 minutos para consumir um job de aprendizado (`.github/workflows/cloud-learning-worker.yml:3`, `.github/workflows/cloud-learning-worker.yml:39`, `backend/cloud_worker.py:131`). Esta separação evita colocar a chave service role no plugin (`backend/cloud_worker.py:1`).

## Persistência, dependências e configuração

| Recurso | Local e comportamento |
| --- | --- |
| Fila local | `backend/job_data/jobs.sqlite3`; inicialização, lease e estados em `backend/job_queue.py:35`, `backend/job_queue.py:48`, `backend/job_queue.py:211`. |
| Transcrição | `backend/transcription_cache/`, chave baseada em caminho, tamanho, mtime, duração e modelo/dispositivo; TTL padrão de 30 dias (`backend/transcription_cache.py:11`, `backend/transcription_cache.py:15`). |
| Decisão editorial | `backend/ai_cache/`, assinatura de fonte, transcrição e configuração parcial; TTL padrão de 30 dias (`backend/editorial_cache.py:11`, `backend/editorial_cache.py:15`). |
| Feedback/outbox | JSON em `backend/learning_data/`, outbox SQLite e cache JSON de configuração aprovada (`backend/learning_feedback.py:20`, `backend/cloud_learning.py:22`). |
| Artefatos | XML e diagnóstico ficam junto ao PGM; outros fluxos escrevem XML, marcadores ou briefing junto às entradas (`backend/main.py:588`, `backend/motion_briefing.py:30`). Logs rotativos ficam em `backend/logs/` (`backend/main.py:48`). |
| Dependências | API local: FastAPI/Uvicorn, Faster-Whisper, PyAV, NumPy, SDK Google, Laya e pacotes CUDA no Windows (`backend/requirements.txt:1`). Serviço cloud instala conjunto menor FastAPI/Uvicorn/httpx (`backend/requirements-cloud.txt:3`). FFmpeg/FFprobe e Premiere são dependências de execução fora desses requirements (`backend/media_utils.py:17`, `premiere_plugin/manifest.json:8`). |
| Configuração | `.env.example:3` documenta chaves/modelos/provedores, limites de chamadas, TTLs, timeout FFmpeg e cloud opcional; `editorial_ai.py` carrega `.env` (`backend/editorial_ai.py:35`). `pytest.ini:1` configura diretório temporário e desliga cache do pytest. `render.yaml:1` e o workflow cloud separam variáveis e secrets do serviço. |

## Componentes críticos e pontos únicos de falha

- O PGM, sua trilha de áudio e o FFmpeg são pré-condições do corte; falhas de leitura/sincronização impedem ou reduzem a saída (`backend/main.py:407`, `backend/main.py:440`, `backend/media_utils.py:17`). O Whisper local é a fonte única de transcrição neste pipeline, com fallback de GPU para CPU, mas sem transcritor alternativo (`backend/transcriber.py:99`, `backend/transcriber.py:129`).
- A fila SQLite e seu worker único concentram operações pesadas; status incorreto, lease presa ou banco indisponível podem afetar todos os fluxos da fila (`backend/main.py:1005`, `backend/job_queue.py:200`).
- O Premiere ativo é necessário para importar XML e aplicar ações na timeline; testes com mocks não validam a API UXP em projeto real (`premiere_plugin/main.js:86`, `premiere_plugin/main.js:814`).
- Provedores editoriais têm cadeia de fallback; indisponibilidade remota não é, por si só, falha total, mas pode reduzir a análise a regras locais. A ordem detalhada e a qualidade dos modelos ficam para etapa própria (`backend/editorial_ai.py:249`, `backend/logic_engine.py:59`).
- Cloud learning é opcional para concluir feedback local, mas Supabase e o agendamento do worker são pontos únicos para sincronizar e publicar novas configurações (`backend/main.py:1122`, `backend/cloud_learning.py:98`, `backend/cloud_worker.py:58`).

## Riscos iniciais

| Prioridade | Evidência e interpretação |
| --- | --- |
| Alta | A inicialização da fila marca todos os jobs `running` como `interrupted` antes de conferir a lease do worker (`backend/job_queue.py:48`, `backend/job_queue.py:84`, `backend/job_queue.py:200`). Reprodução isolada observou a transição após construir uma segunda instância, mas falta validação em processos reais. |
| Alta | A assinatura do cache editorial não inclui tipo de projeto nem versão/conteúdo das regras cloud (`backend/editorial_cache.py:15`, `backend/editorial_cache.py:37`, `backend/main.py:515`, `backend/editorial_ai.py:623`). Isso permite hipótese de reaproveitamento entre perfis/regras; falta reproduzir uma decisão incorreta. |
| Média | Configuração cloud é regravada diretamente em JSON (`backend/cloud_learning.py:157`); leitura parcial sob concorrência/queda é hipótese não demonstrada. |
| Média | A API aceita caminhos locais e grava artefatos junto à mídia (`backend/main.py:106`, `backend/main.py:588`); validar limites e isolamento local em etapa própria. Nenhum acesso indevido foi demonstrado. |
| Média | Auditoria técnica admite resultado parcial e não checa fatos contra fontes externas (`backend/quality_audit.py:77`, `backend/quality_audit.py:134`). Revisão humana permanece necessária. |
| Média | O painel envia `skip_unsynced_sources=true` para ambos os tipos de projeto (`premiere_plugin/main.js:150`, `premiere_plugin/main.js:167`); uma fonte opcional pode ser omitida após falha de sincronismo. Verificar clareza do aviso e cobertura dos testes, sem mudar a regra nesta etapa. |

## Testes e limites

Busca estática encontrou 22 arquivos `backend/test_*.py` e 232 funções de teste, além de quatro arquivos UXP `test_*.cjs`. Abrangem regras editoriais, XML, fila, provedores com mocks, feedback e painel. Isso não é percentual de cobertura; não foi identificada configuração de coverage em `pytest.ini:1` nem workflow de testes em `.github`. Os testes UXP usam mocks/inspeção de código (`premiere_plugin/test_panel_structure.cjs:1`) e não substituem Premiere real.

Na árvore atual, passaram 104 casos Python selecionados (90 centrais, nove editoriais simulados e cinco da API) e seis testes UXP; comandos em `CONTEXTO_AUDITORIA.md`. Não houve execução com mídias longas FIAP, Premiere real, cloud ou provedores. Estado de produção e conjunto editorial de referência não foram validados.
