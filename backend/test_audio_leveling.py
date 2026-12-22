"""Regressões locais, sem IA ou mídias de aula."""

import math
import sys
import time
import wave

import numpy as np
import pytest

import audio_leveling as level


def _wav(path, *, channels=1, rate=16000, duration=2.0, quiet=False):
    count = int(rate * duration)
    time = np.arange(count) / rate
    signal = 0.18 * np.sin(2 * np.pi * 180 * time)
    if quiet:
        signal[:count // 2] *= 0.15
    signal[int(rate * 0.8):int(rate * 0.9)] = 0.0
    if channels > 1:
        signal = np.stack([signal * (1 - index * 0.1) for index in range(channels)], axis=1)
    pcm = np.clip(signal * 32767, -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm.tobytes())
    return count


@pytest.mark.parametrize("channels,rate", [(1, 16000), (2, 48000)])
def test_analise_e_normalizacao_preservam_duracao_e_canais(tmp_path, monkeypatch, channels, rate):
    source = tmp_path / "dialogue.wav"
    count = _wav(source, channels=channels, rate=rate)
    analyzed = level.process_audio(str(source), "analyze")
    assert analyzed["output_path"] is None
    assert analyzed["before"]["rms_dbfs"] is not None
    normalized = level.process_audio(str(source), "normalize")
    output = level.Path(normalized["output_path"])
    assert output.parent == source.parent
    assert output != source
    assert output.with_suffix(".json").is_file()
    assert normalized["sample_delta"] == 0
    assert normalized["channels"] == channels
    assert normalized["sample_rate"] == rate
    assert normalized["samples"] == count
    assert normalized["after"]["integrated_lufs"] is not None
    assert normalized["after"]["true_peak_dbtp"] <= -1.35
    assert level.process_audio(str(source), "normalize")["cache_hit"] is True


def test_wav_tratado_fica_ao_lado_da_midia_selecionada_sem_sobrescreve_la(tmp_path):
    media_dir = tmp_path / "material" / "aula"
    media_dir.mkdir(parents=True)
    source = media_dir / "dialogue.wav"
    _wav(source)
    original = source.read_bytes()
    result = level.process_audio(str(source), "normalize")
    output = level.Path(result["output_path"])
    assert output.parent == media_dir
    assert output.name.startswith("dialogue_nivelado_")
    assert output != source
    assert source.read_bytes() == original
    assert result["cache_hit"] is False
    assert level.process_audio(str(source), "normalize")["cache_hit"] is True


def test_adaptativo_usa_mapa_vad_e_nao_amplifica_janela_sem_voz(tmp_path, monkeypatch):
    source = tmp_path / "alternating.wav"
    _wav(source, quiet=True, duration=4)
    raw = tmp_path / "samples.f32"
    signal = np.concatenate([np.full(16000, 0.02, np.float32), np.full(16000, 0.16, np.float32),
                             np.full(16000, 0.002, np.float32), np.full(16000, 0.16, np.float32)])
    raw.write_bytes(signal.tobytes())
    times = (np.arange(125) + 0.5) * 0.032
    probs = np.where(times < 2, 0.95, np.where(times < 3, 0.0, 0.95)).astype(np.float32)
    centers, gain, diagnostics = level._gain_curve(raw, len(signal), 16000, 1, times, probs)
    assert diagnostics["speech_windows"] > 0
    assert float(np.max(gain)) <= 6.0
    assert abs(float(gain[5])) < 0.01  # silêncio/ruído de fundo protegido no centro
    output = tmp_path / "adapted.f32"
    level._apply_curve(raw, output, len(signal), 16000, 1, centers, gain)
    rendered = np.fromfile(output, dtype="<f4")
    assert np.max(np.abs(rendered[40000:48000] - signal[40000:48000])) < 0.002


def test_intervalo_e_cache_invalido(tmp_path, monkeypatch):
    source = tmp_path / "dialogue.wav"
    _wav(source, duration=3)
    result = level.process_audio(str(source), "normalize", start=1.0, end=2.0)
    assert abs(result["samples"] / result["sample_rate"] - 1) <= 1 / result["sample_rate"]
    output = level.Path(result["output_path"])
    output.write_bytes(b"broken")
    rerun = level.process_audio(str(source), "normalize", start=1.0, end=2.0)
    assert rerun["cache_hit"] is False
    assert level._wav_frames(output)[0] == rerun["samples"]
    with output.open("r+b") as wav:
        wav.seek(100)
        original = wav.read(1)
        wav.seek(100)
        wav.write(bytes([original[0] ^ 1]))
    assert level.process_audio(str(source), "normalize", start=1.0, end=2.0)["cache_hit"] is False


def test_cancelamento_antes_da_extracao_nao_publica_wav(tmp_path, monkeypatch):
    source = tmp_path / "dialogue.wav"
    _wav(source)
    with pytest.raises(level.AudioLevelingCancelled):
        level.process_audio(str(source), "normalize", is_cancelled=lambda: True)
    assert not list(tmp_path.glob("*_nivelado_*.wav"))


def test_parametros_e_midia_invalida(tmp_path):
    source = tmp_path / "dialogue.wav"
    _wav(source)
    with pytest.raises(ValueError):
        level.process_audio(str(source), "adaptive", preset="custom", custom={"lufs": 0})
    with pytest.raises(ValueError):
        level.process_audio(str(source), "normalize", start=2, end=1)


def test_adaptativo_real_sem_voz_detectada_mantem_amostras_e_nao_amplifica_silencio(tmp_path, monkeypatch):
    source = tmp_path / "tone_not_speech.wav"
    _wav(source, quiet=True, duration=3)
    result = level.process_audio(str(source), "adaptive")
    assert result["sample_delta"] == 0
    assert result["adaptive"]["gain_max_db"] <= 6
    assert result["after"]["clipped_samples"] == 0


def test_multiplos_canais_e_gravacao_mais_longa(tmp_path, monkeypatch):
    source = tmp_path / "three_microphones.wav"
    count = _wav(source, channels=3, rate=44100, duration=12)
    result = level.process_audio(str(source), "normalize")
    assert (result["channels"], result["sample_rate"], result["samples"], result["sample_delta"]) == (3, 44100, count, 0)


def test_silencio_integral_nao_recebe_ganho_artificial(tmp_path, monkeypatch):
    source = tmp_path / "silence.wav"
    with wave.open(str(source), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\0\0" * 16000)
    result = level.process_audio(str(source), "adaptive")
    assert result["sample_delta"] == 0
    assert result["adaptive"]["gain_max_db"] == 0
    assert result["after"]["clipped_samples"] == 0


def test_falha_ffmpeg_nao_publica_resultado(tmp_path, monkeypatch):
    source = tmp_path / "dialogue.wav"
    _wav(source)
    real_run = level._run
    def fail_on_render(command, cancelled=None):
        if "pcm_s24le" in command:
            raise RuntimeError("FFmpeg simulado indisponível")
        return real_run(command, cancelled)
    monkeypatch.setattr(level, "_run", fail_on_render)
    with pytest.raises(RuntimeError, match="simulado"):
        level.process_audio(str(source), "normalize")
    assert not list(tmp_path.glob("*_nivelado_*.wav"))


def test_cancelamento_interrompe_subprocesso_em_andamento():
    started = time.monotonic()
    with pytest.raises(level.AudioLevelingCancelled):
        level._run([sys.executable, "-c", "import time; time.sleep(5)"], cancelled=lambda: True)
    assert time.monotonic() - started < 2


def test_comparacao_pico_loudnorm_adaptativo_com_vad_simulado(tmp_path, monkeypatch):
    source = tmp_path / "two_speakers.wav"
    _wav(source, quiet=True, duration=4)
    def speech_everywhere(_raw, samples, rate, _channels, _cancelled=None):
        times = (np.arange(int(math.ceil(samples / rate * 16000 / 512))) + 0.5) * 512 / 16000
        return times, np.full(len(times), 0.95, np.float32)
    monkeypatch.setattr(level, "_speech_map", speech_everywhere)
    normal = level.process_audio(str(source), "normalize")
    adaptive = level.process_audio(str(source), "adaptive")
    peak_wav = tmp_path / "peak_only.wav"
    level._run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(source),
                "-af", "volume=4.72", "-c:a", "pcm_s24le", str(peak_wav)])
    peak_raw = tmp_path / "peak_only.f32"
    level._run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(peak_wav),
                "-f", "f32le", str(peak_raw)])
    times, probs = speech_everywhere(None, 64000, 16000, 1)
    peak_only_spread = level._speech_rms_spread(peak_raw, 64000, 16000, 1, times, probs)
    assert peak_only_spread == pytest.approx(normal["before"]["speech_rms_spread_db"], abs=0.02)
    assert adaptive["after"]["speech_rms_spread_db"] < normal["after"]["speech_rms_spread_db"]
    assert normal["sample_delta"] == adaptive["sample_delta"] == 0
    assert adaptive["adaptive"]["gain_max_db"] <= 6


def test_fila_usa_contrato_existente_sem_alterar_politica(monkeypatch):
    import main
    payload = {"source_path": "dialogue.wav", "mode": "analyze", "preset": "mba"}
    observed = {}
    def fake_process(path, mode, preset, start, end, custom, report, cancelled):
        observed.update(path=path, mode=mode, preset=preset, report=report, cancelled=cancelled)
        return {"mode": mode, "after": None}
    monkeypatch.setattr(level, "process_audio", fake_process)
    main._validar_job("audio_leveling", payload)
    report = lambda *_: None
    cancelled = lambda: False
    assert main._execute_queued_job("audio_leveling", payload, report, cancelled)["mode"] == "analyze"
    assert observed == {"path": "dialogue.wav", "mode": "analyze", "preset": "mba",
                        "report": report, "cancelled": cancelled}


def test_clipping_preexistente_e_transiente_nao_sao_confundidos_com_lufs(tmp_path, monkeypatch):
    source = tmp_path / "clipped.wav"
    pcm = np.zeros(32000, dtype="<i2")
    pcm[100:110] = 32767
    pcm[16000:30000] = (0.1 * np.sin(2 * np.pi * 200 * np.arange(14000) / 16000) * 32767).astype("<i2")
    with wave.open(str(source), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(pcm.tobytes())
    result = level.process_audio(str(source), "analyze")
    assert result["before"]["clipped_samples"] >= 10
    assert result["before"]["integrated_lufs"] != result["before"]["rms_dbfs"]


def test_microfones_separados_nao_sao_misturados(tmp_path, monkeypatch):
    source = tmp_path / "separate_mics.wav"
    samples = 32000
    left = (np.sin(2 * np.pi * 180 * np.arange(samples) / 16000) * 8000).astype("<i2")
    stereo = np.stack([left, np.zeros_like(left)], axis=1)
    with wave.open(str(source), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(stereo.tobytes())
    result = level.process_audio(str(source), "normalize")
    decoded = tmp_path / "decoded.f32"
    level._run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", result["output_path"],
                "-f", "f32le", str(decoded)])
    channels = np.fromfile(decoded, dtype="<f4").reshape(-1, 2)
    assert np.max(np.abs(channels[:, 0])) > 0.1
    assert np.max(np.abs(channels[:, 1])) == 0


def test_mapa_vad_simulado_protege_digitacao_ar_respira_silencio_e_pico(tmp_path):
    rate = 16000
    rng = np.random.default_rng(42)
    # 8 janelas de 0,5 s: fala baixa, alta, ar-condicionado, digitação,
    # respiração, silêncio, ruído impulsivo e fala simultânea com ruído.
    signal = np.zeros(rate * 4, dtype=np.float32)
    t = np.arange(rate // 2) / rate
    signal[0:rate // 2] = 0.02 * np.sin(2 * np.pi * 180 * t)
    signal[rate // 2:rate] = 0.2 * np.sin(2 * np.pi * 180 * t)
    signal[rate:rate * 3 // 2] = rng.normal(0, 0.003, rate // 2)
    signal[rate * 3 // 2] = 0.7
    signal[rate * 2:rate * 5 // 2] = rng.normal(0, 0.004, rate // 2)
    signal[rate * 3] = 0.9
    signal[rate * 7 // 2:rate * 4] = 0.025 * np.sin(2 * np.pi * 180 * t) + rng.normal(0, 0.008, rate // 2)
    raw = tmp_path / "scenarios.f32"
    raw.write_bytes(signal.tobytes())
    times = (np.arange(125) + 0.5) * 512 / rate
    probs = np.where((times < 1) | (times >= 3.5), 0.95, 0.1).astype(np.float32)
    _, gain, info = level._gain_curve(raw, len(signal), rate, 1, times, probs)
    assert np.all(gain[2:7] == 0)
    assert -6 <= info["gain_min_db"] <= info["gain_max_db"] <= 6
    # A janela com fala sobre ruído entra no mapa de voz, mas o piso de ruído
    # pode bloquear ganho; o teste não presume separação de fontes.
    assert info["speech_windows"] == 3


def test_audio_acima_de_um_bloco_vad_preserva_duracao(tmp_path, monkeypatch):
    source = tmp_path / "long_fixture.wav"
    count = _wav(source, rate=16000, duration=61)
    result = level.process_audio(str(source), "analyze")
    assert result["before"]["duration_seconds"] == count / 16000
