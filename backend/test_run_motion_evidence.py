from fractions import Fraction
import json
from pathlib import Path
from zipfile import ZipFile

import motion_visual_evidence as visual_module
from motion_timeline import parse_motion_timeline
from run_motion_evidence import run_pipeline
from transcription_cache import _source_provenance


def _controlled_inputs(tmp_path):
    source = tmp_path / "source.mov"
    source.write_bytes(b"controlled source media" * 200)
    xml = tmp_path / "sequence.xml"
    xml.write_text(
        '<xmeml><sequence><duration>60</duration><rate><timebase>30</timebase><ntsc>FALSE</ntsc></rate>'
        '<media><video><track><clipitem id="clip"><enabled>TRUE</enabled><start>0</start><end>60</end>'
        '<in>0</in><out>60</out><rate><timebase>30</timebase><ntsc>FALSE</ntsc></rate><file id="media"/>'
        '</clipitem></track></video></media><file id="media"><name>source.mov</name>'
        f'<pathurl>{source.as_uri()}</pathurl><rate><timebase>30</timebase><ntsc>FALSE</ntsc></rate>'
        '</file></sequence></xmeml>', encoding="utf-8")
    mp4 = tmp_path / "final.mp4"
    mp4.write_bytes(b"controlled mp4 fixture")
    provenance = _source_provenance(str(source), {"duration": 2, "video_start": 0, "fps": 30})
    transcript = tmp_path / "transcript.json"
    transcript.write_text(json.dumps({
        "segments": [{"start": 0, "end": 2, "text": "Kanban limita trabalho em andamento"}],
        "provenance": provenance,
    }), encoding="utf-8")
    deck = tmp_path / "slides.pptx"
    with ZipFile(deck, "w") as archive:
        archive.writestr("ppt/slides/slide1.xml",
                         '<p:sld xmlns:p="p" xmlns:a="a"><p:txBody><a:t>Kanban limita trabalho em andamento</a:t></p:txBody></p:sld>')
    return xml, mp4, transcript, deck


def test_controlled_3a_3b_3c_pipeline_writes_json_and_markdown(tmp_path, monkeypatch):
    xml, mp4, transcript, deck = _controlled_inputs(tmp_path)
    monkeypatch.setattr(visual_module, "_probe", lambda _path: {
        "duration": Fraction(2), "fps": Fraction(30), "width": 96, "height": 64,
        "time_base": "1/30", "start_time": "0",
    })
    monkeypatch.setattr(
        visual_module, "extrair_frames_cinza",
        lambda _path, times, tamanho=32: [bytes([0 if time < 0.5 else 255] * (tamanho * tamanho)) for time in times],
    )

    json_path, markdown_path = run_pipeline(
        xml_path=xml, mp4_path=mp4, output_dir=tmp_path / "reports",
        transcript_path=transcript, slide_path=deck, confirm_mp4_sequence_export=True,
    )

    report = json.loads(json_path.read_text(encoding="utf-8"))
    markdown = markdown_path.read_text(encoding="utf-8")
    assert json_path.parent == markdown_path.parent
    assert report["timeline"]["compatibility"] == "compatible"
    assert report["visual_evidence"]["temporal_binding"]["status"] == "confirmed"
    assert report["association"]["transcript_alignment"] == "compatible"
    assert report["results"]
    assert report["results"][0]["speech"] == ["Kanban limita trabalho em andamento"]
    assert report["results"][0]["slide_candidates"][0]["document_page_or_slide_number"] == 1
    assert report["results"][0]["classification"].startswith("forte")
    assert "REVISAR" in markdown or "revisão humana" in markdown
    assert "não confirma slide" in markdown
    assert (json_path.parent / "timeline.json").is_file()
    saved_visual = json_path.parent / "visual_evidence.json"
    assert saved_visual.is_file()

    reused_json, _ = run_pipeline(
        xml_path=xml, mp4_path=mp4, output_dir=tmp_path / "reports",
        transcript_path=transcript, slide_path=deck, visual_evidence_path=saved_visual,
        confirm_mp4_sequence_export=True,
    )
    reused_report = json.loads(reused_json.read_text(encoding="utf-8"))
    assert reused_report["inputs"]["visual_evidence_reused"] is True
    assert reused_report["results"] == report["results"]


def test_saved_visual_evidence_is_rejected_when_timeline_provenance_differs(tmp_path):
    xml, mp4, _transcript, _deck = _controlled_inputs(tmp_path)
    timeline = parse_motion_timeline(xml)
    saved = tmp_path / "visual.json"
    saved.write_text(json.dumps({
        "schema_version": 1,
        "timeline_xml_provenance": {**timeline.xml_provenance, "mtime_ns": -1},
        "mp4_provenance": visual_module._mp4_provenance(mp4.resolve()),
        "temporal_binding": {"status": "confirmed", "caller_asserted_sequence_export": True},
    }), encoding="utf-8")

    try:
        run_pipeline(xml_path=xml, mp4_path=mp4, output_dir=tmp_path / "reports",
                     visual_evidence_path=saved, confirm_mp4_sequence_export=True)
    except ValueError as exc:
        assert "outro XML" in str(exc)
    else:
        raise AssertionError("A evidência visual de outro XML foi aceita.")
