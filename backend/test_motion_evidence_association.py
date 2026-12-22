from fractions import Fraction
from types import SimpleNamespace
import sys
from zipfile import ZipFile

from motion_evidence_association import associate_motion_evidence
from motion_timeline import parse_motion_timeline
from transcription_cache import _source_provenance, TIMESTAMP_ORIGIN_AUDIO_ZERO


def _timeline(tmp_path, clips=None, duration=120):
    source = tmp_path / "source.mov"
    if not source.exists():
        source.write_bytes(b"representative source fixture" * 20)
    clip_xml = []
    for index, (start, end, media_in, media_out) in enumerate(clips or [(0, duration, 0, duration)]):
        clip_xml.append(
            f'<clipitem id="clip{index}"><enabled>TRUE</enabled><start>{start}</start><end>{end}</end>'
            f'<in>{media_in}</in><out>{media_out}</out><rate><timebase>30</timebase><ntsc>FALSE</ntsc></rate>'
            '<file id="media"/></clipitem>'
        )
    xml = tmp_path / "sequence.xml"
    xml.write_text(
        '<xmeml><sequence><duration>' + str(duration) + '</duration>'
        '<rate><timebase>30</timebase><ntsc>FALSE</ntsc></rate><media><video><track>'
        + ''.join(clip_xml) + '</track></video></media><file id="media"><name>source.mov</name>'
        + f'<pathurl>{source.as_uri()}</pathurl><rate><timebase>30</timebase><ntsc>FALSE</ntsc></rate>'
        + '</file></sequence></xmeml>', encoding="utf-8")
    return parse_motion_timeline(xml), source


def _provenance(source, duration=4, fps=30, video_start=0):
    return _source_provenance(
        str(source), {"duration": duration, "video_start": video_start, "fps": fps})


def _visual(timeline, *, groups=None, confirmed=True, transitions=True):
    groups = groups or [(0, 0), (1, 0), (2, 1), (3, 1)]
    frames = [{
        "requested_timestamp_seconds": {"numerator": second, "denominator": 1},
        "sequence_frame": second * 30 if confirmed else None,
        "group_id": group,
        "state": "candidate" if confirmed else "review_required",
        "indicators_from_previous": {"mean_absolute_difference": 0.8, "changed_pixel_fraction": 1.0},
        "extraction": {"decoded_pts_verified": True, "method": "test"},
    } for second, group in groups]
    cuts = ([{"from_seconds": {"numerator": 1, "denominator": 1},
              "to_seconds": {"numerator": 2, "denominator": 1},
              "candidate_time_seconds": {"numerator": 3, "denominator": 2},
              "state": "candidate"}] if transitions else [])
    return {"temporal_binding": {"status": "confirmed" if confirmed else "inconclusive"},
            "mp4_provenance": {"fingerprint": "mp4-test"}, "frames": frames,
            "change_candidates": cuts}


def _slides(*contents):
    return [{"number": index, "title": text.split(" ", 1)[0], "items": [], "text": text}
            for index, text in enumerate(contents, 1)]


def test_valid_timeline_transcript_and_strong_text_match_are_candidate(tmp_path):
    timeline, source = _timeline(tmp_path)
    result = associate_motion_evidence(
        timeline, _visual(timeline),
        transcript_segments=[{"start": 0.5, "end": 1.5, "text": "Kanban limita trabalho em andamento"}],
        transcript_provenance=_provenance(source),
        slides=_slides("Kanban limita trabalho em andamento"),
    )

    candidate = result["candidates"][0]
    assert result["transcript_alignment"] == "compatible"
    assert result["visual_timeline_alignment"] == "confirmed"
    assert candidate["state"] == "candidate"
    assert candidate["slide_candidates"][0]["match_kind"] == "strong_lexical"
    assert candidate["sequence_interval_frames"]["start"] == {"numerator": 0, "denominator": 1}
    assert candidate["transcript_fragments"][0]["timestamp_origin"] == TIMESTAMP_ORIGIN_AUDIO_ZERO


def test_unknown_or_incompatible_transcript_provenance_is_not_aligned(tmp_path):
    timeline, source = _timeline(tmp_path)
    provenance = _provenance(source)
    provenance["timestamp_origin"] = "unknown"

    result = associate_motion_evidence(
        timeline, _visual(timeline), transcript_segments=[{"start": 0, "end": 1, "text": "Kanban"}],
        transcript_provenance=provenance, slides=_slides("Kanban quadro"),
    )

    assert result["transcript_alignment"] == "review_required"
    assert result["candidates"][0]["transcript_fragments"] == []
    assert result["candidates"][0]["state"] == "review_required"


def test_segment_crossing_cut_is_explicit(tmp_path):
    timeline, source = _timeline(tmp_path, clips=[(0, 60, 0, 60), (60, 120, 60, 120)])
    result = associate_motion_evidence(
        timeline, _visual(timeline, groups=[(0, 0), (3, 0)], transitions=False),
        transcript_segments=[{"start": 1.5, "end": 2.5, "text": "algoritmo e sistema"}],
        transcript_provenance=_provenance(source), slides=_slides("algoritmo sistema"),
    )

    assert result["candidates"][0]["transcript_fragments"]
    assert result["candidates"][0]["transcript_fragments"][0]["crosses_cut"] is True
    assert any("crosses multiple timeline" in issue
               for issue in result["candidates"][0]["limitations_and_conflicts"])


def test_speech_segment_spanning_visual_group_boundary_is_flagged(tmp_path):
    timeline, source = _timeline(tmp_path)
    result = associate_motion_evidence(
        timeline, _visual(timeline),
        transcript_segments=[{"start": 0.5, "end": 2.5, "text": "Kanban limita trabalho em andamento"}],
        transcript_provenance=_provenance(source), slides=_slides("Kanban limita trabalho em andamento"),
    )

    first = result["candidates"][0]
    assert first["transcript_fragments"][0]["crosses_visual_boundary"] is True
    assert any("visual group boundary" in issue for issue in first["limitations_and_conflicts"])


def test_segment_crossing_timeline_gap_is_explicit(tmp_path):
    timeline, source = _timeline(tmp_path, clips=[(0, 30, 0, 30), (60, 90, 30, 60)], duration=90)
    provenance = _provenance(source, duration=3)
    result = associate_motion_evidence(
        timeline, _visual(timeline, groups=[(0, 0), (2, 0)], transitions=False),
        transcript_segments=[{"start": 0.8, "end": 2.2, "text": "arquitetura do sistema"}],
        transcript_provenance=provenance, slides=_slides("arquitetura sistema"),
    )

    fragments = result["candidates"][0]["transcript_fragments"]
    assert len(fragments) == 2
    assert all(fragment["crosses_gap"] for fragment in fragments)
    assert any("timeline gap" in issue for issue in result["candidates"][0]["limitations_and_conflicts"])


def test_transcript_video_start_offset_is_applied_exactly(tmp_path):
    timeline, source = _timeline(tmp_path)
    provenance = _provenance(source)
    provenance["video_start_seconds"] = {"numerator": 1, "denominator": 2}
    result = associate_motion_evidence(
        timeline, _visual(timeline), transcript_segments=[{"start": 0.5, "end": 1, "text": "Kanban limites"}],
        transcript_provenance=provenance, slides=_slides("Kanban limites"),
    )

    fragment = result["candidates"][0]["transcript_fragments"][0]
    assert fragment["sequence_interval_frames"]["start"] == {"numerator": 30, "denominator": 1}
    assert fragment["sequence_interval_frames"]["end"] == {"numerator": 45, "denominator": 1}


def test_weak_text_match_is_not_reported_as_strong(tmp_path):
    timeline, source = _timeline(tmp_path)
    result = associate_motion_evidence(
        timeline, _visual(timeline), transcript_segments=[{"start": 0.5, "end": 1.5,
                                                           "text": "Vamos discutir Kanban agora"}],
        transcript_provenance=_provenance(source), slides=_slides("Kanban"),
    )

    candidate = result["candidates"][0]
    assert candidate["slide_candidates"][0]["match_kind"] == "thematic_or_weak"
    assert candidate["state"] == "review_required"
    assert any("thematic/weak" in item for item in candidate["limitations_and_conflicts"])


def test_multiple_equally_plausible_pages_require_review(tmp_path):
    timeline, source = _timeline(tmp_path)
    result = associate_motion_evidence(
        timeline, _visual(timeline), transcript_segments=[{"start": 0.5, "end": 1.5,
                                                           "text": "Kanban limita trabalho"}],
        transcript_provenance=_provenance(source),
        slides=_slides("Kanban limita trabalho", "Kanban limita trabalho"),
    )

    candidate = result["candidates"][0]
    assert len(candidate["slide_candidates"]) == 2
    assert candidate["state"] == "review_required"
    assert any("Multiple pages/slides" in item for item in candidate["limitations_and_conflicts"])


def test_pdf_without_match_and_document_order_are_not_used_as_timing(tmp_path, monkeypatch):
    timeline, source = _timeline(tmp_path)

    class Page:
        def __init__(self, text):
            self.text = text

        def extract_text(self):
            return self.text

    class Reader:
        pages = [Page("Introdução geral"), Page("Outro tema")]

    monkeypatch.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=lambda _path: Reader()))
    pdf = tmp_path / "deck.pdf"
    pdf.write_bytes(b"%PDF-1.4\nfixture material")
    result = associate_motion_evidence(
        timeline, _visual(timeline), transcript_segments=[{"start": 0.5, "end": 1.5,
                                                           "text": "Kanban sistema distribuido"}],
        transcript_provenance=_provenance(source), slide_material_path=pdf,
    )

    candidate = result["candidates"][0]
    assert candidate["slide_candidates"] == []
    assert candidate["state"] == "review_required"
    assert result["slide_material_provenance"]["display_identity"] == "unverified"
    assert any("displayed or when" in item for item in result["limitations"])


def test_pptx_text_parser_returns_document_indices_not_display_order(tmp_path):
    timeline, source = _timeline(tmp_path)
    pptx = tmp_path / "deck.pptx"
    with ZipFile(pptx, "w") as archive:
        archive.writestr("ppt/slides/slide1.xml",
                         '<p:sld xmlns:p="p" xmlns:a="a"><p:txBody><a:t>Primeiro</a:t></p:txBody></p:sld>')
        archive.writestr("ppt/slides/slide2.xml",
                         '<p:sld xmlns:p="p" xmlns:a="a"><p:txBody><a:t>Kanban limites trabalho</a:t></p:txBody></p:sld>')
    result = associate_motion_evidence(
        timeline, _visual(timeline), transcript_segments=[{"start": 0.5, "end": 1.5,
                                                           "text": "Kanban limites trabalho"}],
        transcript_provenance=_provenance(source), slide_material_path=pptx,
    )

    match = result["candidates"][0]["slide_candidates"][0]
    assert match["document_page_or_slide_number"] == 2
    assert match["display_identity"] == "unverified"


def test_visual_groups_with_inconclusive_binding_have_no_sequence_interval(tmp_path):
    timeline, _source = _timeline(tmp_path)

    result = associate_motion_evidence(timeline, _visual(timeline, confirmed=False))

    assert result["visual_timeline_alignment"] == "inconclusive"
    assert result["candidates"][0]["sequence_interval_frames"] is None
    assert result["candidates"][0]["transcript_fragments"] == []
    assert result["candidates"][0]["state"] == "review_required"


def test_source_map_review_does_not_invalidate_time_mapping_of_final_render(tmp_path):
    timeline, _source = _timeline(tmp_path)
    timeline = timeline.__class__(**{**timeline.__dict__, "compatibility": "review"})

    result = associate_motion_evidence(timeline, _visual(timeline))

    assert result["visual_timeline_alignment"] == "confirmed"
    assert result["candidates"][0]["sequence_interval_frames"] is not None
    assert result["candidates"][0]["state"] == "review_required"


def test_malformed_provenance_is_review_not_runtime_failure(tmp_path):
    timeline, source = _timeline(tmp_path)
    provenance = _provenance(source)
    provenance["frame_rate"] = {"numerator": 30, "denominator": 0}

    result = associate_motion_evidence(
        timeline, _visual(timeline), transcript_segments=[{"start": 0, "end": 1, "text": "fala"}],
        transcript_provenance=provenance, slides=_slides("fala sistema"),
    )

    assert result["transcript_alignment"] == "review_required"
    assert any("malformed" in item for item in result["limitations"])


def test_missing_transcript_visual_or_material_is_reported_without_guessing(tmp_path):
    timeline, _source = _timeline(tmp_path)

    absent = associate_motion_evidence(timeline, None)
    no_transcript = associate_motion_evidence(timeline, _visual(timeline), slides=_slides("Kanban"))

    assert absent["candidates"] == []
    assert any("Visual evidence is absent" in item for item in absent["limitations"])
    assert no_transcript["candidates"][0]["transcript_fragments"] == []
    assert no_transcript["candidates"][0]["slide_candidates"] == []
    assert no_transcript["candidates"][0]["state"] == "review_required"


def test_visual_samples_marked_review_propagate_conflict(tmp_path):
    timeline, source = _timeline(tmp_path)
    evidence = _visual(timeline)
    evidence["frames"][0]["state"] = "review_required"
    result = associate_motion_evidence(
        timeline, evidence, transcript_segments=[{"start": 0.5, "end": 1.5, "text": "Kanban limites"}],
        transcript_provenance=_provenance(source), slides=_slides("Kanban limites"),
    )

    assert result["candidates"][0]["state"] == "review_required"
    assert any("visual samples require review" in item
               for item in result["candidates"][0]["limitations_and_conflicts"])
