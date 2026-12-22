"""Testes da API FastAPI (health-check e validação de caminho)."""

from fastapi.testclient import TestClient
from contextlib import contextmanager, nullcontext

import pytest

from main import app, MotionBriefingRequest
from audio_sync import SyncError, SyncResult
from transcriber import ModelUnavailableError

client = TestClient(app)


def test_motion_request_accepts_missing_optional_slide_material():
    request = MotionBriefingRequest(
        revised_xml_path="final.xml", transcript_path="transcript.json",
        screen_media_hint="screen",
    )
    assert request.slides_path is None


def test_list_jobs_filtra_tipo_e_limite_sem_alterar_rota(monkeypatch) -> None:
    capturado = {}

    def listar(*, active_only=False, task=None, limit=50):
        capturado.update(active_only=active_only, task=task, limit=limit)
        return [{"id": "m1", "task": task, "status": "succeeded"}]

    monkeypatch.setattr("main.JOB_QUEUE.list", listar)
    resposta = client.get("/jobs?task=motion&limit=500")
    assert resposta.status_code == 200
    assert resposta.json()["jobs"][0]["task"] == "motion"
    assert capturado == {"active_only": False, "task": "motion", "limit": 500}


@pytest.fixture(autouse=True)
def isolar_arquivos_da_api(tmp_path, monkeypatch):
    """Diagnosticos de fontes ficticias devem ficar na area temporaria do teste."""
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize(
    "duracao_camera,status", [(1435.402035, 200), (1430.0, 200), (1500.0, 200)]
)
def test_validacao_duracao_camera(monkeypatch, duracao_camera, status):
    monkeypatch.setattr(
        "main.obter_metadados",
        lambda path: {
            "duration": 1435.435402 if path == "pgm.mp4" else duracao_camera,
            "fps": 29.97,
            "path": path,
        },
    )
    monkeypatch.setattr("main.extrair_audio_temporario", lambda *args: nullcontext("audio.wav"))
    monkeypatch.setattr("main.sincronizar_audio", lambda *args: SyncResult(2.0, 0.99, 0.0, 5))
    monkeypatch.setattr("main.transcrever_audio", lambda path: [])
    monkeypatch.setattr("main.classificar_segmentos", lambda *args, **kwargs: [])
    monkeypatch.setattr("main.gerar_fcp_xml", lambda *args, **kwargs: "resultado.xml")
    resposta = client.post(
        "/process", json={"pgm_path": "pgm.mp4", "camera_1_path": "cam.mp4"}
    )
    assert resposta.status_code == status
    assert resposta.json()["synchronization"][0]["offset_seconds"] == 2.0
    assert resposta.json()["performance_seconds"]["total"] >= 0
    assert "transcription" in resposta.json()["performance_seconds"]
    assert resposta.json()["performance_durations"]["total"] >= 0
    assert resposta.json()["operation_summary"]["performance"]["transcription_cache_hit"] is False
    assert resposta.json()["operation_summary"]["performance"]["queue_wait_seconds"] is None


def test_diagnostico_nvidia_distingue_autenticacao_de_limite(monkeypatch) -> None:
    from urllib.error import HTTPError
    import io
    monkeypatch.setattr("main.NVIDIA_API_KEY", "chave")
    erro = HTTPError("https://integrate.api.nvidia.com/v1/models", 401, "Unauthorized", {}, io.BytesIO(
        b"Incorrect API key provided."
    ))
    monkeypatch.setattr("main._request_url", lambda *args, **kwargs: (_ for _ in ()).throw(erro))
    resposta = client.get("/diagnostics/nvidia")
    assert resposta.status_code == 200
    assert resposta.json()["authentication_failed"] is True


def test_diagnostico_nvidia_identifica_bloqueio_de_rede(monkeypatch) -> None:
    from urllib.error import HTTPError
    import io
    monkeypatch.setattr("main.NVIDIA_API_KEY", "chave")
    erro = HTTPError("https://integrate.api.nvidia.com/v1/models", 403, "Forbidden", {}, io.BytesIO(
        b"error code: 1010"
    ))
    monkeypatch.setattr("main._request_url", lambda *args, **kwargs: (_ for _ in ()).throw(erro))
    resposta = client.get("/diagnostics/nvidia")
    assert resposta.status_code == 200
    assert resposta.json()["network_blocked"] is True


def test_sync_insegura_interrompe_antes_da_transcricao(monkeypatch) -> None:
    monkeypatch.setattr("main.obter_metadados", lambda path: {
        "path": path, "duration": 60, "fps": 30,
    })
    monkeypatch.setattr("main.extrair_audio_temporario", lambda *args: nullcontext("audio.wav"))
    def falhar(*args):
        raise SyncError("Audio ambiguo")
    monkeypatch.setattr("main.sincronizar_audio", falhar)
    def nao_transcrever(*args):
        pytest.fail("Nao deve transcrever apos falha de sincronizacao")
    monkeypatch.setattr("main.transcrever_audio", nao_transcrever)
    resposta = client.post("/process", json={"pgm_path": "pgm.mp4", "camera_1_path": "cam.mp4"})
    assert resposta.status_code == 422
    assert "cam.mp4" in resposta.json()["detail"]
    assert "Audio ambiguo" in resposta.json()["detail"]


def test_health_check(monkeypatch) -> None:
    monkeypatch.setattr("main.GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setattr("main.GEMINI_MODEL", "gemini-2.5-flash")
    monkeypatch.setattr("main.GEMMA_MODEL", "gemma-4-26b-a4b-it")
    monkeypatch.setattr("main.NVIDIA_API_KEY", None)
    monkeypatch.setattr("main.NVIDIA_MODEL", "moonshotai/kimi-k3")
    resposta = client.get("/health")
    assert resposta.status_code == 200
    assert resposta.json() == {
        "status": "ok",
        "revision": "retake-pairs-v21",
        "gemini_model": "gemini-2.5-flash",
        "gemini_configured": "yes",
        "gemma_model": "gemma-4-26b-a4b-it",
        "gemma_configured": "yes",
        "nvidia_model": "moonshotai/kimi-k3",
        "nvidia_configured": "no",
    }


def test_backend_local_responde_sem_token() -> None:
    """O painel UXP deve se conectar sem credencial ou configuração manual."""
    resposta = client.get("/health")
    assert resposta.status_code == 200


def test_abertura_curta_e_entregue_com_aviso(monkeypatch, tmp_path) -> None:
    from main import OpeningRequest, create_videocast_opening

    monkeypatch.setattr("main.obter_metadados", lambda _path: {
        "path": str(tmp_path / "videocast.mp4"), "duration": 60, "fps": 30, "video_start": 0,
    })
    monkeypatch.setattr("main.extrair_audio_temporario", lambda *_args: nullcontext("audio.wav"))
    monkeypatch.setattr("main.get_or_transcribe", lambda *_args: ([{"text": "fala"}], False))
    monkeypatch.setattr("main.selecionar_abertura", lambda *_args: [
        {"start": 1, "end": 4.5, "duration": 3.5, "text": "Primeira fala."},
        {"start": 10, "end": 13.8, "duration": 3.8, "text": "Segunda fala."},
    ])
    monkeypatch.setattr("main.aparar_silencios_das_bordas", lambda _audio, trechos: trechos)
    monkeypatch.setattr("main.validar_trechos", lambda _trechos: None)
    monkeypatch.setattr("main.gerar_fcp_xml_abertura", lambda *_args: None)

    resposta = create_videocast_opening(OpeningRequest(revised_media_path="videocast.mp4"))

    assert resposta["status"] == "success"
    assert resposta["operation_summary"]["quantities"]["duration_seconds"] == 7.3
    assert len(resposta["warnings"]) == 1
    assert "XML foi gerado" in resposta["warnings"][0]


def test_fila_rejeita_tipo_de_tarefa_desconhecido() -> None:
    resposta = client.post("/jobs", json={"task": "desconhecida", "payload": {}})
    assert resposta.status_code == 422
    assert "Tarefa invalida" in resposta.json()["detail"]


def test_diagnostico_gemini_indica_credencial_recusada(monkeypatch) -> None:
    from urllib.error import HTTPError
    import io

    monkeypatch.setattr("main.GEMINI_API_KEY", "chave-de-teste")
    erro = HTTPError("https://example.test", 401, "Unauthorized", {}, io.BytesIO(b"API key not valid"))
    monkeypatch.setattr("main._request_url", lambda *args, **kwargs: (_ for _ in ()).throw(erro))

    resposta = client.get("/diagnostics/gemini")

    assert resposta.status_code == 200
    assert resposta.json()["authentication_failed"] is True
    assert "Gere uma chave nova" in resposta.json()["action"]


def test_cors_libera_origem_do_plugin() -> None:
    resposta = client.options(
        "/process",
        headers={
            "Origin": "http://127.0.0.1:8000",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert resposta.status_code in (200, 204)
    assert resposta.headers.get("access-control-allow-origin") == "http://127.0.0.1:8000"


def test_process_audio_file_not_found() -> None:
    caminho_inexistente = "C:\\caminho\\inexistente\\aula.mp4"
    resposta = client.post("/process", json={"pgm_path": caminho_inexistente})
    assert resposta.status_code == 404
    detalhe = resposta.json()["detail"]
    assert "não encontrado" in detalhe.lower()
    assert caminho_inexistente in detalhe


def test_process_exige_pgm() -> None:
    resposta = client.post(
        "/process",
        json={"camera_1_path": "C:\\aulas\\camera1.mp4"},
    )
    assert resposta.status_code == 422


def test_modelo_indisponivel_retorna_503(monkeypatch) -> None:
    monkeypatch.setattr("main.obter_metadados", lambda path: {
        "path": path, "duration": 60, "fps": 30,
    })
    monkeypatch.setattr("main.extrair_audio_temporario", lambda *args: nullcontext("audio.wav"))
    monkeypatch.setattr("main.transcrever_audio", lambda path: (_ for _ in ()).throw(ModelUnavailableError("modelo ausente")))
    resposta = client.post("/process", json={"pgm_path": "pgm.mp4"})
    assert resposta.status_code == 503
    assert resposta.json()["detail"] == "modelo ausente"


def test_analyze_lettering_gera_xml_auxiliar(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("main.obter_metadados", lambda path: {
        "path": path, "duration": 12, "fps": 30, "width": 1920,
        "height": 1080, "video_start": 0,
    })
    monkeypatch.setattr("main.extrair_audio_temporario", lambda *args: nullcontext("audio.wav"))
    monkeypatch.setattr("main.transcrever_audio", lambda path: [
        {"start": 1, "end": 4, "text": "Uma definição importante."},
    ])
    monkeypatch.setattr("main.sugerir_letterings", lambda segmentos, **kwargs: [
        {"start": 1, "end": 4, "text": "Definição", "reason": "definicao"},
    ])
    media = tmp_path / "revisada.mp4"
    resposta = client.post("/analyze-lettering", json={"revised_media_path": str(media)})
    assert resposta.status_code == 200, resposta.text
    dados = resposta.json()
    assert dados["suggestions"][0]["text"] == "Definição"
    assert "_lettering_sugerido_" in dados["xml_path"]
    assert dados["xml_path"].endswith(".xml")
    assert dados["operation_summary"]["quantities"] == {
        "transcribed_segments": 1, "suggestions": 1,
    }
    assert dados["operation_summary"]["models"]["transcription"] == "faster-whisper/base (local)"


def test_auditoria_de_qualidade_retorna_achados(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("main.obter_metadados", lambda path: {
        "path": path, "duration": 12, "fps": 30, "width": 1920,
        "height": 1080, "video_start": 0,
    })
    monkeypatch.setattr("main.extrair_audio_temporario", lambda *args: nullcontext("audio.wav"))
    monkeypatch.setattr("main.transcrever_audio", lambda _path: [{"start": 0, "end": 1, "text": "Teste"}])
    monkeypatch.setattr("main.auditar_sequencia", lambda *args, **kwargs: {
        "findings": [{"category": "jump_cut", "color": "red", "start": 1, "end": 1.2,
                      "title": "JUMP CUT", "description": "Conferir."}],
        "summary": {"jump_cut": 1}, "checked": {},
    })
    media = tmp_path / "final.mp4"
    xml = tmp_path / "final.xml"
    resposta = client.post("/audit-quality", json={
        "revised_media_path": str(media), "revised_xml_path": str(xml),
    })
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["findings"][0]["color"] == "red"
    resumo = resposta.json()["operation_summary"]
    assert resumo["quantities"] == {"transcribed_segments": 1, "findings": 1, "mba_direction_suggestions": 0}
    assert resumo["models"]["transcription"] == "faster-whisper/base (local)"


def test_aula_longa_com_revisao_completa_exige_modo_economico(monkeypatch) -> None:
    monkeypatch.setattr("main.obter_metadados", lambda _path: {
        "path": "pgm.mp4", "duration": 3600.1, "fps": 30,
        "width": 1920, "height": 1080, "video_start": 0,
    })
    resposta = client.post(
        "/process", json={"pgm_path": "pgm.mp4", "editorial_review": True}
    )
    assert resposta.status_code == 409
    assert resposta.json()["detail"]["code"] == "ECONOMIC_MODE_REQUIRED"


def test_modo_auto_prioriza_audio_em_aula_de_ate_uma_hora(monkeypatch) -> None:
    monkeypatch.setattr("main.obter_metadados", lambda _path: {
        "path": "pgm.mp4", "duration": 1200.1, "fps": 30,
        "width": 1920, "height": 1080, "video_start": 0,
    })
    monkeypatch.setattr("main.extrair_audio_temporario", lambda *args: nullcontext("audio.wav"))
    monkeypatch.setattr("main.transcrever_audio", lambda _path: [])
    recebido = {}
    monkeypatch.setattr("main.classificar_segmentos", lambda _segmentos, **kwargs: recebido.update(kwargs) or [])
    monkeypatch.setattr("main.gerar_fcp_xml", lambda *args, **kwargs: "resultado.xml")
    resposta = client.post("/process", json={
        "pgm_path": "pgm.mp4", "editorial_review": True, "editorial_mode": "auto",
    })
    assert resposta.status_code == 200
    assert recebido["modo_economico"] is False
    assert resposta.json()["editorial_mode_used"] == "full"


def test_videocast_repassa_direcao_editorial_para_classificacao(monkeypatch) -> None:
    monkeypatch.setattr("main.obter_metadados", lambda _path: {
        "path": "pgm.mp4", "duration": 60, "fps": 30,
        "width": 1920, "height": 1080, "video_start": 0,
    })
    monkeypatch.setattr("main.extrair_audio_temporario", lambda *args: nullcontext("audio.wav"))
    monkeypatch.setattr("main.transcrever_audio", lambda _path: [])
    recebido = {}
    monkeypatch.setattr("main.classificar_segmentos", lambda _segmentos, **kwargs: recebido.update(kwargs) or [])
    monkeypatch.setattr("main.gerar_fcp_xml", lambda *args, **kwargs: "resultado.xml")

    resposta = client.post("/process", json={
        "pgm_path": "pgm.mp4", "project_type": "videocast", "editorial_review": True,
        "editorial_notes": "Usar ultima opcao de final\n21'35 cortar a parte adicional.",
    })

    assert resposta.status_code == 200
    assert recebido["project_type"] == "videocast"
    assert "21'35" in recebido["editorial_notes"]


@pytest.mark.parametrize("duracao", [60.0, 419.9, 420.0])
def test_revisao_editorial_sempre_tenta_ia_remota(monkeypatch, duracao):
    monkeypatch.setattr("main.obter_metadados", lambda _path: {
        "path": "pgm.mp4", "duration": duracao, "fps": 30,
        "width": 1920, "height": 1080, "video_start": 0,
    })
    monkeypatch.setattr("main.extrair_audio_temporario", lambda *args: nullcontext("audio.wav"))
    monkeypatch.setattr("main.transcrever_audio", lambda _path: [])
    recebido = {}

    @contextmanager
    def limite(permitir_remotas, limite):
        recebido.update({"permitir_remotas": permitir_remotas, "limite": limite})
        yield

    monkeypatch.setattr("main.limitar_chamadas_remotas", limite)
    monkeypatch.setattr("main.classificar_segmentos", lambda *args, **kwargs: [])
    monkeypatch.setattr("main.gerar_fcp_xml", lambda *args, **kwargs: "resultado.xml")
    resposta = client.post("/process", json={
        "pgm_path": "pgm.mp4", "editorial_review": True,
    })
    assert resposta.status_code == 200
    assert recebido["permitir_remotas"] is True


def test_process_sincroniza_midias_e_gera_xml_com_lacunas(tmp_path, monkeypatch) -> None:
    """FFmpeg, correlacao e XML reais; somente a transcricao e substituida."""
    import shutil
    import subprocess
    import xml.etree.ElementTree as ET
    from test_audio_sync import _sinal, _wav, RATE

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg/ffprobe nao instalados")
    sinal = _sinal()
    paths = []
    for nome, audio in (("pgm", sinal), ("cam", sinal[5 * RATE:45 * RATE])):
        wav = _wav(tmp_path / f"{nome}.wav", audio)
        video = tmp_path / f"{nome}.mkv"
        subprocess.run([
            "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", wav,
            "-f", "lavfi", "-i", "color=size=32x32:rate=30",
            "-c:v", "ffv1", "-c:a", "pcm_s16le", "-shortest", str(video),
        ], check=True, capture_output=True)
        paths.append(str(video))
    monkeypatch.setattr("main.transcrever_audio", lambda path: [
        {"start": 0.0, "end": 60.0, "text": "Uma explicacao completa."}
    ])
    monkeypatch.setattr("main.classificar_segmentos", lambda segmentos, **kwargs: [
        {"start": 0.0, "end": 60.0, "enabled": True, "text": segmentos[0]["text"]}
    ])
    resposta = client.post("/process", json={"pgm_path": paths[0], "camera_1_path": paths[1]})
    assert resposta.status_code == 200, resposta.text
    dados = resposta.json()
    assert dados["synchronization"][0]["offset_seconds"] == pytest.approx(5.0, abs=0.001)
    root = ET.parse(dados["xml_path"])
    tracks = root.findall("./sequence/media/video/track")
    cam = tracks[1].find("clipitem")
    assert [cam.findtext(k) for k in ("start", "end", "in", "out")] == ["150", "1350", "0", "1200"]
    assert root.findtext("./sequence/duration") == "1800"
