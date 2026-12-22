/**
 * Painel UXP: coleta as fontes multicâmera e dispara o backend local.
 */

const BACKEND_BASE_URL = "http://localhost:8000";
const JOBS_URL = BACKEND_BASE_URL + "/jobs";
const LEARNING_URL = BACKEND_BASE_URL + "/learning/compare-xml";
const CLOUD_STATUS_URL = BACKEND_BASE_URL + "/learning/cloud-status";
const HEALTH_URL = BACKEND_BASE_URL + "/health";
const NOME_TAREFA = { process: "Corte", opening: "Abertura", audit: "Auditoria", lettering: "Lettering", motion: "Briefing Motion", audio_leveling: "Nivelamento de áudio" };
const PREFIXO_FILA_POR_TAREFA = { process: "Corte", opening: "Abertura", audit: "Auditoria", lettering: "Lettering", motion: "Briefing Motion", audio_leveling: "Normalização" };
const TAREFAS_POR_TELA = { cortar: "process", abertura: "opening", letterings: "lettering", motion: "motion", audio: "audio_leveling", auditar: "audit", aprender: null };
const TITULO_FILA_POR_TELA = { cortar: "Fila de Corte", abertura: "Fila de Abertura", letterings: "Fila de Lettering", motion: "Fila de Motion", audio: "Fila de Normalização", auditar: "Fila de Auditoria", aprender: "Fila de Aprendizado" };
let telaAtiva = "cortar";
let ultimosJobsDaFila = [];
let ultimaSolicitacaoDeProcessamento = null;
let corteEmAndamento = false;
let ultimoXmlGeradoPath = null;
let ultimoDiagnosticoPath = null;
let feedbackAberto = null;
let indiceExemplo = 0;
let bancoOcupado = false;
let atualizacaoFilaEmAndamento = false;
const elementosJobsPorId = new Map();
const rolagemFilaPorTela = Object.create(null);
let tarefaCancelavelId = null;
const BANK_URL = BACKEND_BASE_URL + "/learning/records";

const uxp = require("uxp");
const { localFileSystem } = uxp.storage;
const mapaCenasNativoCache = new Map();

/** Executa Scene Edit Detection em uma sequencia temporaria contendo so o PGM. */
async function capturarCortesNativosPgm(caminhoPgm) {
  let projeto;
  let sequenciaOriginal;
  let posicaoOriginal;
  let selecaoOriginal;
  let sequenciaAnalise;
  let itemPgm;
  let marcadoresOriginaisPgm = [];
  let snapshotPgmConcluido = false;
  let resultadoNativo;
  let falhaLimpeza = false;
  const premiere = require("premierepro");
  const normalizarCaminho = (valor) => String(valor || "").replace(/\\/g, "/").toLowerCase();
  let chaveCache = null;
  try {
    const url = "file:///" + encodeURI(String(caminhoPgm).replace(/\\/g, "/").replace(/^\/+/, ""));
    const arquivo = await localFileSystem.getEntryWithUrl(url);
    const metadata = await arquivo.getMetadata();
    chaveCache = [normalizarCaminho(caminhoPgm), metadata.size,
      new Date(metadata.dateModified).getTime(), uxp.host?.version || "unknown"].join("|");
    const cache = mapaCenasNativoCache.get(chaveCache);
    if (cache) return { ...cache, cache_hit: true };
  } catch (_) {}
  const assinaturaMarcador = (marcador) => JSON.stringify([
    marcador.guid || "", marcador.getName(), marcador.getType(),
    marcador.getStart()?.seconds, marcador.getDuration()?.seconds, marcador.getComments(),
  ]);
  const obterMarcadores = async (proprietario) => {
    const colecao = await premiere.Markers.getMarkers(proprietario);
    return { colecao, itens: colecao.getMarkers() || [] };
  };
  const removerMarcadoresNovos = async (proprietario, antes) => {
    const depois = await obterMarcadores(proprietario);
    const contagens = new Map();
    for (const marcador of antes) {
      const chave = assinaturaMarcador(marcador);
      contagens.set(chave, (contagens.get(chave) || 0) + 1);
    }
    const novos = [];
    for (const marcador of depois.itens) {
      const chave = assinaturaMarcador(marcador);
      const quantidade = contagens.get(chave) || 0;
      if (quantidade) contagens.set(chave, quantidade - 1);
      else novos.push(marcador);
    }
    if (novos.length) {
      projeto.executeTransaction((transacao) => {
        for (const marcador of novos) transacao.addAction(depois.colecao.createRemoveMarkerAction(marcador));
      }, "Restaurar marcadores da análise de cenas");
    }
    return novos;
  };
  try {
    if (!premiere.SequenceUtils?.performSceneEditDetectionOnSelection
        || !premiere.SequenceUtils.SEQUENCE_OPERATION_CREATEMARKER
        || !premiere.TrackItemSelection?.createEmptySelection) {
      throw new Error("Scene Edit Detection UXP indisponível nesta versão do Premiere.");
    }
    projeto = await premiere.Project.getActiveProject();
    if (!projeto) throw new Error("Nenhum projeto ativo para análise do PGM.");
    sequenciaOriginal = await projeto.getActiveSequence();
    if (sequenciaOriginal) {
      posicaoOriginal = await sequenciaOriginal.getPlayerPosition();
      selecaoOriginal = await sequenciaOriginal.getSelection();
    }
    const raiz = await projeto.getRootItem();
    const pilha = [raiz];
    while (pilha.length && !itemPgm) {
      const item = pilha.pop();
      try {
        const clip = premiere.ClipProjectItem.cast(item);
        if (normalizarCaminho(await clip.getMediaFilePath()) === normalizarCaminho(caminhoPgm)) {
          itemPgm = clip;
        }
      } catch (_) {}
      if (itemPgm) break;
      try {
        const filhos = await premiere.FolderItem.cast(item).getItems();
        if (filhos?.length) pilha.push(...filhos);
      } catch (_) {}
    }
    if (!itemPgm) throw new Error("O PGM não está importado no projeto ativo; análise nativa ignorada.");
    const snapshotsMarcadores = await obterMarcadores(itemPgm);
    marcadoresOriginaisPgm = [...snapshotsMarcadores.itens];
    snapshotPgmConcluido = true;
    sequenciaAnalise = await projeto.createSequenceFromMedia(
      "__analise_cenas_pgm__" + Date.now(), [itemPgm]
    );
    const trilha = await sequenciaAnalise.getVideoTrack(0);
    const clipes = trilha.getTrackItems(premiere.Constants.TrackItemType.CLIP, false);
    if (!clipes || clipes.length !== 1) throw new Error("A sequência temporária não contém apenas o PGM.");
    let operacao;
    const selecaoCriada = premiere.TrackItemSelection.createEmptySelection((selecao) => {
      if (!selecao.addItem(clipes[0])) throw new Error("Não foi possível selecionar o clipe PGM isolado.");
      // A chamada começa dentro do callback síncrono: TrackItemSelection não escapa do seu escopo.
      operacao = premiere.SequenceUtils.performSceneEditDetectionOnSelection(
        premiere.SequenceUtils.SEQUENCE_OPERATION_CREATEMARKER, selecao
      );
    });
    if (!selecaoCriada || !operacao) throw new Error("Falha ao criar seleção temporária do PGM.");
    if (!await operacao) throw new Error("O Premiere não concluiu a detecção nativa de cenas.");
    const marcadoresAnalise = await obterMarcadores(sequenciaAnalise);
    const marcadoresFonteNovos = await removerMarcadoresNovos(itemPgm, marcadoresOriginaisPgm);
    const cortesNativos = marcadoresAnalise.itens
      .map((marcador) => {
        const inicio = marcador.getStart();
        return { seconds: Number(inicio?.seconds), ticks: inicio?.ticks || null };
      })
      .filter((corte) => Number.isFinite(corte.seconds) && corte.seconds > 0)
      .sort((a, b) => a.seconds - b.seconds)
      .filter((corte, indice, lista) => indice === 0 || Math.abs(corte.seconds - lista[indice - 1].seconds) > 1e-6);
    for (const marcador of marcadoresFonteNovos) {
      const inicio = marcador.getStart();
      const seconds = Number(inicio?.seconds);
      if (Number.isFinite(seconds) && seconds > 0) cortesNativos.push({ seconds, ticks: inicio?.ticks || null });
    }
    cortesNativos.sort((a, b) => a.seconds - b.seconds);
    for (let indice = cortesNativos.length - 1; indice > 0; indice -= 1) {
      if (Math.abs(cortesNativos[indice].seconds - cortesNativos[indice - 1].seconds) <= 1e-6) {
        cortesNativos.splice(indice, 1);
      }
    }
    const pontoZero = await sequenciaAnalise.getZeroPoint();
    const mapa = resultadoNativo = {
      status: "ok", method: "premiere_uxp_scene_edit_detection",
      sequence_timebase: await sequenciaAnalise.getTimebase(),
      sequence_zero_point_ticks: pontoZero?.ticks || null,
      cuts_seconds: cortesNativos.map((corte) => corte.seconds),
      cuts_ticks: cortesNativos.map((corte) => corte.ticks),
    };
    if (chaveCache) {
      mapaCenasNativoCache.set(chaveCache, mapa);
      if (mapaCenasNativoCache.size > 20) mapaCenasNativoCache.delete(mapaCenasNativoCache.keys().next().value);
    }
    return mapa;
  } catch (erro) {
    console.warn("[Decupagem] Scene Edit Detection indisponível; direção atual por áudio será mantida:", erro);
    return { status: "unavailable", reason: erro?.message || String(erro), cuts_seconds: [] };
  } finally {
    if (itemPgm && projeto && snapshotPgmConcluido) {
      try { await removerMarcadoresNovos(itemPgm, marcadoresOriginaisPgm); }
      catch (erro) { falhaLimpeza = true; console.error("[Decupagem] Não foi possível restaurar marcadores adicionados à mídia PGM:", erro); }
    }
    if (sequenciaAnalise && projeto) {
      try { await projeto.deleteSequence(sequenciaAnalise); }
      catch (erro) { falhaLimpeza = true; console.error("[Decupagem] Não foi possível excluir sequência temporária de análise:", erro); }
    }
    if (sequenciaOriginal && projeto) {
      try {
        await projeto.setActiveSequence(sequenciaOriginal);
        if (posicaoOriginal) await sequenciaOriginal.setPlayerPosition(posicaoOriginal);
        if (selecaoOriginal) await sequenciaOriginal.setSelection(selecaoOriginal);
      } catch (erro) {
        falhaLimpeza = true;
        console.error("[Decupagem] Não foi possível restaurar estado da sequência ativa:", erro);
      }
    }
    if (falhaLimpeza) {
      if (chaveCache) mapaCenasNativoCache.delete(chaveCache);
      if (resultadoNativo) {
        resultadoNativo.status = "unavailable";
        resultadoNativo.reason = "A limpeza/restauração da análise não foi confirmada.";
        resultadoNativo.cuts_seconds = [];
        resultadoNativo.cuts_ticks = [];
      }
    }
  }
}

/** Envia requisições diretamente ao backend local iniciado em localhost. */
function backendFetch(url, options = {}) {
  return fetch(url, options);
}

/** Confirma automaticamente que o serviço local está disponível ao abrir o painel. */
async function verificarBackendLocal() {
  try {
    const resposta = await backendFetch(HEALTH_URL);
    if (!resposta.ok) throw new Error("HTTP " + resposta.status);
    definirStatus("Backend local conectado. Escolha uma ação para iniciar.");
  } catch (erro) {
    // Algumas versões do UXP podem negar esta sondagem inicial e, ainda assim,
    // permitir a chamada usada pela ação escolhida. Não mostramos um falso
    // alerta permanente: cada fluxo informa a falha real da sua requisição.
    console.warn("[Decupagem] Não foi possível sondar o backend ao abrir:", erro);
  }
}

/**
 * Atualiza o texto de status visível no painel.
 * @param {string} mensagem
 * @returns {void}
 */
function definirStatus(mensagem) {
  const statusText = document.getElementById("statusText");
  if (statusText) {
    statusText.textContent = mensagem;
  }
}

/**
 * Solicita uma fonte de mídia ao usuário.
 * @param {string} nomeFonte
 * @param {boolean} obrigatoria
 * @returns {Promise<string|null>}
 */
async function selecionarFonte(nomeFonte, obrigatoria, tipos = ["mp4", "mov", "mxf", "mkv", "avi", "webm"]) {
  definirStatus(
    "Selecione " + nomeFonte + (obrigatoria ? "." : " (Cancelar para pular).")
  );
  console.log("[Decupagem] Solicitando fonte:", nomeFonte);

  const arquivo = await localFileSystem.getFileForOpening({
    types: tipos,
    allowMultiple: false,
  });

  if (!arquivo) {
    console.log("[Decupagem] Fonte não selecionada:", nomeFonte);
    return null;
  }

  console.log("[Decupagem] Fonte selecionada:", nomeFonte, arquivo.nativePath);
  return arquivo.nativePath;
}

/**
 * Importa o XMEML no bin atualmente selecionado no projeto ativo.
 * @param {string} xmlPath
 * @returns {Promise<void>}
 */
async function importarXmlNoPremiere(xmlPath) {
  // Carregamento tardio: uma falha na API do host nao impede os botoes de
  // abrir o seletor de arquivos e mostrar mensagens ao editor.
  const premiere = require("premierepro");
  const projeto = await premiere.Project.getActiveProject();
  if (!projeto) {
    throw new Error("Nenhum projeto ativo no Premiere Pro.");
  }
  const binDestino = await projeto.getInsertionBin();
  const importado = await projeto.importFiles(
    [xmlPath],
    false,
    binDestino,
    false
  );
  if (!importado) {
    throw new Error("O Premiere Pro recusou a importação do XML.");
  }
}

/**
 * Coleta PGM obrigatório e fontes opcionais, depois aciona o FastAPI.
 * @returns {Promise<void>}
 */
const PRESETS_DECUPAGEM_UI = { suave: [1000, 450, 200, 250], equilibrada: [600, 300, 120, 180], intensiva: [400, 200, 80, 120] };
function lerConfiguracaoDecupagem() {
  const ids = ["silenceMinMs", "desiredPauseMs", "protectBeforeMs", "protectAfterMs", "silenceThresholdDbfs"];
  const keys = ["silence_min_ms", "desired_pause_ms", "protect_before_ms", "protect_after_ms", "silence_threshold_dbfs"];
  const values = {}; keys.forEach((key, i) => { values[key] = Number(document.getElementById(ids[i]).value); });
  // UXP can return a number for input[type=number], unlike a browser DOM.
  const thresholdText = String(document.getElementById("silenceThresholdDbfs").value ?? "").trim();
  if (thresholdText === "" || !Number.isFinite(values.silence_threshold_dbfs) || values.silence_threshold_dbfs < -96 || values.silence_threshold_dbfs > 0) {
    throw new Error("Informe um limite entre -96 e 0 dBFS.");
  }
  const result = { preset: document.getElementById("decupagemPreset").value, values };
  try { localStorage.setItem("decupagemConfig", JSON.stringify(result)); } catch (_) {}
  return result;
}
function restaurarConfiguracaoDecupagem() {
  const ids = ["silenceMinMs", "desiredPauseMs", "protectBeforeMs", "protectAfterMs", "silenceThresholdDbfs"];
  const keys = ["silence_min_ms", "desired_pause_ms", "protect_before_ms", "protect_after_ms", "silence_threshold_dbfs"];
  document.getElementById("decupagemPreset").onchange = () => PRESETS_DECUPAGEM_UI[document.getElementById("decupagemPreset").value].forEach((value, i) => { document.getElementById(ids[i]).value = value; });
  const toggle = document.getElementById("toggleDecupagemAvancada");
  if (toggle) toggle.onclick = () => {
    const advanced = document.getElementById("decupagemAvancada");
    advanced.hidden = !advanced.hidden;
    toggle.setAttribute("aria-expanded", String(!advanced.hidden));
  };
  try {
    const saved = JSON.parse(localStorage.getItem("decupagemConfig") || "null");
    if (saved) {
      document.getElementById("decupagemPreset").value = saved.preset || "equilibrada";
      keys.forEach((key, i) => { if (saved.values?.[key] != null && Number.isFinite(Number(saved.values[key]))) document.getElementById(ids[i]).value = saved.values[key]; });
      return;
    }
  } catch (_) {}
}

async function processarAula(fontesSalvas = null) {
  if (corteEmAndamento) return;
  definirCorteEmAndamento(true);
  try {
    // Um novo clique em "Selecionar fontes e processar" inicia uma tentativa
    // nova e descarta a prévia temporária cancelada. Já "Tentar novamente"
    // passa as fontes salvas e, por isso, a reaproveita.
    if (!fontesSalvas) ultimaSolicitacaoDeProcessamento = null;
    let fontes = fontesSalvas ? { ...fontesSalvas } : null;
    if (!fontes) {
    const pgmPath = await selecionarFonte("o vídeo PGM", true);
    if (!pgmPath) {
      definirStatus("Processamento cancelado: o PGM é obrigatório.");
      return;
    }
    const tipoProjeto = document.getElementById("projectType").value;
    const revisaoEditorial = Boolean(document.getElementById("editorialReview").checked);
    const modoEconomico = Boolean(document.getElementById("economicMode").checked);
    const configDecupagem = lerConfiguracaoDecupagem();
    const tiposAudio = ["mp4", "mov", "m4a", "mp3", "wav", "aac"];
    if (tipoProjeto === "videocast") {
      const participantes = [];
      for (let indice = 1; indice <= 4; indice += 1) {
        const video = await selecionarFonte("a câmera do Participante " + indice, false);
        const audio = video
          ? await selecionarFonte("o áudio do Participante " + indice, false, tiposAudio)
          : null;
        participantes.push({ video, audio });
      }
      const cameraGeral = await selecionarFonte("a Câmera geral", false);
      const audioCameraGeral = cameraGeral
        ? await selecionarFonte("o áudio da Câmera geral", false, tiposAudio)
        : null;
      const audioMaster = await selecionarFonte(
        "o áudio master/final (Cancelar para usar o áudio do PGM)", false, tiposAudio
      );
      fontes = {
        pgm_path: pgmPath, project_type: "videocast", editorial_review: revisaoEditorial,
        decupagem_preset: configDecupagem.preset, silence_config: configDecupagem.values,
        editorial_notes: document.getElementById("editorialNotes").value.trim(),
        audio_follows_camera: Boolean(document.getElementById("audioFollowsCamera").checked),
        scene_reference_compare: Boolean(document.getElementById("sceneReferenceCompare")?.checked),
        editorial_mode: modoEconomico ? "economic" : "auto",
        skip_unsynced_sources: true,
        participante_1_path: participantes[0].video,
        participante_2_path: participantes[1].video,
        participante_3_path: participantes[2].video,
        participante_4_path: participantes[3].video,
        camera_geral_path: cameraGeral,
        audio_participante_1_path: participantes[0].audio,
        audio_participante_2_path: participantes[1].audio,
        audio_participante_3_path: participantes[2].audio,
        audio_participante_4_path: participantes[3].audio,
        audio_camera_geral_path: audioCameraGeral,
        audio_path: audioMaster,
      };
    } else {
      fontes = {
        pgm_path: pgmPath, project_type: "videoaula", editorial_review: revisaoEditorial,
        decupagem_preset: configDecupagem.preset, silence_config: configDecupagem.values,
        editorial_mode: modoEconomico ? "economic" : "auto",
        skip_unsynced_sources: true,
        camera_1_path: await selecionarFonte("a Câmera 1", false),
        camera_2_path: await selecionarFonte("a Câmera 2", false),
        ppt_path: await selecionarFonte("o PPT/Tela", false),
        audio_path: await selecionarFonte(
          "o áudio final (Cancelar para usar o áudio do PGM)", false, tiposAudio
        ),
      };
    }

    }
    if (fontes.project_type === "videocast" && fontes.scene_reference_compare
        && !fontes.native_scene_map_attempted) {
      definirStatus("Analisando cortes do PGM em uma sequência temporária; indisponibilidade do Premiere mantém o fluxo atual.");
      fontes.native_scene_map = await capturarCortesNativosPgm(fontes.pgm_path);
      fontes.native_scene_map_attempted = true;
    }
    definirStatus("Sincronizando pelo audio e processando a aula... Aguarde.");

    ultimaSolicitacaoDeProcessamento = fontes;
    definirStatus("Corte enviado para a fila com prioridade alta.");
    const job = await enfileirarTarefa("process", fontes);
    const dadosDaFila = await aguardarTarefa(job, "Corte da aula");
    console.log("[Decupagem] Resposta da fila:", dadosDaFila);
    await concluirProcessamento(dadosDaFila);
    return;

    /* Implementacao direta mantida abaixo apenas como referencia temporaria.
    let resposta;
    try {
      resposta = await backendFetch(BACKEND_URL, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify(fontes),
      });
    } catch (erroRede) {
      console.error("[Decupagem] Backend inacessível:", erroRede);
      definirStatus(
        "Erro de rede: " + (erroRede && erroRede.message ? erroRede.message : String(erroRede))
      );
      return;
    }

    if (!resposta.ok) {
      const detalhe = await resposta.text();
      console.error("[Decupagem] HTTP", resposta.status, detalhe);
      let mensagem = detalhe;
      try {
        const erro = JSON.parse(detalhe);
        if (
          resposta.status === 409 && erro.detail &&
          erro.detail.code === "ECONOMIC_MODE_REQUIRED"
        ) {
          mostrarAcaoModoEconomico(true);
          definirStatus("Esta aula tem mais de uma hora. Clique em 'Processar esta aula no modo economico'.");
          return;
        }
        mensagem = typeof erro.detail === "string" ? erro.detail : detalhe;
      } catch (_) {
        // Servidores intermediarios podem retornar texto em vez de JSON.
      }
      definirStatus(
        "Erro ao processar a aula (HTTP " + resposta.status + "): " + mensagem
      );
      return;
    }

    const dados = await resposta.json();
    console.log("[Decupagem] Resposta do backend:", dados);

    await concluirProcessamento(dados);
    */
  } catch (erro) {
    if (erro && erro.cancelled) {
      // `ultimaSolicitacaoDeProcessamento` só é substituída após uma nova
      // seleção completa de fontes. Assim, cancelar não faz o editor perder
      // o que já escolheu e "Tentar novamente" reaproveita exatamente isso.
      definirStatus("Processamento cancelado. As fontes e opções desta tentativa foram mantidas temporariamente; use Tentar novamente para retomá-las ou selecione novas fontes para substituir.");
      return;
    }
    if (erro && erro.detail && erro.detail.code === "ECONOMIC_MODE_REQUIRED") {
      mostrarAcaoModoEconomico(true);
      definirStatus("Esta aula tem mais de uma hora. Clique em 'Processar esta aula no modo economico'.");
      return;
    }
    console.error("[Decupagem] Falha inesperada ao processar a aula:", erro);
    definirStatus(
      "Erro: " + (erro && erro.message ? erro.message : String(erro))
    );
  } finally {
    definirCorteEmAndamento(false);
  }
}

async function selecionarFontes(nomeFonte, obrigatoria, tipos = ["xml"]) {
  const caminhos = [];
  while (true) {
    const arquivo = await selecionarFonte(
      caminhos.length
        ? "o próximo XML original da IA (Cancelar para concluir)"
        : nomeFonte,
      caminhos.length === 0 && obrigatoria,
      tipos,
    );
    if (!arquivo) break;
    caminhos.push(arquivo);
  }
  return caminhos;
}

const MENSAGENS_CARREGAMENTO = {
  process: [
    "Lendo a mídia e organizando as fontes.",
    "Escutando o áudio para localizar pausas e retakes.",
    "Avaliando contexto, ritmo e trechos úteis.",
    "Preparando a primeira timeline para sua revisão."
  ],
  opening: [
    "Escutando o episódio em busca de falas marcantes.",
    "Conectando ideias para criar uma abertura com sentido.",
    "Conferindo duração, falas completas e repetições.",
    "Montando uma abertura pronta para você lapidar."
  ],
  lettering: [
    "Transcrevendo a fala da edição final.",
    "Mapeando conceitos e termos que ajudam o aluno.",
    "Conferindo evidências para não inventar textos.",
    "Preparando os marcadores de lettering."
  ],
  audit: [
    "Lendo a estrutura da sua sequência.",
    "Conferindo cortes, áudio, imagem e continuidade.",
    "Procurando pontos que merecem seu olhar.",
    "Organizando marcadores para a revisão final."
  ],
  learning: [
    "Comparando a sugestão inicial com sua edição.",
    "Identificando decisões editoriais para registrar.",
    "Preparando o material para sua confirmação."
  ]
};

function mostrarCarregamento(task, titulo) {
  const overlay = document.getElementById("loadingOverlay");
  const heading = document.getElementById("loadingTitle");
  const mensagem = document.getElementById("loadingMessage");
  const cancelar = document.getElementById("btnCancelarCarregamento");
  if (!overlay || !heading || !mensagem) return;
  if (intervaloMensagensCarregamento) clearInterval(intervaloMensagensCarregamento);
  const mensagens = MENSAGENS_CARREGAMENTO[task] || ["Organizando sua tarefa com cuidado."];
  let indice = 0;
  heading.textContent = titulo || "Preparando sua edição";
  mensagem.textContent = mensagens[indice];
  if (cancelar) cancelar.disabled = false;
  // Não use somente `element.hidden`: algumas versões do UXP/Premiere não
  // redesenham um elemento que nasceu com [hidden]. Forçamos os dois estados.
  overlay.removeAttribute("hidden");
  document.body.classList.add("tarefa-em-andamento");
  overlay.classList.add("ativo");
  overlay.style.display = "flex";
  overlay.style.visibility = "visible";
  overlay.setAttribute("aria-hidden", "false");
  console.log("[Decupagem] Tela de carregamento aberta para:", task);
  intervaloMensagensCarregamento = setInterval(() => {
    indice = (indice + 1) % mensagens.length;
    mensagem.style.opacity = "0";
    setTimeout(() => {
      mensagem.textContent = mensagens[indice];
      mensagem.style.opacity = "1";
    }, 160);
  }, 3200);
}

function esconderCarregamento() {
  if (intervaloMensagensCarregamento) clearInterval(intervaloMensagensCarregamento);
  intervaloMensagensCarregamento = null;
  const overlay = document.getElementById("loadingOverlay");
  if (overlay) {
    overlay.classList.remove("ativo");
    overlay.style.display = "none";
    overlay.style.visibility = "hidden";
    overlay.setAttribute("hidden", "");
    overlay.setAttribute("aria-hidden", "true");
  }
  document.body.classList.remove("tarefa-em-andamento");
  console.log("[Decupagem] Tela de carregamento fechada.");
}

function alternarCarregamentoMinimizado() {
  const caixa = document.querySelector("#loadingOverlay .carregamento-caixa");
  const botao = document.getElementById("btnMinimizarCarregamento");
  if (!caixa || !botao) return;
  const minimizado = caixa.classList.toggle("minimizado");
  botao.textContent = minimizado ? "+" : "−";
  botao.title = minimizado ? "Expandir atividade" : "Minimizar atividade";
  botao.setAttribute("aria-label", botao.title);
}

function resumoOperacao(dados) {
  const resumo = dados.operation_summary || {};
  const modelos = Object.entries(resumo.models || {})
    .filter(([, modelo]) => modelo && modelo !== "não usada")
    .map(([etapa, modelo]) => etapa + ": " + modelo).join(" | ");
  const quantidades = Object.entries(resumo.quantities || {})
    .map(([nome, valor]) => nome.replaceAll("_", " ") + ": " + valor).join(" | ");
  return [quantidades, modelos ? "Modelos — " + modelos : ""].filter(Boolean).join(" | ");
}

function mostrarResumoOperacao(titulo, mensagem, dados) {
  const popup = document.getElementById("operationPopup");
  if (!popup) return;
  document.getElementById("operationPopupTitle").textContent = titulo;
  const avisos = Array.isArray(dados.warnings) ? dados.warnings.filter(Boolean) : [];
  document.getElementById("operationPopupMessage").textContent = mensagem;
  if (avisos.length) {
    document.getElementById("operationPopupMessage").textContent += "\n\nAviso: " + avisos.join(" ");
  }
  const resumo = dados.operation_summary || {};
  const quantidades = Object.entries(resumo.quantities || {})
    .map(([nome, valor]) => nome.replaceAll("_", " ") + ": " + valor).join("\n");
  const modelos = Object.entries(resumo.models || {})
    .filter(([, modelo]) => modelo)
    .map(([etapa, modelo]) => etapa + ": " + modelo).join("\n");
  document.getElementById("operationPopupSummary").textContent =
    "Quantidades\n" + (quantidades || "Não informado") + "\n\nModelos\n" + (modelos || "Não informado");
  if (avisos.length) {
    document.getElementById("operationPopupSummary").textContent += "\n\nAvisos\n" + avisos.join("\n");
  }
  const silencio = dados.silence_audit;
  if (silencio) {
    const preservados = Object.entries(silencio.preservation_reasons || {})
      .map(([motivo, total]) => motivo.replaceAll("_", " ") + ": " + total).join("; ");
    document.getElementById("operationPopupSummary").textContent +=
      "\n\nAuditoria de silêncio (estimativa XML)\n" +
      "Original: " + silencio.original_seconds + "s | Final estimado: " + silencio.estimated_final_seconds +
      "s | Proposto como disabled: " + silencio.planned_disabled_seconds + "s; removido automaticamente: 0s\n" +
      "Identificados: " + silencio.silences_identified + " | Propostas: " + silencio.planned_silence_intervals +
      " | Pausas reduzidas: " + silencio.pauses_reduced + " | Preservados: " + silencio.preserved_intervals +
      " | Residuais: " + silencio.residual_silences + "\n" +
      "Divergência plano/XML: " + silencio.plan_xml_divergence_seconds + "s\n" +
      "Motivos preservados: " + (preservados || "nenhum") +
      "\nO áudio renderizado ainda precisa de auditoria. Diagnostico: " + (dados.silence_diagnostic_path || dados.diagnostic_path || "indisponivel");
  }
  popup.hidden = false;
  popup.style.display = "flex";
}

function fecharResumoOperacao() {
  const popup = document.getElementById("operationPopup");
  if (popup) { popup.hidden = true; popup.style.display = "none"; }
}

function atualizarBotaoCancelar() {
  const botao = document.getElementById("btnCancelarTarefa");
  if (!botao) return;
  botao.classList.toggle("visivel", Boolean(tarefaCancelavelId));
  botao.disabled = !tarefaCancelavelId;
}

async function cancelarTarefaAtual() {
  if (!tarefaCancelavelId) return;
  const botoes = [document.getElementById("btnCancelarTarefa")].filter(Boolean);
  botoes.forEach((botao) => { botao.disabled = true; });
  try {
    await acaoJob(tarefaCancelavelId, "cancel");
    definirStatus("Cancelamento solicitado. A tarefa será interrompida ao concluir a etapa segura atual.");
  } catch (erro) {
    definirStatus("Não foi possível cancelar: " + (erro.message || String(erro)));
    atualizarBotaoCancelar();
    botoes.forEach((botao) => { botao.disabled = false; });
  }
}

function mensagemErroFila(valor) {
  if (typeof valor === "string") return valor.replace(/\s+/g, " ").trim().slice(0, 240);
  if (Array.isArray(valor)) return valor.slice(0, 2).map(mensagemErroFila).filter(Boolean).join("; ") || "Detalhes indisponíveis";
  if (valor && typeof valor === "object") {
    const humano = valor.detail ?? valor.message ?? valor.msg ?? valor.reason ?? valor.error;
    const tecnico = valor.code ?? valor.status_code;
    if (humano != null && humano !== valor) {
      const texto = mensagemErroFila(humano);
      return tecnico != null && String(tecnico) !== texto ? texto + " (" + String(tecnico).slice(0, 48) + ")" : texto;
    }
    if (tecnico != null) return String(tecnico).slice(0, 120);
  }
  return "Detalhes indisponíveis";
}

function dataLegivelJob(valor) {
  if (valor == null || valor === "") return "";
  let data;
  if (typeof valor === "number" || /^\d+(\.\d+)?$/.test(String(valor))) {
    let timestamp = Number(valor);
    if (timestamp < 1e12) timestamp *= 1000;
    data = new Date(timestamp);
  } else data = new Date(valor);
  return Number.isNaN(data.getTime()) ? "" : data.toLocaleString();
}

function resumoResultadoJob(job) {
  const valor = job.status === "failed" || job.status === "interrupted" || job.status === "cancelled"
    ? job.error : job.result;
  if (typeof valor === "string") return mensagemErroFila(valor);
  if (!valor || typeof valor !== "object") return "";
  for (const chave of ["detail", "message", "summary", "status_text"]) {
    if (valor[chave] != null) return mensagemErroFila(valor[chave]);
  }
  return "";
}

// Controles HTML comuns recebem acabamento FIAP sem o desenho nativo cinza do UXP.
function prepararBotaoUxP(elemento) {
  elemento.classList.add("uxp-button");
  elemento.setAttribute("role", "button");
  elemento.tabIndex = 0;
  let desabilitado = false;
  Object.defineProperty(elemento, "disabled", {
    configurable: true,
    get: () => desabilitado,
    set: (valor) => {
      desabilitado = Boolean(valor);
      elemento.setAttribute("aria-disabled", String(desabilitado));
      elemento.tabIndex = desabilitado ? -1 : 0;
    },
  });
  elemento.disabled = false;
  elemento.addEventListener("click", (evento) => {
    if (!elemento.disabled) return;
    evento.preventDefault();
    if (typeof evento.stopImmediatePropagation === "function") evento.stopImmediatePropagation();
  }, true);
  elemento.addEventListener("keydown", (evento) => {
    if (elemento.disabled || (evento.key !== "Enter" && evento.key !== " ")) return;
    evento.preventDefault();
    if (typeof elemento.onclick === "function") elemento.onclick(evento);
  });
  return elemento;
}

function substituirBotoesNativos() {
  for (const botao of Array.from(document.querySelectorAll("button"))) {
    if (!botao.parentNode) continue;
    const controle = document.createElement("div");
    for (const atributo of Array.from(botao.attributes)) {
      if (atributo.name !== "type") controle.setAttribute(atributo.name, atributo.value);
    }
    controle.textContent = botao.textContent;
    prepararBotaoUxP(controle);
    controle.disabled = botao.disabled;
    botao.parentNode.replaceChild(controle, botao);
  }
}

function textoEstadoJob(job) {
  if (job.task === "motion" && job.status === "succeeded" && job.result?.status === "blocked") return "⛔ Bloqueado";
  if (job.task === "motion" && job.status === "succeeded" && job.result?.status === "partial") return "◐ Concluída parcialmente";
  if (job.task === "motion" && job.status === "succeeded" && job.result?.status === "completed") return "✓ Concluída";
  const nomes = { queued: "• Aguardando", running: "● Processando", succeeded: "✓ Concluída",
    failed: "× Falhou", interrupted: "! Interrompida", cancelled: "− Cancelada" };
  let texto = nomes[job.status] || job.status;
  if (job.status === "queued" && Number.isFinite(job.queue_position)) texto +=
    job.queue_position === 1 ? " | Próxima" : " | depois de " + Math.max(0, job.queue_position - 1) + " tarefa(s)";
  if (job.cancel_requested) texto += " | cancelamento solicitado";
  if (job.status === "running" && job.progress) {
    const etapa = job.progress.stage || "Processando";
    const percentual = Number.isFinite(job.progress.percent) ? " " + job.progress.percent + "%" : "";
    texto += " | " + etapa + percentual;
  }
  if (job.attempts) texto += " | tentativa " + job.attempts;
  if (job.error) texto += " | " + mensagemErroFila(job.error) + " | ID " + String(job.id || "").slice(0, 12);
  return texto;
}

async function acaoJob(id, acao) {
  const resposta = await backendFetch(JOBS_URL + "/" + encodeURIComponent(id) + "/" + acao, { method: "POST" });
  if (!resposta.ok) {
    let detalhe;
    try { detalhe = await resposta.json(); } catch (_) { detalhe = null; }
    throw new Error(detalhe ? mensagemErroFila(detalhe) : "HTTP " + resposta.status);
  }
  await atualizarCentralDeTarefas();
}

function renderizarFila(jobs) {
  const posicaoRolagem = rolagemFilaPorTela[telaAtiva] || {};
  const ativas = document.getElementById("activeJobs");
  const historico = document.getElementById("historyJobs");
  const alternarHistorico = document.getElementById("btnAlternarHistorico");
  if (!ativas || !historico || !alternarHistorico) return;
  for (const [elemento, chave] of [[ativas, "active"], [historico, "history"]]) {
    if (elemento.dataset.scrollPersistente) continue;
    elemento.dataset.scrollPersistente = "1";
    elemento.addEventListener("scroll", () => {
      const posicoes = rolagemFilaPorTela[telaAtiva] || {};
      posicoes[chave] = elemento.scrollTop;
      rolagemFilaPorTela[telaAtiva] = posicoes;
    });
  }
  const posicaoAtiva = posicaoRolagem.active == null ? ativas.scrollTop : posicaoRolagem.active;
  const posicaoHistorico = posicaoRolagem.history == null ? historico.scrollTop : posicaoRolagem.history;
  const tipo = TAREFAS_POR_TELA[telaAtiva];
  const tituloFila = document.getElementById("tituloFila");
  if (tituloFila) tituloFila.textContent = TITULO_FILA_POR_TELA[telaAtiva];
  const jobsDaTela = tipo ? jobs.filter((job) => job.task === tipo) : [];
  const idsConhecidos = new Set(jobs.map((job) => String(job.id)));
  for (const id of elementosJobsPorId.keys()) if (!idsConhecidos.has(id)) elementosJobsPorId.delete(id);
  const ativos = jobsDaTela.filter((job) => job.status === "running" || job.status === "queued");
  const anteriores = jobsDaTela.filter((job) => !["running", "queued"].includes(job.status));
  ativos.sort((a, b) => (a.status === "running" ? 0 : 1) - (b.status === "running" ? 0 : 1) || (a.queue_position || 0) - (b.queue_position || 0));
  const timestamp = (job) => {
    const valor = Number(job.finished_at || job.created_at || 0);
    return Number.isFinite(valor) ? valor : Date.parse(job.finished_at || job.created_at || "") || 0;
  };
  anteriores.sort((a, b) => timestamp(b) - timestamp(a));
  if (!ativos.length) ativas.textContent = tipo ? "Nenhuma tarefa ativa nesta funcionalidade." : "Aprendizado não utiliza a fila de jobs.";
  if (!anteriores.length) {
    historico.textContent = tipo ? "Nenhum registro recente nesta funcionalidade." : "Aprendizado não utiliza a fila de jobs.";
    historico.dataset.emptyMessage = "1";
  } else if (historico.dataset.emptyMessage) {
    historico.textContent = "";
    historico.dataset.emptyMessage = "";
  }
  const historicoExpandido = historico.classList.contains("expandida");
  alternarHistorico.textContent = "Histórico (" + anteriores.length + ") " + (historicoExpandido ? "▾" : "▸");
  if (!ativos.length) ativas.dataset.emptyMessage = "1";
  else if (ativas.dataset.emptyMessage) {
    while (ativas.firstChild) ativas.removeChild(ativas.firstChild);
    ativas.dataset.emptyMessage = "";
  }
  alternarHistorico.setAttribute("aria-expanded", String(historicoExpandido));
  historico.setAttribute("aria-hidden", String(!historicoExpandido));
  for (const [grupo, destino] of [[ativos, ativas], [anteriores, historico]]) {
    const idsEsperados = new Set(grupo.map((job) => String(job.id)));
    for (const filho of Array.from(destino.children || [])) {
      if (filho.dataset?.jobId && !idsEsperados.has(filho.dataset.jobId)) destino.removeChild(filho);
    }
    let posicao = 0;
    for (const job of grupo) {
      const id = String(job.id);
      const assinatura = JSON.stringify({ task: job.task, status: job.status, title: job.title,
        queue_position: job.queue_position, progress: job.progress, cancel_requested: job.cancel_requested,
        attempts: job.attempts, error: job.error, result: job.result,
        created_at: job.created_at, finished_at: job.finished_at });
      let registro = elementosJobsPorId.get(id);
      if (!registro) {
        registro = { elemento: document.createElement("div"), assinatura: null };
        registro.elemento.dataset.jobId = id;
        elementosJobsPorId.set(id, registro);
      }
      const item = registro.elemento;
      if (registro.assinatura !== assinatura) {
        const outcome = job.task === "motion" && job.status === "succeeded" ? job.result?.status : null;
        item.className = "job-item " + job.status + (outcome === "blocked" ? " motion-blocked" : outcome === "partial" ? " motion-partial" : "");
        while (item.firstChild) item.removeChild(item.firstChild);
        const prefixo = document.createElement("span"); prefixo.className = "job-prefixo";
        prefixo.textContent = PREFIXO_FILA_POR_TAREFA[job.task] || job.task;
        const titulo = document.createElement("span"); titulo.className = "job-titulo";
        titulo.textContent = job.title || ((NOME_TAREFA[job.task] || job.task) + " sem titulo");
        titulo.title = titulo.textContent;
        titulo.setAttribute("aria-label", titulo.textContent);
        const detalhe = document.createElement("span"); detalhe.className = "job-detalhe";
        detalhe.textContent = textoEstadoJob(job);
        item.appendChild(prefixo); item.appendChild(titulo); item.appendChild(detalhe);
        const resultado = resumoResultadoJob(job);
        if (resultado && resultado !== "Detalhes indisponíveis") {
          const mensagem = document.createElement("span"); mensagem.className = "job-detalhe job-mensagem";
          mensagem.textContent = resultado;
          item.appendChild(mensagem);
        }
        const data = dataLegivelJob(job.finished_at || job.created_at);
        if (data && destino === historico) {
          const horario = document.createElement("span"); horario.className = "job-data";
          horario.textContent = data;
          item.appendChild(horario);
        }
        if (job.task === "motion" && job.status === "succeeded" && job.result && job.result.status !== "blocked") {
          const abrir = prepararBotaoUxP(document.createElement("button"));
          abrir.textContent = "Ver briefing e exportar arquivos";
          abrir.onclick = () => mostrarResultadoMotion(job.result, job.id);
          item.appendChild(abrir);
        }
        const motionBlocked = job.task === "motion" && job.status === "succeeded" && job.result?.status === "blocked";
        if (["queued", "running", "failed", "interrupted", "cancelled"].includes(job.status) || motionBlocked) {
          const acoes = document.createElement("div"); acoes.className = "job-acoes";
          const botao = prepararBotaoUxP(document.createElement("div"));
          const ativo = job.status === "queued" || job.status === "running";
          botao.textContent = ativo ? (job.status === "running" ? "Solicitar cancelamento" : "Cancelar") : "Repetir";
          botao.disabled = ativo && Boolean(job.cancel_requested);
          botao.onclick = () => acaoJob(job.id, ativo ? "cancel" : "retry").catch((erro) => definirStatus("Fila | ID " + String(job.id).slice(0, 12) + ": " + mensagemErroFila(erro.message)));
          acoes.appendChild(botao);
          item.appendChild(acoes);
        }
        registro.assinatura = assinatura;
      }
      const filhoNaPosicao = destino.children[posicao];
      if (filhoNaPosicao !== item) destino.insertBefore(item, filhoNaPosicao || null);
      posicao += 1;
    }
  }
  ativas.scrollTop = Number(posicaoAtiva) || 0;
  historico.scrollTop = Number(posicaoHistorico) || 0;
  rolagemFilaPorTela[telaAtiva] = { active: ativas.scrollTop, history: historico.scrollTop };
}

async function atualizarCentralDeTarefas() {
  const lista = document.getElementById("activeJobs");
  if (!lista || atualizacaoFilaEmAndamento) return;
  const telaConsultada = telaAtiva;
  const tipo = TAREFAS_POR_TELA[telaConsultada];
  if (!tipo) { renderizarFila([]); return; }
  atualizacaoFilaEmAndamento = true;
  try {
    const resposta = await backendFetch(JOBS_URL + "?task=" + encodeURIComponent(tipo) + "&limit=500");
    if (!resposta.ok) throw new Error("HTTP " + resposta.status);
    const dados = await resposta.json();
    if (!Array.isArray(dados.jobs)) throw new Error("Resposta da fila sem lista de tarefas.");
    if (telaConsultada === telaAtiva) {
      ultimosJobsDaFila = dados.jobs;
      renderizarFila(ultimosJobsDaFila);
    }
  } catch (erro) {
    lista.textContent = "Central indisponível: " + mensagemErroFila(erro.message);
    lista.dataset.emptyMessage = "1";
    const historico = document.getElementById("historyJobs");
    if (historico) {
      historico.textContent = "Histórico indisponível; os registros locais não foram apagados.";
      historico.dataset.emptyMessage = "1";
    }
  } finally {
    atualizacaoFilaEmAndamento = false;
  }
}

/** Envia uma tarefa pesada e recebe seu identificador persistente na fila. */
async function enfileirarTarefa(task, payload) {
  let resposta;
  try {
    resposta = await backendFetch(JOBS_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task, payload }),
    });
  } catch (erro) {
    throw new Error("Backend inacessível: " + (erro.message || String(erro)));
  }
  if (!resposta.ok) {
    const detalhe = await resposta.text();
    throw new Error("Não foi possível entrar na fila (HTTP " + resposta.status + "): " + detalhe);
  }
  const job = await resposta.json();
  atualizarCentralDeTarefas();
  return job;
}

/** Aguarda a tarefa sem travar o painel e mostra a posição enquanto ela espera. */
async function aguardarTarefa(job, nome) {
  tarefaCancelavelId = job.id;
  atualizarBotaoCancelar();
  try {
    while (true) {
      const resposta = await backendFetch(JOBS_URL + "/" + encodeURIComponent(job.id));
      if (!resposta.ok) throw new Error("Não foi possível consultar a tarefa (HTTP " + resposta.status + ").");
      const atual = await resposta.json();
      if (atual.status === "queued") {
      const emExecucao = atual.running_job && NOME_TAREFA[atual.running_job.task];
      definirStatus(
        nome + " aguardando" +
        (atual.queue_position ? " (posicao " + atual.queue_position + " entre as aguardando)" : "") +
        (emExecucao ? ". Em execucao agora: " + emExecucao + "." : ".")
      );
      await new Promise((resolve) => setTimeout(resolve, 1200));
      continue;
      } else if (atual.status === "running") {
      const motionProgress = atual.task === "motion" && atual.progress;
      definirStatus(motionProgress ? nome + ": " + (motionProgress.stage || "Processando") +
        (motionProgress.percent == null ? "" : " (" + motionProgress.percent + "%)") :
        nome + " em processamento. As demais tarefas aguardam na fila.");
      await new Promise((resolve) => setTimeout(resolve, 1200));
      continue;
    } else if (atual.status === "succeeded") {
      return atual.result;
    } else if (atual.status === "failed") {
      const erro = atual.error || {};
      const detalhe = mensagemErroFila(erro.detail);
      const falha = new Error(detalhe !== "Detalhes indisponíveis" ? detalhe : "A tarefa falhou (HTTP " + (erro.status_code || 500) + ").");
      falha.statusCode = erro.status_code;
      falha.detail = erro.detail;
      throw falha;
    } else if (atual.status === "cancelled") {
      const cancelada = new Error("Tarefa cancelada pelo operador.");
      cancelada.cancelled = true;
      throw cancelada;
    } else if (atual.status === "interrupted") {
      throw new Error("A tarefa foi interrompida antes de concluir. Use Repetir na fila.");
    } else {
      throw new Error("Estado desconhecido da tarefa: " + atual.status);
    }
    }
  } finally {
    if (tarefaCancelavelId === job.id) {
      tarefaCancelavelId = null;
      atualizarBotaoCancelar();
    }
    // Mostra imediatamente a acao Repetir para tarefas falhas/interrompidas.
    atualizarCentralDeTarefas().catch(() => {});
  }
}

/** Compatibiliza a resposta da fila com as rotinas ja existentes do painel. */
async function filaComoResposta(task, payload, nome) {
  const job = await enfileirarTarefa(task, payload);
  const dados = await aguardarTarefa(job, nome);
  return { ok: true, json: async () => dados };
}

/**
 * Exporta a sequencia ativa para um XML temporario controlado pelo painel.
 * A API foi introduzida no Premiere 26.2; quem usa uma versao anterior ainda
 * pode selecionar manualmente um XML final ja exportado.
 */
async function exportarSequenciaAtivaParaAprendizado() {
  const premiere = require("premierepro");
  const projeto = await premiere.Project.getActiveProject();
  if (!projeto) throw new Error("Nenhum projeto ativo no Premiere Pro.");
  const sequencia = await projeto.getActiveSequence();
  if (!sequencia) throw new Error("Deixe ativa a sequência final que será usada para aprendizado.");
  const conversor = premiere.ProjectConverter;
  if (!conversor || typeof conversor.exportAsFinalCutProXML !== "function") {
    throw new Error("EXPORTACAO_XML_INDISPONIVEL");
  }
  const pastaDados = await localFileSystem.getDataFolder();
  const nomeSeguro = String(sequencia.name || "sequencia")
    .replace(/[<>:"/\\|?*]+/g, "_").slice(0, 80) || "sequencia";
  const caminhoSaida = pastaDados.nativePath.replace(/[\\/]$/, "") + "\\" +
    "decupagem_revisado_" + nomeSeguro + "_" + Date.now() + ".xml";
  const exportado = await conversor.exportAsFinalCutProXML(
    sequencia, caminhoSaida, true
  );
  if (!exportado) throw new Error("O Premiere não conseguiu exportar a sequência ativa como FCP XML.");
  return caminhoSaida;
}

/** Bloqueia envios simultaneos e oferece repetir apenas depois de uma tentativa. */
function definirCorteEmAndamento(ocupado) {
  corteEmAndamento = ocupado;
  for (const id of ["btnProcessar", "btnProcessarTopo", "btnTentarNovamente", "btnModoEconomico",
    "projectType", "editorialReview", "economicMode", "audioFollowsCamera", "sceneReferenceCompare"]) {
    const elemento = document.getElementById(id);
    if (elemento) elemento.disabled = ocupado;
  }
  const repetir = document.getElementById("btnTentarNovamente");
  if (repetir) repetir.classList.toggle("visivel", !ocupado && Boolean(ultimaSolicitacaoDeProcessamento));
}

/** Repete as fontes e opcoes da ultima solicitacao, sem abrir seletores. */
async function tentarNovamente() {
  if (!ultimaSolicitacaoDeProcessamento || corteEmAndamento) return;
  const fontes = ultimaSolicitacaoDeProcessamento;
  document.getElementById("projectType").value = fontes.project_type;
  document.getElementById("editorialReview").checked = fontes.editorial_review;
  document.getElementById("economicMode").checked = fontes.editorial_mode === "economic";
  document.getElementById("audioFollowsCamera").checked = Boolean(fontes.audio_follows_camera);
  const comparar = document.getElementById("sceneReferenceCompare");
  if (comparar) comparar.checked = Boolean(fontes.scene_reference_compare);
  atualizarOpcoesVideocast();
  await processarAula(fontes);
}

function criarTutorial(texto) {
  const caixa = document.createElement("section");
  caixa.className = "tutorial";
  const alternar = prepararBotaoUxP(document.createElement("div"));
  alternar.className = "tutorial-toggle";
  alternar.classList.add("uxp-button");
  alternar.textContent = "Como usar";
  alternar.setAttribute("aria-expanded", "false");
  const conteudo = document.createElement("div");
  conteudo.className = "tutorial-content";
  let numero = 0;
  conteudo.innerHTML = texto.replace(/^<strong>Como usar<\/strong>/, "")
    .replace(/<ol>/g, '<div class="tutorial-lista">').replace(/<\/ol>/g, "</div>")
    .replace(/<li>/g, () => '<div class="tutorial-item"><span class="tutorial-numero">' + (++numero) + '.</span><span>')
    .replace(/<\/li>/g, "</span></div>");
  alternar.onclick = () => {
    const expandido = !caixa.classList.contains("expandida");
    caixa.classList.toggle("expandida", expandido);
    alternar.setAttribute("aria-expanded", String(expandido));
  };
  caixa.appendChild(alternar);
  caixa.appendChild(conteudo);
  return caixa;
}

function atualizarOpcoesVideocast() {
  const opcao = document.getElementById("audioFollowsCameraOption");
  const compararOpcao = document.getElementById("sceneReferenceCompareOption");
  const direcaoEditorial = document.getElementById("videocastEditorialNotes");
  const tipo = document.getElementById("projectType").value;
  if (opcao) opcao.classList.toggle("visivel", tipo === "videocast");
  if (compararOpcao) compararOpcao.classList.toggle("visivel", tipo === "videocast");
  if (direcaoEditorial) {
    direcaoEditorial.hidden = tipo !== "videocast";
    direcaoEditorial.style.display = tipo === "videocast" ? "block" : "none";
  }
  const tipoAprendizado = document.getElementById("learningProjectType");
  if (tipoAprendizado) tipoAprendizado.value = tipo;
  atualizarContextoAprendizado();
}

function atualizarContextoAprendizado() {
  const tipo = document.getElementById("learningProjectType");
  const dica = document.getElementById("learningContextHint");
  if (!tipo || !dica) return;
  dica.textContent = tipo.value === "videocast"
    ? "Este registro fica isolado para videocast: cortes de fala, ritmo de conversa e direção de câmeras."
    : "Este registro fica isolado para videoaula: cortes, ritmo, clareza didática, tela e recursos de aula. Não será usado para escolhas de câmera de videocast.";
}

function formatarMedidaAudio(valor, unidade) {
  const numero = Number(valor);
  return valor === null || valor === undefined || valor === "" || !Number.isFinite(numero)
    ? "indisponível" : numero.toFixed(2) + " " + unidade;
}

async function nivelarAudioSelecionado() {
  const resultado = document.getElementById("audioLevelingResult");
  resultado.textContent = "";
  const caminho = await selecionarFonte("o áudio de diálogo ou render de diálogo da timeline", true,
    ["wav", "aif", "aiff", "flac", "mp3", "m4a", "mp4", "mov"]);
  if (!caminho) return;
  const modo = document.getElementById("audioMode").value;
  const dados = await aguardarTarefa(await enfileirarTarefa("audio_leveling", {
    source_path: caminho, mode: modo, preset: "graduacao",
    start_seconds: null, end_seconds: null, custom: null
  }), "Nivelamento de áudio");
  const antes = dados.before || {};
  const depois = dados.after || {};
  const linhas = [
    "Arquivo: " + caminho,
    "Modo: " + modo + " | cache: " + (dados.cache_hit ? "hit" : "miss"),
    "LUFS integrado: " + formatarMedidaAudio(antes.integrated_lufs, "LUFS") + " → " + formatarMedidaAudio(depois.integrated_lufs, "LUFS"),
    "True peak: " + formatarMedidaAudio(antes.true_peak_dbtp, "dBTP") + " → " + formatarMedidaAudio(depois.true_peak_dbtp, "dBTP"),
    "LRA: " + formatarMedidaAudio(antes.lra_lu, "LU") + " → " + formatarMedidaAudio(depois.lra_lu, "LU"),
    "RMS: " + formatarMedidaAudio(antes.rms_dbfs, "dBFS") + " → " + formatarMedidaAudio(depois.rms_dbfs, "dBFS"),
    "Variação short-term: " + formatarMedidaAudio(antes.short_term_range_lufs, "LU") + " → " + formatarMedidaAudio(depois.short_term_range_lufs, "LU"),
    "Variação RMS nas janelas com voz: " + formatarMedidaAudio(antes.speech_rms_spread_db, "dB") + " → " + formatarMedidaAudio(depois.speech_rms_spread_db, "dB"),
    "Possível clipping / amostras próximas do limite: " + (antes.clipped_samples ?? "indisponível") + " → " + (depois.clipped_samples ?? "indisponível"),
    "Duração: " + formatarMedidaAudio(antes.duration_seconds, "s") + " → " + formatarMedidaAudio(depois.duration_seconds, "s"),
    "Diferença em amostras: " + (dados.sample_delta ?? "não aplicável"),
    "Processamento: " + formatarMedidaAudio(dados.processing_seconds, "s")
  ];
  if (dados.output_path) linhas.push("WAV validado: " + dados.output_path);
  if (antes.clipped_samples > 0) linhas.push("Aviso: há amostras próximas do limite; confirme clipping por escuta/forma de onda. Sinal já perdido não é restaurado.");
  linhas.push("Nenhuma alteração foi feita na timeline. Posicione manualmente o WAV e desative o áudio original do mesmo diálogo.");
  resultado.textContent = linhas.join("\n");
  definirStatus(modo === "analyze" ? "Análise de áudio concluída." : "WAV tratado e medido. Aplicação na timeline pendente de revisão manual.");
  if (!dados.output_path) return;
  const importar = confirm("Deseja importar o WAV tratado para o bin do projeto ativo? Isso NÃO o coloca na timeline.");
  if (!importar) return;
  const premiere = require("premierepro");
  const projeto = await premiere.Project.getActiveProject();
  if (!projeto) throw new Error("Sem projeto ativo; o WAV foi salvo, mas não importado.");
  const bin = await projeto.getInsertionBin();
  const importado = await projeto.importFiles([dados.output_path], false, bin, false);
  if (!importado) throw new Error("O Premiere não confirmou a importação. O WAV continua salvo em " + dados.output_path);
  definirStatus("WAV importado no projeto. Aplicação na timeline e desligamento do original continuam manuais.");
}

function configurarAbas() {
  if (document.querySelector("#workflowNav")) return;
  const definicoes = [
    { id: "cortar", titulo: "Decupagem", icon: "cut", tutorial: "<strong>Como usar</strong><ol><li>Escolha se é vídeo-aula ou videocast.</li><li>Ative a revisão por IA para avaliar erros, retakes e bastidores.</li><li>Selecione as fontes ao processar. O resultado abre em uma nova sequência no Premiere.</li></ol>" },
    { id: "abertura", titulo: "Abertura de videocast", icon: "film", tutorial: "<strong>Como usar</strong><ol><li>Com o videocast finalizado, escolha seu render completo.</li><li>A ferramenta encontra falas fortes em partes distintas da conversa.</li><li>Importe a sequência curta e ajuste as escolhas editoriais finais.</li></ol>" },
    { id: "letterings", titulo: "Letterings", icon: "type", tutorial: "<strong>Como usar</strong><ol><li>Finalize os cortes e deixe a sequência revisada ativa.</li><li>Informe o contexto e selecione um render completo da sequência final, desde o início e sem alterar os tempos.</li><li>As indicações têm até quatro palavras; siglas recebem indicação a cada menção. Revise os marcadores e confira visualmente slides e textos já presentes na imagem.</li><li>Você pode continuar editando outras sequências enquanto a análise roda; os marcadores serão inseridos na sequência selecionada ao final.</li></ol>" },
    { id: "motion", titulo: "Briefing para Motion", icon: "clapper", tutorial: "<strong>Como usar</strong><ol><li>Selecione o XML e o MP4 finais. Confirme a correspondência somente se o vídeo for a exportação completa da sequência.</li><li>Transcrição e PDF/PPTX são opcionais. Cancele a seleção da transcrição para procurar cache compatível. Declare a base zero somente para transcrição do MP4 final.</li><li>Confira os itens REVISAR, os timecodes e as páginas candidatas no vídeo. Salve os artefatos pelo resultado ou histórico.</li><li>Para usar o legado, desmarque a integração aprimorada e informe o nome da mídia de tela e a transcrição.</li></ol>" },
    { id: "audio", titulo: "Nivelamento de áudio", icon: "audio", tutorial: "<strong>Como usar</strong><ol><li>Selecione somente o áudio de diálogo, sem músicas, efeitos ou ambiências.</li><li>Se houver cortes ou efeitos na timeline, exporte antes um WAV do diálogo editado. O arquivo inteiro será processado com o perfil padrão.</li><li>Confira o diagnóstico e importe opcionalmente o novo WAV; o original não é substituído e a aplicação na timeline é manual.</li></ol>" },
    { id: "auditar", titulo: "Auditoria", icon: "shield", tutorial: "<strong>Como usar</strong><ol><li>Finalize sua edição e deixe a sequência ativa.</li><li>Selecione o render/proxy final da sequência.</li><li>Revise os marcadores coloridos: vermelho para jump cut, e cores distintas para áudio, imagem, continuidade e conteúdo.</li></ol>" },
    { id: "aprender", titulo: "Aprendizado", icon: "brain", tutorial: "<strong>Como usar</strong><ol><li>Selecione os XMLs originais da IA e o XML exportado da sequência final.</li><li>As diferenças e categorias opcionais são registradas automaticamente. O envio agregado ao cloud ocorre em segundo plano quando configurado.</li><li>Registros pendentes permanecem locais até uma nova tentativa; nenhuma regra editorial é promovida diretamente para produção.</li></ol>" },
  ];
  const sidebar = document.getElementById("workflowSidebar");
  const shell = document.getElementById("appShell");
  if (!sidebar || !shell) return;
  const caminhoIcone = (nome, ativo) => "assets/nav_" + nome + (ativo ? "_active" : "") + ".png";
  const ativarPorTeclado = (elemento, acao) => {
    elemento.onkeydown = (evento) => {
      if (evento.key !== "Enter" && evento.key !== " ") return;
      if (typeof evento.preventDefault === "function") evento.preventDefault();
      acao();
    };
  };
  const criarIcone = (nome, ativo) => {
    const icone = document.createElement("span");
    icone.className = "nav-icon";
    const imagem = document.createElement("img");
    imagem.setAttribute("src", caminhoIcone(nome, ativo));
    imagem.setAttribute("width", "20");
    imagem.setAttribute("height", "20");
    imagem.setAttribute("alt", "");
    imagem.style.display = "block";
    imagem.style.width = "20px";
    imagem.style.height = "20px";
    imagem.style.opacity = "1";
    imagem.style.visibility = "visible";
    imagem.onerror = () => console.error("[Decupagem] Ícone PNG não carregado:", imagem.getAttribute("src"));
    icone.appendChild(imagem);
    return icone;
  };
  const navegacao = document.createElement("nav");
  navegacao.id = "workflowNav";
  navegacao.setAttribute("aria-label", "Áreas do painel");
  let ativo = "cortar";
  const alternarMenu = (recolher) => {
    sidebar.classList.toggle("recolhida", recolher);
    shell.classList.toggle("menu-expandido", !recolher);
    controle.setAttribute("aria-expanded", String(!recolher));
    controle.setAttribute("aria-label", recolher ? "Expandir menu" : "Recolher menu");
    controle.title = recolher ? "Expandir menu" : "Recolher menu";
  };
  const mostrar = (id) => {
    const telaAnterior = telaAtiva;
    const ativosFilaAtual = document.getElementById("activeJobs");
    const historicoFilaAtual = document.getElementById("historyJobs");
    if (ativosFilaAtual || historicoFilaAtual) rolagemFilaPorTela[telaAtiva] = {
      active: ativosFilaAtual ? ativosFilaAtual.scrollTop : 0,
      history: historicoFilaAtual ? historicoFilaAtual.scrollTop : 0,
    };
    ativo = id;
    telaAtiva = id;
    for (const painel of document.querySelectorAll(".tab-panel")) {
      const inativo = painel.dataset.tab !== id;
      painel.classList.toggle("inativa", inativo);
      painel.style.display = inativo ? "none" : "block";
      painel.hidden = inativo;
    }
    for (const aba of navegacao.querySelectorAll(".nav-item")) {
      const ativa = aba.dataset.tab === id;
      aba.classList.toggle("ativa", ativa);
      aba.setAttribute("aria-current", ativa ? "page" : "false");
      const imagemIcone = aba.children[0] && aba.children[0].children[0];
      if (imagemIcone) imagemIcone.setAttribute("src", caminhoIcone(aba.dataset.icon, ativa));
    }
    if (typeof renderizarFila === "function" && typeof ultimosJobsDaFila !== "undefined") renderizarFila(ultimosJobsDaFila);
    if (telaAnterior !== id) atualizarCentralDeTarefas();
  };
  const controle = document.createElement("div");
  controle.className = "nav-toggle";
  controle.setAttribute("role", "button");
  controle.setAttribute("tabindex", "0");
  const iconeMenu = criarIcone("menu");
  const textoMenu = document.createElement("span");
  textoMenu.className = "nav-label";
  textoMenu.textContent = "Menu";
  controle.appendChild(iconeMenu);
  controle.appendChild(textoMenu);
  const alternarMenuPorAcao = () => alternarMenu(!sidebar.classList.contains("recolhida"));
  controle.onclick = alternarMenuPorAcao;
  ativarPorTeclado(controle, alternarMenuPorAcao);
  alternarMenu(typeof window !== "undefined" && window.innerWidth <= 480);
  sidebar.appendChild(controle);
  definicoes.forEach((definicao) => {
    const painel = document.querySelector('main.painel > section.bloco[data-workflow="' + definicao.id + '"]');
    if (!painel) {
      console.error("Painel ausente para o fluxo: " + definicao.id);
      return;
    }
    painel.classList.add("tab-panel");
    painel.dataset.tab = definicao.id;
    const inativo = definicao.id !== ativo;
    painel.classList.toggle("inativa", inativo);
    painel.style.display = inativo ? "none" : "block";
    painel.hidden = inativo;
    painel.insertBefore(criarTutorial(definicao.tutorial), painel.children[2] || null);
    const aba = document.createElement("div");
    aba.className = "nav-item" + (definicao.id === ativo ? " ativa" : "");
    aba.setAttribute("role", "button");
    aba.setAttribute("tabindex", "0");
    aba.dataset.tab = definicao.id;
    aba.dataset.icon = definicao.icon;
    aba.title = definicao.titulo;
    aba.setAttribute("aria-label", definicao.titulo);
    aba.setAttribute("aria-current", definicao.id === ativo ? "page" : "false");
    const icone = criarIcone(definicao.icon, definicao.id === ativo);
    const texto = document.createElement("span");
    texto.className = "nav-label";
    texto.textContent = definicao.titulo;
    aba.appendChild(icone);
    aba.appendChild(texto);
    const selecionarAba = () => {
      if (sidebar.classList.contains("recolhida")) { alternarMenu(false); return; }
      mostrar(definicao.id);
      alternarMenu(true);
    };
    aba.onclick = selecionarAba;
    ativarPorTeclado(aba, selecionarAba);
    navegacao.appendChild(aba);
  });
  sidebar.appendChild(navegacao);
  mostrar(ativo);
}

async function processarUltimaNoModoEconomico() {
  if (!ultimaSolicitacaoDeProcessamento || corteEmAndamento) return;
  document.getElementById("economicMode").checked = true;
  await processarAula({ ...ultimaSolicitacaoDeProcessamento, editorial_mode: "economic" });
}

function mostrarAcaoModoEconomico(mostrar) {
  const botao = document.getElementById("btnModoEconomico");
  if (botao) botao.classList.toggle("visivel", mostrar);
}

async function concluirProcessamento(dados) {
  if (dados.status !== "success" || !dados.xml_path) {
    definirStatus("Erro: resposta inesperada do backend.");
    return;
  }
  mostrarAcaoModoEconomico(false);
  ultimoXmlGeradoPath = dados.xml_path;
  ultimoDiagnosticoPath = dados.diagnostic_path || null;
  definirStatus("XML gerado. Importando no Premiere Pro...");
  await importarXmlNoPremiere(dados.xml_path);
  await colorirTagsDeCorteNaSequenciaAtiva();
  const sincronizacao = dados.synchronization || [];
  const resumo = sincronizacao.map((fonte) =>
    fonte.source + ": inicio no PGM " + fonte.offset_seconds.toFixed(3) + "s"
  ).join("; ");
  const modeloCortes = (dados.ai_models && dados.ai_models.cuts) || "modelo configurado";
  const ignoradas = (dados.skipped_sources || []).map((fonte) => fonte.source).join(", ");
  const comparativo = dados.scene_visual_comparison;
  const resumoComparativo = comparativo
    ? comparativo.status === "ok"
      ? " | Comparativo (não aplicado): " + (comparativo.cuts_seconds || []).length + " cortes, " +
        (comparativo.shots || []).filter((shot) => !shot.camera).length + " planos sem câmera identificada, " +
        (comparativo.divergences || []).length + " divergências; relatório: " + (dados.diagnostic_path || "diagnóstico")
      : " | Comparativo visual indisponível; direção por áudio mantida: " +
        (comparativo.reason || "verifique o diagnóstico")
    : "";
  const tempos = dados.performance_seconds || {};
  const auditoriaSilencios = dados.silence_audit || {};
  const resumoSilencios = auditoriaSilencios.audit_basis
    ? " | Silêncio estimado pelo XML: " + auditoriaSilencios.original_seconds + "s → " +
      auditoriaSilencios.estimated_final_seconds + "s; proposto disabled: " + auditoriaSilencios.planned_disabled_seconds + "s; " +
      auditoriaSilencios.planned_silence_intervals + " propostas; residual " + auditoriaSilencios.residual_silences +
      "; divergência plano/XML " + auditoriaSilencios.plan_xml_divergence_seconds + "s. Render final não auditado."
    : "";
  const resumoTempo = tempos.total ? " | Tempo: " + Math.round(tempos.total) + "s" +
    (tempos.transcription ? " (transcrição " + Math.round(tempos.transcription - (tempos.audio_sync || 0)) + "s" : "") +
    (tempos.editorial_analysis ? ", IA " + Math.round(tempos.editorial_analysis - (tempos.transcription || 0)) + "s)" : ")") : "";
  definirStatus("Cortes sugeridos importados como clipes desativados; a sequencia mantem duracao e sincronismo. " + resumo +
    (ignoradas ? " | Fontes ignoradas por falta de sincronizacao: " + ignoradas : "") +
    " | IA dos cortes: " + modeloCortes +
    (dados.editorial_mode_used === "economic" ? " (modo econômico)" : "") +
    " | Trechos com marcador REVISAR: " + (dados.review_count || 0) + resumoTempo +
     resumoComparativo + resumoSilencios +
    (resumoOperacao(dados) ? " | " + resumoOperacao(dados) : ""));
  mostrarResumoOperacao("Corte conclu\u00eddo", "Sugestoes importadas como clipes desativados. Revise os marcadores CORTE e REVISAR; voce decide quais aplicar no Premiere.", dados);
}

/** Aplica uma cor por categoria às tags de corte da sequência recém-importada. */
async function colorirTagsDeCorteNaSequenciaAtiva() {
  const premiere = require("premierepro");
  const projeto = await premiere.Project.getActiveProject();
  const sequencia = projeto && await projeto.getActiveSequence();
  const cores = premiere.Constants && premiere.Constants.MarkerColor;
  if (!sequencia || !cores) return;

  const corParaTag = {
    "REPETIÇÃO": cores.RED,
    "TOSSE": cores.ORANGE,
    "RISADA": cores.YELLOW,
    "SILÊNCIO": cores.CYAN,
    "ERRO DE FALA": cores.RED,
    "FALA INADEQUADA": cores.MAGENTA || cores.MAGNETA,
    "CONVERSA LATERAL": cores.MAGENTA || cores.MAGNETA,
    "DESVIO DE ASSUNTO": cores.MAGENTA || cores.MAGNETA,
    "PROBLEMA TÉCNICO": cores.BLUE,
    "BASTIDOR": cores.MAGENTA || cores.MAGNETA,
    "COMANDO DE CORTE": cores.ORANGE,
    "CORTE": cores.GREEN,
  };
  const marcadores = await premiere.Markers.getMarkers(sequencia);
  const listaMarcadores = await marcadores.getMarkers();
  projeto.lockedAccess(() => {
    projeto.executeTransaction((transacao) => {
      for (const marcador of listaMarcadores) {
        const nome = marcador.getName();
        if (!nome || !nome.startsWith("CORTE: ")) continue;
        const tag = nome.slice("CORTE: ".length);
        transacao.addAction(marcador.createSetColorByIndexAction(
          corParaTag[tag] || cores.GREEN
        ));
      }
    }, "Colorir tags de corte");
  });
}

/**
 * Cria uma sequencia auxiliar com marcadores de lettering para a versao que
 * o editor ja revisou. O arquivo deve ser uma exportacao da sequencia final.
 * @returns {Promise<void>}
 */
async function gerarBriefingMotion() {
  const botao = document.getElementById("btnMotionBriefing");
  if (botao && botao.disabled) return;
  const campoMidia = document.getElementById("motionScreenMedia");
  const midiaTela = String(campoMidia && campoMidia.value || "").trim();
  const enhanced = Boolean(document.getElementById("motionEnhanced")?.checked);
  const confirmExport = Boolean(document.getElementById("motionConfirmExport")?.checked);
  const confirmTranscript = Boolean(document.getElementById("motionConfirmTranscript")?.checked);
  const confirmTranscriptSequence = Boolean(document.getElementById("motionConfirmTranscriptSequence")?.checked);
  if (!enhanced && !midiaTela) throw new Error("No legado, informe parte do nome da mídia de tela como aparece no XML final.");
  if (botao) botao.disabled = true;
  try {
    const xml = await selecionarFonte("o XML exportado da sequência final", true, ["xml"]);
    if (!xml) return;
    const mp4 = enhanced ? await selecionarFonte("o MP4 final correspondente ao XML (Cancelar para briefing textual)", false, ["mp4"]) : null;
    const transcricao = await selecionarFonte("a transcrição temporal (Cancelar para buscar cache no aprimorado)", !enhanced, ["json", "srt", "vtt"]);
    if (!enhanced && !transcricao) return;
    const slides = await selecionarFonte("o PDF/PPTX dos slides da aula (Cancelar para continuar sem slides)", false, ["pdf", "pptx"]);
    definirStatus("Lendo XML e transcrição" + (slides ? " com o material de slides" : " sem material de slides") + " para preparar o briefing de motion...");
    const job = await enfileirarTarefa("motion", {
      revised_xml_path: xml, transcript_path: transcricao, slides_path: slides,
      screen_media_hint: midiaTela,
      enhanced, final_mp4_path: mp4, confirm_sequence_export: confirmExport,
      confirm_transcript_final: confirmTranscript,
      confirm_transcript_sequence: confirmTranscriptSequence,
    }, "Briefing para Motion");
    const dados = await aguardarTarefa(job, "Briefing para Motion");
    mostrarResultadoMotion(dados, job.id);
    definirStatus(dados.summary || "Briefing legado concluído.");
  } finally {
    if (botao) botao.disabled = false;
  }
}

function mostrarResultadoMotion(dados, jobId) {
  const panel = document.getElementById("motionResult");
  if (!panel) return;
  panel.textContent = "";
  const heading = document.createElement("p");
  heading.textContent = dados.summary || "Briefing legado — sem evidências do MP4.";
  panel.appendChild(heading);
  if (dados.status === "blocked") heading.style.color = "#ff6b6b";
  else if (dados.status === "partial") heading.style.color = "#ffca70";
  else if (dados.status === "completed") heading.style.color = "#61c9a8";
  if (dados.evidence_status) {
    const statusNames = {
      declared_by_editor_and_xml_fingerprint_checked: "declarada pelo editor; hash XML compatível",
      provided_text_available: "texto disponível; slide não confirmado visualmente",
      not_provided: "não fornecido", unreadable: "não foi possível ler",
      not_provided_or_unreadable: "ausente ou ilegível", unavailable: "indisponível",
      unavailable_or_incompatible: "indisponível ou incompatível", compatible: "compatível",
      confirmed: "confirmado pelas verificações temporais", inconclusive: "não validado",
      not_provided: "não fornecido", review: "revisão necessária",
    };
    const labels = { transcript_sequence: "Transcrição/XML", xml_mp4: "MP4/XML", slides: "PDF/PPTX", source_media_mapping: "Mapeamento de mídia-fonte" };
    const box = document.createElement("div"); box.style.padding = "5px 9px"; box.style.margin = "6px 0";
    for (const [key, label] of Object.entries(labels)) {
      if (dados.evidence_status[key] == null) continue;
      const line = document.createElement("p");
      line.textContent = label + ": " + (statusNames[dados.evidence_status[key]] || String(dados.evidence_status[key]));
      box.appendChild(line);
    }
    panel.appendChild(box);
  }
  const warnings = dados.warnings || [];
  for (const [title, items, color] of [
    ["Bloqueios", warnings.filter(x => String(x).startsWith("ERRO impeditivo")), "#ff7777"],
    ["Avisos", warnings.filter(x => !String(x).startsWith("ERRO impeditivo")), "#ffca70"],
  ]) {
    if (!items.length) continue;
    const group = document.createElement("div");
    group.style.borderLeft = "3px solid " + color;
    group.style.padding = "6px 9px";
    group.style.margin = "8px 0";
    const label = document.createElement("strong"); label.textContent = title; group.appendChild(label);
    for (const warning of items) { const line = document.createElement("p"); line.textContent = warning; group.appendChild(line); }
    panel.appendChild(group);
  }
  for (const [kind, key, label] of [["markdown", "briefing_path", "Markdown"], ["csv", "csv_path", "CSV"], ["json", "json_path", "JSON técnico"], ["editorial", "editorial_package_path", "Pacote editorial"], ["prompt", "prompt_path", "Prompt local"]]) {
    if (!dados[key]) continue;
    const button = prepararBotaoUxP(document.createElement("button"));
    button.textContent = "Salvar cópia: " + label;
    button.onclick = async () => {
      button.disabled = true;
      try {
        const response = await backendFetch(JOBS_URL + "/" + encodeURIComponent(jobId) + "/motion-artifacts/" + kind);
        if (!response.ok) throw new Error("Artefato indisponível (HTTP " + response.status + ").");
        const content = await response.text();
        const name = String(dados[key]).split(/[\\/]/).pop();
        const file = await localFileSystem.getFileForSaving(name);
        if (file) { await file.write(content); definirStatus("Arquivo salvo: " + file.nativePath); }
      } catch (error) { definirStatus("Briefing: " + error.message); }
      finally { button.disabled = false; }
    };
    panel.appendChild(button);
    const path = document.createElement("p"); path.textContent = dados[key]; panel.appendChild(path);
  }
  // Render in batches so long courses do not stall the UXP panel.
  const entries = dados.event_details || [];
  let index = 0;
  const more = prepararBotaoUxP(document.createElement("button"));
  more.textContent = "Mostrar próximas entradas";
  function appendBatch() {
    for (const event of entries.slice(index, index + 30)) {
      const card = document.createElement("div");
      card.style.borderLeft = "3px solid " + (event.status === "REVISAR" ? "#ffca70" : "#61c9a8");
      card.style.padding = "8px";
      card.style.marginBottom = "8px";
      card.textContent = event.status + " · " + event.timecode_start + " → " + event.timecode_end +
        (event.editorial_category ? " · " + event.editorial_category : "") +
        "\nFala: " + (event.speech || "sem fala alinhada") +
        (event.speakers && event.speakers.length ? "\nFalante: " + event.speakers.join(", ") : "") +
        "\nPágina candidata: " + (event.slide_number || "não identificada") +
        "\nInstrução: " + event.instruction + "\nEvidência: " + event.evidence +
        (event.review_reason ? "\nMotivo para revisão: " + event.review_reason : "") +
        (event.slide_review_reason ? "\nPágina candidata: " + event.slide_review_reason : "");
      panel.appendChild(card);
    }
    index += 30;
    more.hidden = index >= entries.length;
    panel.appendChild(more);
  }
  more.onclick = appendBatch;
  more.hidden = entries.length === 0;
  if (entries.length) appendBatch();
}

/**
 * Remove os clipes desativados da sequencia que estiver ativa e fecha as
 * lacunas em uma unica acao reversivel do Premiere. Nao usa a ultima
 * sequencia importada: o editor pode aplicar os cortes em qualquer sequencia.
 */
async function aplicarCortesDesativadosNaSequenciaAtiva() {
  const botao = document.getElementById("btnAplicarCortes");
  if (botao && botao.disabled) return;
  if (botao) botao.disabled = true;
  try {
    const premiere = require("premierepro");
    const projeto = await premiere.Project.getActiveProject();
    const sequencia = projeto && await projeto.getActiveSequence();
    if (!sequencia) throw new Error("Deixe ativa a sequência em que deseja aplicar os cortes.");
    const marcadores = await premiere.Markers.getMarkers(sequencia);
    const intervalosDeCorte = (await marcadores.getMarkers() || [])
      .filter((marker) => String(marker.getName() || "").startsWith("CORTE: "))
      .map((marker) => ({ start: marker.getStart().seconds, end: marker.getStart().seconds + marker.getDuration().seconds }))
      .filter((intervalo) => intervalo.end > intervalo.start)
      .sort((a, b) => a.start - b.start)
      .reduce((merged, intervalo) => {
        const last = merged[merged.length - 1];
        if (last && intervalo.start <= last.end + 1e-7) last.end = Math.max(last.end, intervalo.end);
        else merged.push({ ...intervalo });
        return merged;
      }, []);
    if (!intervalosDeCorte.length) throw new Error("A sequência não tem marcadores CORTE para distinguir remoções de ângulos inativos.");
    const tipoClipe = premiere.Constants && premiere.Constants.TrackItemType
      ? premiere.Constants.TrackItemType.CLIP : 1;
    const desativados = [];
    for (const [contagem, obterTrilha] of [
      [sequencia.getVideoTrackCount, sequencia.getVideoTrack],
      [sequencia.getAudioTrackCount, sequencia.getAudioTrack],
    ]) {
      const total = await contagem.call(sequencia);
      for (let indice = 0; indice < total; indice++) {
        const trilha = await obterTrilha.call(sequencia, indice);
        const clipes = await trilha.getTrackItems(tipoClipe, false);
        for (const clipe of clipes || []) {
          if (!(await clipe.isDisabled())) continue;
          const inicio = (await clipe.getStartTime()).seconds;
          const fim = (await clipe.getEndTime()).seconds;
          if (intervalosDeCorte.some((intervalo) => inicio >= intervalo.start - 1e-7 && fim <= intervalo.end + 1e-7)) desativados.push(clipe);
        }
      }
    }
    if (!desativados.length) {
      definirStatus("A sequência ativa não possui clipes desativados para excluir.");
      return;
    }
    if (typeof confirm === "function" && !confirm(
      "Excluir " + desativados.length + " clipe(s) desativado(s) da sequência ativa e fechar as lacunas?\n\nA operação pode ser desfeita com Ctrl+Z no Premiere."
    )) return;

    // Usamos a selecao viva da sequencia: alem de preservar a operacao em uma
    // unica transacao, evita o problema conhecido de selecoes temporarias do UXP.
    await sequencia.clearSelection();
    const selecao = await sequencia.getSelection();
    for (const clipe of desativados) selecao.addItem(clipe, true);
    const editor = premiere.SequenceEditor.getEditor(sequencia);
    // VIDEO alinhava somente pela grade de video; em uma sequencia gerada pelo
    // painel isso podia deixar lacunas nas faixas de audio. ANY faz o Extract
    // considerar juntos todos os itens selecionados de video e audio.
    const tipoMidia = premiere.Constants && premiere.Constants.MediaType
      ? (premiere.Constants.MediaType.ANY ?? premiere.Constants.MediaType.VIDEO ?? 0) : 0;
    let aplicado = false;
    projeto.lockedAccess(() => {
      projeto.executeTransaction((transacao) => {
        transacao.addAction(editor.createRemoveItemsAction(selecao, true, tipoMidia));
        aplicado = true;
      }, "Excluir clipes desativados e fechar lacunas");
    });
    if (!aplicado) throw new Error("O Premiere não conseguiu aplicar a exclusão de ondulação.");
    definirStatus(desativados.length + " clipe(s) desativado(s) removido(s) de '" + sequencia.name + "'. Lacunas de vídeo e áudio fechadas. Use Ctrl+Z para desfazer.");
  } catch (erro) {
    console.error("[Decupagem] Falha ao aplicar cortes:", erro);
    definirStatus("Aplicar cortes: " + (erro.message || String(erro)));
  } finally {
    if (botao) botao.disabled = false;
  }
}

async function analisarLettering() {
  const botao = document.getElementById("btnLettering");
  if (botao && botao.dataset.task !== "lettering") {
    throw new Error("O botão de lettering está configurado com uma tarefa inválida.");
  }
  if (botao && botao.disabled) return;
  if (botao) botao.disabled = true;
  try {
    const premiere = require("premierepro");
    const projeto = await premiere.Project.getActiveProject();
    const sequencia = projeto && await projeto.getActiveSequence();
    if (!sequencia) throw new Error("Abra e deixe ativa a sequência revisada no Premiere Pro.");
    const mediaPath = await selecionarFonte("o render da sequência revisada completa, desde o início", true);
    if (!mediaPath) return;
    const modoEconomico = Boolean(document.getElementById("economicMode").checked);
    const contexto = document.getElementById("letteringContext");
    definirStatus("Transcrevendo a edição final e analisando o contexto completo da aula...");
    const resposta = await filaComoResposta("lettering", {
      revised_media_path: mediaPath, economic_mode: modoEconomico,
      course_context: contexto ? contexto.value : ""
    }, "Análise de lettering"); /*
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ revised_media_path: mediaPath, economic_mode: modoEconomico,
        course_context: contexto ? contexto.value : "" }),
    }); */
    if (!resposta.ok) {
      const detalhe = await resposta.text();
      let mensagem = detalhe;
      try {
        const erro = JSON.parse(detalhe);
        mensagem = typeof erro.detail === "string" ? erro.detail : detalhe;
      } catch (_) {}
      definirStatus("Erro ao analisar lettering (HTTP " + resposta.status + "): " + mensagem);
      return;
    }
    const dados = await resposta.json();
    if (dados.status !== "success") {
      definirStatus("Erro: resposta inesperada da análise de lettering.");
      return;
    }
    const destino = await obterSequenciaDeDestino(projeto, sequencia.guid, sequencia.name);
    await adicionarMarcadoresNaSequencia(projeto, destino, premiere, dados.suggestions || []);
    const modeloLetterings = (dados.ai_models && dados.ai_models.letterings) ||
      "modelo configurado";
    definirStatus("Sucesso! " + (dados.suggestions || []).length +
      " marcador(es) de lettering inserido(s) em '" + destino.name + "'. | IA dos letterings: " + modeloLetterings +
      (resumoOperacao(dados) ? " | " + resumoOperacao(dados) : ""));
    mostrarResumoOperacao("Letterings concluídos", "Os marcadores foram inseridos em '" + destino.name + "'.", dados);
  } catch (erro) {
    console.error("[Decupagem] Falha na análise de lettering:", erro);
    const detalhe = erro && erro.message ? erro.message : String(erro);
    definirStatus(
      detalhe.toLowerCase().includes("invalid parameter")
        ? "A sequência ativa não possui uma transcrição de clipe compatível. Transcreva o áudio no Premiere e tente novamente."
        : "Erro: " + detalhe
    );
  } finally {
    if (botao) botao.disabled = false;
  }
}

async function criarAberturaVideocast() {
  const botao = document.getElementById("btnAbertura");
  if (botao && botao.disabled) return;
  if (botao) botao.disabled = true;
  try {
    const mediaPath = await selecionarFonte("o render completo do videocast", true);
    if (!mediaPath) return;
    const campoPerguntas = document.getElementById("openingQuestions");
    const perguntasDosBlocos = campoPerguntas ? String(campoPerguntas.value || "").trim() : "";
    definirStatus("Transcrevendo e selecionando falas de impacto para a abertura...");
    const resposta = await filaComoResposta(
      "opening",
      { revised_media_path: mediaPath, block_questions: perguntasDosBlocos },
      "Abertura de videocast"
    );
    if (!resposta.ok) throw new Error(await resposta.text());
    const dados = await resposta.json();
    if (dados.status !== "success" || !dados.xml_path) throw new Error("A abertura não foi gerada.");
    await importarXmlNoPremiere(dados.xml_path);
    const modelo = (dados.ai_models && dados.ai_models.opening) || "modelo configurado";
    const aviso = Array.isArray(dados.warnings) && dados.warnings.length
      ? " | Aviso: " + dados.warnings.join(" ") : "";
    definirStatus("Abertura criada com " + (dados.highlights || []).length + " falas | Curadoria: " + modelo +
      (resumoOperacao(dados) ? " | " + resumoOperacao(dados) : "") + aviso + ". Revise o ritmo no Premiere.");
    mostrarResumoOperacao("Abertura concluída", "A sequência de abertura foi importada no Premiere.", dados);
  } catch (erro) {
    console.error("[Decupagem] Falha na abertura de videocast:", erro);
    definirStatus("Erro ao criar abertura: " + (erro.message || String(erro)));
  } finally {
    if (botao) botao.disabled = false;
  }
}

async function registrarAprendizado() {
  const botao = document.getElementById("btnAprender");
  if (botao && botao.disabled) return;
  if (botao) botao.disabled = true;
  try {
    const sugeridos = await selecionarFontes(
      "o primeiro XML original gerado pela IA dentro da pasta PGM", true, ["xml"]
    );
    if (!sugeridos.length) return;
    const revisado = await selecionarFonte(
      "o XML atual/exportado da sua sequência final", true, ["xml"]
    );
    if (!revisado) return;
    definirStatus("Comparando a sugestão com sua edição final...");
    const geral = Array.from(document.querySelectorAll("#generalFeedback input:checked")).map((item) => item.value);
    const resposta = await backendFetch(LEARNING_URL, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        suggested_xml_paths: sugeridos, revised_xml_path: revisado,
        project_type: document.getElementById("learningProjectType").value,
        diagnostic_path: sugeridos.length === 1 && sugeridos[0] === ultimoXmlGeradoPath ? ultimoDiagnosticoPath : null,
        general_feedback: geral,
        general_note: document.getElementById("generalFeedbackNote").value,
        dataset_role: "reference",
      }),
    });
    const dados = await resposta.json();
    if (!resposta.ok) throw new Error(dados.detail || "Não foi possível comparar os XMLs.");
    const metricas = dados.comparison.metrics;
    const resumoAprendizado = dados.learning_summary || {};
    const reservadoComoBenchmark = dados.cloud_sync && dados.cloud_sync.benchmark_reserved;
    const mensagem = (
      (reservadoComoBenchmark ? "Benchmark reservado localmente. " : "Feedback salvo. ") + "Concordância de material mantido: " +
      (metricas.agreement_rate * 100).toFixed(1) + "% | " +
      "a IA manteve " + metricas.ai_kept_editor_cut_frames +
      " frames que você cortou; recuperou " + metricas.ai_cut_editor_kept_frames + " frames." +
      (resumoAprendizado.diagnostic_found
        ? " " + resumoAprendizado.examples_saved + " exemplo(s) com contexto salvo(s)."
        : " Diagnóstico original não encontrado; foram salvas apenas as métricas.")
    );
    const resultado = document.getElementById("learningResult");
    resultado.hidden = false;
    resultado.style.display = "block";
    resultado.dataset.learningId = String(resumoAprendizado.feedback_id || "");
    const cloud = dados.cloud_sync || {};
    const estadoCloud = cloud.benchmark_reserved ? "Reservado localmente." :
      !cloud.queued ? "Envio cloud não confirmado; confira o registro local." :
      !cloud.status?.enabled || !cloud.status?.configured
        ? "Aprendizado salvo localmente; envio cloud pendente de configuração ou conexão."
        : "Aprendizado salvo localmente e enfileirado para envio cloud. Confirmação do banco ainda pendente.";
    resultado.textContent = mensagem + (resumoAprendizado.duplicate
      ? " Esta edição já estava registrada; não será duplicada."
      : "") + " " + estadoCloud;
    definirStatus("Comparação concluída. " + estadoCloud + " " + resumoOperacao(dados));
    if (cloud.queued && cloud.status?.enabled && cloud.status?.configured) {
      setTimeout(async () => {
        try {
          const confirmacao = await backendFetch(CLOUD_STATUS_URL);
          if (!confirmacao.ok) throw new Error("HTTP " + confirmacao.status);
          const estado = await confirmacao.json();
          if (resultado.dataset.learningId !== String(resumoAprendizado.feedback_id || "")) return;
          resultado.textContent += estado.pending === 0
            ? " Envio confirmado pelo serviço cloud."
            : " Ainda há registros pendentes na outbox local; o envio pode ser tentado novamente com segurança.";
        } catch (erro) {
          if (resultado.dataset.learningId !== String(resumoAprendizado.feedback_id || "")) return;
          resultado.textContent += " Não foi possível confirmar o envio cloud; o registro permanece na outbox local.";
        }
      }, 4000);
    }
    mostrarResumoOperacao("Aprendizado concluído", "A comparação entre as duas sequências foi salva.", dados);
  } catch (erro) {
    definirStatus("Erro ao registrar feedback: " + (erro.message || String(erro)));
  } finally {
    if (botao) botao.disabled = false;
  }
}

async function bancoRequest(url, body) {
  const resposta = await backendFetch(url, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const dados = await resposta.json();
  if (!resposta.ok) throw new Error(dados.detail || "Falha ao consultar feedback.");
  return dados;
}

async function carregarBanco(selectedId) {
  const dados = await bancoRequest(BANK_URL);
  const select = document.getElementById("feedbackRecord");
  while (select.firstChild) select.removeChild(select.firstChild);
  const escolha = document.createElement("option");
  escolha.value = "";
  escolha.textContent = "Escolha uma edição";
  select.appendChild(escolha);
  dados.records.forEach((r, indice) => {
    const option = document.createElement("option");
    option.value = r.id;
    option.textContent = "Edição " + (indice + 1) + " — " + r.approved +
      " de " + r.examples + " mudanças confirmadas" +
      (r.needs_reimport ? " (precisa importar novamente)" : "");
    select.appendChild(option);
  });
  if (selectedId) select.value = selectedId;
  document.getElementById("bankSummary").textContent = dados.records.length + " registros reais. " +
    dados.excluded_test_records + " registro(s) de teste ignorado(s). " + dados.invalid_records + " registro(s) inválido(s).";
}

async function abrirFeedback() {
  const id = document.getElementById("feedbackRecord").value;
  if (!id) throw new Error("Registre um par de XMLs primeiro.");
  feedbackAberto = await bancoRequest(BANK_URL + "/" + id);
  indiceExemplo = 0;
  document.getElementById("evaluationResult").textContent = "";
  document.getElementById("learningReview").hidden = false;
  document.getElementById("learningReview").style.display = "block";
  document.getElementById("feedbackWorkspace").hidden = false;
  document.getElementById("feedbackWorkspace").style.display = "block";
  mostrarExemplo();
}

async function alternarRevisaoAprendizado() {
  const area = document.getElementById("learningReview");
  const abrir = area.style.display === "none";
  area.hidden = !abrir;
  area.style.display = abrir ? "block" : "none";
  if (abrir) await carregarBanco();
}

function mostrarExemplo() {
  if (!feedbackAberto) return;
  const r = feedbackAberto;
  const exemplos = r.examples || [];
  const e = exemplos[indiceExemplo];
  document.getElementById("feedbackDetails").textContent = r.needs_reimport
    ? "Esta edição é antiga e precisa ser importada novamente antes de ensinar."
    : !r.eligible ? "Esta edição pode ser consultada, mas ainda não está pronta para ensinar."
    : "Esta edição está pronta para ensinar com as suas escolhas.";
  document.getElementById("feedbackRole").value = r.dataset_role || "reference";
  document.getElementById("feedbackReason").value = e && e.reason || "";
  document.getElementById("feedbackNote").value = e && e.note || "";
  const texto = (itens) => (itens || []).map(s => s.text || "[pausa]").join(" ");
  document.getElementById("exampleText").textContent = e ?
    "Mudança " + (indiceExemplo + 1) + " de " + exemplos.length +
    "\n\nA IA " + (e.editor_action === "cut" ? "manteve este trecho, mas você cortou:" : "cortou este trecho, mas você manteve:") +
    "\n“" + texto(e.segments) + "”" +
    "\n\nContexto antes: " + texto(e.context_before) +
    "\n\nContexto depois: " + texto(e.context_after)
    : "Não há mudanças com transcrição disponível nesta edição.";
  document.getElementById("btnExamplePrev").disabled = indiceExemplo === 0;
  document.getElementById("btnExampleNext").disabled = indiceExemplo >= exemplos.length - 1;
  document.getElementById("btnConfirmExample").disabled = !e || !r.eligible || r.needs_reimport;
  document.getElementById("btnExcludeExample").disabled = !e || r.needs_reimport;
  document.getElementById("btnPendingExample").disabled = !e || r.needs_reimport;
}

async function anotarExemplo(status) {
  if (!feedbackAberto) throw new Error("Abra uma edição primeiro.");
  const e = feedbackAberto.examples[indiceExemplo];
  if (!e) throw new Error("Não há alteração selecionada.");
  const reason = document.getElementById("feedbackReason").value || null;
  feedbackAberto = await bancoRequest(BANK_URL + "/" + feedbackAberto.id + "/annotations", {
    example_ids: [e.id], status, reason, note: document.getElementById("feedbackNote").value,
  });
  mostrarExemplo();
  definirStatus("Revisão salva. Ela ainda não altera cortes automaticamente.");
}

async function salvarPapelFeedback() {
  if (!feedbackAberto) throw new Error("Abra uma edição primeiro.");
  feedbackAberto = await bancoRequest(BANK_URL + "/" + feedbackAberto.id + "/role", {
    role: document.getElementById("feedbackRole").value,
  });
  mostrarExemplo();
  definirStatus("Uso da edição salvo. Projetos de avaliação ficam separados das referências.");
}

async function avaliarNovoXml() {
  if (!feedbackAberto) throw new Error("Abra uma edição reservada para avaliação.");
  const id = feedbackAberto.id;
  const caminho = await selecionarFonte("o NOVO XML gerado para o mesmo material", true, ["xml"]);
  if (!caminho) return;
  const r = await bancoRequest(BANK_URL + "/" + id + "/evaluate", { candidate_xml: caminho });
  document.getElementById("evaluationResult").textContent =
    "Conteúdo que você preservou, mas a IA removeu: " + r.baseline.useful_removed_seconds + "s → " + r.candidate.useful_removed_seconds + "s." +
    "\nMaterial que você cortou, mas a IA manteve: " + r.baseline.unwanted_kept_seconds + "s → " + r.candidate.unwanted_kept_seconds + "s." +
    "\n" + r.interpretation + (r.useful_content_regressed ? " ATENÇÃO: aumentou a remoção de conteúdo preservado por você." : "");
  definirStatus("Comparação concluída. Nenhuma sequência foi modificada.");
}

async function executarAcaoBanco(acao) {
  if (bancoOcupado) return;
  bancoOcupado = true;
  try { await acao(); } catch (erro) { definirStatus("Feedback: " + (erro.message || String(erro))); }
  finally { bancoOcupado = false; }
}

async function obterTranscricaoDaSequencia(sequencia, premiere) {
  // O Premiere pode rejeitar a sequence project item como origem de transcript.
  // Nesse caso, lemos o primeiro clipe de video e deslocamos seus tempos para
  // a posicao dele na timeline.
  try {
    const itemSequencia = await sequencia.getProjectItem();
    const itemClipe = premiere.ClipProjectItem.cast(itemSequencia);
    const json = await exportarOuCriarTranscricao(premiere, itemClipe);
    return normalizarSegmentosTranscricao(JSON.parse(json));
  } catch (_) {
    const trilha = await sequencia.getVideoTrack(0);
    const tipoClipe = premiere.Constants && premiere.Constants.TrackItemType
      ? premiere.Constants.TrackItemType.CLIP : 1;
    const clipes = trilha && trilha.getTrackItems(tipoClipe, false);
    if (!clipes || !clipes.length) return [];
    const clipe = clipes[0];
    const item = premiere.ClipProjectItem.cast(await clipe.getProjectItem());
    const inicio = await clipe.getStartTime();
    const json = await exportarOuCriarTranscricao(premiere, item);
    return normalizarSegmentosTranscricao(JSON.parse(json)).map((segmento) => ({
      ...segmento,
      start: segmento.start + Number(inicio.seconds || 0),
      end: segmento.end + Number(inicio.seconds || 0),
    }));
  }
}

async function exportarOuCriarTranscricao(premiere, itemClipe) {
  try {
    return await premiere.Transcript.exportToJSON(itemClipe);
  } catch (_) {
    const criado = await premiere.Transcript.transcribeClipProjectItem(
      itemClipe, { language: "pt-BR" }
    );
    if (!criado) throw new Error("Não foi possível transcrever o clipe ativo no Premiere.");
    return await premiere.Transcript.exportToJSON(itemClipe);
  }
}

function normalizarSegmentosTranscricao(valor) {
  const lista = Array.isArray(valor) ? valor : (valor.segments || valor.textSegments || []);
  return lista.map((item) => {
    const inicio = Number(item.start ?? item.startTime ?? item.inicio ?? 0);
    const duracao = Number(item.duration ?? item.duracao ?? 0);
    const palavras = Array.isArray(item.words) ? item.words
      .map((word) => String(word.text || "").trim()).filter(Boolean).join(" ") : "";
    return {
      start: inicio,
      end: Number(item.end ?? item.endTime ?? item.fim ?? (inicio + duracao)),
      text: String(item.text ?? item.transcript ?? item.texto ?? palavras).trim(),
    };
  }).filter((item) => item.end > item.start && item.text);
}

async function adicionarMarcadoresNaSequencia(projeto, sequencia, premiere, sugestoes) {
  const marcadores = await premiere.Markers.getMarkers(sequencia);
  projeto.lockedAccess(() => {
    projeto.executeTransaction((transacao) => {
      for (const sugestao of sugestoes) {
        const inicio = premiere.TickTime.createWithSeconds(Number(sugestao.start));
        const duracao = premiere.TickTime.createWithSeconds(
          Math.max(0.1, Number(sugestao.end) - Number(sugestao.start))
        );
        transacao.addAction(marcadores.createAddMarkerAction(
          "LETTERING: " + sugestao.text, "Comment", inicio, duracao,
          "Categoria: " + (sugestao.reason || "conceito") +
          "\nPor que: " + (sugestao.explanation || "") +
          "\nEvidência: " + (sugestao.evidence || "")
        ));
      }
    }, "Adicionar sugestões de lettering");
  });
}

/** Reencontra o destino original, mesmo que o editor tenha mudado de aba. */
async function obterSequenciaDeDestino(projeto, guid, nome) {
  const destino = await projeto.getSequence(guid);
  if (!destino) {
    throw new Error(
      "A sequência de destino '" + nome + "' não está mais disponível. Nenhum marcador foi inserido."
    );
  }
  return destino;
}

async function auditarSequenciaFinal() {
  const botao = document.getElementById("btnAuditar");
  if (botao && botao.dataset.task !== "audit") {
    throw new Error("O botão de auditoria está configurado com uma tarefa inválida.");
  }
  if (botao && botao.disabled) return;
  if (botao) botao.disabled = true;
  try {
    const premiere = require("premierepro");
    const projeto = await premiere.Project.getActiveProject();
    const sequencia = projeto && await projeto.getActiveSequence();
    if (!sequencia) throw new Error("Deixe ativa a sequência final que será auditada.");
    definirStatus("Exportando a estrutura da sequência para auditoria...");
    let xmlPath;
    try {
      xmlPath = await exportarSequenciaAtivaParaAprendizado();
    } catch (erro) {
      if (String(erro.message || erro) !== "EXPORTACAO_XML_INDISPONIVEL") throw erro;
      xmlPath = await selecionarFonte("o XML exportado da sequência final", true, ["xml"]);
      if (!xmlPath) return;
    }
    const mediaPath = await selecionarFonte(
      "o render ou proxy final da sequência", true,
      ["mp4", "mov", "mxf", "mkv", "avi", "webm"]
    );
    if (!mediaPath) return;
    definirStatus("Auditando áudio, imagem, cortes e continuidade... Aguarde.");
    const perfilAuditoria = document.getElementById("auditProfile");
    const resposta = await filaComoResposta("audit", {
      revised_media_path: mediaPath, revised_xml_path: xmlPath,
      editorial_profile: perfilAuditoria ? perfilAuditoria.value : "standard",
    }, "Auditoria da edição final"); /*
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ revised_media_path: mediaPath, revised_xml_path: xmlPath }),
    }); */
    if (!resposta.ok) {
      const detalhe = await resposta.text();
      let mensagem = detalhe;
      try { const erro = JSON.parse(detalhe); mensagem = erro.detail || detalhe; } catch (_) {}
      throw new Error(typeof mensagem === "string" ? mensagem : "Não foi possível auditar a sequência.");
    }
    const dados = await resposta.json();
    const destino = await obterSequenciaDeDestino(projeto, sequencia.guid, sequencia.name);
    await adicionarMarcadoresDeAuditoria(projeto, destino, premiere, dados.findings || []);
    const resumo = Object.entries(dados.summary || {})
      .map(([categoria, total]) => total + " " + categoria).join(", ");
    const resumoOperacaoFinal = resumoOperacao(dados);
    const mensagemAuditoria = (dados.findings || []).length
      ? "Auditoria concluída: " + resumo + ". Marcadores inseridos em '" + destino.name + "'."
      : "Auditoria concluída: nenhum alerta automático encontrado. Faça ainda a revisão humana final.";
    definirStatus(mensagemAuditoria + (resumoOperacaoFinal ? " | " + resumoOperacaoFinal : ""));
    mostrarResumoOperacao("Auditoria concluída", mensagemAuditoria, dados);
  } catch (erro) {
    console.error("[Decupagem] Falha na auditoria:", erro);
    definirStatus("Auditoria: " + (erro.message || String(erro)));
  } finally {
    if (botao) botao.disabled = false;
  }
}

async function adicionarMarcadoresDeAuditoria(projeto, sequencia, premiere, findings) {
  if (!findings.length) return;
  const marcadores = await premiere.Markers.getMarkers(sequencia);
  projeto.lockedAccess(() => {
    projeto.executeTransaction((transacao) => {
      for (const item of findings) {
        const inicio = premiere.TickTime.createWithSeconds(Number(item.start));
        const duracao = premiere.TickTime.createWithSeconds(Math.max(.1, Number(item.end) - Number(item.start)));
        transacao.addAction(marcadores.createAddMarkerAction(
          "AUDITORIA: " + item.title, "Comment", inicio, duracao, item.description
        ));
      }
    }, "Adicionar marcadores da auditoria");
  });
  const cores = (premiere.Constants && premiere.Constants.MarkerColor) || {};
  const porCategoria = {
    jump_cut: cores.RED, continuidade: cores.ORANGE, repeticao: cores.YELLOW,
    audio: cores.CYAN, imagem: cores.BLUE, conteudo: cores.MAGENTA || cores.MAGNETA,
    revisao: cores.GREEN, direcao: cores.VIOLET || cores.PURPLE || cores.MAGENTA || cores.MAGNETA,
  };
  const colecaoCriados = await premiere.Markers.getMarkers(sequencia);
  const criados = await colecaoCriados.getMarkers();
  projeto.lockedAccess(() => {
    projeto.executeTransaction((transacao) => {
      for (const marcador of criados) {
        const nome = marcador.getName();
        if (!nome || !nome.startsWith("AUDITORIA: ")) continue;
        const categoria = findings.find((item) => "AUDITORIA: " + item.title === nome)?.category;
        if (categoria && porCategoria[categoria] !== undefined) {
          transacao.addAction(marcador.createSetColorByIndexAction(porCategoria[categoria]));
        }
      }
    }, "Colorir marcadores da auditoria");
  });
}

/**
 * Liga o clique do botão Processar Aula.
 * @returns {void}
 */
function iniciarPainel() {
  console.info("[Decupagem] Host/UXP:", uxp.host?.version || "indisponível", uxp.versions?.uxp || "indisponível");
  substituirBotoesNativos();
  configurarAbas();
  const alternarOpcoesAvancadas = document.getElementById("btnLearningAdvanced");
  const painelOpcoesAvancadas = document.getElementById("learningAdvanced");
  if (alternarOpcoesAvancadas && painelOpcoesAvancadas) alternarOpcoesAvancadas.onclick = () => {
    const expandido = !painelOpcoesAvancadas.classList.contains("expandida");
    painelOpcoesAvancadas.classList.toggle("expandida", expandido);
    alternarOpcoesAvancadas.setAttribute("aria-expanded", String(expandido));
  };
  const fila = document.getElementById("centralTarefas");
  const colunas = document.getElementById("workspaceColumns");
  const alternarFila = document.getElementById("btnAlternarFila");
  const historico = document.getElementById("historyJobs");
  const alternarHistorico = document.getElementById("btnAlternarHistorico");
  if (fila && colunas && alternarFila) {
    const definirFilaRecolhida = (recolhida) => {
      fila.classList.toggle("recolhida", recolhida);
      colunas.classList.toggle("fila-expandida", !recolhida);
      const painel = colunas.querySelector(".painel");
      if (painel) painel.classList.toggle("fila-recolhida", recolhida);
      alternarFila.textContent = recolhida ? "‹" : "›";
      alternarFila.title = recolhida ? "Expandir fila" : "Recolher fila";
      alternarFila.setAttribute("aria-label", alternarFila.title);
      alternarFila.setAttribute("aria-expanded", String(!recolhida));
    };
    alternarFila.onclick = () => definirFilaRecolhida(!fila.classList.contains("recolhida"));
    definirFilaRecolhida(typeof window !== "undefined" && window.innerWidth <= 700);
  }
  if (historico && alternarHistorico) alternarHistorico.onclick = () => {
    const expandido = !historico.classList.contains("expandida");
    historico.classList.toggle("expandida", expandido);
    alternarHistorico.setAttribute("aria-expanded", String(expandido));
    historico.setAttribute("aria-hidden", String(!expandido));
    alternarHistorico.textContent = alternarHistorico.textContent.replace(/[▸▾]$/, expandido ? "▾" : "▸");
  };
  document.getElementById("projectType").onchange = atualizarOpcoesVideocast;
  restaurarConfiguracaoDecupagem();
  atualizarOpcoesVideocast();
  const tipoAprendizado = document.getElementById("learningProjectType");
  if (tipoAprendizado) tipoAprendizado.onchange = atualizarContextoAprendizado;
  const acoesBanco = {
    btnBanco: alternarRevisaoAprendizado, btnAbrirFeedback: abrirFeedback,
    btnExamplePrev: () => { if (feedbackAberto && indiceExemplo > 0) { indiceExemplo--; mostrarExemplo(); } },
    btnExampleNext: () => { if (feedbackAberto && indiceExemplo < feedbackAberto.examples.length - 1) { indiceExemplo++; mostrarExemplo(); } },
    btnConfirmExample: () => anotarExemplo("approved"), btnExcludeExample: () => anotarExemplo("excluded"),
    btnPendingExample: () => anotarExemplo("pending"), btnSaveRole: salvarPapelFeedback, btnEvaluate: avaliarNovoXml,
  };
  for (const id of Object.keys(acoesBanco)) {
    const elemento = document.getElementById(id);
    if (elemento) elemento.onclick = () => executarAcaoBanco(acoesBanco[id]);
  }
  const botao = document.getElementById("btnProcessar");
  if (!botao) {
    console.error("[Decupagem] Botão btnProcessar não encontrado.");
    return;
  }
  botao.onclick = () => {
    processarAula().catch((erro) => {
      console.error("[Decupagem] Falha no clique de Processar Aula:", erro);
    });
  };
  const botaoProcessarTopo = document.getElementById("btnProcessarTopo");
  const botaoRepetir = document.getElementById("btnTentarNovamente");
  if (botaoRepetir) botaoRepetir.onclick = tentarNovamente;
  const botaoAplicarCortes = document.getElementById("btnAplicarCortes");
  if (botaoAplicarCortes) botaoAplicarCortes.onclick = () => {
    aplicarCortesDesativadosNaSequenciaAtiva();
  };
  if (botaoProcessarTopo) botaoProcessarTopo.onclick = botao.onclick;
  const botaoLettering = document.getElementById("btnLettering");
  if (botaoLettering) {
    botaoLettering.onclick = () => {
      analisarLettering().catch((erro) => {
        console.error("[Decupagem] Falha no clique de Lettering:", erro);
      });
    };
  }
  const botaoMotion = document.getElementById("btnMotionBriefing");
  if (botaoMotion) botaoMotion.onclick = () => gerarBriefingMotion().catch((erro) => {
    definirStatus("Briefing para Motion: " + (erro.message || String(erro)));
  });
  const motionEnhanced = document.getElementById("motionEnhanced");
  const legacyMediaFields = document.getElementById("motionLegacyMediaFields");
  if (motionEnhanced && legacyMediaFields) {
    const syncMotionMode = () => { legacyMediaFields.hidden = motionEnhanced.checked; };
    motionEnhanced.onchange = syncMotionMode;
    syncMotionMode();
  }
  const botaoAbertura = document.getElementById("btnAbertura");
  if (botaoAbertura) botaoAbertura.onclick = () => criarAberturaVideocast();
  const botaoAprender = document.getElementById("btnAprender");
  if (botaoAprender) {
    botaoAprender.onclick = () => registrarAprendizado().catch((erro) => console.error("[Decupagem] Falha ao registrar feedback:", erro));
  }
  const botaoAuditar = document.getElementById("btnAuditar");
  if (botaoAuditar) botaoAuditar.onclick = () => auditarSequenciaFinal();
  const botaoAudio = document.getElementById("btnAudioLeveling");
  if (botaoAudio) botaoAudio.onclick = () => nivelarAudioSelecionado().catch((erro) => {
    document.getElementById("audioLevelingResult").textContent = "Falha: " + (erro.message || String(erro));
    definirStatus("Nivelamento de áudio: " + (erro.message || String(erro)));
  });
  const botaoLetteringTopo = document.getElementById("btnLetteringTopo");
  if (botaoLetteringTopo && botaoLettering) {
    botaoLetteringTopo.onclick = botaoLettering.onclick;
  }
  const botaoModoEconomico = document.getElementById("btnModoEconomico");
  if (botaoModoEconomico) {
    botaoModoEconomico.onclick = () => {
      processarUltimaNoModoEconomico().catch((erro) => {
        console.error("[Decupagem] Falha no modo economico:", erro);
      });
    };
  }
  const botaoCancelarTarefa = document.getElementById("btnCancelarTarefa");
  if (botaoCancelarTarefa) botaoCancelarTarefa.onclick = cancelarTarefaAtual;
  atualizarBotaoCancelar();
  const botaoFecharResumo = document.getElementById("btnFecharResumo");
  if (botaoFecharResumo) botaoFecharResumo.onclick = fecharResumoOperacao;
  const popupResumo = document.getElementById("operationPopup");
  if (popupResumo) popupResumo.onclick = (evento) => {
    if (evento.target === popupResumo) fecharResumoOperacao();
  };
  definirStatus("Painel pronto. Escolha uma ação para iniciar.");
  verificarBackendLocal();
  atualizarCentralDeTarefas();
  setInterval(atualizarCentralDeTarefas, 2000);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", iniciarPainel);
} else {
  iniciarPainel();
}
