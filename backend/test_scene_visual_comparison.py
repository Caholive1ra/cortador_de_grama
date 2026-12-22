import numpy as np
import shutil
import subprocess
import pytest

import camera_director
from media_utils import extrair_frames_cinza


def _frame(horizontal):
    pixels = np.zeros((32, 32), dtype=np.uint8)
    if horizontal:
        pixels[:16, :] = 255
    else:
        pixels[:, 16:] = 255
    return pixels.tobytes()


def test_comparativo_identifica_planos_sem_alterar_direcao_de_producao(monkeypatch):
    padroes = {"pgm": [_frame(False), _frame(True)],
               "p1": [_frame(False), _frame(False)],
               "p2": [_frame(True), _frame(True)]}
    chamadas = []

    def extrair(path, tempos, tamanho=32):
        chamadas.append((path, list(tempos)))
        return padroes[path]

    monkeypatch.setattr(camera_director, "extrair_frames_cinza", extrair)
    segmentos = [
        {"start": 0, "end": 5, "enabled": True},
        {"start": 5, "end": 10, "enabled": True},
    ]
    audio = ["Participante 2", "Participante 1"]
    relatorio = camera_director.comparar_direcao_com_referencias_visuais(
        "pgm", segmentos, audio,
        [
            {"label": "Participante 1", "path": "p1", "duration": 12,
             "offset_seconds": 0, "fps": 29.97},
            {"label": "Participante 2", "path": "p2", "duration": 12,
             "offset_seconds": 0.5, "fps": 59.94},
        ],
        "Câmera geral", {"status": "ok", "cuts_seconds": [5], "sequence_timebase": "254016000000"},
        10, 29.97,
    )

    assert relatorio["status"] == "ok"
    assert relatorio["audio_direction"] == audio
    assert relatorio["combined_direction"] == ["Participante 1", "Participante 2"]
    assert relatorio["cuts_seconds"] == [5]
    assert [shot["camera"] for shot in relatorio["shots"]] == ["Participante 1", "Participante 2"]
    assert all(shot["confidence"] >= camera_director.CONFIANCA_VISUAL_MINIMA for shot in relatorio["shots"])
    assert relatorio["divergences"]
    assert segmentos == [{"start": 0, "end": 5, "enabled": True},
                         {"start": 5, "end": 10, "enabled": True}]
    assert chamadas[0] == ("pgm", [0.5, 5.5])
    assert chamadas[2] == ("p2", [0.0, 5.0])
    assert relatorio["pgm_fps"] == 29.97
    assert relatorio["camera_sources"][1]["fps"] == 59.94
    assert relatorio["camera_sources"][1]["offset_seconds"] == 0.5


def test_correspondencia_ambigua_fica_desconhecida(monkeypatch):
    quadro = _frame(False)
    monkeypatch.setattr(camera_director, "extrair_frames_cinza", lambda path, tempos, tamanho=32: [quadro])
    relatorio = camera_director.comparar_direcao_com_referencias_visuais(
        "pgm", [{"start": 0, "end": 8, "enabled": True}], ["Participante 1"],
        [
            {"label": "Participante 1", "path": "a", "duration": 8, "offset_seconds": 0, "fps": 30},
            {"label": "Participante 2", "path": "b", "duration": 8, "offset_seconds": 0, "fps": 25},
        ],
        "Câmera geral", {"status": "ok", "cuts_seconds": []}, 8, 30,
    )
    assert relatorio["shots"][0]["camera"] is None
    assert relatorio["shots"][0]["unknown_reason"]
    assert relatorio["combined_direction"] == ["Participante 1"]


def test_api_nativa_indisponivel_nao_pede_frames_nem_muda_motor(monkeypatch):
    def nao_extrair(*_args, **_kwargs):
        raise AssertionError("não deveria iniciar extração de frames")

    monkeypatch.setattr(camera_director, "extrair_frames_cinza", nao_extrair)
    audio = ["Participante 1"]
    relatorio = camera_director.comparar_direcao_com_referencias_visuais(
        "pgm", [{"start": 0, "end": 4, "enabled": True}], audio, [],
        "Câmera geral", {"status": "unavailable", "reason": "API não disponível"}, 4,
    )
    assert relatorio["status"] == "unavailable"
    assert relatorio["audio_direction"] == audio
    assert relatorio["combined_direction"] == audio


def test_extracao_ffmpeg_usa_amostras_esparsas_em_lotes(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg não instalado")
    video = tmp_path / "sample.mp4"
    subprocess.run([
        ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        "testsrc2=size=96x64:rate=10:duration=2", "-an", "-c:v", "mpeg4", str(video),
    ], capture_output=True, check=True, timeout=20)
    quadros = extrair_frames_cinza(str(video), [0.2, 1.2])
    assert len(quadros) == 2
    assert all(len(quadro) == 32 * 32 for quadro in quadros)
    assert quadros[0] != quadros[1]
