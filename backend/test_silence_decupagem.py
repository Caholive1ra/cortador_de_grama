"""Fixtures sintéticas locais para os limites e evidências da decupagem."""
import math
import struct
import wave

import pytest

from logic_engine import auditar_decupagem, classificar_segmentos, resolver_configuracao_decupagem, _nivel_acustico
from xml_generator import seconds_to_frames

RATE = 16000


def _audio(path, duration, gap_start, gap_end, gap_level=0.0):
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(RATE)
        values = []
        for i in range(int(duration * RATE)):
            t = i / RATE
            # Duas palavras sintéticas, com energia suficiente para estabelecer fala.
            active = t < .45 or t > gap_end + .05
            amp = .12 if active else gap_level * ((.2 + .8 * abs(math.sin(2 * math.pi * 3 * t))) if gap_level > .0015 else 1)
            values.append(int(amp * math.sin(2 * math.pi * 220 * t) * 32767))
        out.writeframes(struct.pack("<" + "h" * len(values), *values))


def _classificar_gap(path, gap, preset="equilibrada", level=0.0):
    inicio, fim = .5, .5 + gap
    _audio(path, fim + .5, inicio, fim, level)
    result = classificar_segmentos([
        {"start": 0, "end": inicio, "text": "palavra anterior"},
        {"start": fim, "end": fim + .5, "text": "palavra seguinte"},
    ], duracao_total=fim + .5, revisao_semantica=False, audio_path=str(path),
       silence_config={"preset": preset})
    return result


def _audio_com_gap_db(path, dbfs):
    amplitude = round((10 ** (dbfs / 20)) * 32768)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(RATE)
        samples = []
        for i in range(2 * RATE):
            t = i / RATE
            if .5 <= t < 1.5:
                samples.append(amplitude)
            else:
                samples.append(int(.12 * math.sin(2 * math.pi * 220 * t) * 32767))
        out.writeframes(struct.pack("<" + "h" * len(samples), *samples))


@pytest.mark.parametrize("gap,preset,removed", [
    (.4, "equilibrada", False), (.4, "intensiva", True),
    (.6, "equilibrada", True), (1, "suave", True), (1, "equilibrada", True),
    (2, "suave", True), (5, "equilibrada", True), (10, "equilibrada", True),
])
def test_limiares_de_silencio(tmp_path, gap, preset, removed):
    result = _classificar_gap(tmp_path / "gap.wav", gap, preset)
    cuts = [s for s in result if s.get("reason") == "silencio"]
    assert bool(cuts) is removed
    if cuts:
        conf = resolver_configuracao_decupagem(preset)
        assert cuts[0]["start"] >= .5 + conf["protect_after_ms"] / 1000
        assert cuts[0]["end"] <= .5 + gap - conf["protect_before_ms"] / 1000


def test_ruido_ambiente_estavel_nao_e_confundido_com_voz(tmp_path):
    result = _classificar_gap(tmp_path / "noise.wav", 5, level=.001)
    assert any(s.get("reason") == "silencio" and not s["enabled"] for s in result)


@pytest.mark.parametrize("dbfs,esperado", [(-36.1, "silencio"), (-36.0, "silencio"), (-35.9, "atividade_sem_fala_revisar")])
def test_limiar_explicito_menos_36_dbfs(tmp_path, monkeypatch, dbfs, esperado):
    path = tmp_path / f"limiar_{str(dbfs).replace('.', '_')}.wav"
    _audio_com_gap_db(path, dbfs)
    monkeypatch.setattr("logic_engine._perfil_voz_local", lambda _path: [])
    assert _nivel_acustico(str(path), .5, 1.5) == esperado


def test_fala_baixa_e_respiracao_nao_reconhecida_sao_preservadas_para_revisao(tmp_path, monkeypatch):
    # A modulated sine is not evidence of human speech. Supply voice evidence
    # explicitly; the manual acoustic threshold must not be replaced by variance.
    monkeypatch.setattr("logic_engine._perfil_voz_local", lambda _path: [.9] * 1000)
    result = _classificar_gap(tmp_path / "quiet_voice.wav", 5, level=.002)
    assert not any(s.get("reason") == "silencio" for s in result)
    assert any(s.get("reason") == "atividade_sem_fala_revisar" and s.get("review") for s in result)


def test_intervalo_longo_recebe_marcador_de_revisao_de_contexto(tmp_path):
    result = _classificar_gap(tmp_path / "demo.wav", 5)
    cut = next(s for s in result if s.get("reason") == "silencio")
    assert cut["review"] is True
    assert cut["review_reason"] == "silencio_longo_confirmar_contexto"


def test_transcricao_vazia_nao_apaga_toda_a_aula():
    result = classificar_segmentos([], duracao_total=10, revisao_semantica=False)
    assert result == [{"start": 0.0, "end": 10.0, "text": "[TRANSCRIÇÃO VAZIA: REVISAR]", "track": "V2", "enabled": True, "reason": "transcricao_vazia_revisar", "review": True, "review_reason": "transcricao_vazia_revisar"}]


def test_pausa_interna_do_segmento_whisper_e_separada_por_timestamps_de_palavras(tmp_path):
    path = tmp_path / "internal_gap.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(RATE)
        samples = []
        for i in range(2 * RATE):
            t = i / RATE
            active = t < .2 or 1.2 <= t < 1.5
            samples.append(int((.12 if active else 0) * math.sin(2 * math.pi * 220 * t) * 32767))
        out.writeframes(struct.pack("<" + "h" * len(samples), *samples))
    result = classificar_segmentos([{
        "start": 0, "end": 1.5, "text": "Primeira palavra segunda palavra",
        "words": [
            {"start": 0, "end": .2, "word": "Primeira"},
            {"start": 1.2, "end": 1.5, "word": "segunda"},
        ],
    }], duracao_total=2, revisao_semantica=False, audio_path=str(path))
    cut = next(s for s in result if s.get("reason") == "silencio")
    assert (cut["start"], cut["end"]) == pytest.approx((.38, 1.08))


def test_presets_personalizacao_e_frames_racionais():
    assert resolver_configuracao_decupagem("suave")["silence_min_ms"] == 1000
    custom = resolver_configuracao_decupagem("equilibrada", {"silence_min_ms": 900})
    assert custom["silence_min_ms"] == 900
    assert seconds_to_frames(1001 / 30000, 30000 / 1001) == 1


def test_auditoria_reconcilia_plano_e_xml_e_identifica_residual():
    config = resolver_configuracao_decupagem("equilibrada")
    segments = [
        {"start": 0, "end": .3, "enabled": True, "reason": "fala_util"},
        {"start": .3, "end": 1.7, "enabled": False, "reason": "silencio"},
        {"start": 1.7, "end": 2.0, "enabled": True, "reason": "pausa_protegida"},
        {"start": 2, "end": 5, "enabled": True, "reason": "atividade_sem_fala_revisar"},
    ]
    audit = auditar_decupagem(segments, 5, config, 1.4)
    assert audit["removed_seconds"] == 1.4
    assert audit["plan_xml_divergence_seconds"] == 0
    assert audit["residual_silences"] == 1
    assert audit["preservation_reasons"] == {"atividade_sem_fala_revisar": 1}
    assert audit["residual_intervals_in_result_sequence"][0]["sequence_start"] == .6
    assert audit["audit_basis"] == "xml_estimated; audio_render_not_available"
