"""Experimental, local-only visual evidence for Motion briefing (not integrated)."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from fractions import Fraction
import hashlib
import json
import logging
from pathlib import Path
import subprocess
import threading
from time import perf_counter

from media_utils import extrair_frames_cinza
from motion_timeline import FrameRate, MotionTimeline, seconds_to_frames

logger = logging.getLogger(__name__)
VISUAL_EVIDENCE_SCHEMA_VERSION = 1
_CACHE: OrderedDict[str, dict] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_LIMIT = 8


@dataclass(frozen=True)
class VisualEvidenceConfig:
    sample_interval_seconds: Fraction = Fraction(2, 1)
    max_samples: int = 600
    refinement_samples_per_candidate: int = 1
    frame_size: int = 32
    candidate_mean_difference: float = 0.22
    candidate_changed_fraction: float = 0.30
    pixel_change_threshold: int = 28
    version: int = 1

    def __post_init__(self):
        if self.sample_interval_seconds <= 0 or self.max_samples < 2 or self.frame_size < 8:
            raise ValueError("Invalid visual evidence sampling configuration.")

    def to_dict(self):
        return {
            "sample_interval_seconds": _fraction_dict(self.sample_interval_seconds),
            "max_samples": self.max_samples,
            "refinement_samples_per_candidate": self.refinement_samples_per_candidate,
            "frame_size": self.frame_size,
            "candidate_mean_difference": self.candidate_mean_difference,
            "candidate_changed_fraction": self.candidate_changed_fraction,
            "pixel_change_threshold": self.pixel_change_threshold,
            "version": self.version,
        }


def analyze_motion_visual_evidence(
    mp4_path: str | Path,
    timeline: MotionTimeline,
    *,
    expected_mp4_provenance: dict | None = None,
    validated_sequence_export: bool = False,
    config: VisualEvidenceConfig | None = None,
    cache: OrderedDict | None = None,
) -> dict:
    """Return candidates/review evidence only; never changes the briefing output.

    `validated_sequence_export` is an explicit caller attestation that this
    specific MP4 is a render of this timeline. Duration/FPS checks alone are
    deliberately not treated as proof of that relationship.
    """
    config = config or VisualEvidenceConfig()
    path = Path(mp4_path).resolve()
    provenance = _mp4_provenance(path)
    if expected_mp4_provenance is not None and not _same_provenance(provenance, expected_mp4_provenance):
        return _incompatible_result(provenance, "MP4 provenance differs from the expected media.")

    metadata = _probe(path)
    temporal_binding = _check_temporal_binding(metadata, timeline, validated_sequence_export)
    cache_key = _cache_key(provenance, timeline, config, metadata, temporal_binding)
    evidence_cache = cache if cache is not None else _CACHE
    with _CACHE_LOCK:
        cached = evidence_cache.get(cache_key)
        if cached is not None:
            evidence_cache.move_to_end(cache_key)
            result = json.loads(json.dumps(cached))
            result["cache"] = "hit"
            result["temporal_binding"] = temporal_binding
            _set_mapping_status(result, temporal_binding["status"])
            return result

    points = _sample_points(timeline, config, metadata["duration"])
    start = perf_counter()
    # Existing extractor is intentionally reused. Requested times remain exact
    # in the evidence; its internal FFmpeg seek/cache is quantized to 1 ms.
    frames = extrair_frames_cinza(str(path), [float(point) for point in points], tamanho=config.frame_size)
    if len(frames) != len(points):
        raise RuntimeError("Frame extractor returned an incomplete sample set.")
    comparisons = [_compare(frames[i - 1], frames[i], config.pixel_change_threshold)
                   for i in range(1, len(frames))]
    candidate_intervals = [i for i, metrics in enumerate(comparisons)
                           if metrics["mean_absolute_difference"] >= config.candidate_mean_difference
                           and metrics["changed_pixel_fraction"] >= config.candidate_changed_fraction]

    # One adaptive midpoint per candidate interval; still bounded by max_samples.
    refinements = []
    room = max(0, config.max_samples - len(points))
    for index in candidate_intervals[:min(room, config.refinement_samples_per_candidate * len(candidate_intervals))]:
        refinements.append((points[index] + points[index + 1]) / 2)
    if refinements:
        extra_frames = extrair_frames_cinza(str(path), [float(point) for point in refinements], tamanho=config.frame_size)
        if len(extra_frames) != len(refinements):
            raise RuntimeError("Adaptive frame extraction returned an incomplete sample set.")
        points.extend(refinements)
        frames.extend(extra_frames)
        order = sorted(range(len(points)), key=lambda i: points[i])
        points = [points[i] for i in order]
        frames = [frames[i] for i in order]
        comparisons = [_compare(frames[i - 1], frames[i], config.pixel_change_threshold)
                       for i in range(1, len(frames))]

    groups, transitions = _group_and_transitions(points, comparisons, config)
    mapping_status = temporal_binding["status"]
    if mapping_status != "confirmed":
        for transition in transitions:
            transition["state"] = "review_required"
    frame_records = []
    for index, point in enumerate(points):
        sequence_frame = seconds_to_frames(point, timeline.sequence_rate)
        mapped = mapping_status == "confirmed" and sequence_frame.denominator == 1
        frame_records.append({
            "requested_timestamp_seconds": _fraction_dict(point),
            "sequence_frame": int(sequence_frame) if mapped else None,
            "sequence_frame_candidate": _fraction_dict(sequence_frame),
            "time_reference": "sequence_render_elapsed_from_zero",
            "group_id": groups[index],
            "extraction": {
                "method": "project_media_utils_extrair_frames_cinza_ffmpeg_seek",
                "requested_time_exact": True,
                "decoded_pts_verified": False,
                "seek_resolution_seconds": {"numerator": 1, "denominator": 1000},
                "frame_size": config.frame_size,
            },
            "state": "candidate" if mapped else "review_required",
            "indicators_from_previous": comparisons[index - 1] if index else None,
        })

    result = {
        "schema_version": VISUAL_EVIDENCE_SCHEMA_VERSION,
        "mode": "experimental_local_visual_evidence",
        "mp4_provenance": provenance,
        "timeline_xml_provenance": timeline.xml_provenance,
        "timeline_gaps": [gap.to_dict() for gap in timeline.gaps],
        "timeline_clips": [clip.to_dict() for clip in timeline.clips],
        "temporal_binding": temporal_binding,
        "config": config.to_dict(),
        "frames": frame_records,
        "visual_groups": _group_summary(groups, frames),
        "change_candidates": transitions,
        "limitations": [
            "Visual differences are candidates, not proof of slide changes.",
            "No OCR, semantic interpretation, or slide numbering is performed.",
            "The existing extractor does not report decoded frame PTS; its seek is millisecond-quantized.",
            "Adaptive refinement samples one midpoint only and may miss brief changes between anchors.",
        ],
        "cache": "miss",
        "metrics": {"samples": len(points), "ffmpeg_extract_seconds": round(perf_counter() - start, 3)},
    }
    # Publish only after all requested extraction and analysis succeeded.
    with _CACHE_LOCK:
        evidence_cache[cache_key] = json.loads(json.dumps(result))
        evidence_cache.move_to_end(cache_key)
        while len(evidence_cache) > _CACHE_LIMIT:
            evidence_cache.popitem(last=False)
    return result


def clear_motion_visual_evidence_cache(cache: OrderedDict | None = None) -> None:
    with _CACHE_LOCK:
        (cache if cache is not None else _CACHE).clear()


def _sample_points(timeline: MotionTimeline, config: VisualEvidenceConfig,
                   media_duration: Fraction | None = None) -> list[Fraction]:
    duration = Fraction(timeline.sequence_duration_frames, 1) / timeline.sequence_rate.ticks_per_second
    if duration <= 0:
        return []
    # The reused extractor opens a 250 ms read window per seek. Keep each seek
    # inside the decodable media range instead of sampling the container tail.
    safe_end = min(duration, media_duration) - Fraction(1, 4) if media_duration is not None else duration - Fraction(1, 4)
    safe_end = max(Fraction(0), safe_end)
    requested = {Fraction(0), safe_end}
    interval = config.sample_interval_seconds
    point = interval
    while point < duration and len(requested) < config.max_samples:
        requested.add(point)
        point += interval
    # Include mapped clip starts, ends (one frame inside), and gap edges as anchors.
    for clip in timeline.clips:
        requested.add(Fraction(clip.sequence_start_frame, 1) / timeline.sequence_rate.ticks_per_second)
        requested.add(Fraction(max(clip.sequence_start_frame, clip.sequence_end_frame - 1), 1)
                      / timeline.sequence_rate.ticks_per_second)
    for gap in timeline.gaps:
        requested.add(Fraction(gap.sequence_start_frame, 1) / timeline.sequence_rate.ticks_per_second)
        if gap.sequence_end_frame > gap.sequence_start_frame:
            requested.add(Fraction(gap.sequence_end_frame - 1, 1) / timeline.sequence_rate.ticks_per_second)
    valid = sorted(p for p in requested if 0 <= p <= safe_end and p < duration)
    if len(valid) <= config.max_samples:
        return valid
    # Keep endpoints and spread the remaining quota over the complete duration.
    indices = {0, len(valid) - 1}
    for slot in range(1, config.max_samples - 1):
        indices.add(round(slot * (len(valid) - 1) / (config.max_samples - 1)))
    return [valid[index] for index in sorted(indices)][:config.max_samples]


def _compare(left: bytes, right: bytes, pixel_threshold: int) -> dict:
    if len(left) != len(right) or not left:
        raise ValueError("Visual frame feature dimensions do not match.")
    diffs = [abs(a - b) for a, b in zip(left, right)]
    return {
        "mean_absolute_difference": sum(diffs) / (255 * len(diffs)),
        "changed_pixel_fraction": sum(value >= pixel_threshold for value in diffs) / len(diffs),
    }


def _group_and_transitions(points: list[Fraction], comparisons: list[dict], config: VisualEvidenceConfig):
    groups = [0] if points else []
    transitions = []
    for index, metrics in enumerate(comparisons):
        candidate = (metrics["mean_absolute_difference"] >= config.candidate_mean_difference
                     and metrics["changed_pixel_fraction"] >= config.candidate_changed_fraction)
        groups.append(groups[-1] + int(candidate))
        if candidate:
            transitions.append({
                "from_seconds": _fraction_dict(points[index]),
                "to_seconds": _fraction_dict(points[index + 1]),
                "candidate_time_seconds": _fraction_dict((points[index] + points[index + 1]) / 2),
                "indicators": metrics,
                "state": "candidate",
                "interpretation": "possible_visual_change_not_confirmed_slide_change",
            })
    return groups, transitions


def _group_summary(groups: list[int], frames: list[bytes]) -> list[dict]:
    summaries = []
    for group_id in sorted(set(groups)):
        indices = [index for index, value in enumerate(groups) if value == group_id]
        summaries.append({"group_id": group_id, "sample_count": len(indices),
                          "first_sample_index": indices[0], "last_sample_index": indices[-1],
                          "feature_method": "32x32_grayscale_mean_absolute_difference"})
    return summaries


def _probe(path: Path) -> dict:
    command = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=width,height,avg_frame_rate,r_frame_rate,time_base,start_time,start_pts,duration,duration_ts,nb_frames:format=duration,start_time",
               "-of", "json", str(path)]
    start = perf_counter()
    try:
        run = subprocess.run(command, capture_output=True, text=True, check=True, timeout=30)
    except (FileNotFoundError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        logger.warning("Motion visual ffprobe failed | duration_seconds=%.3f", perf_counter() - start)
        raise RuntimeError("Não foi possível validar os metadados do MP4 para evidência visual.") from exc
    logger.info("Motion visual subprocess concluído | tool=ffprobe | duration_seconds=%.3f", perf_counter() - start)
    data = json.loads(run.stdout)
    if not data.get("streams"):
        raise ValueError("MP4 não contém faixa de vídeo compatível.")
    stream = data["streams"][0]
    fps_text = stream.get("avg_frame_rate")
    fps = Fraction(fps_text) if fps_text and fps_text != "0/0" else None
    frames = int(stream["nb_frames"]) if str(stream.get("nb_frames", "")).isdigit() else None
    stream_duration = (Fraction(stream["duration"]) if stream.get("duration") not in (None, "N/A")
                       else Fraction(frames, 1) / fps if frames and fps else None)
    container_duration = (Fraction(data.get("format", {}).get("duration"))
                          if data.get("format", {}).get("duration") not in (None, "N/A") else None)
    duration = stream_duration or container_duration
    return {"duration": duration,
            "stream_duration": stream_duration,
            "duration_source": "video_stream" if stream_duration is not None else "container_fallback",
            "container_duration": container_duration,
            "frame_count": frames,
            "stream_start_pts": int(stream["start_pts"]) if str(stream.get("start_pts", "")).lstrip("-").isdigit() else None,
            "stream_duration_ts": int(stream["duration_ts"]) if str(stream.get("duration_ts", "")).lstrip("-").isdigit() else None,
            "fps": fps, "width": stream.get("width"), "height": stream.get("height"),
            "time_base": stream.get("time_base"),
            "start_time": Fraction(stream["start_time"]) if stream.get("start_time") not in (None, "N/A") else None,
            "container_start_time": Fraction(data.get("format", {}).get("start_time", "0"))
            if data.get("format", {}).get("start_time") not in (None, "N/A") else None}


def _check_temporal_binding(metadata: dict, timeline: MotionTimeline, asserted: bool) -> dict:
    expected_duration = Fraction(timeline.sequence_duration_frames, 1) / timeline.sequence_rate.ticks_per_second
    expected_fps = timeline.sequence_rate.ticks_per_second
    duration = metadata.get("stream_duration") or metadata.get("duration")
    fps = metadata.get("fps")
    fps_valid = fps is not None and fps > 0
    # ffprobe reports rational stream cadence while NLE XML may describe a
    # nominal timebase. Compare elapsed duration with a one-frame bound from
    # either clock; do not reject a valid cadence conversion by string equality.
    tolerance = max(Fraction(1, 1) / expected_fps, Fraction(1, 1) / fps) if fps_valid else Fraction(1, 1) / expected_fps
    duration_delta = abs(duration - expected_duration) if duration is not None else None
    duration_matches = duration_delta is not None and duration_delta <= tolerance
    offset_value = metadata.get("start_time")
    if offset_value is None:
        offset_value = metadata.get("container_start_time", Fraction(0))
    offset = (Fraction(str(offset_value)) if not isinstance(offset_value, Fraction) else offset_value)
    offset_matches = abs(offset) <= tolerance
    confirmed = bool(asserted and duration_matches and fps_valid and offset_matches)
    reasons = []
    if not asserted:
        reasons.append("No explicit verified binding states that this MP4 is a render of this XML sequence.")
    if not duration_matches:
        source_label = "faixa de vídeo" if metadata.get("stream_duration") is not None else "container (fallback; duração de vídeo indisponível)"
        reasons.append(f"Duração da sequência: {float(expected_duration):.6f}s; duração do {source_label}: {float(duration):.6f}s; diferença: {float(duration_delta):.6f}s; tolerância: {float(tolerance):.6f}s (um frame do relógio mais lento).")
    if not fps_valid:
        reasons.append(f"FPS do XML: {expected_fps}; FPS médio do MP4: indisponível ou inválido ({fps}).")
    elif fps != expected_fps:
        difference = abs(fps - expected_fps)
        reasons.append(f"FPS do XML: {expected_fps} ({float(expected_fps):.6f}); FPS médio do MP4: {fps} ({float(fps):.6f}); diferença: {difference} ({float(difference):.6f}) fps. A conversão é aceita quando a duração e o início permanecem alinhados em segundos.")
    if not offset_matches:
        reasons.append(f"Início da faixa MP4: {offset}s; esperado próximo de 0s; diferença excede {tolerance}s. O deslocamento não foi compensado.")
    if timeline.compatibility != "compatible":
        reasons.extend(f"Mapeamento de mídia-fonte requer revisão, embora o render seja mapeado por tempo de sequência: {reason}"
                       for reason in timeline.review_reasons)
    return {"status": "confirmed" if confirmed else "inconclusive", "duration_matches": duration_matches,
            "duration_delta_seconds": _fraction_dict(duration_delta) if duration_delta is not None else None,
            "duration_tolerance_seconds": _fraction_dict(tolerance), "sequence_duration_seconds": _fraction_dict(expected_duration),
            "mp4_stream_duration_seconds": _fraction_dict(duration) if duration is not None else None,
            "container_duration_seconds": _fraction_dict(metadata.get("container_duration")) if metadata.get("container_duration") is not None else None,
            "stream_start_pts": metadata.get("stream_start_pts"),
            "stream_duration_ts": metadata.get("stream_duration_ts"),
            "stream_time_base": metadata.get("time_base"),
            "sequence_rate": _fraction_dict(expected_fps), "mp4_average_rate": _fraction_dict(fps) if fps is not None else None,
            "mp4_start_time_seconds": _fraction_dict(offset), "fps_matches": fps == expected_fps,
            "sequence_source_map_compatible": timeline.compatibility == "compatible",
            "caller_asserted_sequence_export": bool(asserted), "reasons": reasons}


def _mp4_provenance(path: Path) -> dict:
    stat = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as media:
        first = media.read(65536)
        digest.update(first)
        if stat.st_size > 65536:
            media.seek(max(0, stat.st_size - 65536))
            digest.update(media.read(65536))
    return {"schema_version": 1, "role": "final_mp4_visual_reference",
            "path_id": hashlib.sha256(str(path).casefold().encode("utf-8")).hexdigest(),
            "size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns,
            "fingerprint": {"algorithm": "sha256_first_last_64k", "digest": digest.hexdigest()}}


def _same_provenance(actual: dict, expected: dict) -> bool:
    keys = ("schema_version", "role", "path_id", "size_bytes", "mtime_ns", "fingerprint")
    return all(actual.get(key) == expected.get(key) for key in keys)


def _cache_key(provenance: dict, timeline: MotionTimeline, config: VisualEvidenceConfig, metadata: dict,
               temporal_binding: dict) -> str:
    payload = {"mp4": provenance, "timeline": timeline.xml_provenance,
               "timeline_version": timeline.schema_version, "config": config.to_dict(),
               "temporal_binding": temporal_binding,
               "probe": {"duration": _fraction_dict(metadata["duration"]) if metadata["duration"] else None,
                         "stream_duration": _fraction_dict(metadata["stream_duration"]) if metadata.get("stream_duration") else None,
                         "container_duration": _fraction_dict(metadata["container_duration"]) if metadata.get("container_duration") else None,
                         "start_time": _fraction_dict(metadata["start_time"]) if metadata.get("start_time") is not None else None,
                         "container_start_time": _fraction_dict(metadata["container_start_time"]) if metadata.get("container_start_time") is not None else None,
                         "stream_start_pts": metadata.get("stream_start_pts"),
                         "stream_duration_ts": metadata.get("stream_duration_ts"),
                         "time_base": metadata.get("time_base"),
                         "fps": _fraction_dict(metadata["fps"]) if metadata["fps"] else None,
                         "width": metadata["width"], "height": metadata["height"]}}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _incompatible_result(provenance: dict, reason: str) -> dict:
    return {"schema_version": VISUAL_EVIDENCE_SCHEMA_VERSION, "mode": "experimental_local_visual_evidence",
            "mp4_provenance": provenance, "temporal_binding": {"status": "inconclusive", "reasons": [reason]},
            "frames": [], "visual_groups": [], "change_candidates": [], "cache": "bypass",
            "state": "review_required"}


def _set_mapping_status(result: dict, status: str) -> None:
    for frame in result.get("frames", []):
        if status != "confirmed":
            frame["sequence_frame"] = None
            frame["state"] = "review_required"
    for change in result.get("change_candidates", []):
        if status != "confirmed":
            change["state"] = "review_required"


def _fraction_dict(value: Fraction | int) -> dict:
    item = Fraction(value)
    return {"numerator": item.numerator, "denominator": item.denominator}
