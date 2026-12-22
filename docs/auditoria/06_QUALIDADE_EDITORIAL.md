# Etapa 3 — qualidade editorial

Data: 2026-12-14. Conclusões diferenciam mecanismo implementado de qualidade demonstrada: mocks verificam contratos; não substituem avaliação humana de aulas FIAP.

## Regras existentes e evidências

| Aspecto | Regra/mecanismo observado | Proteção atual / lacuna | Avaliação |
|---|---|---|---|
| Preservação didática | Margem temporal de 0,5 s protege fronteira de fala (`logic_engine.py:21-26,214`); explicações, exemplos e repetições úteis devem permanecer (prompts/regras em `editorial_ai.py`, documentados em `02_REGRAS_DE_NEGOCIO.md`). | Testes mockados em `test_logic_engine.py` e `test_editorial_ai.py`; não há corpus FIAP com decisão de editor e medição de cortes bons/ruins. | Princípio está expresso e testado em casos construídos, mas não há prova de preservação consistente em aulas reais. |
| Erros de fala, falsos começos e retakes | Gatilhos em `logic_engine.py:12-19,343-355`; pares explícitos em `retake_review.py:9,40,124` e `editorial_ai.py:365-421`. | `test_retake_review.py` cobre frases de retomada, substituição, dúvida e conflito; cobertura lexical não garante capturar paráfrase nem evitar marcar uma explicação intencional. | Revisão humana continua apropriada para casos não explícitos. |
| Repetições | Repetição didática deve ser preservada; candidatos locais na auditoria são revisados por IA, mantendo evidências sem decisão (`quality_audit.py:70-76,105,266,332`). | Testes cobrem repetição simples e estado parcial; ausência de conjunto anotado para repetição didática versus erro de gravação. | A auditoria reporta candidatos, não confirma que a fala deve ser cortada. Risco de falso positivo residual. |
| Pausas/silêncios | Lacuna >=1 s é candidata a corte; pausas curtas/naturais permanecem (`logic_engine.py:16,264`); abertura remove/ajusta pausa sem reescrever fala. | Testes de limite e fixture sintética; sem categorias humanas de pausa retórica, respiração e silêncio técnico em mídia real. | Precisão editorial não demonstrada fora dos limites unitários. |
| Cortes e continuidade | Bloqueia corte <2,5 s e conserva margem de fronteira; proteção de limites de fala (`logic_engine.py:26-27,143,214`). | Testes lógicos cobrem duração e limites; não verificam percepção de continuidade audiovisual após render nem corte em fonema com Whisper impreciso. | XML válido pode ainda ter corte perceptível; precisa escuta/revisão do render. |
| Perfis e videocasts | Perfil/notas orientam decisão; aberturas requerem takes inteiros, limites de quantidade/duração e mistura de vozes conforme prompt (`opening_highlights.py:10-18,185-240`). | Testes de abertura cobrem vários casos, mas não o cap de >60 candidatos. Comparação em `:25`/`:162` usa strings diferentes por corrupção de codificação: reproduzido, descarta diversidade de papel quando há mais candidatos que o limite. | Falha confirmada de cumprimento do perfil editorial; proposta B. Fallback também rotula tudo como convidado (`:143,151`), falha confirmada de metadado. |
| Letterings | Texto curto, ancorado na transcrição, sigla comprovada, preservação de negação e contexto didático (`lettering_context.py:197-303`). | 19 testes incluem evidência/siglas e fallback local. Não existe avaliação humana de utilidade/legibilidade nem teste em sequência gráfica; função cria marcadores, não arte final. | Integridade lexical tem contrato; relevância pedagógica/visual não comprovada. |
| Sincronismo e multicâmera | Correlação de forma de onda e teto de drift 1,5 frame (`audio_sync.py:14,102`); câmera por energia, com estabilidade e pontos naturais (`camera_director.py:11-18,69-155`). | Casos sintéticos para offsets/drift e regras de seleção; não há validação de sync em todos os segmentos nem escolha contra rótulo humano. Aceitação com só duas janelas pode deixar intervalo não amostrado, embora gere alerta. | Risco condicionado a material com drift local. Exibir alerta é melhoria A; rejeitar o caso aceito mudaria política (D). |
| Integridade XML/timeline | Conversão para frames, fontes/offsets, tracks, áudio master e marcadores (`xml_generator.py:18,23,83,256,309-420`). | 15 testes cobrem estrutura e cenários; sem import real de Premiere/round-trip. O valor testado é estrutura XML, não aparência ou playback do timeline hospedeiro. | Importabilidade e sincronismo no host permanecem não demonstrados. |
| Relevância da auditoria | Achados locais/IA são alertas; saída contém estado de revisão, checagens parciais e limitação explícita (`quality_audit.py:50-136`). | Testes parciais e mídia sintética; não verifica fatos contra fontes, sem precisão/recall anotados. Texto numérico/datas e conectores podem gerar itens para checar; isso não equivale a erro confirmado. | Relatório deve ser interpretado como triagem para revisão humana, nunca certificado de conteúdo correto. |
| Aprendizado | Feedback compara intervalos de frames e exige anotação/avaliação manual (`learning_feedback.py:23,104`; `learning_bank.py:74-123`). | 17 testes locais de feedback/banco nesta etapa. Métrica de concordância temporal não mede qualidade pedagógica nem aprova regra sozinha. | Evita aprendizagem automática sem revisão, mas benchmark atual é proxy de edição, não avaliação editorial. |

## Falhas e riscos priorizados

### Confirmados por código/probe

1. **Abertura: ranking por papel quebra acima de 60 candidatos.** A classificação produz dica correta, mas a ordenação usa string divergente em `opening_highlights.py:162`; probe com 61 takes reproduziu seleção enviesada para falas do apresentador e exclusão de fala do convidado daquela janela. O prompt exige diversidade e limita pergunta/ponte pura. Impacto: material elegível pode não chegar à IA. **Classe B**, regressão com >60 takes e mais de um papel.
2. **Abertura: metadado do fallback atribui speaker incorreto.** `opening_highlights.py:143,151` devolve `speaker="convidado"` para cada candidato, inclusive host. Impacta diagnóstico/UI/atribuição, não texto/timestamp da fala. **Classe B**, teste host-only/misto.
3. **Cache de transcrição: JSON de raiz inesperada derruba o job.** Probe local com `[]` reproduziu `AttributeError` em `transcription_cache.py:42`; as exceções capturadas não incluem `AttributeError` e não há verificação de tipo da raiz antes de `.get`. **Classe A**: tratar como cache miss, regenerar e validar registros. Não foi observada ocorrência em cache de usuário.
4. **Lettering: falha em bloco posterior descarta resultados contextuais anteriores.** A exceção é capturada em torno do fluxo integral (`lettering_ai.py:24-34`) e cobertura local é refeita com lista vazia. **Confirmado pelo código**, não houve simulação de provedor falhando somente no último bloco. **Classe A**: fallback isolado por bloco e resultado parcial explicitamente assinalado.
5. **Lettering: custo cresce por repetição de contexto/mapas.** `lettering_context.py:207-250` faz uma solicitação de mapa por bloco e uma solicitação de sugestões por bloco; cada segunda solicitação reenvia mapas acumulados e até 12 mil caracteres de contexto. O flag `economico` segue como dado, sem reduzir loops/contexto nesse módulo. O crescimento de tokens/latência é consequência estrutural; consumo/latência real não medidos. **Classe A**: compactar contexto e enviar só mapas pertinentes, registrar tokens/chamadas e comparar qualidade antes/depois.

### Hipóteses ou lacunas, não falhas comprovadas

- Cortes certos podem amputar palavra se os timestamps locais estiverem errados; não há corpus com referência manual para medir.
- Detecção de retake/repetição pode confundir recurso pedagógico com erro de gravação; testes unitários cobrem frases conhecidas, não variedade real de aula.
- Repetição/“checar conteúdo” da auditoria pode gerar falsos positivos; relevância não foi medida por editor FIAP.
- A sincronização baseada em janelas pode não detectar drift entre amostras; caso de duas janelas gera alerta, sem prova de erro em mídia real.
- Câmera por RMS/energia é proxy de quem fala; pode errar com microfone, ruído ou entrevistados em ganho desigual. Sem ground truth.
- XML aceito por ElementTree/testes pode ainda falhar em relink, timebase/áudio ou undo do Premiere; não houve teste host.
- Briefing não usa OCR nem valida significado de slide; associação por tokens pode ser ambígua. A saída já pede revisão, portanto não há evidência de aplicação automática incorreta.
- O fallback local de lettering cobre siglas/termos e não equivale à curadoria contextual; a completude pedagógica não é garantida.

## Regressões recomendadas

1. `opening_highlights`: >60 candidatos distribuídos em janelas com host, convidado, pergunta e frase; garantir diversidade de candidatos enviados à IA; validar que `speaker` do fallback corresponde à dica/origem.
2. `transcription_cache`: JSON truncado, `[]`, objeto sem `segments`, tipo de `segments` inválido e segmento com timestamp/texto inválido; todos devem resultar em cache miss seguro ou erro explicitamente classificado, nunca falha incidental.
3. `lettering_context`: falha de provider no segundo bloco após primeiro bloco válido; assegurar estado parcial, preservar bloco válido e gerar cobertura local apenas para faltante. Registrar chamadas/contexto em mock para detectar regressão de custo; não definir alvo de tokens sem benchmark autorizado.
4. Decupagem: casos pareados de explicação + exemplo, repetição didática, falso começo, negação, pausa retórica e palavra junto a limite; verificar timestamp e decisão contra anotação editorial.
5. Sync/câmera: drift segmentado entre janelas, pista com duas amostras e fala sobreposta em ganho desigual; conferir alertas e saída, sem endurecer regra atual sem aprovação.
6. XML/UXP: abrir fixture curta em Premiere suportado, relink fontes, conferir frames/áudio/markers e undo; testes unitários não substituem esse smoke test.
7. Auditoria: conjunto anotado por editor para precisão/recall de repetição, jump cut, áudio/imagem e relevância; definir metas com a equipe antes de tratar métricas como regra.

## Melhorias por classe

- **A — correção técnica sem alteração de regra:** robustecer cache; manter resultados de lettering por bloco e identificar revisão parcial; reduzir contexto repetido; teste de integração XML/UXP; tornar status de sync/auditoria visível e testado.
- **B — cumprir regra já existente:** comparar a dica de speaker correta na priorização da abertura e não atribuir speaker incorreto no fallback; reforçar regressões de preservação didática e âncoras de lettering.
- **C — proposta de regra nova:** estabelecer corpus FIAP, métricas/meta de qualidade, níveis de confiança e avaliação humana para câmera, lettering e achados. Não implementada; requer decisão editorial.
- **D — mudança de regra que requer aprovação:** alterar limiar de aceitação de sincronismo, limites atuais de corte/pausa/takes ou política de aplicação automática. Não implementada.

## Limites desta avaliação

Testes dirigidos desta etapa: 63 testes backend em sete arquivos (auditoria, lettering, banco/feedback de aprendizado, transcriber, cache e motion) e 4 casos selecionados da API; todos passaram na execução limpa. Um probe de cache reproduziu a exceção reportada. Execução inicial com bloqueio global de sockets afetou o `TestClient` local; foi substituída pela execução limpa. Não foram usados modelos, rede, chamadas pagas, Premiere real, aulas FIAP ou benchmarks pesados. Qualidade editorial final continua sendo hipótese até revisão humana de material representativo.

