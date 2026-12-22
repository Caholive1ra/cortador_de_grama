"""Nivelamento independente de WAV de diálogo; não altera a decupagem."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import subprocess
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

from media_utils import FFMPEG_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)
ALGORITHM_VERSION = 1
PRESETS = {
    "graduacao": {"lufs_stereo": -16.0, "lufs_mono": -19.0, "true_peak": -1.5, "lra": 7.0},
    "mba": {"lufs_stereo": -16.0, "lufs_mono": -19.0, "true_peak": -1.5, "lra": 7.0},
    "videocast": {"lufs_stereo": -16.0, "lufs_mono": -19.0, "true_peak": -1.5, "lra": 7.0},
}


class AudioLevelingCancelled(Exception):
    pass


def _run(command: list[str], cancelled=None) -> subprocess.CompletedProcess[str]:
    """Permite cancelar um FFmpeg em curso, sem shell e sem logs de mídia."""
    started = time.monotonic()
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        while True:
            try:
                stdout, stderr = process.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                if cancelled and cancelled():
                    raise AudioLevelingCancelled("Nivelamento cancelado.")
                if time.monotonic() - started > FFMPEG_TIMEOUT_SECONDS:
                    raise TimeoutError("FFmpeg excedeu o tempo limite.")
        if process.returncode:
            raise RuntimeError(f"{Path(command[0]).name} falhou ({process.returncode}): {stderr[-600:]}")
        logger.info("Audio leveling subprocess | ferramenta=%s | duration_seconds=%.3f",
                    Path(command[0]).name, time.monotonic() - started)
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()


def _probe(source: Path, cancelled=None) -> dict:
    result = _run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                   "stream=channels,sample_rate,channel_layout:format=duration", "-of", "json", str(source)], cancelled)
    data = json.loads(result.stdout)
    if not data.get("streams"):
        raise ValueError("Mídia sem faixa de áudio.")
    stream = data["streams"][0]
    channels, rate = int(stream["channels"]), int(stream["sample_rate"])
    if not 1 <= channels <= 8 or rate < 8000:
        raise ValueError("Canais ou taxa de amostragem não suportados.")
    return {"channels": channels, "sample_rate": rate,
            "channel_layout": stream.get("channel_layout"), "duration": float(data["format"]["duration"])}


def _measure(path: Path, *, rate: int | None = None, channels: int | None = None,
             raw: bool = False, cancelled=None) -> dict:
    opts = ["-f", "f32le", "-ar", str(rate), "-ac", str(channels)] if raw else []
    result = _run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "info", *opts, "-i", str(path),
                   "-af", "ebur128=peak=true,astats=metadata=0:reset=0", "-f", "null", "-"], cancelled)
    stderr = result.stderr
    def value(pattern: str) -> float | None:
        matches = re.findall(pattern, stderr)
        if not matches:
            return None
        number = float(matches[-1])
        return number if math.isfinite(number) else None
    summary = stderr.rsplit("Summary:", 1)[-1]
    momentary = [float(x) for x in re.findall(r"\bM:\s*(-?\d+(?:\.\d+)?)\b", stderr)]
    short_term = [float(x) for x in re.findall(r"\bS:\s*(-?\d+(?:\.\d+)?)\b", stderr)]
    return {
        "integrated_lufs": value_from(summary, r"Integrated loudness:.*?\bI:\s*(-?[\d.]+)\s*LUFS"),
        "true_peak_dbtp": value_from(summary, r"True peak:.*?\bPeak:\s*(-?[\d.]+)\s*dBFS"),
        "lra_lu": value_from(summary, r"Loudness range:.*?\bLRA:\s*([\d.]+)\s*LU"),
        "rms_dbfs": value(r"RMS level dB:\s*(-?[\d.]+)"),
        "momentary_range_lufs": _spread(momentary),
        "short_term_range_lufs": _spread(short_term),
    }


def value_from(text: str, pattern: str) -> float | None:
    match = re.search(pattern, text, re.S)
    if not match:
        return None
    number = float(match.group(1))
    return number if math.isfinite(number) else None


def _spread(values: list[float]) -> float | None:
    valid = [v for v in values if v > -70 and math.isfinite(v)]
    if len(valid) < 2:
        return None
    return round(float(np.percentile(valid, 90) - np.percentile(valid, 10)), 2)


def _speech_map(raw: Path, samples: int, rate: int, channels: int, cancelled=None) -> tuple[np.ndarray, np.ndarray]:
    """Mapa de voz a 16 kHz; nunca altera amostras do áudio original."""
    from faster_whisper.vad import get_vad_model

    aux = raw.with_suffix(".vad.f32")
    _run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "f32le", "-ar", str(rate),
          "-ac", str(channels), "-i", str(raw), "-ac", "1", "-ar", "16000",
          "-f", "f32le", str(aux)], cancelled)
    model = get_vad_model()
    data = np.memmap(aux, dtype="<f4", mode="r")
    probability = []
    # Blocos limitam RAM mesmo em aulas longas; 512 amostras = 32 ms.
    try:
        for start in range(0, len(data), 16000 * 60):
            if cancelled and cancelled():
                raise AudioLevelingCancelled("Nivelamento cancelado.")
            chunk = np.array(data[start:start + 16000 * 60], dtype=np.float32, copy=True)
            if len(chunk) == 0:
                continue
            pad = (-len(chunk)) % 512
            if pad:
                chunk = np.pad(chunk, (0, pad))
            probability.extend(np.asarray(model(chunk), dtype=np.float32).reshape(-1).tolist())
    finally:
        data._mmap.close()
    aux.unlink(missing_ok=True)
    probs = np.asarray(probability, dtype=np.float32)
    # Uma envoltória de 200 ms protege ataques e finais de palavras.
    expanded = np.maximum.reduce([np.pad(probs, (i, 0), constant_values=0)[:len(probs)]
                                  for i in range(7)] +
                                 [np.pad(probs, (0, i), constant_values=0)[i:i + len(probs)]
                                  for i in range(1, 7)]) if len(probs) else probs
    centers = (np.arange(len(expanded), dtype=np.float64) + 0.5) * 512 / 16000
    return centers, expanded


def _gain_curve(raw: Path, samples: int, rate: int, channels: int,
                times: np.ndarray, probs: np.ndarray, cancelled=None) -> tuple[np.ndarray, np.ndarray, dict]:
    data = np.memmap(raw, dtype="<f4", mode="r", shape=(samples, channels))
    window = max(1, rate // 2)
    rms = []
    peaks = []
    speech = []
    try:
        for start in range(0, samples, window):
            if cancelled and cancelled():
                raise AudioLevelingCancelled("Nivelamento cancelado.")
            part = np.asarray(data[start:start + window], dtype=np.float64)
            rms.append(float(np.sqrt(np.mean(part * part))))
            peaks.append(float(np.max(np.abs(part))))
            a, b = start / rate, min(samples, start + window) / rate
            selected = probs[(times >= a) & (times < b)]
            speech.append(float(np.max(selected)) if len(selected) else 0.0)
    finally:
        data._mmap.close()
    levels = np.asarray(rms)
    peaks_array = np.asarray(peaks)
    voice = np.asarray(speech)
    speech_levels = levels[(voice >= 0.6) & (levels > 1e-5)]
    noise_levels = levels[voice < 0.2]
    noise_floor = float(np.percentile(noise_levels, 75)) if len(noise_levels) else 0.0
    reference = float(np.median(speech_levels)) if len(speech_levels) >= 2 else None
    gains_db = np.zeros(len(levels), dtype=np.float64)
    if reference is not None:
        for index, (level, peak, confidence) in enumerate(zip(levels, peaks_array, voice)):
            if confidence < 0.6 or level <= max(noise_floor * 1.5, 1e-5):
                continue
            desired = 20 * math.log10(reference / level)
            # Conservador em voz+ruído e picos: máximo +6 dB, mínimo -6 dB.
            ceiling = 20 * math.log10(0.85 / peak) if peak > 0 else 6.0
            gains_db[index] = max(-6.0, min(6.0, ceiling, desired))
    # Janela temporal de 1,5 s; interpolação por amostra no render.
    kernel = np.array([1., 2., 3., 2., 1.]) / 9
    smoothed = np.convolve(np.pad(gains_db, (2, 2), mode="edge"), kernel, mode="valid")
    # O alisamento não pode espalhar ganho positivo para janelas sem voz.
    smoothed[voice < 0.6] = 0.0
    diagnostics = {"speech_reference_rms_dbfs": round(20 * math.log10(reference), 2) if reference else None,
                   "noise_floor_rms_dbfs": round(20 * math.log10(noise_floor), 2) if noise_floor else None,
                   "speech_windows": int(np.sum(voice >= 0.6)), "gain_max_db": round(float(np.max(smoothed)), 2),
                   "gain_min_db": round(float(np.min(smoothed)), 2)}
    return (np.arange(len(smoothed)) + 0.5) * window / rate, smoothed, diagnostics


def _apply_curve(raw: Path, target: Path, samples: int, rate: int, channels: int,
                 times: np.ndarray, gain_db: np.ndarray, cancelled=None) -> None:
    source = np.memmap(raw, dtype="<f4", mode="r", shape=(samples, channels))
    try:
        with target.open("wb") as output:
            for start in range(0, samples, rate * 10):
                if cancelled and cancelled():
                    raise AudioLevelingCancelled("Nivelamento cancelado.")
                end = min(samples, start + rate * 10)
                seconds = np.arange(start, end, dtype=np.float64) / rate
                db = np.interp(seconds, times, gain_db, left=0.0, right=0.0)
                gain = np.power(10.0, db / 20.0).astype(np.float32)
                output.write((np.asarray(source[start:end]) * gain[:, None]).astype("<f4").tobytes())
    finally:
        source._mmap.close()


def _speech_rms_spread(raw: Path, samples: int, rate: int, channels: int,
                       times: np.ndarray, probs: np.ndarray) -> float | None:
    data = np.memmap(raw, dtype="<f4", mode="r", shape=(samples, channels))
    values = []
    window = max(1, rate // 2)
    for start in range(0, samples, window):
        selected = probs[(times >= start / rate) & (times < min(samples, start + window) / rate)]
        if len(selected) and np.max(selected) >= 0.6:
            part = np.asarray(data[start:start + window], dtype=np.float64)
            rms = float(np.sqrt(np.mean(part * part)))
            if rms > 1e-5:
                values.append(20 * math.log10(rms))
    del data
    return _spread(values)


def _loudnorm_first(raw: Path, rate: int, channels: int, target: float, tp: float, lra: float, cancelled=None) -> dict:
    result = _run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "info", "-f", "f32le", "-ar", str(rate),
                   "-ac", str(channels), "-i", str(raw), "-af",
                   f"loudnorm=I={target}:TP={tp}:LRA={lra}:print_format=json", "-f", "null", "-"], cancelled)
    matches = re.findall(r"\{\s*\"input_i\".*?\}", result.stderr, re.S)
    if not matches:
        raise RuntimeError("Primeira passagem loudnorm não produziu medições.")
    return json.loads(matches[-1])


def _render(raw: Path, output: Path, rate: int, channels: int, samples: int,
            target: float, tp: float, lra: float, first: dict, cancelled=None) -> None:
    params = (f"I={target}:TP={tp}:LRA={lra}:measured_I={first['input_i']}:"
              f"measured_TP={first['input_tp']}:measured_LRA={first['input_lra']}:"
              f"measured_thresh={first['input_thresh']}:offset={first['target_offset']}:linear=true")
    _run(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-v", "error", "-f", "f32le",
          "-ar", str(rate), "-ac", str(channels), "-i", str(raw), "-af",
          f"loudnorm={params},aresample={rate},atrim=end_sample={samples}",
          "-ar", str(rate), "-c:a", "pcm_s24le", str(output)], cancelled)


def _wav_frames(path: Path) -> tuple[int, int, int]:
    with wave.open(str(path), "rb") as wav:
        if wav.getsampwidth() != 3:
            raise ValueError("WAV publicado não é PCM de 24 bits.")
        if path.stat().st_size < wav.getnframes() * wav.getnchannels() * 3 + 44:
            raise ValueError("WAV incompleto.")
        return wav.getnframes(), wav.getframerate(), wav.getnchannels()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as audio:
        for chunk in iter(lambda: audio.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _count_clipped_wav(path: Path) -> int:
    count = 0
    with wave.open(str(path), "rb") as wav:
        while block := wav.readframes(65536):
            packed = np.frombuffer(block, dtype=np.uint8).reshape(-1, 3)
            magnitude = (packed[:, 2].astype(np.int32) << 16) | (packed[:, 1].astype(np.int32) << 8) | packed[:, 0]
            signed = np.where(magnitude & 0x800000, magnitude - 0x1000000, magnitude)
            count += int(np.count_nonzero(np.abs(signed) >= 0x7FFFF0))
    return count


def process_audio(source_path: str, mode: str = "adaptive", preset: str = "graduacao",
                  start: float | None = None, end: float | None = None,
                  custom: dict | None = None, report_progress=None, is_cancelled=None) -> dict:
    started = time.monotonic()
    if mode not in {"analyze", "normalize", "adaptive"}:
        raise ValueError("Modo de áudio inválido.")
    if preset not in (*PRESETS, "custom"):
        raise ValueError("Preset de áudio inválido.")
    source = Path(source_path).expanduser().resolve(strict=True)
    if not source.is_file():
        raise ValueError("Selecione um arquivo de áudio ou mídia válido.")
    stages: dict[str, float] = {}
    stage_start = time.monotonic()
    info = _probe(source, is_cancelled)
    stages["probe"] = round(time.monotonic() - stage_start, 3)
    duration = info["duration"]
    if start is not None and (not math.isfinite(start) or start < 0):
        raise ValueError("Início inválido.")
    if end is not None and (not math.isfinite(end) or end <= (start or 0) or end > duration + 0.1):
        raise ValueError("Fim inválido.")
    if preset == "custom":
        config = custom or {}
        target = float(config.get("lufs", -19 if info["channels"] == 1 else -16))
        tp = float(config.get("true_peak", -1.5))
        lra = float(config.get("lra", 7))
    else:
        config = PRESETS[preset]
        target = config["lufs_mono"] if info["channels"] == 1 else config["lufs_stereo"]
        tp, lra = config["true_peak"], config["lra"]
    if not (-30 <= target <= -10 and -6 <= tp <= -0.5 and 3 <= lra <= 20):
        raise ValueError("Alvos de loudness fora da faixa segura.")
    stat = source.stat()
    signature = {"version": ALGORITHM_VERSION, "source": str(source), "size": stat.st_size,
                 "mtime_ns": stat.st_mtime_ns, "start": start, "end": end, "channels": info["channels"],
                 "sample_rate": info["sample_rate"], "mode": mode, "preset": preset,
                 "target": target, "true_peak": tp, "lra": lra, "vad": "faster-whisper-silero-v6"}
    key = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()[:24]
    output = source.parent / f"{source.stem[:48]}_nivelado_{key}.wav"
    metadata = source.parent / f"{source.stem[:48]}_nivelado_{key}.json"
    stage_start = time.monotonic()
    if mode != "analyze" and output.is_file() and metadata.is_file():
        try:
            saved = json.loads(metadata.read_text(encoding="utf-8"))
            frames, rate, channels = _wav_frames(output)
            if (saved.get("signature") == signature and frames == saved["samples"]
                    and rate == info["sample_rate"] and channels == info["channels"]
                    and saved.get("sha256") == _sha256(output)):
                logger.info("Audio leveling cache hit | key=%s", key)
                return {**saved["result"], "cache_hit": True, "processing_seconds": round(time.monotonic() - started, 3),
                        "performance_durations": {**stages, "cache_lookup": round(time.monotonic() - stage_start, 3)}}
        except (OSError, EOFError, ValueError, KeyError, json.JSONDecodeError, wave.Error):
            pass
    logger.info("Audio leveling cache miss | key=%s | mode=%s", key, mode)
    if report_progress:
        report_progress("Extraindo áudio para nivelamento", 10)
    with tempfile.TemporaryDirectory(prefix="fiap_audio_", dir=source.parent if mode != "analyze" else None) as temporary:
        temp = Path(temporary)
        raw = temp / "source.f32"
        stage_start = time.monotonic()
        select = []
        if start is not None or end is not None:
            first_sample = round((start or 0) * info["sample_rate"])
            last_sample = round(end * info["sample_rate"]) if end is not None else None
            trim = f"atrim=start_sample={first_sample}"
            if last_sample is not None:
                trim += f":end_sample={last_sample}"
            select = ["-af", f"aresample={info['sample_rate']},{trim},asetpts=PTS-STARTPTS"]
        _run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(source), "-map", "0:a:0",
              *select, "-ar", str(info["sample_rate"]), "-ac", str(info["channels"]),
              "-f", "f32le", str(raw)], is_cancelled)
        stages["extract"] = round(time.monotonic() - stage_start, 3)
        samples = raw.stat().st_size // (4 * info["channels"])
        if samples == 0 or raw.stat().st_size != samples * 4 * info["channels"]:
            raise ValueError("Áudio extraído vazio ou incompleto.")
        stage_start = time.monotonic()
        before = _measure(raw, rate=info["sample_rate"], channels=info["channels"], raw=True, cancelled=is_cancelled)
        stages["measure_before"] = round(time.monotonic() - stage_start, 3)
        source_samples = np.memmap(raw, dtype="<f4", mode="r", shape=(samples, info["channels"]))
        before["clipped_samples"] = int(np.sum(np.abs(source_samples) >= 0.999))
        del source_samples
        before["duration_seconds"] = samples / info["sample_rate"]
        stage_start = time.monotonic()
        times, probs = _speech_map(raw, samples, info["sample_rate"], info["channels"], is_cancelled)
        stages["vad"] = round(time.monotonic() - stage_start, 3)
        before["speech_rms_spread_db"] = _speech_rms_spread(raw, samples, info["sample_rate"],
                                                             info["channels"], times, probs)
        if mode == "analyze":
            return {"mode": mode, "preset": preset, "before": before, "after": None,
                    "output_path": None, "cache_hit": False, "sample_delta": None,
                    "processing_seconds": round(time.monotonic() - started, 3), "performance_durations": stages}
        if report_progress:
            report_progress("Medindo e corrigindo intensidade", 35)
        adaptive_info = None
        effective = raw
        if mode == "adaptive":
            stage_start = time.monotonic()
            centers, gain, adaptive_info = _gain_curve(raw, samples, info["sample_rate"], info["channels"],
                                                       times, probs, is_cancelled)
            effective = temp / "adapted.f32"
            _apply_curve(raw, effective, samples, info["sample_rate"], info["channels"], centers, gain, is_cancelled)
            stages["adaptive_gain"] = round(time.monotonic() - stage_start, 3)
        if report_progress:
            report_progress("Gerando WAV PCM 24 bits", 70)
        candidate = temp / "candidate.wav"
        stage_start = time.monotonic()
        first = _loudnorm_first(effective, info["sample_rate"], info["channels"], target, tp, lra, is_cancelled)
        stages["loudnorm_first"] = round(time.monotonic() - stage_start, 3)
        stage_start = time.monotonic()
        if not math.isfinite(float(first["input_i"])):
            # Silêncio integral não possui LUFS alvo; não inventar ganho.
            _run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "f32le", "-ar", str(info["sample_rate"]),
                  "-ac", str(info["channels"]), "-i", str(effective), "-c:a", "pcm_s24le", str(candidate)], is_cancelled)
        else:
            _render(effective, candidate, info["sample_rate"], info["channels"], samples, target, tp, lra, first, is_cancelled)
        stages["render"] = round(time.monotonic() - stage_start, 3)
        frames, rate, channels = _wav_frames(candidate)
        if (frames, rate, channels) != (samples, info["sample_rate"], info["channels"]):
            raise ValueError("Duração, taxa ou canais do WAV tratado divergem da origem extraída.")
        if report_progress:
            report_progress("Validando WAV tratado", 90)
        stage_start = time.monotonic()
        after = _measure(candidate, cancelled=is_cancelled)
        after["duration_seconds"] = frames / rate
        after["clipped_samples"] = _count_clipped_wav(candidate)
        after_raw = temp / "after.f32"
        _run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(candidate), "-f", "f32le",
              "-ar", str(rate), "-ac", str(channels), str(after_raw)], is_cancelled)
        after["speech_rms_spread_db"] = _speech_rms_spread(after_raw, frames, rate, channels, times, probs)
        stages["verify"] = round(time.monotonic() - stage_start, 3)
        if after["true_peak_dbtp"] is None and math.isfinite(float(first["input_i"])):
            raise ValueError("Não foi possível verificar o true peak do WAV tratado.")
        if math.isfinite(float(first["input_i"])) and after["integrated_lufs"] is None:
            raise ValueError("Não foi possível verificar o loudness do WAV tratado.")
        if after["true_peak_dbtp"] is not None and after["true_peak_dbtp"] > tp + 0.15:
            raise ValueError("True peak do WAV tratado excede o teto configurado.")
        if is_cancelled and is_cancelled():
            raise AudioLevelingCancelled("Nivelamento cancelado.")
        result = {"mode": mode, "preset": preset, "before": before, "after": after,
                  "output_path": str(output), "sample_delta": frames - samples,
                  "source_start_seconds": start or 0.0, "source_end_seconds": end,
                  "sample_rate": rate, "channels": channels, "samples": samples,
                  "adaptive": adaptive_info, "automatic_timeline_application": False,
                  "performance_durations": stages,
                  "warning": "Clipping preexistente não é restaurado; importação/posicionamento no Premiere são manuais."}
        # Metadados primeiro no diretório temporário; WAV publicado por troca atômica.
        temporary_meta = temp / "candidate.json"
        temporary_meta.write_text(json.dumps({"signature": signature, "samples": samples,
                                             "sha256": _sha256(candidate), "result": result},
                                             ensure_ascii=False), encoding="utf-8")
        os.replace(candidate, output)
        os.replace(temporary_meta, metadata)
        logger.info("Audio leveling concluido | mode=%s | duration_seconds=%.3f | samples=%s | cache_hit=false",
                    mode, time.monotonic() - started, samples)
        return {**result, "cache_hit": False, "processing_seconds": round(time.monotonic() - started, 3)}
