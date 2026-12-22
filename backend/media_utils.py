"""Extração de metadados e áudio com FFmpeg/ffprobe."""

import json
import logging
import os
import re
import subprocess
import tempfile
import threading
from time import perf_counter
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

logger = logging.getLogger(__name__)
FFMPEG_TIMEOUT_SECONDS = int(os.getenv("FFMPEG_TIMEOUT_SECONDS", "3600"))
_FRAME_CACHE: dict[tuple, bytes] = {}
_FRAME_CACHE_LOCK = threading.Lock()


def _executar(comando: list[str]) -> subprocess.CompletedProcess[str]:
    """Executa utilitarios de midia com limite e mensagens acionaveis."""
    inicio = perf_counter()
    try:
        resultado = subprocess.run(
            comando, capture_output=True, text=True, check=True,
            timeout=FFMPEG_TIMEOUT_SECONDS,
        )
        logger.info("Media subprocess concluido | ferramenta=%s | duration_seconds=%.3f",
                    comando[0], perf_counter() - inicio)
        return resultado
    except FileNotFoundError as exc:
        logger.warning("Media subprocess falhou | ferramenta=%s | motivo=ausente | duration_seconds=%.3f",
                       comando[0], perf_counter() - inicio)
        raise RuntimeError(f"{comando[0]} nao foi encontrado no PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        logger.warning("Media subprocess falhou | ferramenta=%s | motivo=timeout | duration_seconds=%.3f",
                       comando[0], perf_counter() - inicio)
        raise RuntimeError(
            f"{comando[0]} excedeu o tempo limite de {FFMPEG_TIMEOUT_SECONDS}s."
        ) from exc
    except subprocess.CalledProcessError as exc:
        logger.warning("Media subprocess falhou | ferramenta=%s | motivo=exit_%s | duration_seconds=%.3f",
                       comando[0], exc.returncode, perf_counter() - inicio)
        raise


def extrair_frames_cinza(file_path: str, tempos: list[float], tamanho: int = 32) -> list[bytes]:
    """Extrai amostras pequenas em pontos solicitados, com seek e cache em memória."""
    if not tempos:
        return []
    caminho = Path(file_path).resolve()
    stat = caminho.stat()
    chave_base = (str(caminho), stat.st_size, stat.st_mtime_ns, tamanho)
    resultados: list[bytes | None] = [None] * len(tempos)
    faltantes = []
    with _FRAME_CACHE_LOCK:
        for indice, tempo in enumerate(tempos):
            chave = (*chave_base, round(float(tempo), 3))
            resultados[indice] = _FRAME_CACHE.get(chave)
            if resultados[indice] is None:
                faltantes.append((indice, float(tempo), chave))
    if not faltantes:
        return [quadro for quadro in resultados if quadro is not None]

    quadros_extraidos = []
    for inicio in range(0, len(faltantes), 12):
        lote = faltantes[inicio:inicio + 12]
        comando = ["ffmpeg", "-nostdin", "-v", "error", "-threads", "1"]
        filtros = []
        saidas = []
        for indice_lote, (_indice, tempo, _chave) in enumerate(lote):
            comando.extend(["-ss", f"{max(0.0, tempo):.3f}", "-t", "0.25", "-i", str(caminho)])
            rotulo = f"f{indice_lote}"
            filtros.append(
                f"[{indice_lote}:v:0]trim=end_frame=1,setpts=PTS-STARTPTS,"
                f"scale={tamanho}:{tamanho}:flags=area,format=gray[{rotulo}]"
            )
            saidas.append(f"[{rotulo}]")
        filtros.append(f"{''.join(saidas)}concat=n={len(lote)}:v=1:a=0[out]")
        comando.extend([
            "-filter_complex", ";".join(filtros), "-map", "[out]", "-fps_mode", "passthrough",
            "-frames:v", str(len(lote)), "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
        ])
        inicio_execucao = perf_counter()
        try:
            execucao = subprocess.run(
                comando, capture_output=True, check=True, timeout=min(120, FFMPEG_TIMEOUT_SECONDS),
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            logger.warning(
                "Media subprocess falhou | ferramenta=ffmpeg | motivo=frame_sampling | "
                "duration_seconds=%.3f | samples=%d", perf_counter() - inicio_execucao, len(lote),
            )
            raise RuntimeError("Não foi possível extrair os frames de comparação do PGM/câmeras.") from exc
        logger.info(
            "Media subprocess concluído | ferramenta=ffmpeg | duration_seconds=%.3f | "
            "samples=%d | purpose=scene_visual_compare",
            perf_counter() - inicio_execucao, len(lote),
        )
        tamanho_frame = tamanho * tamanho
        if len(execucao.stdout) != tamanho_frame * len(lote):
            raise RuntimeError("FFmpeg retornou quantidade inesperada de frames para a comparação visual.")
        for (indice, _tempo, chave), posicao in zip(lote, range(len(lote))):
            quadro = execucao.stdout[posicao * tamanho_frame:(posicao + 1) * tamanho_frame]
            resultados[indice] = quadro
            quadros_extraidos.append((chave, quadro))
    with _FRAME_CACHE_LOCK:
        for chave, quadro in quadros_extraidos:
            _FRAME_CACHE[chave] = quadro
        if len(_FRAME_CACHE) > 5000:
            for chave in list(_FRAME_CACHE)[:len(_FRAME_CACHE) - 4000]:
                _FRAME_CACHE.pop(chave, None)
    return [quadro for quadro in resultados if quadro is not None]


def obter_metadados(file_path: str) -> dict:
    """Obtém duração, frame rate e dimensões da primeira faixa de vídeo."""
    caminho = Path(file_path)
    if not caminho.is_file():
        raise FileNotFoundError(f"Arquivo de mídia não encontrado: {file_path}")

    comando = [
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height,avg_frame_rate,duration,start_time:format=duration,start_time",
        "-of", "json", str(caminho),
    ]
    logger.info("Lendo metadados de: %s", file_path)
    resultado = _executar(comando)
    dados = json.loads(resultado.stdout)
    streams = dados.get("streams", [])
    if not streams:
        raise ValueError(f"Nenhuma faixa de vídeo encontrada: {file_path}")
    stream = streams[0]
    numerador, denominador = stream["avg_frame_rate"].split("/", 1)
    fps = float(numerador) / float(denominador)
    # A faixa de audio pode terminar depois do video no mesmo container.
    duracao_video = stream.get("duration")
    duracao = float(
        duracao_video
        if duracao_video not in (None, "N/A", "")
        else dados["format"]["duration"]
    )
    if fps <= 0 or duracao <= 0:
        raise ValueError(f"Metadados inválidos para: {file_path}")
    return {
        "path": str(caminho.resolve()),
        "duration": duracao,
        "fps": fps,
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "video_start": float(stream.get("start_time", 0) or 0),
    }


def obter_metadados_audio(file_path: str) -> dict:
    """Obtém a duração de uma fonte de áudio externa."""
    caminho = Path(file_path)
    if not caminho.is_file():
        raise FileNotFoundError(f"Arquivo de mídia não encontrado: {file_path}")
    comando = [
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=duration,start_time:format=duration,start_time",
        "-of", "json", str(caminho),
    ]
    logger.info("Lendo metadados de áudio: %s", file_path)
    resultado = _executar(comando)
    dados = json.loads(resultado.stdout)
    streams = dados.get("streams", [])
    if not streams:
        raise ValueError(f"Nenhuma faixa de áudio encontrada: {file_path}")
    stream = streams[0]
    duracao = float(
        stream.get("duration")
        if stream.get("duration") not in (None, "N/A", "")
        else dados["format"]["duration"]
    )
    if duracao <= 0:
        raise ValueError(f"Metadados de áudio inválidos para: {file_path}")
    return {
        "path": str(caminho.resolve()),
        "duration": duracao,
        "audio_start": float(stream.get("start_time", 0) or 0),
        "kind": "audio",
    }


@contextmanager
def extrair_audio_temporario(file_path: str, video_start: float = 0.0) -> Iterator[str]:
    """Extrai WAV mono/16 kHz e remove o arquivo ao final do processamento."""
    descritor, audio_path = tempfile.mkstemp(prefix="decupagem_", suffix=".wav")
    os.close(descritor)
    try:
        comando = [
            "ffmpeg", "-nostdin", "-y", "-v", "error", "-copyts", "-i", file_path,
            "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
            "-af", f"asetpts=PTS-({video_start:.9f})/TB,aresample=16000:first_pts=0",
            "-c:a", "pcm_s16le", audio_path,
        ]
        logger.info("Extraindo audio temporario: %s", file_path)
        inicio = perf_counter()
        try:
            _executar(comando)
        except subprocess.CalledProcessError as exc:
            logger.error("FFmpeg: %s", exc.stderr)
            raise ValueError(
                f"Nao foi possivel extrair o audio de {Path(file_path).name}. "
                "Verifique se o arquivo possui uma faixa de audio valida; "
                "fontes opcionais sem audio devem ser puladas."
            ) from exc
        logger.info("Extracao de audio concluida | ferramenta=ffmpeg | duration_seconds=%.3f",
                    perf_counter() - inicio)
        yield audio_path
    finally:
        try:
            os.unlink(audio_path)
        except FileNotFoundError:
            pass


@contextmanager
def extrair_audio_silencio(file_path: str, origin_start: float = 0.0):
    """PCM16/16 kHz for metering, preserving channels and unity gain."""
    fd, path = tempfile.mkstemp(prefix="silence_channels_", suffix=".wav")
    os.close(fd)
    try:
        _executar([
            "ffmpeg", "-nostdin", "-y", "-v", "error", "-copyts", "-i", file_path,
            "-map", "0:a:0", "-vn", "-ar", "16000",
            "-af", f"asetpts=PTS-({origin_start:.9f})/TB,aresample=16000:first_pts=0",
            "-c:a", "pcm_s16le", path,
        ])
        yield path
    finally:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


def aparar_silencios_das_bordas(audio_path: str, trechos: list[dict]) -> list[dict]:
    """Remove no máximo 200 ms de silêncio real em cada ponta de um take.

    Os limites vindos do Whisper são usados como guarda para que a detecção de
    silêncio nunca avance sobre a primeira ou a última palavra reconhecida.
    """
    resultado = []
    for trecho in trechos:
        inicio, fim = float(trecho["start"]), float(trecho["end"])
        duracao = fim - inicio
        comando = [
            "ffmpeg", "-nostdin", "-hide_banner", "-ss", f"{inicio:.3f}", "-t", f"{duracao:.3f}",
            "-i", audio_path, "-af", "silencedetect=noise=-38dB:d=0.10", "-f", "null", "-",
        ]
        try:
            execucao = subprocess.run(comando, capture_output=True, text=True, check=False, timeout=30)
            if execucao.returncode != 0:
                raise ValueError("Não foi possível conferir o áudio do take.")
            texto = execucao.stderr
            inicios_silencio = [float(valor) for valor in re.findall(r"silence_start: ([0-9.]+)", texto)]
            fins_silencio = [float(valor) for valor in re.findall(r"silence_end: ([0-9.]+)", texto)]
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise ValueError("Conferência de áudio indisponível; abertura não gerada.") from exc
        copia = dict(trecho)
        if inicios_silencio and inicios_silencio[0] <= 0.03 and fins_silencio:
            proposto = inicio + fins_silencio[0] - 0.10
            seguro = float(trecho.get("safe_start", proposto))
            copia["start"] = max(inicio, min(proposto, seguro, inicio + 0.20))
        fim_silencio = next((marca for marca in reversed(inicios_silencio) if marca >= duracao - 0.5), None)
        if fim_silencio is not None and (not fins_silencio or fins_silencio[-1] >= duracao - .01):
            proposto = inicio + fim_silencio + 0.10
            seguro = float(trecho.get("safe_end", proposto))
            copia["end"] = min(fim, max(proposto, seguro, fim - 0.20))
        if float(copia["end"]) - float(copia["start"]) >= 3:
            copia["duration"] = round(float(copia["end"]) - float(copia["start"]), 2)
        else:
            copia = dict(trecho)
        resultado.append(copia)
    return resultado
