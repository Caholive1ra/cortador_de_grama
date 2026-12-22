# Etapa 2 — Integrações e fallback

Conferência incremental em 2026-12-14: relatório recuperado; os seis módulos com hash na evidência anterior não mudaram e a configuração local relevante foi reconferida sem chamadas de inferência. Mantidos os achados E2-01 a E2-06 e suas limitações. Não houve repetição de testes, nova medição de latência ou revalidação remota. A etapa permanece concluída, sem implementação das propostas e sem avanço à etapa seguinte.

Snapshot e inventário: `03_MODELOS_IA.md`. Somente investigação e recomendações; sem alterações de produção.

## Cadeias realmente executadas

| Fluxo | Seleção/fallback | Observação |
|---|---|---|
| Decupagem completa | Gemini áudio (3 modelos) → NVIDIA texto (GLM, Lightning) → Gemma texto → Laya → Ollama com aprovação remota | `editorial_ai.py:249`. Não passa pela lista Gemini textual depois de áudio nesse ramo. |
| Modo econômico | Gemini texto → NVIDIA → Gemma, sobre candidatos; depois Laya/Ollama | `editorial_ai.py:474`. Candidatos limitados, não revisão equivalente à integral. |
| Remotos proibidos | Ollama direto, sem aprovação remota | `editorial_ai.py:249`. Não confundir com fallback após falha de remotos. |
| JSON textual genérico | Gemini texto → NVIDIA → Gemma | `editorial_ai.py:1162`; retorna ao obter JSON, antes do schema específico do chamador. |
| JSON com fallback local | Ordem anterior → Ollama; opção preferir_gemma inverte a prioridade | `editorial_ai.py:1194`; existência da opção não prova uso em todos os fluxos. |
| Abertura rápida atual | Lista Gemini de abertura → reserva local do chamador | `editorial_ai.py:1244`, `main.py:824`. Não segue automaticamente Gemma/NVIDIA apesar do comentário de curadoria em outro helper. |
| Lettering | Gemini → NVIDIA → Gemma → Ollama → cobertura local | `lettering_ai.py:24`, `:37`. Schema da tarefa é posterior; erro editorial não necessariamente tenta o próximo remoto. |
| Auditoria de repetições | Candidatos locais em lotes de 12 → JSON remoto/local → validação → partial/completed | `quality_audit.py:332`; encerra após duas falhas acumuladas de lote, preservando evidências locais. |
| Direção visual MBA | Gemini textual com frames, até 3 modelos | `mba_direction.py:66`; usa `_request_url` diretamente, sem orçamento/retry/cooldown central. |
| Aprendizado cloud | Ultra via httpx → validar proposta → uma reparação de schema → avaliação | `learning_agent.py:91`, `cloud_worker.py:145`. Não participa da cadeia editorial nem do mesmo orçamento. |

O fallback textual completo tem argumento `fallback_provider`, mas as chamadas atuais em `editorial_ai.py:273` e `:278` não o passam. A existência do recurso e mensagens históricas de recuperação por lote não significam que o fluxo atual o use.

## Achados prioritários

### E2-01 — Perda do trabalho válido entre lotes (alta, confirmada)

`_decidir_cortes_textuais_completos` acumula decisões em memória; se um lote falha, retorna decisão vazia e status failed (`editorial_ai.py:695`). O próximo provedor começa novamente. Mock: primeiro lote aprovado, segundo falha → decisão retornada vazia, apesar de um batch ok no diagnóstico. O histórico Gemma com tokens seguidos de 429/503 é compatível com esse mecanismo (`backend.log:2595`, `:2598`), sem precisar supor JSON inválido no primeiro lote.

Correção proposta: checkpoints de lotes validados, por assinatura de entrada/prompt/perfil; fallback somente para pendentes. Manter regra de não apresentar revisão parcial como integral. A política de aplicar cortes de lotes parciais precisa de decisão editorial explícita; não está autorizada nesta auditoria.

### E2-02 — Orçamento bloqueia fallbacks e não é verdadeiramente global (alta, confirmada)

`editorial_ai.py:178`, `:198`, `:963`: cada tentativa consome uma unidade, inclusive a que termina em timeout/HTTP. O limite por contexto não reserva chamadas para modelos seguintes. Log `backend.log:2898`, `:2901`: NVIDIA esgota orçamento e Gemma é bloqueado. Mock com limite 1 reproduz bloqueio antes da segunda chamada. Mensagem “continuando com Ollama” pode ser enganosa: proposta Ollama no ramo remoto precisa de aprovação remota (`editorial_ai.py:295`), que também pode estar sem orçamento.

`main.py:537` delimita a classificação; `quality_audit.py:346` cria orçamento próprio. Abertura/lettering não envolvem sua chamada nessa proteção; MBA e aprendizado usam outros transportes. Upload/delete do Gemini não são contabilizados. Não existe teto único de tempo/tokens por operação atravessando todos esses componentes.

Correção proposta: orçamento por job que distinga tentativas, tokens previstos/observados e prazo restante; reservar capacidade para ao menos um fallback qualificado e para aprovação final quando necessária. Identificar exaustão como budget_exhausted, não falha do modelo. Não aumentar o limite isoladamente: pode apenas aumentar o tempo de fila e repetir conteúdo.

### E2-03 — Validação de conclusão desigual (alta, confirmada)

- REST Google rejeita MAX_TOKENS/SAFETY e texto vazio (`editorial_ai.py:1256`); NVIDIA rejeita finish_reason diferente de stop/None (`:1478`). São proteções úteis, não defeitos por rejeitarem HTTP200.
- Gemini SDK aceita parsed/text sem checar finish_reason (`:900`). Mock com MAX_TOKENS + JSON válido foi aceito.
- Ollama ignora done/done_reason (`:1220`, `:1562`); mock done=false e JSON válido foi aceito.
- Aprendizado extrai arguments JSON sem conferir length (`learning_agent.py:81`); mock confirmou. Validação posterior de schema não identifica truncamento de um objeto ainda sintaticamente íntegro.
- REST Google/NVIDIA aceitam término ausente. O contrato Google informa que finishReason vazio pode indicar geração não encerrada; não basta confiar em JSON válido. Ver fonte em `03_MODELOS_IA.md`.

Correção proposta: envelope normalizado e validação de término antes do parser. Não “consertar” JSON truncado para autorizar cortes; reduzir tamanho do lote ou solicitar nova resposta dentro de orçamento explícito. Não usar texto de raciocínio como resposta final.

### E2-04 — Cooldown parcial, não um circuit breaker uniforme (alta, confirmada)

503 registra 600 s de cooldown, sem retry imediato (`editorial_ai.py:954`). Somente Gemini áudio/REST consulta essa memória antes de chamar. Mocks mostram NVIDIA e Gemma chamando mesmo com cooldown ativo. Não há estado compartilhado entre processos, janela de falhas, half-open coordenado ou bloqueio persistente por 410. Timeouts repetidos não abrem esse circuito. MBA ignora o mecanismo.

Correção proposta: estado por provedor/endpoint/modelo/classe de erro; 503 temporário, 429 conforme quota, 401/403 configuração, 410 aposentadoria. Uma tentativa de recuperação coordenada; não impedir um modelo saudável por erro de outro. Monitoramento passivo e sondas opt-in com orçamento próprio.

### E2-05 — Validação semântica acontece depois da escolha do provedor (média/alta, confirmada)

Um HTTP200 com objeto JSON mas índice 999 passa pelo adaptador e falha em `_validar_indices_resposta` (`editorial_ai.py:1140`). Mocks registram ambas as etapas separadamente. Em vários fluxos a falha acontece fora da cadeia de fallback; pode descartar o lote/fluxo em vez de consultar o próximo modelo. Schema editorial também não é comprovação de qualidade: requer preservar exemplos, reforços e explicações, conforme etapa 1.

Correção proposta: chamar validadores específicos da tarefa dentro da unidade de tentativa/fallback, sem relaxar motivos permitidos, índices ou salvaguardas; rastrear transport_error, parse_error, finish_error, schema_error, editorial_rejection e budget_exhausted separadamente. Índices de corte não são autorização de exclusão automática da timeline.

### E2-06 — Sonda não representa a chamada real (média, confirmada)

`editorial_ai.py:1281`: Gemini default é Hydrogen, mas allowlist usa modelos textuais. No ambiente atual retorna executed=true/allowed_model=false sem chamar transporte; reproduzido por mock. Gemma diagnóstico omite thinkingConfig e reduz saída para 256. NVIDIA também usa 256, não 16384. Timeout diagnóstico45 não corresponde à produção. “Falhou na sonda” não prova indisponibilidade com o payload editorial.

Correção proposta: separar requested/executed e teste de conectividade de teste de contrato editorial; reutilizar perfil de parâmetros real, com entrada sintética pequena e saída suficiente. Registrar conclusão, uso e motivo de rejeição, sem transcrição, credenciais ou raciocínio bruto.

## Latência, retries e filas

| Caminho | Valores no código | Tempo nominal de duas tentativas, se ambas atingirem timeout |
|---|---|---|
| Gemini REST | 120 s → 60 s, espera normalmente2 s | 182 s/modelo |
| NVIDIA / Gemma | 180 s → 60 s, espera normalmente2 s | 242 s/modelo |
| Gemini áudio SDK | Sem timeout explícito e sem segunda operação com prazo reduzido | Não há limite total demonstrável pelo código da aplicação |
| Ollama | urllib180 s, sem retry nesse helper | 180 s/chamada |
| MBA | 120 s/modelo, até3 | 360 s nominais |
| Cloud Ultra | httpx90 s; reparação pode repetir | Até180 s nominais + processamento/transportes cloud |

Referências: `editorial_ai.py:963`, `:1379`, `:1431`, `:1478`, `:1594`; `mba_direction.py:86`; `learning_agent.py:107`. Os valores urllib/httpx são timeouts de operações de transporte, **não um deadline absoluto de job**. DNS, upload, leitura progressiva, processamento local e chamadas adicionais impedem interpretá-los como garantia de duração máxima.

Exemplo derivado, não benchmark: num helper textual sem limite de chamadas, três Gemini + dois NVIDIA + Gemma esgotando duas tentativas custariam nominalmente `3×182 + 3×242 = 1272 s` (21min12s), antes do Ollama. Com limite10, nesse mesmo cenário os três Gemini e os dois NVIDIA consumiriam tudo, 1030 s nominais (17min10s), sem tentar Gemma. A decupagem completa tem cadeia diferente, começando por áudio.

O retry permite duas tentativas para 429/500/502/504 e erros de transporte reconhecidos, não para erro de JSON. 503 vai imediatamente ao fallback. Retry-After numérico é limitado a30 s, datas HTTP não são interpretadas; não há jitter central. Isso pode tentar antes do permitido pelo servidor. Quota diária identificada em mensagem interrompe retries/alternância Gemini. Erros HTTP não transitórios, inclusive410, não são repetidos dentro da tentativa, mas podem reaparecer em futuros lotes/jobs.

SDK instalado: `.venv/Lib/site-packages/google/genai/_api_client.py:248` transforma timeout ausente em None; `:562` usa uma tentativa se retry_options=None. Não foi encontrada prova de cinco retries automáticos nesta configuração; a constante5 só vale quando opções de retry são fornecidas. Não atribuir latência a retries ocultos sem evidência. O áudio continua sem deadline explicitamente definido pela aplicação.

Evidência temporal histórica: Mistral em `backend.log:40` anuncia retry às14:56:03.780 e falha às14:57:06.033, intervalo62,253 s compatível com backoff2+timeout60. Isso não mede a primeira tentativa nem isola latência de inferência. GLM em `:3339`–`:3341` registra respostas separadas por74,227 s e79,895 s; são intervalos entre eventos, não percentis de serviço. O worker único da arquitetura agrava o impacto de esperas sequenciais; não foi executado benchmark de fila.

## Revisão parcial e cache

Auditoria de repetições (`quality_audit.py:332`) considera completo somente quando todos os candidatos entram em reviewed_ids. Respostas incerta, IDs ausentes e falhas produzem partial; duas falhas acumuladas interrompem o restante. Isso é degradação conservadora e não necessariamente bug. Falha de schema após HTTP200 não dispara o fallback remoto interno já encerrado. Recomenda-se expor contagem revisada/total, causas e proveniência, mantendo achados locais e revisão humana.

Cache existente de decupagem evita refazer resultados concluídos; a etapa1 já demonstrou ausência de perfil/versão das regras na chave. Não foi refeito esse experimento. Para cache por lote proposto, incluir perfil, regras aprovadas, versão de prompt/schema/adaptador, modelo e entrada canônica. Não guardar falhas como sucesso nem usar sucesso de um perfil em outro. Definir invalidação e prazo de retenção sem armazenar segredos. O cache não deve esconder mudança de qualidade ou contrato do provedor.

## Plano de correção proposto, sem implementação

| Prioridade | Ação | Critério de aceitação |
|---|---|---|
| P0 | Uniformizar término/envelope e validação por tarefa | Truncado, vazio e índice inválido nunca autorizam corte; teste para cada transporte, inclusive SDK/cloud. |
| P0 | Preservar lotes válidos e explicitar cobertura | Falha no lote N não repete os anteriores; parcial nunca é rotulado integral. |
| P0 | Deadline e orçamento com reserva de fallback | Simulações de timeout/503 terminam no prazo contratado e não esgotam silenciosamente a aprovação final. |
| P1 | Perfis por modelo/endpoint e contrato versionado | Aceitação de parâmetros comprovada; sem extrapolar NIM local para hosted; mudanças de modelo passam por corpus FIAP. |
| P1 | Circuit breaker e rate limit consistentes | Cooldown funciona em todos os adaptadores; Retry-After respeitado;410 não reaparece em cada job; estado observável. |
| P1 | Cache seguro por lote/perfil/configuração | Mudança de perfil/regra invalida o resultado; somente sucesso validado é reaproveitado. |
| P1 | Telemetria e sonda fiel | job/lote/attempt, modelo/endpoint, duração, HTTP, finish, tokens input/output/reasoning, validações e motivo de fallback; contabilização também em rejeições. |
| P2 | Escolha orientada por qualidade e disponibilidade | Corpus aprovado mede preservação didática, falsos cortes e retakes; velocidade/tokens só decidem entre alternativas editorialmente aceitáveis. |

Não recomendar mudança de modelo simplesmente por tamanho/velocidade. Tampouco remover aprovação remota do Ollama para contornar orçamento: seria alteração de regra de negócio. Recomendações são propostas para aprovação futura.

## Reprodução e encerramento

Contratos isolados e evidências: `test_model_contracts.py`, `evidencias_modelos_mock.json`. Resultado final: 91 registros +7 verificações; suíte existente69 aprovados/1 excluído. O bloqueio de socket impede inferência acidental. Para a seleção existente foi usado `pytest.main` sob patches de `socket.socket.connect` e `socket.create_connection`, com argumentos `backend/test_editorial_ai.py backend/test_ai_resilience.py backend/test_provider_diagnostics.py backend/test_cloud_learning.py -k not endpoint_de_diagnostico -q -o addopts= -p no:cacheprovider --basetemp=backend/.pytest-auditoria-etapa2`.

Limitações restantes: não se confirmou contrato hosted em execução, estado atual do Ollama, ambiente cloud implantado, faturamento nem qualidade comparativa. Logs antigos podem refletir código diferente. Pendências de concorrência SQLite e cache da etapa1 permanecem registradas, sem nova investigação nesta etapa. Etapa2 concluída no escopo de auditoria local; nenhuma etapa seguinte iniciada.
