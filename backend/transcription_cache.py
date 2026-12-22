"""Cache local de transcrições para evitar refazer Whisper no mesmo render."""

import hashlib
import json
import logging
import os
from fractions import Fraction
import time
from fractions import Fraction
from pathlib import Path

logger = logging.getLogger(__name__)


CACHE_VERSION = 1
CACHE_DIR = Path(__file__).resolve().parent / "transcription_cache"
CACHE_TTL_SECONDS = int(os.getenv("TRANSCRIPTION_CACHE_TTL_SECONDS", "2592000"))
PROVENANCE_VERSION = 1
TIMESTAMP_ORIGIN_AUDIO_ZERO = "audio_extraction_zero_after_video_start"
_FINGERPRINT_SAMPLE_BYTES = 64 * 1024


def transcript_content_binding(segments: list, provenance: dict) -> str:
    """Integrity binding, not an authentication signature or proof of authorship."""
    def serialize(value):
        if isinstance(value, Fraction):
            return {"numerator": value.numerator, "denominator": value.denominator}
        raise TypeError(f"unsupported transcript binding value: {type(value).__name__}")
    return hashlib.sha256(json.dumps(
        {"segments": segments, "provenance": provenance}, sort_keys=True,
        ensure_ascii=False, separators=(",", ":"), allow_nan=False, default=serialize,
    ).encode("utf-8")).hexdigest()


def _key(media_path: str, metadata: dict) -> str:
    source = Path(media_path)
    stat = source.stat()
    payload = {
        "version": CACHE_VERSION,
        "path": str(source.resolve()),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "duration": round(float(metadata["duration"]), 3),
        "video_start": round(float(metadata.get("video_start", 0)), 3),
        "whisper_model": os.getenv("WHISPER_MODEL", "base"),
        "whisper_device": os.getenv("WHISPER_DEVICE", "auto"),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def get_cached_transcription(
    media_path: str,
    metadata: dict,
    *,
    expected_timestamp_origin: str,
) -> dict | None:
    """Return a transcription only when its stored source/time provenance matches.

    Legacy cache entries remain valid for ``get_or_transcribe`` but are not
    eligible for cross-feature reuse because their timestamp basis was not
    recorded. This lookup never transcribes and never changes cache entries.
    """
    if expected_timestamp_origin != TIMESTAMP_ORIGIN_AUDIO_ZERO:
        return None
    try:
        key = _key(media_path, metadata)
        expected = _source_provenance(media_path, metadata)
        saved = json.loads((CACHE_DIR / f"{key}.json").read_text(encoding="utf-8"))
        if (saved.get("version") != CACHE_VERSION
                or time.time() - float(saved["created_at"]) > CACHE_TTL_SECONDS
                or not isinstance(saved.get("segments"), list)
                or saved.get("provenance") != expected
                or saved.get("content_binding") != transcript_content_binding(saved["segments"], expected)):
            return None
        return {"segments": saved["segments"], "provenance": saved["provenance"], "cache_key": key,
                "content_binding": saved["content_binding"]}
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def _source_provenance(media_path: str, metadata: dict) -> dict:
    source = Path(media_path).resolve()
    stat = source.stat()
    fingerprint = hashlib.sha256()
    with source.open("rb") as media:
        first = media.read(_FINGERPRINT_SAMPLE_BYTES)
        fingerprint.update(first)
        if stat.st_size > _FINGERPRINT_SAMPLE_BYTES:
            media.seek(max(0, stat.st_size - _FINGERPRINT_SAMPLE_BYTES))
            fingerprint.update(media.read(_FINGERPRINT_SAMPLE_BYTES))
    final_stat = source.stat()
    if (stat.st_size, stat.st_mtime_ns) != (final_stat.st_size, final_stat.st_mtime_ns):
        raise ValueError("Media changed while transcription provenance was being read.")

    def rational(value) -> dict | None:
        if value is None:
            return None
        result = Fraction(str(value)).limit_denominator(1_000_000)
        return {"numerator": result.numerator, "denominator": result.denominator}

    normalized_path_id = hashlib.sha256(str(source).casefold().encode("utf-8")).hexdigest()
    return {
        "schema_version": PROVENANCE_VERSION,
        "media_path_id": normalized_path_id,
        "size_bytes": stat.st_size,
        "mtime_ns": final_stat.st_mtime_ns,
        "fingerprint": {"algorithm": "sha256-first-last-64k", "digest": fingerprint.hexdigest()},
        "duration_seconds": rational(metadata.get("duration")),
        "video_start_seconds": rational(metadata.get("video_start", 0)),
        "frame_rate": rational(metadata.get("fps")),
        "timestamp_origin": TIMESTAMP_ORIGIN_AUDIO_ZERO,
        "time_basis": "audio_samples_relative_to_extracted_stream_start",
        "transcription": {
            "model": os.getenv("WHISPER_MODEL", "base"),
            "requested_device": os.getenv("WHISPER_DEVICE", "auto").strip().lower(),
            "language": "pt",
            "vad_filter": True,
            "min_silence_duration_ms": 500,
            "word_timestamps": True,
        },
    }


def get_or_transcribe(media_path: str, metadata: dict, audio_path: str, transcribe) -> tuple[list[dict], bool]:
    """Devolve a transcrição válida ou a gera uma vez e a grava atomicamente."""
    try:
        key = _key(media_path, metadata)
    except OSError:
        # Chamadas de teste e integrações podem fornecer uma fonte virtual;
        # nesse caso a transcrição continua funcionando sem cache.
        logger.info("Cache de transcricao indisponivel | hit=false | motivo=fonte_virtual")
        return transcribe(audio_path), False
    target = CACHE_DIR / f"{key}.json"
    try:
        saved = json.loads(target.read_text(encoding="utf-8"))
        if (saved.get("version") == CACHE_VERSION
                and time.time() - float(saved["created_at"]) <= CACHE_TTL_SECONDS
                and isinstance(saved.get("segments"), list)):
            logger.info("Cache de transcricao | hit=true | key=%s", key[:12])
            return saved["segments"], True
    except (FileNotFoundError, OSError, ValueError, TypeError, json.JSONDecodeError):
        logger.info("Cache de transcricao | hit=false | key=%s", key[:12])

    segments = transcribe(audio_path)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    try:
        provenance = _source_provenance(media_path, metadata)
    except (OSError, ValueError, TypeError, ZeroDivisionError):
        provenance = None
    temporary.write_text(json.dumps({"version": CACHE_VERSION, "created_at": time.time(),
                                     "segments": segments, "provenance": provenance,
                                     "content_binding": transcript_content_binding(segments, provenance)}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(target)
    logger.info("Cache de transcricao gravado | hit=false | key=%s | segmentos=%s", key[:12], len(segments))
    return segments, False
