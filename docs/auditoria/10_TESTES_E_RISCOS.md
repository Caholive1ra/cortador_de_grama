# Etapa 5 — Testes de resiliência e riscos

Data: 2026-12-14. Relatório incremental baseado no código atual e nas etapas anteriores. Nenhuma alteração funcional.

## Testes executados nesta etapa

| Execução | Resultado | O que sustenta | O que não sustenta |
|---|---:|---|---|
| pytest backend/test_job_queue.py backend/test_xml_generator.py backend/test_cloud_learning.py backend/test_cloud_worker.py backend/test_transcription_cache.py backend/test_editorial_cache.py -q | 37 passed | Contratos locais atuais de fila simples, XML gerado, cache/outbox, autenticação cloud e cache de transcrição. Mocks impedem chamadas reais de rede. | Não cobre duas instâncias com worker ativo, crash em subprocesso, Windows file-lock, disco cheio ou disputa de escrita real. |
| pytest backend/test_motion_briefing.py backend/test_quality_audit.py backend/test_main.py -q -k "rejeita_xml_com_entidade_externa or aceita_doctype_simples_do_premiere or entrega_parcial_quando_audio_e_imagem_falham or backend_local_responde_sem_token or cors_libera_origem_do_plugin or auditoria_de_qualidade_retorna_achados" | 6 passed, 42 deselected | Rejeição de entidade/DTD externa no parser motion, aceitação do DOCTYPE simples Premiere, auditoria parcial com achados e endpoints locais selecionados. | Não cobre XML malicioso nos leitores da auditoria/aprendizado, interação API/worker ou controle de acesso em todos endpoints. |

Total: **43 testes aprovados** em seleções locais e de baixo custo. As duas execuções emitiram os mesmos dois avisos de depreciação da combinação Starlette TestClient/httpx. Não houve chamada paga/externa. Não se repetiram os 26 testes Python/6 UXP ou suítes mais amplas das etapas anteriores; os testes não revalidam as alterações funcionais presentes no worktree todo.

## Matriz de riscos priorizada

| Prioridade | Risco | Probabilidade / impacto | Evidência / incerteza |
|---|---|---|---|
| P0 — confiabilidade | Segunda instância reclassifica running antes de confirmar lease; retry/conclusão concorrente pode duplicar ou sobrescrever estado. | Probabilidade não quantificada; impacto alto (trabalho e estado incorretos). | Ordem do código confirmada (job_queue.py:84-92, 200-245, 266-281); observação histórica com owner PID ativo. Dano em execução real ainda não provado. |
| P0 — resultado enganoso | Auditoria retorna HTTP/resultado success enquanto verificações estão indisponíveis; fila grava succeeded. | Certo quando ocorre falha tratável; impacto médio/alto se painel/operador interpretar como auditoria integral. | quality_audit.py:80-137, main.py:974-985, job_queue.py:272; teste atual garante aviso e partial_checks, não tradução do status no UXP. |
| P1 — superfície local | Rotas sem autenticação e payloads de caminho local mais fila sem limite prático. | Requer acesso local/navegador ao loopback; impacto alto em confidencialidade/consumo de recursos. | CORS não equivale a autenticação; main.py:92-98,1048-1062,1229. Health sem token está testado; autorização dos demais endpoints não está. |
| P1 — integridade de artefato | Escrita direta pode deixar XML/JSON parcial em disco cheio, cancelamento do processo ou falha durante gravação. | Baixa a média; impacto alto se artefato incompleto for importado/entregue. | Padrão de escrita direta confirmado; falha não reproduzida. |
| P1 — privacidade | Logs/resultados locais contêm caminhos; alguns diagnósticos armazenam transcrição. Conteúdo editorial pode ser enviado a provedores conforme configuração existente. | Dependente de permissões/compartilhamento e provedor; impacto alto para mídia confidencial. | Caminhos e diagnósticos confirmados. .env ignore/tracking conferido sem leitura; integração cloud declara payload agregado. Retenção efetiva e permissões do host não auditadas. |
| P1 — XML/arquivos não confiáveis | Parsers sem limite consistente e PPTX/PDF/XML grandes ou estruturados adversarialmente podem consumir memória/tempo. | Não demonstrado; impacto potencial de indisponibilidade ou rejeição tardia. | Um leitor impõe 50 MiB e bloqueia DTD externo; outros usam ET.parse sem limite explícito. |
| P1 — recuperação e filesystem | SMB indisponível/arquivo movido pode falhar tarde; timeout de FFmpeg de 3600s pode reter worker serial. | Dependente do ambiente; impacto alto em fila parada. | Valor default confirmado; não foi reproduzido em share. WinError 32 da etapa anterior segue hipótese sem root cause. |
| P1 — persistência opcional | Cache de config cloud grava JSON sem atomicidade; outbox SQLite é melhor preservada, mas locking em múltiplos processos não foi testado. | Falha/corrida hipotética; impacto médio (usar config antiga/sem config ou retry). | cloud_learning.py:145-160; testes cobrem indisponibilidade de rede/outbox, não concorrência ou kill no meio da gravação. |
| P2 — compatibilidade | Dependências transitivas e versões entre desktop/cloud/UXP podem divergir. | Depende do processo de instalação; impacto de médio a alto em update. | Requirements fixam dependências diretas, sem lockfile observado; sem matriz de máquinas/Premiere. |

## Plano mínimo de regressão recomendado

### P0 — preservar job e evitar perda/duplicação

1. **Duas instâncias do mesmo DB:** instância A adquire lease e mantém tarefa bloqueada por evento; B instancia fila, tenta start e consulta job; provar que B não muda running. Então liberar A e verificar uma única conclusão.
2. **Worker perdido/reinício:** encerrar subprocesso durante fase e após gravação de resultado; reiniciar; garantir que apenas owner morto com lease expirada vira interrupted, e nunca succeeded sem resultado integral.
3. **Retry e finalização tardia:** marcar interrupção/retry enquanto A termina; update da tentativa antiga deve ser rejeitado por owner/generation. Assert de uma única execução por job/artefato.
4. **SQLite Windows:** repetir teste em subprocesso Windows com conexões, thread e WAL/default journal, fechamento explícito, coleta e cleanup; registrar arquivo/handle que causa WinError 32. Até reproduzir, causa permanece desconhecida.
5. **Contrato sem quebra:** manter status legados (queued, running, succeeded, failed, cancelled, interrupted) e testar campo aditivo no resultado: completion_state=complete|partial, unavailable_checks, retry_after/motivo. queued representa aguardando nova tentativa; failed, cancelled e interrupted continuam distintos.

### P1 — falhas externas e resultados incompletos

6. Mock por API para offline/connect timeout/read timeout, HTTP 401/410/429/503/5xx, resposta 200 inválida, JSON truncado, finish incompleto, mudança de schema/parâmetro e fallback esgotado; assert em status, número de tentativas, deadline, uso de orçamento, não duplicação de operação e motivo sanitizado.
7. Falha de chave expirada e Ollama offline sem credencial real: mock de resposta e garantir fallback permitido, estado partial/failed correto e indicação de provedor realmente usado.
8. Revisão IA parcial: falhar lote do meio após lotes válidos; verificar checkpoint, não perder análises concluídas, não chamar parcial de integral e não liberar cortes de resposta incompleta.
9. Cloud: token ausente/incorreto, Supabase 401/429/503/timeout, duplicação de idempotency key e reinício com outbox pendente; nenhuma transcrição, XML, caminho ou observação textual no payload. Testes existentes cobrem parte dessas condições com mocks.

### P1 — arquivos, XML, cache e segurança

10. Arquivo desaparece após enqueue, permissão negada, mídia truncada/corrompida, tamanho acima do limite, disco cheio e pasta SMB indisponível; confirmar erro acionável, timeout limitado, cleanup e retomada de outros jobs.
11. XML em cada leitor: válido, truncado, namespace inesperado, DTD simples/externo, entidade, aninhamento profundo, atributo/elemento excessivo e tamanho excessivo; confirmar rejeição segura sem expansão/recurso excessivo. Validar todos XMLs gerados com parser independente; smoke import no Premiere continua integração manual.
12. Falha durante escrita: injetar erro antes/durante flush e provar que artefato anterior permanece íntegro e arquivo temporário é limpo. Concorrência de refresh cloud/cache: duas gravações e processo encerrado no meio; config aprovada anterior deve sobreviver.
13. API local: matriz de endpoints sem token, token/origin inválidos e origem UXP (null); evitar exposição de payload/result/path e impedir enqueue ilimitado. Testar limitação de campos/tamanho e que detalhes de exceção não vazam segredos.
14. Prompt injection sintético em transcript, slide e XML em testes sem modelo: delimitação e validação de schema; nenhum texto de mídia deve ser executado como comando.

### P2 — compatibilidade e atualização

15. Instalação limpa em Windows suportado, Python e CUDA configurados/ausentes, Premiere mínimo e versão corrente; atualizar plugin/backend parcialmente ou interromper atualização e conferir detecção de incompatibilidade/rollback.
16. Lockfile com hashes e verificação de versões em CI; comparar versões diretas e transitivas e validar contrato API UXP/backend. Executar smoke de reconexão quando Premiere/backend reinicia.
17. Suite estável no Windows incluindo testes UXP, jobs, caches, XML, rede mockada e validação de artefatos. Adicionar cobertura não substitui avaliação editorial humana em corpus FIAP.

## Proposta de estados compatíveis

Não adicionar novos valores ao status persistido do job sem migração e aprovação. Preservar o contrato externo de ciclo de vida; adicionar informação no objeto de resultado/resumo:

- status=succeeded + completion_state=complete quando todas as verificações pedidas concluíram.
- status=succeeded + completion_state=partial e unavailable_checks=[...] quando a operação produziu resultado útil, mas verificações previstas falharam; painel mostra “Concluído parcialmente” e lista o que faltou.
- status=failed para erro que impede resultado utilizável; status=cancelled para cancelamento solicitado; status=interrupted para processo perdido/reinício.
- Retentativa agendada permanece status=queued para compatibilidade e ganha metadados aditivos retry_after/retry_reason; sem retentativa automática até haver idempotência/ownership.

Isso é proposta de representação, não mudança implementada nem nova regra editorial.
