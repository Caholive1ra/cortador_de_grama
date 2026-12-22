"""Exact, conservative temporal maps for Final Cut Pro XML sequences.

This module is additive: the existing Motion briefing parser and its output
contract are intentionally unchanged. Unsupported structures are reported in
the map instead of being guessed.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urlparse

from motion_briefing import MAX_XML_BYTES, _xml_sem_doctype_simples
from transcription_cache import TIMESTAMP_ORIGIN_AUDIO_ZERO


TEMPORAL_SCHEMA_VERSION = 1


class MotionTimelineError(ValueError):
    """The sequence timeline cannot be parsed into a trustworthy frame map."""


@dataclass(frozen=True)
class FrameRate:
    """Frame/tick rate, retaining the XML nominal timebase and exact rate."""

    nominal_timebase: int
    ntsc: bool
    exact_rate: Fraction | None = None

    @property
    def ticks_per_second(self) -> Fraction:
        if self.exact_rate is not None:
            return self.exact_rate
        return Fraction(self.nominal_timebase * 1000, 1001) if self.ntsc else Fraction(self.nominal_timebase, 1)

    @property
    def nominal_fps(self) -> int:
        return self.nominal_timebase

    def to_dict(self) -> dict:
        rate = self.ticks_per_second
        result = {
            "nominal_timebase": self.nominal_timebase,
            "ntsc": self.ntsc,
            "ticks_per_second": {"numerator": rate.numerator, "denominator": rate.denominator},
        }
        if self.exact_rate is not None:
            result["rate_source"] = "measured_media_rate"
        return result


@dataclass(frozen=True)
class ClipTimeMap:
    track_index: int
    clip_id: str | None
    media_id: str | None
    media_path: str | None = field(repr=False)
    media_identity: str | None
    sequence_start_frame: int
    sequence_end_frame: int
    media_in_frame: int | None
    media_out_frame: int | None
    media_rate: FrameRate | None
    source_mapping_supported: bool
    review_reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "track_index": self.track_index,
            "clip_id": self.clip_id,
            "media_id": self.media_id,
            "media_identity": self.media_identity,
            "sequence_start_frame": self.sequence_start_frame,
            "sequence_end_frame": self.sequence_end_frame,
            "media_in_frame": self.media_in_frame,
            "media_out_frame": self.media_out_frame,
            "media_rate": self.media_rate.to_dict() if self.media_rate else None,
            "source_mapping_supported": self.source_mapping_supported,
            "review_reasons": list(self.review_reasons),
        }


@dataclass(frozen=True)
class TimelineGap:
    track_index: int
    sequence_start_frame: int
    sequence_end_frame: int

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class MotionTimeline:
    schema_version: int
    xml_provenance: dict
    sequence_rate: FrameRate
    sequence_duration_frames: int
    clips: tuple[ClipTimeMap, ...]
    gaps: tuple[TimelineGap, ...]
    timecode_convention: str
    compatibility: str
    review_reasons: tuple[str, ...]
    timecode_start_frame: int = 0

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "xml_provenance": self.xml_provenance,
            "sequence_rate": self.sequence_rate.to_dict(),
            "sequence_duration_frames": self.sequence_duration_frames,
            "clips": [clip.to_dict() for clip in self.clips],
            "gaps": [gap.to_dict() for gap in self.gaps],
            "timecode_convention": self.timecode_convention,
            "timecode_start_frame": self.timecode_start_frame,
            "compatibility": self.compatibility,
            "review_reasons": list(self.review_reasons),
        }


def frame_to_seconds(frame: int | Fraction, rate: FrameRate) -> Fraction:
    """Convert frame/tick coordinates to exact rational seconds."""
    return Fraction(frame, 1) / rate.ticks_per_second if isinstance(frame, int) else frame / rate.ticks_per_second


def seconds_to_frames(seconds: Fraction | int | str, rate: FrameRate) -> Fraction:
    """Convert seconds to an exact (possibly fractional) frame coordinate."""
    return Fraction(seconds) * rate.ticks_per_second


def frame_to_timecode(frame: int, rate: FrameRate, *, drop_frame: bool = False) -> str:
    """Format an elapsed frame count as SMPTE NDF or 29.97 DF labels."""
    if frame < 0:
        raise ValueError("Frame index must be non-negative.")
    if drop_frame:
        _require_2997_df(rate)
        ten_minute_blocks, remainder = divmod(frame, 17982)
        dropped = 18 * ten_minute_blocks + 2 * max(0, (remainder - 2) // 1798)
        labeled_frame = frame + dropped
        hours, remainder = divmod(labeled_frame, 30 * 3600)
        minutes, remainder = divmod(remainder, 30 * 60)
        seconds, frames = divmod(remainder, 30)
        return f"{hours:02}:{minutes:02}:{seconds:02};{frames:02}"
    fps = rate.nominal_fps
    hours, rem = divmod(frame, fps * 3600)
    minutes, rem = divmod(rem, fps * 60)
    seconds, frames = divmod(rem, fps)
    return f"{hours:02}:{minutes:02}:{seconds:02}:{frames:02}"


def timecode_to_frame(value: str, rate: FrameRate, *, drop_frame: bool = False) -> int:
    """Parse a SMPTE label to elapsed frames; DF omits labels, not video frames."""
    separator = ";" if drop_frame else ":"
    parts = re.fullmatch(r"(\d+):(\d{2}):(\d{2})[:;](\d{2})", value.strip())
    if not parts:
        raise ValueError("Invalid SMPTE timecode.")
    hours, minutes, seconds, frames = map(int, parts.groups())
    if minutes >= 60 or seconds >= 60:
        raise ValueError("SMPTE minute/second field is out of range.")
    if drop_frame:
        _require_2997_df(rate)
        if seconds == 0 and minutes % 10 and frames < 2:
            raise ValueError("This SMPTE drop-frame label is skipped.")
        nominal = 30
        total_minutes = hours * 60 + minutes
        nominal_frames = ((hours * 3600 + minutes * 60 + seconds) * nominal + frames)
        elapsed = nominal_frames - 2 * (total_minutes - total_minutes // 10)
    else:
        nominal = rate.nominal_fps
        elapsed = ((hours * 3600 + minutes * 60 + seconds) * nominal + frames)
    if frames >= nominal:
        raise ValueError("SMPTE frame field is out of range.")
    # Reject a separator that contradicts the caller's convention.
    if (separator == ";") != (";" in value.strip()):
        raise ValueError("SMPTE separator does not match the selected convention.")
    return elapsed


def _require_2997_df(rate: FrameRate) -> None:
    if rate.nominal_fps != 30 or rate.ticks_per_second != Fraction(30000, 1001):
        raise MotionTimelineError("SMPTE drop-frame labels are supported only at 30000/1001 fps.")


def sequence_frame_to_media_frame(clip: ClipTimeMap, sequence_frame: int | Fraction,
                                  sequence_rate: FrameRate) -> Fraction:
    """Map a sequence position to a source-frame coordinate without rounding."""
    if not clip.source_mapping_supported or clip.media_rate is None or clip.media_in_frame is None:
        raise MotionTimelineError("Source-time mapping is incompatible; review this clip.")
    point = Fraction(sequence_frame)
    start, end = Fraction(clip.sequence_start_frame), Fraction(clip.sequence_end_frame)
    if point < start or point > end:
        raise ValueError("Sequence frame is outside this clip.")
    return Fraction(clip.media_in_frame) + (point - start) * clip.media_rate.ticks_per_second / sequence_rate.ticks_per_second


def transcript_seconds_to_sequence_frame(
    clip: ClipTimeMap,
    transcript_seconds: Fraction | int | str,
    sequence_rate: FrameRate,
    *,
    timestamp_origin: str,
    media_video_start_seconds: Fraction | int | str = 0,
) -> Fraction:
    """Map cached Whisper time (extracted-audio zero) into sequence frames.

    This is permitted only for the known cache timestamp origin and a clip
    whose source mapping was proven. No float rounding occurs in the mapping.
    """
    if timestamp_origin != TIMESTAMP_ORIGIN_AUDIO_ZERO:
        raise MotionTimelineError("Transcript timestamp origin is incompatible; review alignment.")
    if not clip.source_mapping_supported or clip.media_rate is None or clip.media_in_frame is None:
        raise MotionTimelineError("Transcript source cannot be mapped through this clip; review alignment.")
    media_seconds = Fraction(transcript_seconds) + Fraction(media_video_start_seconds)
    media_frame = media_seconds * clip.media_rate.ticks_per_second
    media_out = Fraction(clip.media_out_frame) if clip.media_out_frame is not None else None
    if media_frame < clip.media_in_frame or media_out is None or media_frame > media_out:
        raise ValueError("Transcript time is outside the source interval of this clip.")
    return Fraction(clip.sequence_start_frame) + (
        (media_frame - clip.media_in_frame) * sequence_rate.ticks_per_second
        / clip.media_rate.ticks_per_second
    )


def parse_motion_timeline(xml_path: str | Path) -> MotionTimeline:
    path = Path(xml_path)
    initial_stat = path.stat()
    size = initial_stat.st_size
    if size > MAX_XML_BYTES:
        raise MotionTimelineError(f"XML exceeds {MAX_XML_BYTES} bytes.")
    xml_bytes = path.read_bytes()
    final_stat = path.stat()
    if (initial_stat.st_size, initial_stat.st_mtime_ns) != (final_stat.st_size, final_stat.st_mtime_ns):
        raise MotionTimelineError("XML changed while being read; retry with a stable sequence export.")
    try:
        root = ET.fromstring(_xml_sem_doctype_simples(xml_bytes))
    except ET.ParseError as exc:
        raise MotionTimelineError("Invalid or incomplete FCP XML.") from exc
    if root.tag != "xmeml":
        raise MotionTimelineError("Expected an xmeml document.")
    sequence = root.find("./sequence")
    if sequence is None:
        raise MotionTimelineError("XML has no top-level sequence.")
    sequence_rate = _rate(sequence.find("rate"), "sequence")
    reasons: list[str] = []
    timecode_display = sequence.findtext("timecode/displayformat", "NDF").strip().upper()
    tc_frame = sequence.findtext("timecode/frame")
    tc_string = sequence.findtext("timecode/string")
    timecode_start = int(tc_frame) if tc_frame is not None else 0
    if tc_frame is None and tc_string and timecode_display in {"DF", "NDF"}:
        timecode_start = timecode_to_frame(tc_string, sequence_rate, drop_frame=timecode_display == "DF")
    if timecode_display not in {"DF", "NDF"}:
        reasons.append("Unknown timecode display convention; review timecode labels.")
    if timecode_display == "DF" and sequence_rate.ticks_per_second != Fraction(30000, 1001):
        reasons.append("DF timecode is only supported at 30000/1001 fps.")
    if sequence.findall("./media/video//transitionitem"):
        reasons.append("Transitions are not yet included in clip/source mapping.")
    duration_text = sequence.findtext("duration")
    if duration_text is None:
        raise MotionTimelineError("Sequence duration is missing.")
    duration = _integer(duration_text, "sequence duration")
    if duration < 0:
        raise MotionTimelineError("Sequence duration cannot be negative.")

    files: dict[str, ET.Element] = {}
    for file_node in sequence.findall(".//file"):
        file_id = file_node.get("id")
        if file_id and (file_id not in files or _file_has_definition(file_node)):
            if file_id not in files or _file_has_definition(file_node):
                files[file_id] = file_node

    clips: list[ClipTimeMap] = []
    gaps: list[TimelineGap] = []
    video = sequence.find("./media/video")
    if video is None:
        raise MotionTimelineError("Sequence has no video tracks.")
    tracks = video.findall("./track")
    if not tracks:
        raise MotionTimelineError("Sequence has no video tracks.")
    for track_index, track in enumerate(tracks, 1):
        active: list[ClipTimeMap] = []
        for item in track.findall("./clipitem"):
            if item.findtext("enabled", "TRUE").strip().upper() == "FALSE":
                continue
            clip, clip_reasons = _parse_clip(item, files, track_index, sequence_rate)
            clips.append(clip)
            reasons.extend(clip_reasons)
            if clip.sequence_start_frame >= duration or clip.sequence_end_frame > duration:
                reasons.append(f"Clip {clip.clip_id or '(no id)'} extends beyond declared sequence duration.")
            if clip.sequence_end_frame > clip.sequence_start_frame:
                active.append(clip)
        ordered = sorted(active, key=lambda clip: (clip.sequence_start_frame, clip.sequence_end_frame))
        cursor = 0
        previous_end = 0
        for clip in ordered:
            if clip.sequence_start_frame < previous_end:
                reasons.append(f"Overlapping clips on video track {track_index} are ambiguous.")
            if clip.sequence_start_frame > cursor:
                gaps.append(TimelineGap(track_index, cursor, clip.sequence_start_frame))
            cursor = max(cursor, clip.sequence_end_frame)
            previous_end = max(previous_end, clip.sequence_end_frame)
        if cursor < duration:
            gaps.append(TimelineGap(track_index, cursor, duration))

    nested = sequence.findall(".//clipitem/sequence")
    if nested:
        reasons.append("Nested sequences are not supported.")
    for item in sequence.findall(".//clipitem"):
        if _has_speed_effect(item):
            reasons.append(f"Clip {item.get('id') or '(no id)'} has a speed/time-remap effect.")

    if not clips:
        reasons.append("No active video clips were found in the sequence.")
    unique_reasons = tuple(dict.fromkeys(reasons))
    compatibility = "compatible" if not unique_reasons and all(c.source_mapping_supported for c in clips) else "review"
    convention = "drop_frame" if timecode_display == "DF" and sequence_rate.ticks_per_second == Fraction(30000, 1001) else (
        "drop_frame_unsupported" if timecode_display == "DF" else (
        "non_drop_frame_assumed" if timecode_display == "NDF" else "unknown"
    ))
    xml_provenance = {
        "schema_version": 1,
        "role": "sequence_xml",
        "path_id": _path_identity(str(path.resolve())),
        "size_bytes": size,
        "mtime_ns": final_stat.st_mtime_ns,
        "fingerprint": {"algorithm": "sha256_full", "digest": hashlib.sha256(xml_bytes).hexdigest()},
        "timestamp_origin": "sequence_frame_ticks",
    }
    return MotionTimeline(
        TEMPORAL_SCHEMA_VERSION, xml_provenance, sequence_rate, duration, tuple(clips), tuple(gaps),
        convention, compatibility, unique_reasons, timecode_start,
    )


def _parse_clip(item: ET.Element, files: dict[str, ET.Element], track_index: int,
                sequence_rate: FrameRate) -> tuple[ClipTimeMap, list[str]]:
    reasons: list[str] = []
    start = _integer(item.findtext("start"), "clip start")
    end = _integer(item.findtext("end"), "clip end")
    if start < 0 or end <= start:
        raise MotionTimelineError(f"Invalid timeline bounds for clip {item.get('id') or '(no id)'}.")
    clip_rate = _rate_optional(item.find("rate"))
    if clip_rate and clip_rate != sequence_rate:
        reasons.append("Clip rate differs from sequence rate; timeline interpretation requires review.")
    file_node = item.find("file")
    media_id = file_node.get("id") if file_node is not None else None
    definition = files.get(media_id or "")
    if definition is None and file_node is not None and _file_has_definition(file_node):
        definition = file_node
    if definition is None:
        reasons.append("Clip media reference has no file definition.")
    source_path = _file_path(definition) if definition is not None else None
    if definition is not None and source_path is None:
        reasons.append("Media path URL is missing; source identity cannot be verified.")
    media_rate = _rate_optional(definition.find("rate")) if definition is not None else None
    if media_rate is None:
        reasons.append("Media frame rate is missing; source-time mapping is unavailable.")
    in_text, out_text = item.findtext("in"), item.findtext("out")
    media_in = _integer(in_text, "clip media in") if in_text is not None else None
    media_out = _integer(out_text, "clip media out") if out_text is not None else None
    if media_in is None or media_out is None or media_out <= media_in:
        reasons.append("Clip media in/out is missing or invalid.")
    if clip_rate is None:
        reasons.append("Clip frame rate is missing; sequence/source mapping needs review.")
    if item.find("sequence") is not None:
        reasons.append("Nested sequence clip is not supported.")
    if _has_speed_effect(item):
        reasons.append("Speed/time-remap effect is not supported.")
    supported = not reasons and media_rate is not None and media_in is not None and media_out is not None
    if supported:
        seq_duration = Fraction(end - start, 1) / sequence_rate.ticks_per_second
        media_duration = Fraction(media_out - media_in, 1) / media_rate.ticks_per_second
        if seq_duration != media_duration:
            reasons.append("Sequence and media in/out durations differ; retiming is not inferred.")
            supported = False
    return ClipTimeMap(
        track_index=track_index, clip_id=item.get("id"), media_id=media_id,
        media_path=source_path, media_identity=_path_identity(source_path) if source_path else None,
        sequence_start_frame=start, sequence_end_frame=end, media_in_frame=media_in,
        media_out_frame=media_out, media_rate=media_rate,
        source_mapping_supported=supported, review_reasons=tuple(reasons),
    ), reasons


def _rate(node: ET.Element | None, label: str) -> FrameRate:
    value = _rate_optional(node)
    if value is None:
        raise MotionTimelineError(f"{label} frame rate/timebase is missing or invalid.")
    return value


def _rate_optional(node: ET.Element | None) -> FrameRate | None:
    if node is None:
        return None
    text = node.findtext("timebase")
    if text is None:
        return None
    try:
        nominal = int(text)
    except (TypeError, ValueError):
        return None
    if nominal <= 0:
        return None
    ntsc_value = node.findtext("ntsc")
    if ntsc_value is None:
        return None
    ntsc_text = ntsc_value.strip().upper()
    if ntsc_text not in {"TRUE", "FALSE"}:
        return None
    ntsc = ntsc_text == "TRUE"
    return FrameRate(nominal, ntsc)


def _integer(value: str | None, label: str) -> int:
    if value is None or not re.fullmatch(r"-?\d+", value.strip()):
        raise MotionTimelineError(f"{label} must be an integer frame/tick value.")
    return int(value)


def _file_has_definition(node: ET.Element) -> bool:
    return bool(node.findtext("name") or node.findtext("pathurl"))


def _file_path(node: ET.Element) -> str | None:
    raw = node.findtext("pathurl")
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme.lower() == "file":
        path = unquote(parsed.path)
        if re.match(r"^/[A-Za-z]:/", path):
            path = path[1:]
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            path = "//" + parsed.netloc + path
        return str(Path(path).resolve())
    return str(Path(unquote(raw)).resolve())


def _path_identity(path: str) -> str:
    canonical = str(Path(path).resolve()).casefold()
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _has_speed_effect(item: ET.Element) -> bool:
    for node in item.findall("./filter"):
        text = " ".join(value for value in node.itertext() if value).casefold()
        if any(term in text for term in ("speed", "time remap", "time-remap", "timewarp", "time warp")):
            return True
    return False
