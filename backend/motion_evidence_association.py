"""Local association of visual, transcript and deck evidence.

Used by the enhanced briefing and the standalone evidence runner. Associations
remain candidates and never establish a confirmed slide identity.
"""

from __future__ import annotations

from fractions import Fraction
import hashlib
from pathlib import Path
import re

from motion_briefing import STOPWORDS, _ler_slides, _ler_transcricao, _norm
from motion_timeline import MotionTimeline, seconds_to_frames
from transcription_cache import TIMESTAMP_ORIGIN_AUDIO_ZERO

ASSOCIATION_SCHEMA_VERSION = 1
_EXPECTED_TIME_BASIS = "audio_samples_relative_to_extracted_stream_start"
_EXPECTED_FINGERPRINT_ALGORITHM = "sha256-first-last-64k"


def associate_motion_evidence(
    timeline: MotionTimeline,
    visual_evidence: dict | None,
    *,
    transcript_segments: list[dict] | str | Path | None = None,
    transcript_provenance: dict | None = None,
    slide_material_path: str | Path | None = None,
    slides: list[dict] | None = None,
    transcript_timeline: MotionTimeline | None = None,
) -> dict:
    """Build evidence-backed candidates without OCR, AI, network, or legacy writes."""
    limitations: list[str] = []
    visual_groups = _visual_intervals(visual_evidence, timeline, limitations) if visual_evidence else []
    visual_ok = bool(visual_evidence and visual_evidence.get("temporal_binding", {}).get("status") == "confirmed")
    if not visual_evidence:
        limitations.append("Visual evidence is absent; no group-to-speech association can be made.")

    transcript_path = None
    transcript_bundle = transcript_segments if isinstance(transcript_segments, dict) else None
    if transcript_bundle is not None:
        raw_segments = transcript_bundle.get("segments", [])
        supplied_provenance = transcript_bundle.get("provenance")
        if transcript_provenance is not None and transcript_provenance != supplied_provenance:
            supplied_provenance = None
        transcript_provenance = supplied_provenance
        normalized_segments = [_normalize_segment(item) for item in raw_segments if isinstance(item, dict)]
        normalized_segments = [item for item in normalized_segments if item["end"] > item["start"] and item["text"]]
    elif isinstance(transcript_segments, (str, Path)):
        transcript_path = Path(transcript_segments)
        normalized_segments = _ler_transcricao(transcript_path)
    elif isinstance(transcript_segments, list):
        normalized_segments = [_normalize_segment(item) for item in transcript_segments if isinstance(item, dict)]
        normalized_segments = [item for item in normalized_segments if item["end"] > item["start"] and item["text"]]
    else:
        normalized_segments = []
    sequence_transcript = bool(isinstance(transcript_provenance, dict) and
                               transcript_provenance.get("timestamp_origin") == "sequence_start_zero")
    provenance_issues = _validate_transcript_provenance(transcript_timeline or timeline, transcript_provenance)
    transcript_ok = bool(normalized_segments) and not provenance_issues
    if not normalized_segments:
        limitations.append("No transcript segments were supplied.")
    limitations.extend(provenance_issues)
    if transcript_ok and not sequence_transcript:
        limitations.append("Transcript segments are paired with provenance by the caller; the cache schema has no signed transcript-content binding.")
    mapping_provenance = ({**transcript_provenance, "video_start_seconds": {"numerator": 0, "denominator": 1}}
                          if transcript_ok and transcript_timeline else transcript_provenance)
    mapped_segments = _map_transcript(normalized_segments, transcript_timeline or timeline, mapping_provenance) if transcript_ok else []
    if sequence_transcript and not visual_groups:
        limitations.append("Sequence transcript provides temporal text only; it does not establish displayed imagery.")
        for index, segment in enumerate(mapped_segments):
            start, end = segment["sequence_start"], segment["sequence_end"]
            if end <= start:
                continue
            visual_groups.append({
                "group_id": f"transcript-{index}",
                "sequence_interval_frames": _interval_dict(start, end),
                "sequence_interval_seconds": _interval_dict(start / timeline.sequence_rate.ticks_per_second,
                                                               end / timeline.sequence_rate.ticks_per_second),
                "samples": [], "temporal_evidence": {"visual_binding": "unavailable",
                    "boundary_method": "declared_sequence_transcript_interval",
                    "sequence_mapping_status": "confirmed", "timeline_gaps": [], "intersecting_clip_ids": []},
                "crosses_timeline_gaps": False, "crosses_timeline_cuts": False,
                "has_visual_change_evidence": False, "evidence_insufficient": True,
                "conflicts": ["Não há evidência visual alinhada para esta sequência."],
                "limitations": ["A transcrição confirma palavras e tempo, não a arte ou slide exibido."],
            })

    material = None
    if slide_material_path is not None:
        material_path = Path(slide_material_path).resolve()
        slides = _ler_slides(material_path) if slides is None else slides
        material = _material_provenance(material_path)
    else:
        slides = slides or []
        if slides:
            material = {"role": "provided_slide_text", "source_file_verified": False}
            limitations.append("Slide text has no source-file provenance; material identity is unverified.")
    slides = slides or []
    if not slides:
        limitations.append("No readable PDF/PPTX text was supplied; slide candidates are unavailable.")
    else:
        limitations.append("PDF/PPTX text and document order do not prove which material was displayed or when.")
        limitations.append("Frames are not compared to rendered pages; slide appearance similarity is not measured and OCR is not used.")

    candidates = []
    for visual in visual_groups:
        speech = _speech_for_visual_interval(visual, mapped_segments) if transcript_ok and (visual_ok or sequence_transcript) else []
        speech_text = " ".join(item["text"] for item in speech)
        matches = _match_slides(speech_text, slides) if speech_text and slides else []
        conflicts = list(visual["conflicts"])
        if not visual_ok and not sequence_transcript:
            conflicts.append("MP4-to-sequence temporal binding is not confirmed.")
        if not transcript_ok:
            conflicts.append("Transcript timing/source provenance is absent or incompatible.")
        if transcript_ok and not speech:
            conflicts.append("No compatible transcript fragment overlaps this visual interval.")
        if not slides:
            conflicts.append("No readable PDF/PPTX text is available for slide/page association.")
        if visual["crosses_timeline_gaps"]:
            conflicts.append("Visual interval intersects timeline gap(s).")
        if visual["crosses_timeline_cuts"]:
            conflicts.append("Visual interval spans multiple timeline clip segments/cuts.")
        if any(item.get("crosses_gap") for item in speech):
            conflicts.append("Transcript segment maps on both sides of an edited timeline gap.")
        if any(item.get("crosses_cut") for item in speech):
            conflicts.append("Transcript segment crosses multiple timeline clip segments/cuts.")
        if any(item.get("crosses_visual_boundary") for item in speech):
            conflicts.append("Transcript segment crosses a visual group boundary.")
        if len(matches) > 1 and all(item["match_kind"] == "strong_lexical" for item in matches[:2]):
            conflicts.append("Multiple pages/slides have strong lexical evidence; page identity is ambiguous.")
        if matches and matches[0]["match_kind"] != "strong_lexical":
            conflicts.append("Text overlap is thematic/weak, not a strong lexical match.")
        if speech_text and slides and not matches:
            conflicts.append("No meaningful lexical match was found in the supplied material.")
        if visual["evidence_insufficient"]:
            conflicts.append("Visual group has insufficient samples or an unverified boundary.")
        conflicts = list(dict.fromkeys(conflicts))
        state = ("candidate" if visual_ok and transcript_ok and not conflicts
                 and visual["has_visual_change_evidence"] else "review_required")
        speech_records = [{
            "segment_index": item.get("segment_index"),
            "text": item["text"],
            "transcript_interval_seconds": _interval_dict(item["transcript_start"], item["transcript_end"]),
            "sequence_interval_frames": _interval_dict(item["sequence_start"], item["sequence_end"]),
            "source_media_identity": item["media_identity"],
            "timestamp_origin": transcript_provenance.get("declared_origin", TIMESTAMP_ORIGIN_AUDIO_ZERO),
            "speaker": item.get("speaker"),
            "crosses_gap": item.get("crosses_gap", False),
            "crosses_cut": item.get("crosses_cut", False),
            "crosses_visual_boundary": item.get("crosses_visual_boundary", False),
        } for item in speech]
        candidates.append({
            "sequence_interval_frames": visual["sequence_interval_frames"],
            "sequence_interval_seconds": visual["sequence_interval_seconds"],
            "visual_group_id": visual["group_id"],
            "visual_evidence": visual["samples"],
            "transcript_fragments": speech_records,
            "slide_candidates": matches,
            "temporal_evidence": visual["temporal_evidence"],
            "textual_evidence": [item["text_evidence"] for item in matches],
            "reason": _association_reason(visual, speech, matches, visual_ok, transcript_ok),
            "limitations": list(visual["limitations"]),
            "limitations_and_conflicts": conflicts,
            "state": state,
        })
    if visual_groups and not visual_ok:
        limitations.append("Visual groups are retained for inspection but are not aligned to transcript time.")
    return {
        "schema_version": ASSOCIATION_SCHEMA_VERSION,
        "mode": "experimental_local_evidence_association",
        "timeline_xml_provenance": timeline.xml_provenance,
        "visual_mp4_provenance": visual_evidence.get("mp4_provenance") if visual_evidence else None,
        "transcript_provenance": transcript_provenance,
        "transcript_payload_binding": "caller_asserted_segments_and_provenance_pair",
        "transcript_source_file_id": _path_id(transcript_path) if transcript_path else None,
        "slide_material_provenance": material,
        "transcript_alignment": "compatible" if transcript_ok else "review_required",
        "visual_timeline_alignment": "confirmed" if visual_ok else ("not_provided" if visual_evidence is None else "inconclusive"),
        "transcript_sequence_alignment": "declared_and_range_checked" if transcript_ok and sequence_transcript else "not_declared",
        "text_match_method": {
            "method": "normalized_local_lexical_overlap",
            "strong_match_rule": "contiguous phrase or at least two informative shared terms",
            "weak_match_rule": "one informative shared term",
            "validation_status": "experimental_unvalidated_on_real_course_material",
            "numeric_confidence": None,
        },
        "candidates": candidates,
        "limitations": list(dict.fromkeys(limitations)),
        "policy": "No association confirms slide identity, display order, or editorial instruction.",
    }


def _visual_intervals(evidence: dict, timeline: MotionTimeline, limitations: list[str]) -> list[dict]:
    frames = evidence.get("frames")
    if not isinstance(frames, list) or not frames:
        limitations.append("Visual evidence contains no usable frame samples.")
        return []
    samples = []
    for frame in frames:
        try:
            point = _fraction_dict_value(frame["requested_timestamp_seconds"])
            samples.append((point, int(frame["group_id"]), frame))
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            limitations.append("Some visual samples have malformed timestamp/group identifiers.")
    samples.sort(key=lambda item: item[0])
    transitions = []
    for item in evidence.get("change_candidates", []):
        try:
            transitions.append(_fraction_dict_value(item["candidate_time_seconds"]))
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
    binding_ok = evidence.get("temporal_binding", {}).get("status") == "confirmed"
    duration_frames = Fraction(timeline.sequence_duration_frames)
    rate = timeline.sequence_rate.ticks_per_second
    grouped: dict[int, list[tuple[Fraction, dict]]] = {}
    for point, group_id, frame in samples:
        grouped.setdefault(group_id, []).append((point, frame))
    ordered_ids = sorted(grouped, key=lambda key: min(item[0] for item in grouped[key]))
    results = []
    for index, group_id in enumerate(ordered_ids):
        group = grouped[group_id]
        start_seconds = min(point for point, _frame in group)
        end_seconds = (min(point for point, _frame in grouped[ordered_ids[index + 1]])
                       if index + 1 < len(ordered_ids) else duration_frames / rate)
        if index:
            previous_end = max(point for point, _frame in grouped[ordered_ids[index - 1]])
            start_seconds = next((point for point in transitions if previous_end <= point <= start_seconds), start_seconds)
        if index + 1 < len(ordered_ids):
            next_start = min(point for point, _frame in grouped[ordered_ids[index + 1]])
            end_seconds = next((point for point in transitions if start_seconds <= point <= next_start), end_seconds)
        start_frame = seconds_to_frames(start_seconds, timeline.sequence_rate) if binding_ok else None
        end_frame = seconds_to_frames(end_seconds, timeline.sequence_rate) if binding_ok else None
        gaps = ([gap.to_dict() for gap in timeline.gaps
                 if Fraction(gap.sequence_start_frame) < end_frame and Fraction(gap.sequence_end_frame) > start_frame]
                if binding_ok else [])
        intersecting_clips = ([clip for clip in timeline.clips
                               if Fraction(clip.sequence_start_frame) < end_frame
                               and Fraction(clip.sequence_end_frame) > start_frame]
                              if binding_ok else [])
        group_limits = []
        caveats = []
        if not binding_ok:
            group_limits.append("MP4-to-sequence temporal binding is inconclusive; no sequence interval is asserted.")
        if binding_ok and end_frame <= start_frame:
            group_limits.append("Visual group interval is empty or reversed.")
        if any(frame.get("state") != "candidate" for _point, frame in group):
            group_limits.append("One or more visual samples require review.")
        if any(not frame.get("extraction", {}).get("decoded_pts_verified", False) for _point, frame in group):
            caveats.append("Decoded frame PTS is not verified by the extraction method.")
        changes = [item for item in evidence.get("change_candidates", [])
                   if _candidate_overlaps(item, start_seconds, end_seconds)]
        if group_id and not changes:
            group_limits.append("Group boundary lacks an explicit visual-change candidate record.")
        results.append({
            "group_id": group_id,
            "sequence_interval_frames": _interval_dict(start_frame, end_frame) if binding_ok else None,
            "sequence_interval_seconds": _interval_dict(start_seconds, end_seconds) if binding_ok else None,
            "source_elapsed_interval_seconds": _interval_dict(start_seconds, end_seconds),
            "samples": [{"timestamp_seconds": _fraction_dict(point),
                         "indicators_from_previous": frame.get("indicators_from_previous"),
                         "extraction": frame.get("extraction"), "state": frame.get("state")}
                        for point, frame in group],
            "temporal_evidence": {"visual_binding": evidence.get("temporal_binding", {}).get("status"),
                                  "boundary_method": "visual_candidate_midpoint_or_group_sample_boundary",
                                  "sequence_mapping_status": "confirmed" if binding_ok else "inconclusive",
                                  "timeline_gaps": gaps,
                                  "intersecting_clip_ids": [clip.clip_id for clip in intersecting_clips]},
            "crosses_timeline_gaps": bool(gaps),
            "crosses_timeline_cuts": len({clip.clip_id for clip in intersecting_clips}) > 1,
            "has_visual_change_evidence": bool(changes),
            "evidence_insufficient": bool(group_limits),
            "conflicts": group_limits,
            "limitations": caveats,
        })
    return results


def _validate_transcript_provenance(timeline: MotionTimeline, provenance: dict | None) -> list[str]:
    if not isinstance(provenance, dict):
        return ["Transcript provenance is missing; segment timestamps cannot be trusted."]
    if provenance.get("timestamp_origin") == "sequence_start_zero":
        expected_digest = (timeline.xml_provenance.get("fingerprint") or {}).get("digest")
        expected_duration = Fraction(timeline.sequence_duration_frames, 1) / timeline.sequence_rate.ticks_per_second
        try:
            declared_duration = _fraction_dict_value(provenance.get("sequence_duration_seconds"))
            declared_rate = _fraction_dict_value(provenance.get("sequence_frame_rate"))
        except (TypeError, ValueError, KeyError, ZeroDivisionError):
            return ["Declared sequence transcript has invalid rational duration or frame rate."]
        if provenance.get("declared_origin") != "editor_asserted_transcript_of_selected_xml_at_sequence_zero":
            return ["Sequence transcript provenance was not explicitly declared by the editor."]
        if provenance.get("time_basis") != "sequence_seconds":
            return ["Sequence transcript time basis is not declared in sequence-relative seconds."]
        if provenance.get("sequence_xml_fingerprint") != expected_digest:
            return ["Transcript declaration refers to a different XML sequence/version."]
        if declared_duration != expected_duration or declared_rate != timeline.sequence_rate.ticks_per_second:
            return ["Transcript sequence duration or rational frame rate differs from the selected XML."]
        return []
    required = ("schema_version", "media_path_id", "size_bytes", "mtime_ns", "fingerprint",
                "duration_seconds", "video_start_seconds", "frame_rate", "timestamp_origin",
                "time_basis", "transcription")
    missing = [key for key in required if key not in provenance]
    if missing:
        return ["Transcript provenance is incomplete: " + ", ".join(missing) + "."]
    if provenance.get("schema_version") != 1:
        return ["Transcript provenance schema is unsupported."]
    if provenance.get("timestamp_origin") != TIMESTAMP_ORIGIN_AUDIO_ZERO:
        return ["Transcript timestamp origin is unknown or incompatible."]
    if provenance.get("time_basis") != _EXPECTED_TIME_BASIS:
        return ["Transcript timestamp basis is unknown or incompatible."]
    if not isinstance(provenance.get("transcription"), dict):
        return ["Transcription model/configuration provenance is missing."]
    fingerprint = provenance.get("fingerprint")
    if (not isinstance(fingerprint, dict)
            or fingerprint.get("algorithm") != _EXPECTED_FINGERPRINT_ALGORITHM
            or not isinstance(fingerprint.get("digest"), str)):
        return ["Transcript source fingerprint format is unsupported."]
    source_clips = [clip for clip in timeline.clips if clip.media_identity == provenance.get("media_path_id")]
    if not source_clips:
        return ["Transcript source does not match any media identity in the sequence map."]
    issues = []
    try:
        saved_rate = _fraction_dict_value(provenance.get("frame_rate"))
        source_duration = _fraction_dict_value(provenance.get("duration_seconds"))
        _fraction_dict_value(provenance.get("video_start_seconds"))
        if saved_rate <= 0 or source_duration <= 0:
            raise ValueError("non-positive media metadata")
    except (TypeError, ValueError, KeyError, ZeroDivisionError):
        return ["Transcript rational media metadata is malformed or non-positive."]
    verified = False
    for clip in source_clips:
        if not clip.source_mapping_supported or not clip.media_path or not clip.media_rate:
            continue
        if not _live_source_matches(clip.media_path, provenance):
            continue
        verified = True
        expected_rate = clip.media_rate.ticks_per_second
        if saved_rate != expected_rate:
            issues.append("Transcript source frame rate differs from timeline media rate.")
        if clip.media_out_frame is None or clip.media_out_frame / expected_rate > source_duration + 1 / expected_rate:
            issues.append("Timeline clip source out-point exceeds transcript source duration.")
    if not verified:
        issues.append("Current source file does not match transcript path/stat/content fingerprint.")
    return list(dict.fromkeys(issues))


def _live_source_matches(path: str, provenance: dict) -> bool:
    try:
        source = Path(path).resolve()
        stat = source.stat()
        digest = hashlib.sha256()
        with source.open("rb") as media:
            digest.update(media.read(65536))
            if stat.st_size > 65536:
                media.seek(max(0, stat.st_size - 65536))
                digest.update(media.read(65536))
        final_stat = source.stat()
        fingerprint = provenance["fingerprint"]
        return ((stat.st_size, stat.st_mtime_ns) == (final_stat.st_size, final_stat.st_mtime_ns)
                and hashlib.sha256(str(source).casefold().encode("utf-8")).hexdigest() == provenance["media_path_id"]
                and stat.st_size == provenance["size_bytes"] and stat.st_mtime_ns == provenance["mtime_ns"]
                and digest.hexdigest() == fingerprint.get("digest"))
    except (OSError, KeyError, TypeError):
        return False


def _map_transcript(segments: list[dict], timeline: MotionTimeline, provenance: dict) -> list[dict]:
    mapped = []
    if provenance.get("timestamp_origin") == "sequence_start_zero":
        for index, segment in enumerate(segments):
            start, end = _fraction(segment["start"]), _fraction(segment["end"])
            if end <= start:
                continue
            mapped.append({"segment_index": index, "text": segment["text"],
                           "transcript_start": start, "transcript_end": end,
                           "sequence_start": start * timeline.sequence_rate.ticks_per_second,
                           "sequence_end": end * timeline.sequence_rate.ticks_per_second,
                           "media_identity": None, "clip_id": None,
                           "speaker": segment.get("speaker"), "crosses_gap": False,
                           "crosses_cut": False, "crosses_visual_boundary": False})
        return mapped
    source_clips = [clip for clip in timeline.clips
                    if clip.source_mapping_supported and clip.media_rate
                    and clip.media_identity == provenance.get("media_path_id")]
    video_start = _fraction_dict_value(provenance["video_start_seconds"])
    for index, segment in enumerate(segments):
        start, end = _fraction(segment["start"]), _fraction(segment["end"])
        if end <= start:
            continue
        for clip in source_clips:
            source_start = (start + video_start) * clip.media_rate.ticks_per_second
            source_end = (end + video_start) * clip.media_rate.ticks_per_second
            clip_in, clip_out = Fraction(clip.media_in_frame), Fraction(clip.media_out_frame)
            overlap_start, overlap_end = max(source_start, clip_in), min(source_end, clip_out)
            if overlap_end <= overlap_start:
                continue
            seq_start = Fraction(clip.sequence_start_frame) + (overlap_start - clip_in) * timeline.sequence_rate.ticks_per_second / clip.media_rate.ticks_per_second
            seq_end = Fraction(clip.sequence_start_frame) + (overlap_end - clip_in) * timeline.sequence_rate.ticks_per_second / clip.media_rate.ticks_per_second
            mapped.append({"segment_index": index, "text": segment["text"],
                           "transcript_start": start, "transcript_end": end,
                           "sequence_start": seq_start, "sequence_end": seq_end,
                           "media_identity": clip.media_identity, "clip_id": clip.clip_id,
                           "speaker": segment.get("speaker")})
    for index in range(len(segments)):
        pieces = sorted((item for item in mapped if item["segment_index"] == index),
                        key=lambda item: item["sequence_start"])
        crosses_gap = any(right["sequence_start"] > left["sequence_end"]
                          for left, right in zip(pieces, pieces[1:]))
        crosses_cut = len({item["clip_id"] for item in pieces}) > 1
        for item in pieces:
            item["crosses_gap"] = crosses_gap
            item["crosses_cut"] = crosses_cut
            item["crosses_visual_boundary"] = False
    return mapped


def _speech_for_visual_interval(visual: dict, segments: list[dict]) -> list[dict]:
    if visual["sequence_interval_frames"] is None:
        return []
    interval = visual["sequence_interval_frames"]
    start, end = _fraction_dict_value(interval["start"]), _fraction_dict_value(interval["end"])
    result = []
    for segment in segments:
        overlap_start = max(start, segment["sequence_start"])
        overlap_end = min(end, segment["sequence_end"])
        if overlap_end <= overlap_start:
            continue
        item = dict(segment)
        item["sequence_start"], item["sequence_end"] = overlap_start, overlap_end
        item["crosses_visual_boundary"] = segment["sequence_start"] < start or segment["sequence_end"] > end
        result.append(item)
    return result


def _match_slides(speech: str, slides: list[dict]) -> list[dict]:
    speech_norm = _norm(speech)
    speech_terms = _terms(speech)
    if not speech_terms:
        return []
    results = []
    for slide in slides:
        text = str(slide.get("text", " ".join([str(slide.get("title", "")), *slide.get("items", [])])))
        slide_norm, slide_terms = _norm(text), _terms(text)
        shared = sorted(speech_terms & slide_terms)
        phrase = bool(speech_norm and len(speech_norm) >= 8 and speech_norm in slide_norm)
        if phrase:
            kind = "strong_lexical"
            reason = "A contiguous normalized speech phrase occurs in this document page/slide text."
        elif len(shared) >= 2:
            kind = "strong_lexical"
            reason = "At least two informative terms overlap; this is lexical evidence, not slide confirmation."
        elif len(shared) == 1:
            kind = "thematic_or_weak"
            reason = "Only one informative term overlaps; this may be topical resemblance."
        else:
            continue
        results.append({
            "document_page_or_slide_number": slide.get("number"),
            "document_title": slide.get("title"),
            "match_kind": kind,
            "text_evidence": {"shared_terms": shared, "phrase_match": phrase, "reason": reason,
                              "source_field": "locally_extracted_document_text"},
            "display_identity": "unverified",
        })
    results.sort(key=lambda item: (item["match_kind"] != "strong_lexical",
                                   -len(item["text_evidence"]["shared_terms"]),
                                   str(item["document_page_or_slide_number"])))
    return results


def _terms(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9]+", _norm(text))
            if len(word) > 2 and word not in STOPWORDS}


def _normalize_segment(segment: dict) -> dict:
    start = segment.get("start", segment.get("startTime"))
    end = segment.get("end", segment.get("endTime"))
    if end is None and segment.get("duration") is not None and start is not None:
        end = _fraction(start) + _fraction(segment["duration"])
    text = str(segment.get("text", segment.get("transcript", ""))).strip()
    words = segment.get("words")
    if not text and isinstance(words, list):
        text = " ".join(str(word.get("text", "")).strip() for word in words
                        if isinstance(word, dict) and word.get("type", "word") in {"word", "punctuation"}
                        and str(word.get("text", "")).strip())
    if start is None and isinstance(words, list):
        starts = [_fraction(word["start"]) for word in words
                  if isinstance(word, dict) and word.get("start") is not None and word.get("text")]
        start = min(starts) if starts else None
    if end is None and isinstance(words, list):
        ends = [_fraction(word["end"]) if word.get("end") is not None else
                _fraction(word["start"]) + _fraction(word["duration"])
                for word in words if isinstance(word, dict) and word.get("start") is not None
                and (word.get("end") is not None or word.get("duration") is not None)
                and word.get("text")]
        end = max(ends) if ends else None
    if start is None or end is None or not text:
        return {"start": None, "end": None, "text": ""}
    return {"start": _fraction(start), "end": _fraction(end), "text": text,
            "speaker": segment.get("speaker_name", segment.get("speaker"))}


def _association_reason(visual: dict, speech: list[dict], matches: list[dict], visual_ok: bool, transcript_ok: bool) -> str:
    parts = []
    if visual["has_visual_change_evidence"]:
        parts.append("Visual group has a detected-pixel-difference candidate.")
    if visual_ok and transcript_ok and speech:
        parts.append("Speech fragments overlap this sequence interval through validated source provenance.")
    if matches:
        parts.append("Slide/page candidates come from local lexical overlap; document order was not used as timing.")
    if not parts:
        parts.append("Insufficient confirmed temporal/textual evidence for a substantive association.")
    return " ".join(parts)


def _candidate_overlaps(candidate: dict, start: Fraction, end: Fraction) -> bool:
    try:
        left = _fraction_dict_value(candidate["from_seconds"])
        right = _fraction_dict_value(candidate["to_seconds"])
        return left < end and right > start
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return False


def _material_provenance(path: Path) -> dict:
    stat = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as source:
        digest.update(source.read(65536))
        if stat.st_size > 65536:
            source.seek(max(0, stat.st_size - 65536))
            digest.update(source.read(65536))
    return {"role": "slide_reference_document", "path_id": _path_id(path), "size_bytes": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "fingerprint": {"algorithm": "sha256_first_last_64k", "digest": digest.hexdigest()},
            "source_file_verified": True, "display_identity": "unverified"}


def _path_id(path: Path | None) -> str | None:
    if path is None:
        return None
    return hashlib.sha256(str(path.resolve()).casefold().encode("utf-8")).hexdigest()


def _fraction(value: Any) -> Fraction:
    return value if isinstance(value, Fraction) else Fraction(str(value))


def _fraction_dict_value(value: dict | int | str | Fraction) -> Fraction:
    if isinstance(value, dict):
        return Fraction(int(value["numerator"]), int(value["denominator"]))
    return _fraction(value)


def _fraction_dict(value: Fraction | int) -> dict:
    item = Fraction(value)
    return {"numerator": item.numerator, "denominator": item.denominator}


def _interval_dict(start: Fraction | int, end: Fraction | int) -> dict:
    return {"start": _fraction_dict(Fraction(start)), "end": _fraction_dict(Fraction(end))}
