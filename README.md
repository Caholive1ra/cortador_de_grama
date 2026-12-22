# Assistente de Decupagem

> Pré-edição local para videoaulas e videocasts no Adobe Premiere Pro, com IA editorial e revisão humana no controle final.

O Assistente de Decupagem reduz o tempo gasto para localizar pausas, retakes, erros de fala, repetições e pontos relevantes. Ele não substitui o editor: produz uma primeira linha do tempo e marcadores explicáveis para acelerar uma revisão humana segura.

## Visão geral

```mermaid
flowchart LR
    P[Premiere Pro\npainel UXP] --> A[Backend FastAPI local]
    A --> M[FFmpeg e ffprobe]
    M --> T[faster-whisper\ntranscrição local]
    T --> E[Revisão editorial\nGemini → NVIDIA → Gemma → Ollama]
    E --> X[FCP XML ou marcadores]
    X --> P
```

| Recurso | Resultado para o editor |
| --- | --- |
| Corte de aula | XML FCP multicâmera para importar e revisar. |
| Abertura de videocast | XML com 30 a 40 segundos de falas completas e conectadas. |
| Lettering | Marcadores com texto curto, evidência e justificativa. |
| Briefing para Motion | Timecodes da mídia de tela no XML final, cruzados localmente com a transcrição e o PDF dos slides. |
| Auditoria | Marcadores de possíveis problemas de corte, áudio, imagem e continuidade. |
| Aprendizado | Comparação entre sugestão inicial e edição humana. |

## Privacidade

Vídeos, áudios, XMLs, logs e dados de aprendizado permanecem locais por padrão. A transcrição é feita localmente com `faster-whisper`. Com **Usar revisão por IA** ativado no corte, o WAV temporário e a transcrição podem ser enviados aos provedores configurados. A abertura e o lettering enviam somente texto quando usam provedores remotos. Na auditoria MBA, frames JPEG do render e trechos de transcrição podem ser enviados ao Gemini. O backend tenta apagar o arquivo temporário remoto ao concluir a revisão de áudio.

Leia [SECURITY.md](SECURITY.md) antes de configurar qualquer chave.

## Requisitos

- Windows 10 ou 11;
- Python 3.11 ou superior;
- FFmpeg e `ffprobe` no `PATH`;
- Adobe Premiere Pro 25.6 ou superior;
- UXP Developer Tool;
- Opcional: chaves Gemini e/ou NVIDIA; Ollama para fallback local.

## Instalação rápida

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\setup_teste_windows.ps1
```

Instalação manual:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r .\backend\requirements.txt
pytest .\backend
```

## Configurar IA remota

```powershell
Copy-Item .env.example .env
```

```dotenv
GEMINI_API_KEY="sua_chave"
NVIDIA_API_KEY="sua_chave"
```

| Variável | Função |
| --- | --- |
| `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_FALLBACK_MODELS` | Revisão editorial Gemini e fallbacks. |
| `GEMMA_MODEL` | Revisor textual pela integração Google. |
| `NVIDIA_API_KEY`, `NVIDIA_MODEL`, `NVIDIA_BASE_URL` | Fallback textual NVIDIA. |
| `LIMITE_CHAMADAS_REMOTAS_POR_JOB` | Teto de chamadas remotas por tarefa. |
| `EDITORIAL_CACHE_TTL_SECONDS` | Tempo de cache de revisão remota concluída. |
| `FFMPEG_TIMEOUT_SECONDS` | Limite de operações longas de mídia. |

Nunca publique `.env`, chaves ou logs que as contenham. Não acrescente `Bearer ` à chave NVIDIA.

## Iniciar o backend

```powershell
.\.venv\Scripts\python.exe .\backend\main.py
Invoke-RestMethod http://127.0.0.1:8000/health
```

Diagnósticos seguros: `http://127.0.0.1:8000/diagnostics/gemini` e `http://127.0.0.1:8000/diagnostics/nvidia`.

Logs: `backend/logs/backend.log` e `backend/logs/operacoes.log`.

## Usar no Premiere

1. Carregue `premiere_plugin` no UXP Developer Tool e recarregue o painel após atualizações.
2. Abra **Assistente de Decupagem** no Premiere com o backend em execução.
3. Escolha a tarefa e os arquivos solicitados.
4. Use a fila para acompanhar, cancelar ou repetir tarefas.
5. Ao fim, leia o popup: ele informa quantidades e modelo usado.

### Corte de aula

1. Selecione o PGM e, se existirem, câmeras, tela e áudios auxiliares.
2. Marque **Usar revisão por IA** para priorizar provedores remotos.
3. Importe o XML retornado e revise cortes, sincronia, câmera e mixagem.

Com revisão por IA marcada, o corte tenta provedores configurados antes do Ollama, independentemente da duração: **Gemini → NVIDIA (GLM/Nemotron) → Gemma → Ollama**. O popup e o JSON de diagnóstico registram o modelo realmente usado.

### Abertura de videocast

Selecione o render completo. A ferramenta cria de 2 a 4 falas completas, cronológicas, com narrativa mínima e duração total entre 30 e 40 segundos. O XML é separado da sequência principal e exige revisão editorial.

### Lettering e auditoria em paralelo à edição

As duas tarefas ficam vinculadas à sequência ativa no início. Você pode trocar de aba e continuar trabalhando: os marcadores serão inseridos na sequência de origem, nunca na aba que estiver ativa no fim.

- **Lettering:** use render da mesma sequência, começando no mesmo zero da timeline. Ele analisa fala editada e não lê visualmente slides.

### Briefing para Motion a partir de XML e PDF

No painel, informe uma parte do nome da mídia de tela que aparece no XML final e selecione: o XML final exportado pelo Premiere, uma transcrição temporal (`JSON`, `SRT` ou `VTT`) e o PDF dos slides. A ferramenta cria um Markdown legível, um CSV de timecodes e um prompt para a equipe anexar manualmente a um chat de IA.

Os timecodes são extraídos deterministicamente do XML. A associação entre fala, página e elemento do slide é textual, local e conservadora: quando não houver prova suficiente, o resultado será `REVISAR`, nunca uma instrução inventada. PDFs escaneados, sem texto selecionável, precisam de OCR antes de serem usados.

Para a análise final, a equipe anexa o PDF e `*_briefing_motion.json` ao chat, copia o conteúdo de `*_prompt_motion_ia.md` e recebe somente uma tabela cronológica de produção. O JSON preserva a transcrição integral e os segundos originais; candidatos de página são hipóteses locais, não confirmação visual. Nenhuma API é chamada pelo Cortador nesse fluxo.
- **Auditoria:** use render/proxy da mesma sequência. No perfil **MBA**, ela analisa frames e transcrição para sugerir zoom-in sutil, zoom-out, plano estável, destaque de slide ou pausa visual. Ela apenas cria marcadores; não altera cortes, mídia ou efeitos.

A auditoria compara janelas de até três segmentos, com busca próxima de até dois minutos e busca de frases muito semelhantes ao longo de toda a transcrição. Os alertas de repetição mostram os tempos das duas ocorrências; a revisão por IA trabalha em lotes, respeita o orçamento remoto e distingue repetição acidental de reforço didático. Candidatos incertos ou não revisados permanecem sinalizados. A busca depende da transcrição e da semelhança textual: não garante detectar toda paráfrase.

O render também recebe uma varredura integral de tela quase preta (a partir de 150 ms), silêncio abaixo de -45 dB (2 s) e imagem estática (3 s), além da análise de possível saturação do áudio e das emendas. Slides, pausas e transições intencionais podem gerar alertas. Essa passagem adicional aumenta o tempo de análise. O diagnóstico informa se a varredura terminou e quantas repetições ficaram pendentes; revisão incompleta não significa ausência de erros. Verificação factual continua dependendo do material oficial do curso.

## Saídas

| Operação | Artefatos |
| --- | --- |
| Corte | `*_cortado_*.xml` e `*_diagnostico_*.json` próximos ao PGM. |
| Abertura | XML e diagnóstico próximos ao render selecionado. |
| Lettering | `*_lettering_sugerido_*.xml` e JSON de sugestões próximos ao render. |
| Briefing Motion | `*_briefing_motion.md`, `*_timecodes_motion.csv`, `*_prompt_motion_ia.md` e JSON próximos ao XML final. |
| Auditoria | JSON de achados próximo ao render/XML analisado. |
| Jobs | `backend/job_data/jobs.sqlite3`. |
| Aprendizado | `backend/learning_data/`. |

## Solução de problemas rápida

| Sintoma | Verifique primeiro |
| --- | --- |
| Gemini/NVIDIA não foi usado | Marque revisão por IA; consulte popup, diagnósticos e logs. |
| Corte ruim | Confira modelo, transcrição e segmentos no JSON de diagnóstico; revise o XML. |
| Marcadores fora de tempo | Confirme render da mesma sequência e mesmo ponto inicial. |
| Painel parece antigo | Recarregue/reinstale no UXP Developer Tool. |
| Job parado | Consulte a fila; cancele, corrija a causa e use **Repetir**. |
| Premiere não importa XML | Confirme caminhos de mídia, versão do Premiere e logs. |

## Testes

```powershell
.\.venv\Scripts\python.exe -m pytest .\backend
node --check .\premiere_plugin\main.js
node .\premiere_plugin\test_markers.cjs
```

## Critérios de qualidade editorial

Antes de alterar regras ou provedores, registre uma edição humana no banco de aprendizado e reserve-a como **benchmark**. Compare o XML candidato pelo painel: `useful_removed_seconds` e `unwanted_kept_seconds` precisam reduzir ou permanecer estáveis. Um resultado só é aceitável após revisão humana de exemplos de conteúdo útil removido, retakes e pausas. Essas métricas medem divergência da edição humana; não substituem avaliação editorial.

## Documentação complementar

- [Manual completo do projeto](docs/MANUAL_DO_PROJETO.md)
- [Tutorial de instalacao no macOS](docs/TUTORIAL_INSTALACAO_MAC.md)
- [Guia de teste em outra máquina](GUIA_TESTE_OUTRA_MAQUINA.md)
- [Segurança](SECURITY.md)
- [Contexto histórico](PROJECT_CONTEXT.md)
- [Backlog e sprints](SPRINTS_BACKLOG.md)

---

O resultado automatizado é uma primeira decisão editorial. A aprovação de conteúdo, ritmo, direitos, acessibilidade, mixagem e entrega final é sempre humana.
