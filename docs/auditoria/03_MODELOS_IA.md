# Etapa 2 — Modelos de IA

## Conferência incremental da retomada — 2026-12-14

Os entregáveis e a evidência JSON foram recuperados do disco. Os SHA-256 dos seis módulos registrados (`editorial_ai`, `learning_agent`, `quality_audit`, `lettering_ai`, `mba_direction`, `main`) continuam iguais aos do experimento salvo. Nova importação local, sem inferência, confirmou as mesmas listas de modelos, endpoints NVIDIA/Ollama, níveis de thinking e limite de 10 chamadas descritos abaixo. `NVIDIA_LEARNING_MODEL` continua sem override local; google-genai 2.24.0 e httpx 0.28.1 permanecem instalados. Não se verificou o ambiente de um servidor já iniciado nem todas as dependências transitivas.

Não foram repetidos os testes ou a consulta documental: reutilizam-se os resultados anteriores, identificados como históricos desta auditoria, sem alegar nova execução ou disponibilidade atual dos provedores. Não houve alteração de produção. Os 91 registros simulados e as 7 verificações continuam disponíveis em `evidencias_modelos_mock.json`.

Data: 2026-12-14. Base: `37ac5af017acb7b0f9f0fa566a6896eba82e49b2`, incluindo alterações locais preexistentes. Leitura inicial: `CONTEXTO_AUDITORIA.md`, `01_ARQUITETURA.md` e `02_REGRAS_DE_NEGOCIO.md`. Esta etapa não refaz o mapeamento arquitetural nem modifica produção. Continuação operacional em `04_INTEGRACOES_E_FALLBACK.md`.

## Método e limites

Configuração obtida importando `editorial_ai` em processo novo, com dotenv/ambiente locais; somente identificadores e presença de credenciais foram consultados. Isso **não comprova a configuração de um servidor já iniciado**, disponibilidade atual, saldo ou permissão da conta. Nenhuma inferência real, sonda remota, download de modelo ou chamada paga foi executada. Documentação pública foi consultada sem credenciais. A orientação de descoberta NVIDIA foi usada; a listagem por npm falhou por permissão no cache e foi substituída pela consulta do catálogo público, sem instalação.

Evidências históricas: `backend/logs/backend.log` e `.1`, que antecedem este snapshot e não demonstram que o código atual ainda reproduza todos os defeitos. Não há envelope completo e correlação por tentativa suficientes para calcular faturamento ou atribuir toda falha ao raciocínio do modelo. Os números dos mocks são explicitamente sintéticos.

## Configuração efetivamente carregada

| Papel | Modelos, em ordem | Endpoint/transporte |
|---|---|---|
| Gemini áudio | `gemini-4-hydrogen`, `gemini-3-flash-preview`, `gemini-3.1-flash-lite` | Google GenAI SDK, Files API + generateContent |
| Gemini texto | `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `gemini-2.5-flash-lite` | `https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent` |
| Abertura rápida | `gemini-4-hydrogen`, `gemini-3-flash-preview`, `gemini-3.5-flash-lite` | Mesmo endpoint REST Google |
| Gemma | `gemma-4-31b-it`, thinking `minimal` | Mesmo endpoint Google; mesma credencial/quota potencialmente correlacionada |
| NVIDIA editorial | `z-ai/glm-5.3-flash`, `nvidia/nemotron-3.5-lightning-30b-a3b` | `https://integrate.api.nvidia.com/v1/chat/completions` |
| Ollama | `qwen2.5:3b` | `http://127.0.0.1:11434/api/generate` |
| Aprendizado cloud | default `nvidia/nemotron-3-ultra-550b-a55b` | NVIDIA chat/completions, cliente httpx separado |
| Laya | `Router()` sem modelo explícito nesta integração | Biblioteca local; modelo/artefatos efetivos não inicializados nesta auditoria |
| Transcrição | Whisper local, fora da cadeia LLM | Mantido no escopo arquitetural da etapa 1; sem benchmark nesta etapa |

Referências: `backend/editorial_ai.py:39`, `:81`, `:109`, `:525`, `:773`, `:1379`, `:1431`, `:1478`, `:1562`; `backend/learning_agent.py:12`, `:91`. Variáveis `NVIDIA_LEARNING_MODEL`, `NVIDIA_LEARNING_MAX_TOKENS` e `NVIDIA_LEARNING_TIMEOUT_SECONDS` ausentes no processo inspecionado: valem os defaults 1600 tokens/90 s, mas o ambiente cloud implantado não foi inspecionado. A presença de chaves Google/NVIDIA editorial foi confirmada, não sua validade. Bibliotecas locais: google-genai 2.24.0, httpx 0.28.1.

**Não ativos na lista editorial carregada:** Mistral Large 4 (`mistralai/mistral-large-4-1t-a52b`), Kimi K3 (`moonshotai/kimi-k3`), Gemini 3.8/3.5/3.6 Flash sem sufixo lite e Gemma 4 26B. Eles aparecem nos logs históricos, não devem ser tratados como configuração atual.

## Parâmetros versus documentação oficial

| Adaptador | Implementação atual | Conferência e consequência |
|---|---|---|
| Gemini áudio | Schema `discard/review`, 8192 saída, temperatura 0, thinking low; automatic function calling desabilitado | Schema ajuda a forma, não comprova julgamento editorial. Upload e geração não têm prazo explícito no cliente (`editorial_ai.py:773`, `:852`). |
| Gemini REST | MIME JSON, 8192 saída, thinkingLevel global low; sem schema por tarefa | Mesmo payload para famílias distintas. Há risco de incompatibilidade do thinkingLevel no caminho GenerateContent 2.5; documentação de Interactions e Firebase diverge em interface. Não foi produzido um HTTP 400 real nesta auditoria. |
| Gemma | MIME JSON, 8192, thinking minimal (ou override) | `minimal` desliga thinking e `high` liga segundo a documentação Gemma; não concluir que o modelo esteja gastando raciocínio com minimal. A sonda usa 256 tokens e **omite thinkingConfig**, portanto não representa a produção. |
| GLM | 16384, temperatura 0, seed 0, não streaming, reasoning_effort low, clear_thinking true; sem response_format | `low/high/max` e default max documentados. `clear_thinking` não é evidência de desligar raciocínio. Build anuncia structured output, mas a referência HTTP consultada não enumera response_format: o comentário “não aceita neste gateway” não fica comprovado nem refutado sem contrato específico. |
| Lightning | 16384, temperatura 0, seed 0, JSON object, enable_thinking false | Guia NIM documenta JSON mode; não equivale a garantir todos os parâmetros no endpoint hospedado. Referência hosted declara temperatura com mínimo **exclusivo 0**, enquanto o código envia 0: divergência documental concreta; rejeição real é hipótese. |
| Mistral Large 4 histórico | Entraria no perfil genérico JSON object/16384 | Identificador hospedado confirmado na documentação NVIDIA; não confundir com ID nativo `mistral-large-4`. Não foi reativado nem avaliado por qualidade. |
| Nemotron Ultra cloud | Function calling forçado, 1600, thinking true, force_nonempty_content true | Extensão enviada corretamente na raiz HTTP, não como `extra_body`. `force_nonempty_content` não garante proposta válida nem conclusão; parser ignora finish_reason. |
| Ollama | format json, num_ctx8192, temperatura0, não streaming | API aceita schema em format e expõe done/done_reason, tokens e durações; integração não aproveita esses sinais de término/telemetria. |

Fontes oficiais consultadas em 2026-12-14: [GenerateContent e finishReason](https://aistudio.google.com/api-reference/generate-content), [schema Gemini](https://aistudio.google.com/docs/structured-output), [thinking Gemini/Interactions](https://aistudio.google.com/docs/thinking), [restrição thinkingLevel do Gemini 2.5 no Firebase](https://firebase.google.com/docs/reference/js/ai.thinkingconfig), [Gemma na API Google](https://github.com/google-gemma/docs/blob/main/docs/deployment/gemini-api.md), [GLM e reasoning_effort](https://docs.api.nvidia.com/nim/reference/z-ai-glm-5-3-flash), [GLM hosted e capacidades](https://build.nvidia.com/z-ai/glm-5-3-flash/build), [contrato HTTP GLM](https://build.nvidia.com/z-ai/glm-5-3-flash/apireference), [contrato hosted Lightning](https://build.nvidia.com/nvidia/nemotron-3.5-lightning-30b-a3b/apireference), [JSON mode Lightning NIM](https://docs.nvidia.com/nim/large-language-models/2.0.10/get-started/advanced/get-started-nemotron-3.5-lightning), [Mistral hospedado](https://docs.api.nvidia.com/nim/reference/mistralai-mistral-large-4-1t-a52b), [Ultra e force_nonempty_content](https://docs.api.nvidia.com/nim/reference/nvidia-nemotron-3-ultra-550b-a55b), [Ollama generate](https://docs.ollama.com/api/generate). Não extrapolar documentação de implantação local para aceitação pelo gateway hosted.

## Problemas, causas e evidências por modelo

| Modelo/família | Evidência verificável | Conclusão e grau de certeza | Recomendação |
|---|---|---|---|
| Gemini Hydrogen/3 Flash/3.1 Lite | `backend.log:3327`, `:3330`, `:3333`, `:3337`: 503, mensagem de alta demanda | Indisponibilidade histórica confirmada. Causa interna exata do provedor não verificável. Cooldown de 600 s confirmado no código. | Prazo global, política por endpoint e preservação de fallback; não repetir imediatamente 503. |
| Gemini 3.5 Lite/3.1 Lite | `backend.log:3112`, `:3113`, `:3114`, `:3123` | Há respostas úteis e 503 no mesmo histórico; não são modelos permanentemente quebrados. | Métricas de sucesso editorial por tarefa, não só HTTP. |
| Gemini 2.5 Lite | `editorial_ai.py:1384` reutiliza thinkingLevel; documentação distingue interfaces | Compatibilidade pendente. Nenhuma prova de conectividade nesta sessão. | Perfil de parâmetros por versão/API; contrato autorizado antes de promoção. |
| Gemini via SDK | `editorial_ai.py:900`; mock MAX_TOKENS com parsed válido foi aceito | Lacuna de validação de término **confirmada localmente**. Não demonstra corte errado numa aula real. | Checar candidatos/término/bloqueio antes de aceitar parsed; falhar de modo conservador. |
| Gemma 31B | `backend.log:2595` registra 10491 tokens; `:2598` falha seguinte 429. `:2755` 8526 tokens; `:2758` falha seguinte 503; `:2830` 9007 tokens; `:2833` 503 | Consumo seguido de falha do conjunto confirmado. Não é prova de que o primeiro HTTP200 era inválido: falha de lote posterior pode descartar o trabalho já válido. Orquestração reproduzida com mock. | Reusar lotes válidos sem aplicar resultados incompletos como revisão integral. |
| Gemma 26B histórico | `backend.log.1:10165`, `:10566`: MAX_TOKENS | Truncamento registrado nesse modelo anterior, não transferível automaticamente ao 31B atual. | Contratos por modelo, medir tokens de saída/raciocínio separadamente. |
| GLM 5.3 Flash | `backend.log:86` timeout; `:2898` orçamento; `:3339` 5342 tokens, `:3340` 4822, `:3341` 5464 | Timeout e respostas com uso confirmado; hipótese de “todos os tokens em raciocínio sem resposta” não demonstrada nesses logs. Caso de conteúdo vazio é reproduzido em `test_provider_diagnostics.py`, com mock. | Medir conteúdo final, finish_reason e reasoning_tokens sem salvar raciocínio; ajustar reserva de saída e tarefa antes de trocar modelo. |
| Lightning 3.5 | `editorial_ai.py:1550`; mocks de length/JSON/schema; divergência temperatura documentada | Comportamento do adaptador confirmado. Disponibilidade, qualidade e consumo real atual não medidos. | Validar contrato hosted e qualidade editorial; não promovê-lo apenas por alegada velocidade. |
| Mistral Large 4 | `backend.log:40`, `:41`, `:86`: timeout; `:152`: 4579 tokens com resposta | Problema histórico, sem evidência de aposentadoria; fora da seleção atual. | Manter fora até avaliação controlada; não atribuir a ele o 410 do Kimi. |
| Kimi K3 histórico | `backend.log.1:2861`: HTTP410 com mensagem de fim de vida em 2026-10-15 | Causa histórica explicitamente informada pelo endpoint. Não configurado atualmente. | Desabilitação persistente por endpoint/modelo em 410 e aviso de manutenção. |
| Ollama Qwen2.5 3B | `backend.log:98`: WinError10061 no fallback local; `editorial_ai.py:1220` ignora done/done_reason | Recusa histórica confirmada; serviço parado/porta errada/firewall são hipóteses. Aceitação de envelope incompleto reproduzida em mock. | Verificação local de saúde/modelo antes do job; validar término; manter salvaguardas editoriais. |
| Ultra cloud | `learning_agent.py:81`, `:91`; mock arguments válido com length aceito | Parser não verifica truncamento. Validação de proposta continua posterior, mas não recupera o motivo de término. | Validar envelope antes do schema; registrar telemetria mesmo quando parser falha. |

## Tokens, descarte e qualidade

O limite atual é de **10 chamadas** por contexto; `.env.example:44` sugere 4. Não há teto global por tokens ou custo monetário. Os máximos 8192/16384 são limites configurados, não consumo medido. Cada retry reapresenta o prompt; um fallback de provedor pode reprocessar todos os lotes. Janelas completas são de 420 s, não de tokens, portanto densidade de fala e tamanho do prompt variam (`editorial_ai.py:695`).

Não somar indiscriminadamente `reasoning_tokens` aos completion_tokens: alguns provedores já incluem aquele valor neste total. `None` nos logs significa não informado, não zero. NVIDIA produção registra entrada/saída/total, mas não término nem decomposição de raciocínio. Gemini áudio não registra uso com a mesma granularidade do REST. Em timeouts o provedor pode ter processado a solicitação: não se conhece o consumo sem reconciliar request ID/fatura. Não foi calculado “custo desperdiçado” a partir desses dados incompletos.

Respostas podem ser descartadas por: HTTP/timeout; ausência de candidatos/conteúdo final; JSON inválido; término length/MAX_TOKENS; schema/índice/motivo editorial inválido; falha posterior de outro lote; recusa da aprovação remota de proposta local. São classes distintas. Relaxar validação para aproveitar tokens colocaria a preservação didática em risco. O plano é corrigir transporte/orquestração e tornar cobertura explícita, não diminuir a exigência editorial.

## Testes locais e rastreabilidade

- Suíte existente, sockets bloqueados: `test_editorial_ai.py`, `test_ai_resilience.py`, `test_provider_diagnostics.py` exceto endpoint que importa main, `test_cloud_learning.py`: **69 passed, 1 deselected**, 5,08 s; um aviso de depreciação em google.genai.types. O endpoint foi excluído para não inicializar worker de produção.
- `docs/auditoria/test_model_contracts.py`: **91 registros de contrato + 7 verificações de lacunas**. Dez modelos editoriais/históricos × nove cenários, mais Ultra cloud. Casos: válido, truncado com JSON íntegro, término ausente, JSON inválido, índice editorial inválido, final vazio, 503, 410 e timeout. São testes de caracterização: passar significa reproduzir o comportamento esperado, inclusive defeitos conhecidos.
- Saída persistida: `evidencias_modelos_mock.json`, com modelo, endpoint, HTTP simulado, tempo local, latência de provedor nula, tokens sintéticos, término, validações e falha. “Validação editorial” aqui é **contrato estrutural/índices**, não julgamento de qualidade de uma aula. Ultra exercita extração de ferramenta, não aprovação da proposta.
- O script bloqueia conexões por socket, substitui o transporte e o sleep; não reproduz rede, limites reais de conta nem desempenho. Os IDs Gemini áudio também são exercitados no adaptador REST isolado; o SDK tem verificações específicas de upload/503 e parser, não uma bateria multimodal por modelo.
- SHA-256 dos módulos centrais fica no JSON para detectar obsolescência após futuras alterações. Reprodução: `.\.venv\Scripts\python.exe docs/auditoria/test_model_contracts.py`. A execução sobrescreve apenas o artefato de evidência da auditoria.

Pendências: contrato hosted de parâmetros divergentes, conectividade atual, qualidade comparativa FIAP, distribuição de latência/tokens por lote e custo faturado. Exigem nova autorização para chamadas reais e dados representativos. Nenhuma seleção de modelo ou regra foi alterada.
