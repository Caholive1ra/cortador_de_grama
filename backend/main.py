"""API local do Assistente de Decapagem (Pancake Editing)."""

import logging
import os
import json
import sys
import traceback
import threading
import xml.etree.ElementTree as ET
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import perf_counter
from uuid import uuid4
from contextlib import ExitStack

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from audio_sync import SyncError, sincronizar_audio
from camera_director import comparar_direcao_com_referencias_visuais, dirigir_cameras
from editorial_ai import (
    GEMINI_API_KEY, GEMINI_MODEL, GEMMA_MODEL, NVIDIA_API_KEY, NVIDIA_BASE_URL, NVIDIA_MODEL, OLLAMA_MODEL, EditorialModelError,
    obter_diagnostico_editorial, obter_ultimo_modelo_textual,
    solicitar_json_abertura_rapida,
    _modelos_gemini, _modelos_gemini_audio, _modelos_gemini_abertura, _request_url, _detalhe_erro_remoto, _erro_gemini_fatal, _erro_nvidia_autenticacao,
    _erro_nvidia_bloqueio_rede, definir_diagnostico_editorial, limitar_chamadas_remotas,
    LIMITE_CHAMADAS_REMOTAS_POR_JOB, diagnosticar_provedor_editorial,
)
from editorial_cache import chave_editorial_remota, ler_resultado as ler_cache_editorial, salvar_resultado as salvar_cache_editorial
from lettering_ai import LetteringModelError, sugerir_letterings
from opening_highlights import selecionar_abertura, validar_trechos
from learning_feedback import comparar_xmls, salvar_feedback
from learning_bank import listar_banco, ler_registro, anotar, definir_papel, avaliar
from cloud_learning import cloud_status, enqueue_feedback, flush_outbox, pending_outbox, refresh_configuration
from logic_engine import auditar_decupagem, classificar_segmentos, resolver_configuracao_decupagem
from silence_analysis import analyze_output_audio, verify_xml, summarize_report, VERSION as SILENCE_ENGINE_VERSION
from media_utils import aparar_silencios_das_bordas, extrair_audio_temporario, obter_metadados, obter_metadados_audio
from quality_audit import auditar_sequencia
from job_queue import JobCancelledError, JobExecutionError, PriorityJobQueue
from transcriber import ModelUnavailableError, transcrever_audio
from transcription_cache import get_or_transcribe
from xml_generator import gerar_fcp_xml, gerar_fcp_xml_abertura, seconds_to_frames
from motion_briefing import gerar_briefing

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
LOG_DIR = Path(__file__).resolve().parent / "logs"
LOG_DIR.mkdir(exist_ok=True)
LOG_FILE = LOG_DIR / "backend.log"
OPERATIONS_LOG_FILE = LOG_DIR / "operacoes.log"
root_logger = logging.getLogger()
if "pytest" not in sys.modules and not any(
    isinstance(handler, RotatingFileHandler) and Path(handler.baseFilename) == LOG_FILE
    for handler in root_logger.handlers
):
    file_handler = RotatingFileHandler(
        LOG_FILE, maxBytes=2_000_000, backupCount=3, encoding="utf-8",
    )
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    ))
    root_logger.addHandler(file_handler)
operacoes_logger = logging.getLogger("operacoes")
if "pytest" not in sys.modules and not any(
    isinstance(handler, RotatingFileHandler) and Path(handler.baseFilename) == OPERATIONS_LOG_FILE
    for handler in operacoes_logger.handlers
):
    operations_handler = RotatingFileHandler(
        OPERATIONS_LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8",
    )
    operations_handler.setFormatter(logging.Formatter("%(asctime)s | %(message)s"))
    operacoes_logger.addHandler(operations_handler)
operacoes_logger.setLevel(logging.INFO)
operacoes_logger.propagate = False
logger = logging.getLogger(__name__)
BACKEND_REVISION = "retake-pairs-v21"
MODELO_TRANSCRICAO_LOCAL = "faster-whisper/base (local)"
LIMITE_AULA_MODO_COMPLETO_SEGUNDOS = 3600.0
# O modo automatico nunca reduz a analise para texto. O economico so e usado
# por escolha explicita, pois nao identifica eventos audiveis como tosse e
# risada. Midias acima de uma hora pedem essa escolha ao operador.

app = FastAPI(
    title="Assistente de Decapagem",
    description="Backend local para pré-edição de aulas (Pancake Editing).",
    version="0.1.0",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["null", "http://127.0.0.1", "http://localhost",
                   "http://127.0.0.1:8000", "http://localhost:8000"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
logger.info("CORS restrito ao painel UXP local.")


def log_operacao(etapa: str, mensagem: str, *args) -> None:
    """Registro curto, em portugues, para acompanhamento de producao."""
    operacoes_logger.info("%s | " + mensagem, etapa, *args)


class MediaRequest(BaseModel):
    """Fontes com audio comum; somente o PGM e obrigatorio."""

    pgm_path: str
    camera_1_path: str | None = None
    camera_2_path: str | None = None
    camera_3_path: str | None = None
    ppt_path: str | None = None
    audio_path: str | None = None
    project_type: str = "videoaula"
    participante_1_path: str | None = None
    participante_2_path: str | None = None
    participante_3_path: str | None = None
    participante_4_path: str | None = None
    camera_geral_path: str | None = None
    audio_participante_1_path: str | None = None
    audio_participante_2_path: str | None = None
    audio_participante_3_path: str | None = None
    audio_participante_4_path: str | None = None
    audio_camera_geral_path: str | None = None
    editorial_review: bool = False
    editorial_mode: str = "full"
    skip_unsynced_sources: bool = False
    audio_follows_camera: bool = False
    scene_reference_compare: bool = False
    native_scene_map: dict | None = None
    # Orientacoes do editor para esta gravacao, especialmente uteis em
    # videocasts onde uma transcricao nao revela a intencao de uma retomada.
    editorial_notes: str = ""
    decupagem_preset: str = "equilibrada"
    silence_config: dict | None = None


class LetteringRequest(BaseModel):
    """Arquivo exportado apos a revisao humana da sequencia."""

    revised_media_path: str
    economic_mode: bool = False
    course_context: str = ""


class OpeningRequest(BaseModel):
    """Render final de um videocast do qual saem as falas da abertura."""
    revised_media_path: str
    block_questions: str = ""


class LetteringSegmentsRequest(BaseModel):
    """Transcricao/timestamps exportados da sequencia ativa do Premiere."""

    segments: list[dict]
    economic_mode: bool = False
    course_context: str = ""


class QualityAuditRequest(BaseModel):
    """Render final e XML da sequencia humana que sera auditada."""

    revised_media_path: str
    revised_xml_path: str
    editorial_profile: str = "standard"


class MotionBriefingRequest(BaseModel):
    """Arquivos locais para preparar um pacote de motion sem API externa."""

    revised_xml_path: str
    transcript_path: str | None = None
    slides_path: str | None = None
    screen_media_hint: str = ""
    enhanced: bool = False
    final_mp4_path: str | None = None
    confirm_sequence_export: bool = False
    confirm_transcript_final: bool = False
    confirm_transcript_sequence: bool = False


class AudioLevelingRequest(BaseModel):
    """Uma mídia ou WAV de diálogo explicitamente escolhido pelo editor."""

    source_path: str
    mode: str = "adaptive"
    preset: str = "graduacao"
    start_seconds: float | None = None
    end_seconds: float | None = None
    custom: dict | None = None


class JobRequest(BaseModel):
    """Pedido assíncrono para uma das operações pesadas do painel."""

    task: str
    payload: dict


class LearningFeedbackRequest(BaseModel):
    """XML original da IA e XML da sequencia final exportada pelo editor."""

    suggested_xml_path: str | None = None
    suggested_xml_paths: list[str] | None = None
    revised_xml_path: str
    project_type: str | None = None
    diagnostic_path: str | None = None
    general_feedback: list[str] = []
    general_note: str = ""
    dataset_role: str = "reference"


class LearningAnnotationRequest(BaseModel):
    example_ids: list[str]
    status: str
    reason: str | None = None
    note: str = ""


class LearningRoleRequest(BaseModel):
    role: str


class LearningEvaluationRequest(BaseModel):
    candidate_xml: str


class ProviderDiagnosticRequest(BaseModel):
    model: str | None = None
    execute: bool = False


class EconomicModeRequiredError(ValueError):
    """Aula longa precisa de revisao economica para evitar prompt excessivo."""

    def __init__(self, duration_seconds: float):
        self.duration_seconds = duration_seconds
        super().__init__("Aulas acima de uma hora exigem o modo economico para revisao por IA.")


@app.get("/health")
def health_check() -> dict[str, str]:
    """Confirma que o servidor local está no ar."""
    try:
        logger.info("Health-check solicitado.")
        return {
            "status": "ok",
            "revision": BACKEND_REVISION,
            "gemini_model": GEMINI_MODEL,
            "gemini_configured": "yes" if GEMINI_API_KEY else "no",
            "gemma_model": GEMMA_MODEL,
            "gemma_configured": "yes" if GEMINI_API_KEY else "no",
            "nvidia_model": NVIDIA_MODEL,
            "nvidia_configured": "yes" if NVIDIA_API_KEY else "no",
        }
    except Exception:
        logger.error("Falha no health-check.\n%s", traceback.format_exc())
        raise


@app.get("/diagnostics/gemini")
def diagnostics_gemini() -> dict:
    """Confere acesso real aos modelos Gemini, sem retornar a chave secreta."""
    modelos_configurados = tuple(dict.fromkeys((*_modelos_gemini_audio(), *_modelos_gemini(), *_modelos_gemini_abertura())))
    if not GEMINI_API_KEY:
        return {"configured": False, "configured_models": list(modelos_configurados)}
    try:
        resposta = _request_url(
            "GET", f"https://generativelanguage.googleapis.com/v1beta/models",
            headers={"x-goog-api-key": GEMINI_API_KEY}, timeout=30,
        )
        disponiveis = [
            item.get("name", "").removeprefix("models/")
            for item in resposta.get("models", [])
            if "generateContent" in item.get("supportedGenerationMethods", [])
        ]
        sondas = {}
        for modelo in dict.fromkeys((*modelos_configurados, GEMMA_MODEL)):
            if modelo not in disponiveis:
                sondas[modelo] = {"reachable": False, "reason": "modelo nao listado para esta chave"}
                continue
            try:
                retorno = _request_url(
                    "POST", f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
                    {"contents": [{"parts": [{"text": "Responda somente OK."}]}],
                     "generationConfig": {"maxOutputTokens": 8, "temperature": 0}},
                    {"x-goog-api-key": GEMINI_API_KEY}, timeout=30,
                )
                sondas[modelo] = {"reachable": bool(retorno.get("candidates"))}
            except Exception as probe_exc:
                sondas[modelo] = {
                    "reachable": False, "error_type": type(probe_exc).__name__,
                    "error": _detalhe_erro_remoto(probe_exc)[:500],
                }
        return {
            "configured": True,
            "configured_models": list(modelos_configurados),
            "available_generate_content_models": disponiveis,
            "configured_models_available": {
                modelo: modelo in disponiveis for modelo in modelos_configurados
            },
            "gemma_model": GEMMA_MODEL,
            "gemma_model_available": GEMMA_MODEL in disponiveis,
            "model_probes": sondas,
        }
    except Exception as exc:
        logger.error("Diagnostico Gemini falhou: %s", exc, exc_info=True)
        autenticacao = _erro_gemini_fatal(exc)
        return {
            "configured": True,
            "configured_models": list(modelos_configurados),
            "gemma_model": GEMMA_MODEL,
            "error_type": type(exc).__name__,
            "error": _detalhe_erro_remoto(exc)[:1000],
            "authentication_failed": autenticacao,
            "action": (
                "Gere uma chave nova no Google AI Studio, atualize somente GEMINI_API_KEY no arquivo .env e reinicie o backend."
                if autenticacao else
                "Verifique a conexao com generativelanguage.googleapis.com e os limites do projeto Google AI Studio."
            ),
        }


@app.get("/diagnostics/nvidia")
def diagnostics_nvidia() -> dict:
    """Confere a chave NVIDIA e lista modelos, sem retornar a credencial."""
    if not NVIDIA_API_KEY:
        return {"configured": False, "configured_model": NVIDIA_MODEL}
    try:
        resposta = _request_url(
            "GET", f"{NVIDIA_BASE_URL}/models",
            headers={"Authorization": f"Bearer {NVIDIA_API_KEY}"}, timeout=30,
        )
        disponiveis = [item.get("id") for item in resposta.get("data", []) if item.get("id")]
        return {
            "configured": True,
            "configured_model": NVIDIA_MODEL,
            "configured_model_available": NVIDIA_MODEL in disponiveis,
            "available_models": disponiveis,
        }
    except Exception as exc:
        logger.error("Diagnostico NVIDIA falhou: %s", exc, exc_info=True)
        autenticacao = _erro_nvidia_autenticacao(exc)
        bloqueio_rede = _erro_nvidia_bloqueio_rede(exc)
        return {
            "configured": True, "configured_model": NVIDIA_MODEL,
            "error_type": type(exc).__name__, "error": _detalhe_erro_remoto(exc)[:1000],
            "authentication_failed": autenticacao,
            "network_blocked": bloqueio_rede,
            "action": (
                "Substitua NVIDIA_API_KEY no .env por uma chave valida do console NVIDIA e reinicie o backend."
                if autenticacao else
                "Solicite ao TI a liberacao HTTPS de integrate.api.nvidia.com; a rede devolveu error code 1010."
                if bloqueio_rede else "Verifique os limites e permissoes do projeto NVIDIA."
            ),
        }


@app.post("/diagnostics/providers/{provider}")
def diagnostics_provider(provider: str, request: ProviderDiagnosticRequest) -> dict:
    """Sonda unitária e opt-in; não envia transcrição, XML ou áudio."""
    try:
        return diagnosticar_provedor_editorial(provider, request.model, request.execute)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/process")
def process_media(request: MediaRequest, report_progress=None, is_cancelled=None) -> dict:
    profile_id = {
        "videoaula": "videoaula_editorial_v1",
        "videocast": "videocast_editorial_camera_v1",
        "videocast_graduacao": "videocast_graduacao_editorial_v1",
        "videocast_mba": "videocast_mba_editorial_v1",
    }.get(request.project_type, "videoaula_editorial_v1")
    # A rede e assíncrona: esta aula usa somente o cache atual; a próxima pode
    # usar a versão baixada, sem trocar regra durante o processamento.
    threading.Thread(target=refresh_configuration, args=(profile_id,), daemon=True,
                     name="editorial-config-refresh").start()
    """Transcreve o PGM e prepara as fontes para o XML multicâmera."""
    try:
        inicio_processamento = perf_counter()
        desempenho: dict[str, float] = {}
        duracoes_etapas: dict[str, float] = {}
        editorial_cache_hit = False
        inicio_etapa = inicio_processamento

        def marcar_etapa(nome: str) -> None:
            nonlocal inicio_etapa
            agora = perf_counter()
            desempenho[nome] = round(agora - inicio_processamento, 3)
            duracoes_etapas[nome] = round(agora - inicio_etapa, 3)
            inicio_etapa = agora
            logger.info("Desempenho: %s concluido em %.3fs.", nome, desempenho[nome])
            log_operacao("CORTE", "ETAPA CONCLUIDA | aula=%s | etapa=%s | acumulado=%.1fs | delta=%.1fs",
                         os.path.basename(request.pgm_path), nome, desempenho[nome], duracoes_etapas[nome])

        def checkpoint(etapa: str, percentual: int) -> None:
            if report_progress:
                report_progress(etapa, percentual)
            if is_cancelled and is_cancelled():
                raise JobExecutionError(499, "Cancelada pelo operador antes da próxima etapa.")

        checkpoint("Lendo fontes", 5)
        resolver_configuracao_decupagem(request.decupagem_preset, request.silence_config)

        if request.editorial_mode not in {"auto", "full", "economic"}:
            raise ValueError("Modo editorial invalido. Use auto, full ou economic.")
        if request.project_type not in {"videoaula", "videocast"}:
            raise ValueError("Tipo de projeto inválido. Use videoaula ou videocast.")
        fontes = (
            {
                "PGM": request.pgm_path,
                "Participante 1": request.participante_1_path,
                "Participante 2": request.participante_2_path,
                "Participante 3": request.participante_3_path,
                "Participante 4": request.participante_4_path,
                "Câmera geral": request.camera_geral_path,
            }
            if request.project_type == "videocast"
            else {
                "PGM": request.pgm_path,
                "Câmera 1": request.camera_1_path,
                "Câmera 2": request.camera_2_path,
                "PPT/Tela": request.ppt_path,
            }
        )
        logger.info(
            "Processamento solicitado. Fontes: %s",
            {nome: caminho for nome, caminho in fontes.items() if caminho},
        )
        log_operacao("CORTE", "INICIO | aula=%s | projeto=%s | revisao_IA=%s",
                     os.path.basename(request.pgm_path), request.project_type, request.editorial_review)
        metadados = []
        for nome, caminho in fontes.items():
            if not caminho:
                continue
            dados = obter_metadados(caminho)
            dados["label"] = nome
            dados["name"] = os.path.basename(caminho)
            metadados.append(dados)
        marcar_etapa("metadata")
        checkpoint("Sincronizando fontes", 15)

        pgm = metadados[0]
        modo_editorial_efetivo = request.editorial_mode
        if modo_editorial_efetivo == "auto":
            modo_editorial_efetivo = "full"
            logger.info("Modo automatico usa revisao completa com audio.")
        if (
            request.editorial_review
            and modo_editorial_efetivo == "full"
            and float(pgm["duration"]) > LIMITE_AULA_MODO_COMPLETO_SEGUNDOS
        ):
            raise EconomicModeRequiredError(float(pgm["duration"]))
        pgm["offset_seconds"] = 0.0
        fontes_sincronizadas = [pgm]
        fontes_ignoradas = []
        for fonte in metadados[1:]:
            if abs(float(fonte["fps"]) - float(pgm["fps"])) > 0.02:
                logger.info(
                    "Fonte %s usa %.3f fps; a timeline permanece em %.3f fps.",
                    fonte["name"], fonte["fps"], pgm["fps"],
                )

        sincronizacao = []
        with extrair_audio_temporario(request.pgm_path, pgm.get("video_start", 0.0)) as audio_path:
            for fonte in metadados[1:]:
                try:
                    with extrair_audio_temporario(fonte["path"], fonte.get("video_start", 0.0)) as fonte_audio:
                        ajuste = sincronizar_audio(audio_path, fonte_audio, float(pgm["fps"]))
                except (SyncError, ValueError) as exc:
                    detalhe = f"{fonte['label']} ({fonte['name']}): {exc}"
                    if not request.skip_unsynced_sources:
                        raise SyncError(detalhe) from exc
                    logger.warning("Fonte opcional ignorada: %s", detalhe)
                    fontes_ignoradas.append({"source": fonte["label"], "reason": str(exc)})
                    continue
                fonte["offset_seconds"] = ajuste.offset_seconds
                inicio = max(0.0, ajuste.offset_seconds)
                fim = min(float(pgm["duration"]), ajuste.offset_seconds + float(fonte["duration"]))
                if fim <= inicio:
                    raise SyncError(f"{fonte['name']}: o video nao cobre nenhum trecho do PGM.")
                sincronizacao.append({
                    "source": fonte["label"], **ajuste.to_dict(),
                    "coverage_start": inicio, "coverage_end": fim,
                })
                fontes_sincronizadas.append(fonte)
            metadados = fontes_sincronizadas
            entradas_audio = [("Áudio master", request.audio_path, None)]
            if request.project_type == "videocast":
                entradas_audio.extend([
                    ("Áudio participante 1", request.audio_participante_1_path, "Participante 1"),
                    ("Áudio participante 2", request.audio_participante_2_path, "Participante 2"),
                    ("Áudio participante 3", request.audio_participante_3_path, "Participante 3"),
                    ("Áudio participante 4", request.audio_participante_4_path, "Participante 4"),
                    ("Áudio câmera geral", request.audio_camera_geral_path, "Câmera geral"),
                ])
            audios_externos = []
            for rotulo, caminho_audio, camera_associada in entradas_audio:
                if not caminho_audio:
                    continue
                fonte_audio = obter_metadados_audio(caminho_audio)
                fonte_audio["label"] = rotulo
                fonte_audio["name"] = os.path.basename(caminho_audio)
                fonte_audio["camera_label"] = camera_associada
                with extrair_audio_temporario(
                    fonte_audio["path"], fonte_audio.get("audio_start", 0.0)
                ) as audio_externo:
                    try:
                        ajuste = sincronizar_audio(audio_path, audio_externo, float(pgm["fps"]))
                    except SyncError as exc:
                        raise SyncError(
                            f"{rotulo} ({fonte_audio['name']}): {exc}"
                        ) from exc
                fonte_audio["offset_seconds"] = ajuste.offset_seconds
                inicio = max(0.0, ajuste.offset_seconds)
                fim = min(float(pgm["duration"]), ajuste.offset_seconds + float(fonte_audio["duration"]))
                if fim <= inicio:
                    raise SyncError("Áudio externo não cobre nenhum trecho do PGM.")
                sincronizacao.append({
                    "source": fonte_audio["label"], **ajuste.to_dict(),
                    "coverage_start": inicio, "coverage_end": fim,
                })
                audios_externos.append(fonte_audio)
            marcar_etapa("audio_sync")
            checkpoint("Transcrevendo áudio", 30)
            segmentos, transcription_cache_hit = get_or_transcribe(
                request.pgm_path, pgm, audio_path, transcrever_audio,
            )
            marcar_etapa("transcription")
            checkpoint("Analisando decisões editoriais", 55)
            # Revisão editorial é uma escolha explícita do editor. Não use a
            # duração para pular Gemini/NVIDIA/Gemma: isso fazia aulas curtas
            # caírem diretamente no Ollama, contrariando a ordem de provedores
            # configurada para os cortes.
            usar_ia_remota = request.editorial_review
            chave_cache = None
            resultado_cache = None
            if usar_ia_remota:
                try:
                    chave_cache = chave_editorial_remota(
                        request.pgm_path, pgm, segmentos,
                        {
                            "editorial_mode": modo_editorial_efetivo,
                            "gemini_model": GEMINI_MODEL,
                            "gemini_audio_models": list(_modelos_gemini_audio()),
                            "gemini_text_models": list(_modelos_gemini()),
                            "gemma_model": GEMMA_MODEL,
                            "nvidia_model": NVIDIA_MODEL,
                            "editorial_notes": request.editorial_notes.strip(),
                            "decupagem_preset": request.decupagem_preset,
                            "silence_config": request.silence_config or {},
                            "silence_engine": SILENCE_ENGINE_VERSION,
                        },
                    )
                    resultado_cache = ler_cache_editorial(chave_cache)
                except OSError as exc:
                    logger.warning("Cache editorial indisponivel para esta fonte: %s", exc)
            if resultado_cache:
                editorial_cache_hit = True
                segmentos_classificados = resultado_cache["segments"]
                diagnostico_cache = dict(resultado_cache["diagnostic"])
                diagnostico_cache.update({"cache_hit": True, "cache_key": chave_cache[:12]})
                definir_diagnostico_editorial(diagnostico_cache)
                logger.info("Cache editorial utilizado para %s.", pgm["name"])
            else:
                with limitar_chamadas_remotas(
                    permitir_remotas=usar_ia_remota,
                    limite=LIMITE_CHAMADAS_REMOTAS_POR_JOB,
                ):
                    segmentos_classificados = classificar_segmentos(
                        segmentos,
                        duracao_total=float(pgm["duration"]),
                        revisao_semantica=request.editorial_review,
                        audio_path=audio_path,
                        modo_economico=modo_editorial_efetivo == "economic",
                        project_type=request.project_type,
                        editorial_notes=request.editorial_notes,
                        silence_config={"preset": request.decupagem_preset, **(request.silence_config or {})},
                        defer_silence=True,
                    )
                diagnostico_atual = obter_diagnostico_editorial()
                if (
                    chave_cache
                    and diagnostico_atual.get("status") == "ok"
                    and str(diagnostico_atual.get("mode", "")).startswith(("gemini", "gemma", "nvidia"))
                ):
                    salvar_cache_editorial(chave_cache, segmentos_classificados, diagnostico_atual)
            marcar_etapa("editorial_analysis")
            checkpoint("Definindo câmeras", 72)
            camera_por_segmento = None
            camera_comparison = None
            if request.project_type == "videocast":
                with ExitStack() as arquivos_temporarios:
                    fontes_direcao = []
                    for fonte in audios_externos:
                        if fonte.get("camera_label") in (None, "Câmera geral"):
                            continue
                        wav = arquivos_temporarios.enter_context(
                            extrair_audio_temporario(
                                fonte["path"], fonte.get("audio_start", 0.0)
                            )
                        )
                        fontes_direcao.append((
                            fonte["camera_label"], wav, float(fonte["offset_seconds"])
                        ))
                    camera_geral = (
                        "Câmera geral" if request.camera_geral_path else "PGM"
                    )
                    cameras_detectadas = []
                    camera_por_segmento = dirigir_cameras(
                        segmentos_classificados, fontes_direcao, camera_geral,
                        cameras_detectadas=cameras_detectadas,
                    )
                    for segmento, camera, detectada in zip(
                        segmentos_classificados, camera_por_segmento, cameras_detectadas
                    ):
                        segmento["audio_master_required"] = camera != detectada
            marcar_etapa("camera_direction")
            if (request.project_type == "videocast" and request.scene_reference_compare
                    and request.native_scene_map):
                try:
                    camera_comparison = comparar_direcao_com_referencias_visuais(
                        request.pgm_path, segmentos_classificados, camera_por_segmento or [],
                        [{key: fonte.get(key) for key in (
                            "label", "path", "duration", "offset_seconds", "fps", "video_start"
                        )} for fonte in metadados[1:]],
                        camera_geral, request.native_scene_map, float(pgm["duration"]), float(pgm["fps"]),
                    )
                except Exception as exc:
                    logger.warning("Comparação visual indisponível; direção de áudio preservada: %s", exc)
                    camera_comparison = {
                        "status": "unavailable", "reason": str(exc),
                        "audio_direction": list(camera_por_segmento or []),
                        "combined_direction": list(camera_por_segmento or []),
                        "cuts_seconds": [], "shots": [], "divergences": [],
                    }
                marcar_etapa("scene_visual_compare")

        raiz_arquivo, _extensao = os.path.splitext(request.pgm_path)
        job_id = uuid4().hex[:12]
        xml_output_path = f"{raiz_arquivo}_cortado_{job_id}.xml"
        config_decupagem = resolver_configuracao_decupagem(request.decupagem_preset, request.silence_config)
        fontes_audio_saida = _preparar_fontes_audio_xml(pgm, audios_externos, bool(request.audio_path))
        seguir_audio = request.project_type == "videocast" and request.audio_follows_camera
        segmentos_classificados, camera_por_segmento, silencio_detalhado = analyze_output_audio(
            segmentos_classificados, segmentos, fontes_audio_saida if seguir_audio else fontes_audio_saida[:1],
            float(pgm["duration"]), float(pgm["fps"]), config_decupagem, cameras=camera_por_segmento,
        )

        xml_gerado = gerar_fcp_xml(
            segmentos_classificados,
            metadados,
            xml_output_path,
            fps=float(pgm["fps"]),
            duracao_total=float(pgm["duration"]),
            fontes_audio=fontes_audio_saida,
            camera_por_segmento=camera_por_segmento,
            audio_follows_camera=request.project_type == "videocast" and request.audio_follows_camera,
        )
        marcar_etapa("xml_generation")
        config_decupagem = resolver_configuracao_decupagem(request.decupagem_preset, request.silence_config)
        raiz_xml_auditoria = ET.parse(xml_gerado) if os.path.isfile(xml_gerado) else None
        if raiz_xml_auditoria is not None:
            verify_xml(silencio_detalhado, raiz_xml_auditoria, float(pgm["fps"]))
        itens_xml = []
        for item in (raiz_xml_auditoria.findall(".//clipitem") if raiz_xml_auditoria is not None else []):
            inicio, fim = item.findtext("start"), item.findtext("end")
            if inicio is not None and fim is not None and int(fim) > int(inicio):
                itens_xml.append((int(inicio), int(fim), item.findtext("enabled", "TRUE").upper() != "FALSE"))
        limites = sorted({ponto for inicio, fim, _ativo in itens_xml for ponto in (inicio, fim)})
        cortes_xml = []
        for inicio, fim in zip(limites, limites[1:]):
            cobrindo = [ativo for a, b, ativo in itens_xml if a <= inicio and b >= fim]
            if cobrindo and not any(cobrindo):
                if cortes_xml and cortes_xml[-1][1] == inicio:
                    cortes_xml[-1] = (cortes_xml[-1][0], fim)
                else:
                    cortes_xml.append((inicio, fim))
        total_xml_frames = sum(fim - inicio for inicio, fim in cortes_xml)
        auditoria_silencios = auditar_decupagem(
            segmentos_classificados, float(pgm["duration"]), config_decupagem,
            total_xml_frames / float(pgm["fps"]) if raiz_xml_auditoria is not None else None,
        )
        auditoria_silencios.update(summarize_report(silencio_detalhado, float(pgm["duration"])))
        checkpoint("Gravando diagnóstico", 92)
        diagnostico_path = f"{raiz_arquivo}_diagnostico_{job_id}.json"
        with open(diagnostico_path, "w", encoding="utf-8") as diagnostico:
            json.dump(
                {
                    "source": request.pgm_path,
                    "editorial_review": obter_diagnostico_editorial(),
                    "editorial_notes": request.editorial_notes.strip(),
                    "segmentos": segmentos_classificados,
                    "scene_visual_comparison": camera_comparison,
                    "silence_diagnostics": silencio_detalhado,
                },
                diagnostico, ensure_ascii=False, indent=2,
            )
        logger.info("Esteira concluída. XML gerado em: %s", xml_gerado)
        log_operacao("CORTE", "CONCLUIDO | aula=%s | segmentos=%s | total=%.1fs | xml=%s",
                     os.path.basename(request.pgm_path), len(segmentos_classificados),
                     perf_counter() - inicio_processamento, os.path.basename(xml_gerado))
        segmentos_mantidos = sum(bool(s.get("enabled", s.get("track") != "V1")) for s in segmentos_classificados)
        modelo_cortes = (
            "regras locais" if not request.editorial_review
            else _nome_modelo_cortes(obter_diagnostico_editorial())
        )
        return {
            "status": "success", "xml_path": xml_gerado,
            "editorial_mode_used": modo_editorial_efetivo,
            "performance_seconds": {
                **desempenho, "total": round(perf_counter() - inicio_processamento, 3),
            },
            "performance_durations": {**duracoes_etapas,
                                       "total": round(perf_counter() - inicio_processamento, 3)},
            "review_count": sum(bool(s.get("review")) for s in segmentos_classificados),
            "diagnostic_path": os.path.abspath(diagnostico_path),
            "synchronization": sincronizacao,
            "scene_visual_comparison": camera_comparison,
            "silence_audit": auditoria_silencios,
            "silence_diagnostic_path": os.path.abspath(diagnostico_path),
            "skipped_sources": fontes_ignoradas,
            "ai_models": {
                "transcription": MODELO_TRANSCRICAO_LOCAL,
                "cuts": modelo_cortes,
                "letterings": None,
            },
            "operation_summary": {
                "operation": "corte",
                "models": {"transcription": MODELO_TRANSCRICAO_LOCAL, "cuts": modelo_cortes},
                "quantities": {
                    "sources": len(metadados), "transcribed_segments": len(segmentos),
                    "timeline_segments": len(segmentos_classificados), "kept_segments": segmentos_mantidos,
                    "cut_segments": len(segmentos_classificados) - segmentos_mantidos,
                    "review_markers": sum(bool(s.get("review")) for s in segmentos_classificados),
                    "estimated_removed_seconds": auditoria_silencios["removed_seconds"],
                    "residual_silences": auditoria_silencios["residual_silences"],
                    "silences_removed": auditoria_silencios["silences_removed"],
                    "plan_xml_divergence_seconds": auditoria_silencios["plan_xml_divergence_seconds"],
                },
                "performance": {
                    "durations_seconds": {**duracoes_etapas,
                                           "total": round(perf_counter() - inicio_processamento, 3)},
                    "transcription_cache_hit": transcription_cache_hit,
                    "editorial_cache_hit": editorial_cache_hit,
                    "vram_peak_mb": None,
                    "queue_wait_seconds": None,
                },
            },
        }
    except EditorialModelError as exc:
        logger.error("Revisor editorial indisponivel: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ModelUnavailableError as exc:
        logger.error("Modelo de transcricao indisponivel: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except EconomicModeRequiredError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "ECONOMIC_MODE_REQUIRED",
                "duration_seconds": exc.duration_seconds,
                "message": str(exc),
            },
        ) from exc
    except ValueError as exc:
        logger.warning("Midias invalidas: %s", exc, exc_info=True)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        logger.error(
            "Áudio não encontrado: %s\n%s",
            request.pgm_path,
            traceback.format_exc(),
        )
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.error(
            "Falha no processamento: %s\n%s",
            request.pgm_path,
            traceback.format_exc(),
        )
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/analyze-lettering")
def analyze_lettering(request: LetteringRequest, report_progress=None, is_cancelled=None) -> dict:
    """Analisa a versao revisada e gera XML auxiliar com marcadores de texto."""
    try:
        inicio = perf_counter()
        duracoes: dict[str, float] = {}
        inicio_fase = inicio
        if report_progress:
            report_progress("Lendo render", 10)
        log_operacao("LETTERING", "INICIO | aula=%s | modo=%s", os.path.basename(request.revised_media_path),
                     "economico" if request.economic_mode else "completo")
        logger.info("Lettering: inicio | arquivo=%s | economico=%s | contexto=%s caracteres",
                    request.revised_media_path, request.economic_mode, len(request.course_context or ""))
        midia = obter_metadados(request.revised_media_path)
        duracoes["metadata"] = perf_counter() - inicio_fase
        inicio_fase = perf_counter()
        logger.info("Lettering: midia | duracao=%.1fs | fps=%s", float(midia["duration"]), midia.get("fps"))
        with extrair_audio_temporario(
            request.revised_media_path, midia.get("video_start", 0.0)
        ) as audio_path:
            segmentos, transcription_cache_hit = get_or_transcribe(
                request.revised_media_path, midia, audio_path, transcrever_audio,
            )
        duracoes["audio_transcription"] = perf_counter() - inicio_fase
        inicio_fase = perf_counter()
        if report_progress:
            report_progress("Selecionando letterings", 55)
        if is_cancelled and is_cancelled():
            raise JobExecutionError(499, "Cancelada pelo operador antes da análise.")
        log_operacao("LETTERING", "TRANSCRICAO CONCLUIDA | aula=%s | segmentos=%s | tempo=%.1fs",
                     os.path.basename(request.revised_media_path), len(segmentos), perf_counter() - inicio)
        logger.info("Lettering: transcricao concluida | segmentos=%s | tempo=%.1fs", len(segmentos), perf_counter() - inicio)
        sugestoes = sugerir_letterings(segmentos, modo_economico=request.economic_mode,
                                       contexto_curso=request.course_context)
        duracoes["ai_analysis"] = perf_counter() - inicio_fase
        inicio_fase = perf_counter()
        if report_progress:
            report_progress("Gerando marcadores e diagnóstico", 85)
        log_operacao("LETTERING", "ANALISE CONCLUIDA | aula=%s | sugestoes=%s | modelo=%s",
                     os.path.basename(request.revised_media_path), len(sugestoes),
                     obter_ultimo_modelo_textual() or GEMINI_MODEL)
        logger.info("Lettering: selecao concluida | sugestoes=%s | modelo=%s | tempo=%.1fs",
                    len(sugestoes), obter_ultimo_modelo_textual() or GEMINI_MODEL, perf_counter() - inicio)
        raiz_arquivo, _ = os.path.splitext(request.revised_media_path)
        job_id = uuid4().hex[:12]
        xml_path = f"{raiz_arquivo}_lettering_sugerido_{job_id}.xml"
        diagnostico_path = f"{raiz_arquivo}_lettering_sugerido_{job_id}.json"
        gerar_fcp_xml(
            [{"start": 0.0, "end": float(midia["duration"]), "enabled": True}],
            [dict(midia, name=os.path.basename(request.revised_media_path), label="Video revisado")],
            xml_path,
            fps=float(midia["fps"]),
            duracao_total=float(midia["duration"]),
            lettering_suggestions=sugestoes,
            sequence_name="Aula_Revisada_Sugestoes_Lettering",
        )
        with open(diagnostico_path, "w", encoding="utf-8") as diagnostico:
            json.dump({
                "source": request.revised_media_path,
                "suggestions": sugestoes,
                "transcript": segmentos,
            }, diagnostico, ensure_ascii=False, indent=2)
        duracoes["xml_and_diagnostic"] = perf_counter() - inicio_fase
        logger.info("Lettering: concluido | xml=%s | diagnostico=%s | total=%.1fs",
                    xml_path, diagnostico_path, perf_counter() - inicio)
        log_operacao("LETTERING", "CONCLUIDO | aula=%s | total=%.1fs | arquivo=%s",
                     os.path.basename(request.revised_media_path), perf_counter() - inicio, os.path.basename(xml_path))
        return {
            "status": "success",
            "xml_path": os.path.abspath(xml_path),
            "diagnostic_path": os.path.abspath(diagnostico_path),
            "suggestions": sugestoes,
            "ai_models": {
                "transcription": MODELO_TRANSCRICAO_LOCAL,
                "cuts": None,
                "letterings": obter_ultimo_modelo_textual() or GEMINI_MODEL,
            },
            "operation_summary": {
                "operation": "lettering",
                "models": {
                    "transcription": MODELO_TRANSCRICAO_LOCAL,
                    "letterings": obter_ultimo_modelo_textual() or GEMINI_MODEL,
                },
                "quantities": {"transcribed_segments": len(segmentos), "suggestions": len(sugestoes)},
                "performance": {"durations_seconds": {**{k: round(v, 3) for k, v in duracoes.items()},
                                                         "total": round(perf_counter() - inicio, 3)},
                                 "transcription_cache_hit": transcription_cache_hit,
                                 "vram_peak_mb": None,
                                 "queue_wait_seconds": None},
            },
        }
    except LetteringModelError as exc:
        log_operacao("LETTERING", "FALHOU | aula=%s | motivo=%s", os.path.basename(request.revised_media_path), exc)
        logger.warning("Analise de lettering indisponivel: %s", exc)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ModelUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except EconomicModeRequiredError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "ECONOMIC_MODE_REQUIRED", "duration_seconds": exc.duration_seconds, "message": str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Falha na analise de lettering.\n%s", traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/analyze-lettering-segments")
def analyze_lettering_segments(request: LetteringSegmentsRequest) -> dict:
    """Sugere letterings sem exigir que a sequencia seja um arquivo no disco."""
    try:
        sugestoes = sugerir_letterings(request.segments, modo_economico=request.economic_mode,
                                       contexto_curso=request.course_context)
        return {
            "status": "success",
            "suggestions": sugestoes,
            "ai_models": {
                "transcription": "não usada",
                "cuts": None,
                "letterings": obter_ultimo_modelo_textual() or GEMINI_MODEL,
            },
            "operation_summary": {
                "operation": "lettering",
                "models": {"transcription": "não usada", "letterings": obter_ultimo_modelo_textual() or GEMINI_MODEL},
                "quantities": {"transcribed_segments": len(request.segments), "suggestions": len(sugestoes)},
            },
        }
    except LetteringModelError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except EconomicModeRequiredError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "ECONOMIC_MODE_REQUIRED", "duration_seconds": exc.duration_seconds, "message": str(exc)},
        ) from exc


@app.post("/create-videocast-opening")
def create_videocast_opening(request: OpeningRequest, report_progress=None, is_cancelled=None) -> dict:
    """Monta uma abertura curta com a melhor IA configurada para curadoria."""
    try:
        inicio = perf_counter()
        if report_progress:
            report_progress("Lendo render", 10)
        midia = obter_metadados(request.revised_media_path)
        modelo_abertura = ""

        def curar_abertura(prompt: str) -> str:
            nonlocal modelo_abertura
            resposta = solicitar_json_abertura_rapida(prompt)
            modelo_abertura = obter_ultimo_modelo_textual() or GEMMA_MODEL
            return resposta

        with extrair_audio_temporario(request.revised_media_path, midia.get("video_start", 0.0)) as audio_path:
            segmentos, transcription_cache_hit = get_or_transcribe(
                request.revised_media_path, midia, audio_path, transcrever_audio,
            )
            if report_progress:
                report_progress("Selecionando falas", 55)
            if is_cancelled and is_cancelled():
                raise JobExecutionError(499, "Cancelada pelo operador antes da curadoria.")
            trechos = selecionar_abertura(
                segmentos, curar_abertura, request.block_questions, 1,
            )
            if any(trecho.get("fallback_local") for trecho in trechos):
                modelo_abertura = "reserva_local_indisponibilidade_ou_validacao"
            trechos = aparar_silencios_das_bordas(audio_path, trechos)
            validar_trechos(trechos)
        duracao_abertura = sum(float(trecho["duration"]) for trecho in trechos)
        avisos_abertura: list[str] = []
        if not 30 <= duracao_abertura <= 40:
            aviso = (
                f"A abertura ficou com {duracao_abertura:.1f}s após aparar os silêncios. "
                "O XML foi gerado mesmo assim; revise o ritmo no Premiere."
            )
            avisos_abertura.append(aviso)
            logger.warning("Abertura fora da faixa preferida, mas entregue | duracao=%.1fs", duracao_abertura)
        if len(trechos) < 2:
            aviso = "A transcricao trouxe pouco material; o XML foi gerado com o unico trecho aproveitavel."
            avisos_abertura.append(aviso)
            logger.warning("Abertura com material curto; entrega local mantida | trechos=%s", len(trechos))
        raiz_arquivo, _ = os.path.splitext(request.revised_media_path)
        job_id = uuid4().hex[:12]
        xml_path = f"{raiz_arquivo}_abertura_videocast_{job_id}.xml"
        diagnostico_path = f"{raiz_arquivo}_abertura_videocast_{job_id}.json"
        gerar_fcp_xml_abertura(trechos, dict(midia, name=os.path.basename(request.revised_media_path), label="Videocast"),
                               xml_path, float(midia["fps"]))
        if report_progress:
            report_progress("Gravando abertura", 90)
        with open(diagnostico_path, "w", encoding="utf-8") as diagnostico:
            json.dump({"source": request.revised_media_path, "block_questions": request.block_questions,
                       "highlights": trechos,
                       "transcript_segments": len(segmentos), "transcript": segmentos,
                       "model": modelo_abertura, "warnings": avisos_abertura,
                       "opening_version": 2}, diagnostico, ensure_ascii=False, indent=2)
        logger.info("Abertura videocast concluida | trechos=%s | tempo=%.1fs", len(trechos), perf_counter() - inicio)
        return {"status": "success", "xml_path": os.path.abspath(xml_path),
                "diagnostic_path": os.path.abspath(diagnostico_path), "highlights": trechos,
                "warnings": avisos_abertura,
                "ai_models": {"transcription": MODELO_TRANSCRICAO_LOCAL, "opening": modelo_abertura},
                "operation_summary": {
                    "operation": "abertura",
                    "models": {"transcription": MODELO_TRANSCRICAO_LOCAL, "opening": modelo_abertura},
                    "quantities": {
                        "transcribed_segments": len(segmentos), "highlights": len(trechos),
                        "duration_seconds": round(duracao_abertura, 2),
                    },
                }}
    except ModelUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=422 if isinstance(exc, ValueError) else 404, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Falha ao criar abertura de videocast.\n%s", traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/create-motion-briefing")
def create_motion_briefing(request: MotionBriefingRequest, report_progress=None, is_cancelled=None) -> dict:
    """Prepara CSV/Markdown/prompt para motion apenas com arquivos locais."""
    try:
        if report_progress:
            report_progress("Lendo XML final e transcricao; material de slides opcional", 20)
        if is_cancelled and is_cancelled():
            raise JobExecutionError(499, "Cancelada antes de gerar o briefing de motion.")
        motion_options = ({"enhanced": True, "final_mp4_path": request.final_mp4_path,
                           "confirm_sequence_export": request.confirm_sequence_export,
                           "confirm_transcript_final": request.confirm_transcript_final,
                           "confirm_transcript_sequence": request.confirm_transcript_sequence,
                           "report_progress": report_progress, "is_cancelled": is_cancelled}
                          if request.enhanced else {})
        resultado = gerar_briefing(
            request.revised_xml_path, request.transcript_path, request.slides_path,
            request.screen_media_hint,
            **motion_options,
        )
        if report_progress:
            report_progress("Gravando briefing para motion", 90)
        logger.info("Motion: briefing local concluido | xml=%s | eventos=%s", request.revised_xml_path, resultado["events"])
        return {**resultado, "operation_summary": {"operation": "motion_briefing", "models": {"analysis": "regras locais (sem API)"}, "quantities": {"events": resultado["events"], "screen_intervals": resultado["screen_intervals"]}}}
    except JobExecutionError:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Falha ao criar briefing de motion.\n%s", traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/audit-quality")
def audit_quality(request: QualityAuditRequest, report_progress=None, is_cancelled=None) -> dict:
    """Audita a edicao final e devolve marcadores; nunca altera a sequencia."""
    try:
        if request.editorial_profile not in {"standard", "mba"}:
            raise ValueError("Perfil editorial inválido. Use standard ou mba.")
        inicio = perf_counter()
        duracoes: dict[str, float] = {}
        inicio_fase = inicio
        if report_progress:
            report_progress("Lendo render e XML", 10)
        log_operacao("AUDITORIA", "INICIO | aula=%s", os.path.basename(request.revised_media_path))
        logger.info("Auditoria: inicio | render=%s | xml=%s", request.revised_media_path, request.revised_xml_path)
        midia = obter_metadados(request.revised_media_path)
        duracoes["metadata"] = perf_counter() - inicio_fase
        inicio_fase = perf_counter()
        logger.info("Auditoria: midia | duracao=%.1fs | fps=%s", float(midia["duration"]), midia.get("fps"))
        with extrair_audio_temporario(
            request.revised_media_path, midia.get("video_start", 0.0)
        ) as audio_path:
            segmentos, transcription_cache_hit = get_or_transcribe(
                request.revised_media_path, midia, audio_path, transcrever_audio,
            )
        duracoes["audio_transcription"] = perf_counter() - inicio_fase
        inicio_fase = perf_counter()
        if report_progress:
            report_progress("Auditando montagem", 50)
        if is_cancelled and is_cancelled():
            raise JobExecutionError(499, "Cancelada pelo operador antes da auditoria.")
        log_operacao("AUDITORIA", "TRANSCRICAO CONCLUIDA | aula=%s | segmentos=%s | tempo=%.1fs",
                     os.path.basename(request.revised_media_path), len(segmentos), perf_counter() - inicio)
        logger.info("Auditoria: transcricao concluida | segmentos=%s | tempo=%.1fs", len(segmentos), perf_counter() - inicio)
        resultado = auditar_sequencia(
            request.revised_xml_path, request.revised_media_path, segmentos,
            editorial_profile=request.editorial_profile,
        )
        if report_progress:
            report_progress("Gravando relatório", 85)
        logger.info("Auditoria: analise concluida | achados=%s | categorias=%s | ia_texto=%s | tempo=%.1fs",
                    len(resultado["findings"]), resultado["summary"],
                    resultado["checked"].get("text_ai_review"), perf_counter() - inicio)
        log_operacao("AUDITORIA", "ANALISE CONCLUIDA | aula=%s | alertas=%s | categorias=%s | IA=%s",
                     os.path.basename(request.revised_media_path), len(resultado["findings"]),
                     resultado["summary"], resultado["checked"].get("text_ai_review"))
        raiz, _ = os.path.splitext(request.revised_media_path)
        diagnostico_path = f"{raiz}_auditoria_qualidade_{uuid4().hex[:12]}.json"
        with open(diagnostico_path, "w", encoding="utf-8") as arquivo:
            json.dump(resultado, arquivo, ensure_ascii=False, indent=2)
        duracoes["diagnostic_write"] = perf_counter() - inicio_fase
        logger.info("Auditoria: concluida | diagnostico=%s | total=%.1fs", diagnostico_path, perf_counter() - inicio)
        log_operacao("AUDITORIA", "CONCLUIDA | aula=%s | total=%.1fs | relatorio=%s",
                     os.path.basename(request.revised_media_path), perf_counter() - inicio,
                     os.path.basename(diagnostico_path))
        status_revisao = str(resultado.get("checked", {}).get("text_ai_review", "not_needed"))
        modelo_auditoria = (
            obter_ultimo_modelo_textual() or "API textual configurada"
            if "remote" in status_revisao else
            "Ollama/" + OLLAMA_MODEL if "ollama" in status_revisao else
            "regras locais (sem revisão textual)"
        )
        if resultado.get("checked", {}).get("mba_direction") == "gemini_vision":
            modelo_auditoria += " | direção: Gemini Vision"
        elif request.editorial_profile == "mba":
            modelo_auditoria += " | direção: regras locais"
        return {
            "status": "success", **resultado,
            "diagnostic_path": os.path.abspath(diagnostico_path),
            "ai_models": {"transcription": MODELO_TRANSCRICAO_LOCAL, "audit": modelo_auditoria},
            "operation_summary": {
                "operation": "auditoria",
                "models": {"transcription": MODELO_TRANSCRICAO_LOCAL, "audit": modelo_auditoria},
                "quantities": {"transcribed_segments": len(segmentos), "findings": len(resultado["findings"]),
                               "mba_direction_suggestions": len([f for f in resultado["findings"] if f["category"] == "direcao"])},
                "performance": {"durations_seconds": {**{k: round(v, 3) for k, v in duracoes.items()},
                                                         "total": round(perf_counter() - inicio, 3)},
                                 "transcription_cache_hit": transcription_cache_hit,
                                 "vram_peak_mb": None,
                                 "queue_wait_seconds": None},
            },
        }
    except ModelUnavailableError as exc:
        log_operacao("AUDITORIA", "FALHOU | aula=%s | transcricao indisponivel: %s",
                     os.path.basename(request.revised_media_path), exc)
        logger.warning("Auditoria: modelo de transcricao indisponivel | %s", exc)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        logger.warning("Auditoria: arquivo nao encontrado | %s", exc)
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        logger.warning("Auditoria: entrada invalida | %s", exc)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Falha na auditoria de qualidade.\n%s", traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# Uma só tarefa pesada por vez protege CPU, disco, Whisper e os provedores de IA.
# O menor numero sai primeiro: corte > auditoria > lettering.
JOB_PRIORITIES = {"process": 0, "opening": 10, "audit": 20, "lettering": 30, "motion": 35, "audio_leveling": 40}
JOB_QUEUE = PriorityJobQueue(Path(__file__).resolve().parent / "job_data" / "jobs.sqlite3")


def _execute_queued_job(task: str, payload: dict, report_progress=None, is_cancelled=None) -> dict:
    try:
        if task == "process":
            return process_media(MediaRequest(**payload), report_progress, is_cancelled)
        if task == "audit":
            return audit_quality(QualityAuditRequest(**payload), report_progress, is_cancelled)
        if task == "lettering":
            return analyze_lettering(LetteringRequest(**payload), report_progress, is_cancelled)
        if task == "opening":
            return create_videocast_opening(OpeningRequest(**payload), report_progress, is_cancelled)
        if task == "motion":
            return create_motion_briefing(MotionBriefingRequest(**payload), report_progress, is_cancelled)
        if task == "audio_leveling":
            from audio_leveling import AudioLevelingCancelled, process_audio
            request = AudioLevelingRequest(**payload)
            try:
                return process_audio(request.source_path, request.mode, request.preset,
                                     request.start_seconds, request.end_seconds, request.custom,
                                     report_progress, is_cancelled)
            except AudioLevelingCancelled as exc:
                raise JobCancelledError() from exc
        raise ValueError(f"Tipo de tarefa nao suportado: {task}")
    except HTTPException as exc:
        raise JobExecutionError(exc.status_code, exc.detail) from exc


JOB_QUEUE.start(_execute_queued_job)


def _validar_job(task: str, payload: dict) -> None:
    if task == "process":
        MediaRequest(**payload)
    elif task == "audit":
        QualityAuditRequest(**payload)
    elif task == "lettering":
        LetteringRequest(**payload)
    elif task == "opening":
        OpeningRequest(**payload)
    elif task == "motion":
        MotionBriefingRequest(**payload)
    elif task == "audio_leveling":
        AudioLevelingRequest(**payload)


def _titulo_job(task: str, payload: dict) -> str:
    caminho = payload.get("pgm_path") or payload.get("revised_media_path") or payload.get("source_path") or (payload.get("revised_xml_path") if task == "motion" else None) or "Aula sem nome"
    operacao = {"process": "Corte", "opening": "Abertura", "audit": "Auditoria", "lettering": "Lettering", "motion": "Briefing Motion", "audio_leveling": "Nivelamento de audio"}[task]
    return f"{operacao}: {Path(caminho).name}"


@app.post("/jobs", status_code=202)
def create_job(request: JobRequest) -> dict:
    """Aceita tarefas sem limite pratico e devolve o identificador para consulta."""
    if request.task not in JOB_PRIORITIES:
        raise HTTPException(status_code=422, detail="Tarefa invalida.")
    try:
        _validar_job(request.task, request.payload)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Dados invalidos para a tarefa: {exc}") from exc
    job = JOB_QUEUE.enqueue(
        request.task, request.payload, JOB_PRIORITIES[request.task], _titulo_job(request.task, request.payload),
    )
    logger.info("Tarefa %s enfileirada: %s (prioridade %s).", request.task, job["id"], job["priority"])
    return job


@app.get("/jobs")
def list_jobs(active_only: bool = False, task: str | None = None, limit: int = 50) -> dict:
    """Central de tarefas para o painel, ordenada pela execucao real."""
    return {"jobs": JOB_QUEUE.list(active_only=active_only, task=task, limit=max(1, min(limit, 500)))}


@app.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    job = JOB_QUEUE.cancel(job_id)
    if job is None:
        raise HTTPException(status_code=409, detail="Somente tarefas aguardando ou em execução podem ser canceladas.")
    return job


@app.post("/jobs/{job_id}/retry")
def retry_job(job_id: str) -> dict:
    job = JOB_QUEUE.retry(job_id)
    if job is None:
        raise HTTPException(status_code=409, detail="Somente tarefas falhas, interrompidas, canceladas ou Briefings bloqueados podem ser repetidos.")
    return job


@app.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    """Informa se uma tarefa aguarda, executa, concluiu ou falhou."""
    job = JOB_QUEUE.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Tarefa nao encontrada.")
    return job


@app.get("/jobs/{job_id}/motion-artifacts/{kind}")
def get_motion_artifact(job_id: str, kind: str):
    """Serve only artifacts recorded by a completed or partial Motion job."""
    from fastapi.responses import FileResponse
    keys = {"markdown": "briefing_path", "csv": "csv_path", "json": "json_path",
            "editorial": "editorial_package_path", "prompt": "prompt_path"}
    job = JOB_QUEUE.get(job_id)
    if (kind not in keys or not job or job.get("task") != "motion" or job.get("status") != "succeeded"
            or (job.get("result") or {}).get("status") == "blocked"):
        raise HTTPException(status_code=404, detail="Artefato de Motion não encontrado.")
    path_value = (job.get("result") or {}).get(keys[kind])
    if not path_value or not Path(path_value).is_file():
        raise HTTPException(status_code=404, detail="Arquivo removido ou indisponível no disco.")
    return FileResponse(path_value, filename=Path(path_value).name, media_type="text/plain; charset=utf-8")


@app.post("/learning/compare-xml")
def compare_learning_xml(request: LearningFeedbackRequest) -> dict:
    """Registra localmente e coloca a versao agregada na outbox cloud."""
    try:
        if request.dataset_role not in {"reference", "benchmark"}:
            raise ValueError("Uso do registro invalido.")
        xmls_sugeridos = request.suggested_xml_paths or ([request.suggested_xml_path] if request.suggested_xml_path else [])
        invalidos = [caminho for caminho in xmls_sugeridos if "_cortado_" not in os.path.basename(caminho).lower()]
        if invalidos:
            raise ValueError(
                "Selecione o XML original gerado pela IA dentro da pasta PGM "
                "(arquivo com '_cortado_' no nome), e nao o XML consolidado do Premiere."
            )
        comparison = comparar_xmls(
            xmls_sugeridos, request.revised_xml_path,
            project_type=request.project_type,
        )
        feedback_path, summary = salvar_feedback(
            comparison, xmls_sugeridos, request.revised_xml_path,
            request.project_type, request.diagnostic_path,
        )
        duracoes["audit"] = perf_counter() - inicio_fase
        inicio_fase = perf_counter()
        record = ler_registro(summary["feedback_id"])
        if request.dataset_role == "benchmark":
            definir_papel(summary["feedback_id"], "benchmark")
            cloud = {"queued": False, "benchmark_reserved": True}
        else:
            cloud = enqueue_feedback(record, request.general_feedback, request.general_note)
            # O envio nunca e requisito para concluir o feedback no Premiere.
            threading.Thread(target=flush_outbox, name="cloud-learning-sync", daemon=True).start()
        return {
            "status": "success", "comparison": comparison,
            "feedback_path": feedback_path, "learning_summary": summary,
            "cloud_sync": {**cloud, "pending": pending_outbox(), "status": cloud_status()},
            "operation_summary": {
                "operation": "aprendizado",
                "models": {"comparison": "regras locais (comparação XML)"},
                "quantities": {"examples_saved": int(summary.get("examples_saved", 0))},
            },
        }
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/learning/cloud-status")
def learning_cloud_status() -> dict:
    """Estado sem segredos, usado pelo painel para explicar modo offline."""
    return {**cloud_status(), "pending": pending_outbox()}


@app.post("/learning/configurations/{profile_id}/refresh")
def refresh_learning_configuration(profile_id: str) -> dict:
    if profile_id not in {"videoaula_editorial_v1", "videocast_editorial_camera_v1", "videocast_graduacao_editorial_v1", "videocast_mba_editorial_v1"}:
        raise HTTPException(status_code=422, detail="Perfil editorial invalido.")
    return refresh_configuration(profile_id)


def _learning_call(func, *args) -> dict:
    try:
        return func(*args)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Registro ou XML nao encontrado.") from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/learning/records")
def learning_records() -> dict:
    logger.info("Consulta ao banco de feedback.")
    return _learning_call(listar_banco)


@app.get("/learning/records/{record_id}")
def learning_record(record_id: str) -> dict:
    return _learning_call(ler_registro, record_id)


@app.post("/learning/records/{record_id}/annotations")
def learning_annotations(record_id: str, request: LearningAnnotationRequest) -> dict:
    return _learning_call(anotar, record_id, request.example_ids, request.status, request.reason, request.note)


@app.post("/learning/records/{record_id}/role")
def learning_role(record_id: str, request: LearningRoleRequest) -> dict:
    return _learning_call(definir_papel, record_id, request.role)


@app.post("/learning/records/{record_id}/evaluate")
def learning_evaluate(record_id: str, request: LearningEvaluationRequest) -> dict:
    logger.info("Avaliacao comparativa de cortes: %s", record_id)
    return _learning_call(avaliar, record_id, request.candidate_xml)


def _preparar_fontes_audio_xml(
    pgm: dict, audios_externos: list[dict], tem_audio_master: bool
) -> list[dict]:
    """Deixa apenas o master ativo; áudios de câmera ficam como alternativas."""
    if tem_audio_master:
        master = dict(audios_externos[0])
        master["enabled_by_default"] = True
        alternativas = [dict(fonte, enabled_by_default=False) for fonte in audios_externos[1:]]
    else:
        master = dict(pgm)
        master["enabled_by_default"] = True
        alternativas = [dict(fonte, enabled_by_default=False) for fonte in audios_externos]
    fontes = [master, *alternativas]
    logger.info(
        "Áudios incluídos no XML: %s (ativo: %s)",
        [fonte["name"] for fonte in fontes], master["name"],
    )
    return fontes


def _nome_modelo_cortes(diagnostico: dict) -> str:
    """Converte o diagnóstico do fallback em nome legível para o painel."""
    modo = str(diagnostico.get("mode", ""))
    if modo.startswith("nvidia"):
        return str(diagnostico.get("model") or NVIDIA_MODEL)
    if modo.startswith("gemma"):
        return str(diagnostico.get("model") or GEMMA_MODEL)
    if modo.startswith("laya"):
        return "Laya local"
    if modo == "ollama":
        return "Ollama/" + OLLAMA_MODEL
    return str(diagnostico.get("gemini_model_used") or diagnostico.get("model") or GEMINI_MODEL)


if __name__ == "__main__":
    import uvicorn

    logger.info("Iniciando servidor na porta 8000.")
    # Passar o objeto evita que ``python backend/main.py`` importe este modulo
    # uma segunda vez como ``main`` e crie dois workers da fila.
    uvicorn.run(app, host="127.0.0.1", port=8000, reload=False)
