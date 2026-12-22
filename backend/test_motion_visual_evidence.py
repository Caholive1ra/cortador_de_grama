from collections import OrderedDict
from fractions import Fraction
import shutil
import subprocess

import pytest

import motion_visual_evidence as visual
from motion_timeline import parse_motion_timeline


def _xml(duration=60, rate="30", ntsc="FALSE"):
    # A complete, single-source map; source media need not exist for XML parsing.
    return (
        '<xmeml><sequence><duration>' + str(duration) + '</duration><rate><timebase>' + rate
        + '</timebase><ntsc>' + ntsc + '</ntsc></rate><media><video><track>'
        '<clipitem id="c"><start>0</start><end>' + str(duration) + '</end><in>0</in><out>'
        + str(duration) + '</out><rate><timebase>' + rate + '</timebase><ntsc>' + ntsc
        + '</ntsc></rate><file id="f"/></clipitem></track></video></media>'
        '<file id="f"><name>source.mov</name><pathurl>file:///C:/source.mov</pathurl>'
        '<rate><timebase>' + rate + '</timebase><ntsc>' + ntsc + '</ntsc></rate></file>'
        '</sequence></xmeml>'
    )


def _make_timeline(tmp_path, duration=60, rate="30", ntsc="FALSE"):
    xml = tmp_path / "sequence.xml"
    xml.write_text(_xml(duration, rate, ntsc), encoding="utf-8")
    return parse_motion_timeline(xml)


def _video(path, lavfi, *, extra=()):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", lavfi,
                    "-an", *extra, "-c:v", "mpeg4", "-y", str(path)],
                   check=True, capture_output=True, timeout=30)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg not installed")
def test_static_video_has_group_and_unconfirmed_timeline_by_default(tmp_path):
    timeline = _make_timeline(tmp_path)
    video = tmp_path / "static.mp4"
    _video(video, "color=c=0x333333:size=96x64:rate=30:duration=2")

    result = visual.analyze_motion_visual_evidence(video, timeline)

    assert result["frames"]
    assert len(result["visual_groups"]) == 1
    assert result["change_candidates"] == []
    assert result["temporal_binding"]["status"] == "inconclusive"
    assert all(frame["sequence_frame"] is None for frame in result["frames"])
    assert result["frames"][0]["requested_timestamp_seconds"] == {"numerator": 0, "denominator": 1}


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg not installed")
def test_synthetic_slide_change_is_only_a_visual_candidate(tmp_path):
    timeline = _make_timeline(tmp_path)
    video = tmp_path / "slides.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        "color=c=white:size=96x64:rate=30:duration=1", "-f", "lavfi", "-i",
        "color=c=black:size=96x64:rate=30:duration=1", "-filter_complex",
        "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]", "-an", "-c:v", "mpeg4", "-y", str(video),
    ], check=True, capture_output=True, timeout=30)

    result = visual.analyze_motion_visual_evidence(
        video, timeline, config=visual.VisualEvidenceConfig(sample_interval_seconds=Fraction(1, 2)))

    assert result["change_candidates"]
    assert all(item["interpretation"] == "possible_visual_change_not_confirmed_slide_change"
               for item in result["change_candidates"])
    assert all(item["state"] == "review_required" for item in result["change_candidates"])


def test_minor_changes_and_small_animation_stay_in_same_visual_group():
    config = visual.VisualEvidenceConfig(candidate_mean_difference=0.22,
                                         candidate_changed_fraction=0.30)
    base = bytes([20] * 1024)
    minor = bytes([30] * 1024)
    moved_small_object = bytearray(base)
    moved_small_object[:20] = bytes([255] * 20)
    points = [Fraction(0), Fraction(1), Fraction(2)]
    comparisons = [visual._compare(base, minor, config.pixel_change_threshold),
                   visual._compare(minor, bytes(moved_small_object), config.pixel_change_threshold)]

    groups, transitions = visual._group_and_transitions(points, comparisons, config)

    assert groups == [0, 0, 0]
    assert transitions == []


def test_fractional_fps_timestamp_mapping_uses_rational_frames(tmp_path, monkeypatch):
    timeline = _make_timeline(tmp_path, duration=60, rate="30", ntsc="TRUE")
    video = tmp_path / "fractional.mp4"
    video.write_bytes(b"synthetic")
    monkeypatch.setattr(visual, "_probe", lambda _path: {
        "duration": Fraction(1001, 1000) * 2, "fps": Fraction(30000, 1001),
        "width": 64, "height": 64, "time_base": "1/30000", "start_time": "0",
    })
    monkeypatch.setattr(visual, "extrair_frames_cinza",
                        lambda _path, times, tamanho=32: [bytes(tamanho * tamanho)] * len(times))

    result = visual.analyze_motion_visual_evidence(
        video, timeline, validated_sequence_export=True,
        config=visual.VisualEvidenceConfig(sample_interval_seconds=Fraction(1001, 30000)),
    )

    assert result["temporal_binding"]["fps_matches"]
    assert result["frames"][1]["requested_timestamp_seconds"] == {"numerator": 1001, "denominator": 30000}
    assert result["frames"][1]["sequence_frame_candidate"] == {"numerator": 1, "denominator": 1}


def test_expected_mp4_provenance_mismatch_skips_extraction(tmp_path, monkeypatch):
    timeline = _make_timeline(tmp_path)
    video = tmp_path / "media.mp4"
    video.write_bytes(b"one")
    monkeypatch.setattr(visual, "extrair_frames_cinza", lambda *_a, **_k: pytest.fail("must not extract"))

    result = visual.analyze_motion_visual_evidence(video, timeline, expected_mp4_provenance={})

    assert result["cache"] == "bypass"
    assert result["temporal_binding"]["status"] == "inconclusive"
    assert result["frames"] == []


def test_cache_hit_and_invalidation_by_file_or_config(tmp_path, monkeypatch):
    timeline = _make_timeline(tmp_path)
    video = tmp_path / "media.mp4"
    video.write_bytes(b"stable media")
    monkeypatch.setattr(visual, "_probe", lambda _p: {
        "duration": Fraction(2), "fps": Fraction(30), "width": 32, "height": 32,
        "time_base": "1/30", "start_time": "0",
    })
    calls = []
    monkeypatch.setattr(visual, "extrair_frames_cinza",
                        lambda _p, times, tamanho=32: calls.append(list(times)) or [bytes(1024)] * len(times))
    cache = OrderedDict()
    config = visual.VisualEvidenceConfig(sample_interval_seconds=Fraction(1))

    first = visual.analyze_motion_visual_evidence(video, timeline, config=config, cache=cache)
    second = visual.analyze_motion_visual_evidence(video, timeline, config=config, cache=cache)
    visual.analyze_motion_visual_evidence(
        video, timeline, config=visual.VisualEvidenceConfig(sample_interval_seconds=Fraction(1, 2)), cache=cache)

    assert first["cache"] == "miss"
    assert second["cache"] == "hit"
    assert len(calls) == 2
    video.write_bytes(b"changed media")
    visual.analyze_motion_visual_evidence(video, timeline, config=config, cache=cache)
    assert len(calls) == 3


def test_extraction_failure_does_not_replace_existing_cache_result(tmp_path, monkeypatch):
    timeline = _make_timeline(tmp_path)
    video = tmp_path / "media.mp4"
    video.write_bytes(b"stable media")
    monkeypatch.setattr(visual, "_probe", lambda _p: {
        "duration": Fraction(2), "fps": Fraction(30), "width": 32, "height": 32,
        "time_base": "1/30", "start_time": "0",
    })
    cache = OrderedDict()
    monkeypatch.setattr(visual, "extrair_frames_cinza", lambda _p, times, tamanho=32: [bytes(1024)] * len(times))
    result = visual.analyze_motion_visual_evidence(video, timeline, cache=cache)
    key, preserved = next(iter(cache.items()))
    monkeypatch.setattr(visual, "extrair_frames_cinza", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("decode")))

    with pytest.raises(RuntimeError, match="decode"):
        visual.analyze_motion_visual_evidence(
            video, timeline, config=visual.VisualEvidenceConfig(frame_size=40), cache=cache)

    assert cache[key] == preserved
    assert result["frames"]


def test_source_media_mapping_review_does_not_invalidate_confirmed_sequence_render(tmp_path, monkeypatch):
    timeline = _make_timeline(tmp_path)
    timeline = timeline.__class__(**{**timeline.__dict__, "compatibility": "review"})
    video = tmp_path / "media.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(visual, "_probe", lambda _p: {
        "duration": Fraction(2), "fps": Fraction(30), "width": 32, "height": 32,
        "time_base": "1/30", "start_time": "0",
    })
    monkeypatch.setattr(visual, "extrair_frames_cinza", lambda _p, times, tamanho=32: [bytes(1024)] * len(times))

    result = visual.analyze_motion_visual_evidence(video, timeline, validated_sequence_export=True)

    assert result["temporal_binding"]["status"] == "confirmed"
    assert result["temporal_binding"]["sequence_source_map_compatible"] is False
    assert any(frame["state"] == "candidate" for frame in result["frames"])


def test_fps_conversion_is_accepted_only_when_elapsed_video_duration_aligns(tmp_path):
    from motion_visual_evidence import _check_temporal_binding
    timeline = _make_timeline(tmp_path, duration=60, rate="30", ntsc="FALSE")
    valid = _check_temporal_binding({
        "duration": Fraction(2), "stream_duration": Fraction(2),
        "container_duration": Fraction(21, 10), "fps": Fraction(24000, 1001),
        "start_time": "0",
    }, timeline, True)
    assert valid["status"] == "confirmed"
    assert valid["fps_matches"] is False
    assert any("FPS do XML: 30" in reason and "23.976024" in reason for reason in valid["reasons"])

    invalid = _check_temporal_binding({
        "duration": Fraction(5, 2), "stream_duration": Fraction(5, 2),
        "container_duration": Fraction(5, 2), "fps": Fraction(30),
        "start_time": "0",
    }, timeline, True)
    assert invalid["status"] == "inconclusive"
    assert any("2.500000s" in reason and "0.500000s" in reason for reason in invalid["reasons"])

    container_offset = _check_temporal_binding({
        "duration": Fraction(2), "stream_duration": Fraction(2),
        "fps": Fraction(30), "start_time": None,
        "container_start_time": Fraction(1, 10),
    }, timeline, True)
    assert container_offset["status"] == "inconclusive"
    assert container_offset["mp4_start_time_seconds"] == {"numerator": 1, "denominator": 10}
    assert any("Início da faixa MP4" in reason for reason in container_offset["reasons"])
