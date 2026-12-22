import json

from transcription_cache import (
    TIMESTAMP_ORIGIN_AUDIO_ZERO,
    get_cached_transcription,
    get_or_transcribe,
)


def test_reutiliza_transcricao_da_mesma_midia(tmp_path, monkeypatch) -> None:
    media = tmp_path / "aula.mp4"
    media.write_bytes(b"video")
    monkeypatch.setattr("transcription_cache.CACHE_DIR", tmp_path / "cache")
    calls = []

    def transcribe(audio_path):
        calls.append(audio_path)
        return [{"start": 0, "end": 1, "text": "Olá"}]

    metadata = {"duration": 1, "video_start": 0}
    first, hit_first = get_or_transcribe(str(media), metadata, "audio.wav", transcribe)
    second, hit_second = get_or_transcribe(str(media), metadata, "audio.wav", transcribe)

    assert first == second
    assert hit_first is False
    assert hit_second is True
    assert calls == ["audio.wav"]


def test_consulta_segura_exige_proveniencia_e_origem_temporal(monkeypatch, tmp_path):
    media = tmp_path / "aula.mp4"
    media.write_bytes(b"same-media-content")
    monkeypatch.setattr("transcription_cache.CACHE_DIR", tmp_path / "cache")
    metadata = {"duration": 2, "video_start": 0.04, "fps": 30000 / 1001}
    segments = [{"start": 0.0, "end": 1.0, "text": "Fala"}]

    assert get_cached_transcription(
        str(media), metadata, expected_timestamp_origin=TIMESTAMP_ORIGIN_AUDIO_ZERO
    ) is None
    get_or_transcribe(str(media), metadata, "audio.wav", lambda _: segments)

    reusable = get_cached_transcription(
        str(media), metadata, expected_timestamp_origin=TIMESTAMP_ORIGIN_AUDIO_ZERO
    )
    assert reusable is not None
    assert reusable["segments"] == segments
    assert reusable["provenance"]["time_basis"] == "audio_samples_relative_to_extracted_stream_start"
    assert str(media) not in json.dumps(reusable["provenance"])
    assert get_cached_transcription(
        str(media), {**metadata, "fps": 25}, expected_timestamp_origin=TIMESTAMP_ORIGIN_AUDIO_ZERO
    ) is None
    assert get_cached_transcription(str(media), metadata, expected_timestamp_origin="sequence_zero") is None


def test_consulta_segura_rejeita_mudanca_de_fingerprint_sem_alterar_chave_stat(monkeypatch, tmp_path):
    media = tmp_path / "aula.mp4"
    media.write_bytes(b"AAAA")
    monkeypatch.setattr("transcription_cache.CACHE_DIR", tmp_path / "cache")
    metadata = {"duration": 2, "video_start": 0}
    get_or_transcribe(str(media), metadata, "audio.wav", lambda _: [{"start": 0, "end": 1, "text": "Fala"}])
    stat = media.stat()
    media.write_bytes(b"BBBB")
    import os
    os.utime(media, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    assert get_cached_transcription(
        str(media), metadata, expected_timestamp_origin=TIMESTAMP_ORIGIN_AUDIO_ZERO
    ) is None


def test_legacy_cache_continua_atendendo_decupagem_mas_nao_reuso_cruzado(monkeypatch, tmp_path):
    media = tmp_path / "legacy.mp4"
    media.write_bytes(b"legacy")
    monkeypatch.setattr("transcription_cache.CACHE_DIR", tmp_path / "cache")
    metadata = {"duration": 1, "video_start": 0}
    expected = [{"start": 0, "end": 1, "text": "legado"}]
    get_or_transcribe(str(media), metadata, "audio.wav", lambda _: expected)

    from transcription_cache import _key, CACHE_DIR
    cache_file = CACHE_DIR / f"{_key(str(media), metadata)}.json"
    record = json.loads(cache_file.read_text(encoding="utf-8"))
    record.pop("provenance")
    cache_file.write_text(json.dumps(record), encoding="utf-8")

    assert get_cached_transcription(
        str(media), metadata, expected_timestamp_origin=TIMESTAMP_ORIGIN_AUDIO_ZERO
    ) is None
    cached, hit = get_or_transcribe(str(media), metadata, "ignored.wav", lambda _: [])
    assert hit is True
    assert cached == expected
