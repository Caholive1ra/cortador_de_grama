from fractions import Fraction

import pytest

from motion_timeline import (
    FrameRate,
    MotionTimelineError,
    frame_to_seconds,
    frame_to_timecode,
    timecode_to_frame,
    parse_motion_timeline,
    seconds_to_frames,
    sequence_frame_to_media_frame,
    transcript_seconds_to_sequence_frame,
)
from transcription_cache import TIMESTAMP_ORIGIN_AUDIO_ZERO


def _clip(clip_id, start, end, source_in, source_out, media_id, *, media_rate="30", extra=""):
    return (
        f'<clipitem id="{clip_id}"><enabled>TRUE</enabled><start>{start}</start><end>{end}</end>'
        f'<in>{source_in}</in><out>{source_out}</out><rate><timebase>30</timebase><ntsc>FALSE</ntsc></rate>'
        f'<file id="{media_id}"/>{extra}</clipitem>'
    )


def _xml(clips, *, seq_rate="30", seq_ntsc="FALSE", duration="100", file_nodes=None):
    file_nodes = file_nodes or (
        '<file id="a"><name>screen_a.mov</name><pathurl>file:///C:/media/screen_a.mov</pathurl>'
        '<rate><timebase>30</timebase><ntsc>FALSE</ntsc></rate></file>'
        '<file id="b"><name>screen_b.mov</name><pathurl>file:///C:/media/screen_b.mov</pathurl>'
        '<rate><timebase>30</timebase><ntsc>FALSE</ntsc></rate></file>'
    )
    return (
        '<xmeml><sequence><duration>' + duration + '</duration><rate><timebase>' + seq_rate
        + '</timebase><ntsc>' + seq_ntsc + '</ntsc></rate><media><video><track>' + clips
        + '</track></video></media>' + file_nodes + '</sequence></xmeml>'
    )


def test_integer_rate_multiple_media_gaps_and_exact_source_mapping(tmp_path):
    path = tmp_path / "timeline.xml"
    path.write_text(_xml(
        _clip("one", 0, 30, 30, 60, "a") + _clip("two", 40, 100, 0, 60, "b"),
    ), encoding="utf-8")

    timeline = parse_motion_timeline(path)

    assert timeline.compatibility == "compatible"
    assert len(timeline.clips) == 2
    assert timeline.gaps[0].sequence_start_frame == 30
    assert timeline.gaps[0].sequence_end_frame == 40
    assert sequence_frame_to_media_frame(timeline.clips[0], 15, timeline.sequence_rate) == 45
    assert frame_to_seconds(30, timeline.sequence_rate) == Fraction(1, 1)
    assert timeline.to_dict()["schema_version"] == 1
    assert "media_path" not in timeline.to_dict()["clips"][0]
    assert timeline.xml_provenance["fingerprint"]["algorithm"] == "sha256_full"
    assert str(path) not in str(timeline.xml_provenance)


def test_fractional_rate_and_fractional_source_frame_conversion(tmp_path):
    clip = (
        '<clipitem id="ntsc"><enabled>TRUE</enabled><start>0</start><end>30</end><in>0</in><out>24</out>'
        '<rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate><file id="a"/></clipitem>'
    )
    files = (
        '<file id="a"><name>camera.mov</name><pathurl>file:///C:/camera.mov</pathurl>'
        '<rate><timebase>24</timebase><ntsc>TRUE</ntsc></rate></file>'
    )
    path = tmp_path / "ntsc.xml"
    path.write_text(_xml(clip, seq_rate="30", seq_ntsc="TRUE", duration="30", file_nodes=files), encoding="utf-8")

    timeline = parse_motion_timeline(path)

    assert timeline.sequence_rate.ticks_per_second == Fraction(30000, 1001)
    assert frame_to_seconds(30, timeline.sequence_rate) == Fraction(1001, 1000)
    assert seconds_to_frames(Fraction(1001, 1000), timeline.sequence_rate) == 30
    assert sequence_frame_to_media_frame(timeline.clips[0], 15, timeline.sequence_rate) == 12
    assert frame_to_timecode(1800, timeline.sequence_rate) == "00:01:00:00"
    assert frame_to_timecode(1800, timeline.sequence_rate, drop_frame=True) == "00:01:00;02"


def test_transcript_segments_map_only_with_explicit_origin_and_media_offset(tmp_path):
    clip = _clip("offset", 100, 130, 30, 60, "a")
    path = tmp_path / "offset.xml"
    path.write_text(_xml(clip, duration="130"), encoding="utf-8")
    timeline = parse_motion_timeline(path)
    item = timeline.clips[0]

    mapped = transcript_seconds_to_sequence_frame(
        item, Fraction(3, 2), timeline.sequence_rate,
        timestamp_origin=TIMESTAMP_ORIGIN_AUDIO_ZERO,
        media_video_start_seconds=Fraction(1, 2),
    )

    assert mapped == 130
    with pytest.raises(MotionTimelineError, match="origin is incompatible"):
        transcript_seconds_to_sequence_frame(
            item, Fraction(1, 2), timeline.sequence_rate, timestamp_origin="unknown"
        )
    with pytest.raises(ValueError, match="outside the source interval"):
        transcript_seconds_to_sequence_frame(
            item, 3, timeline.sequence_rate, timestamp_origin=TIMESTAMP_ORIGIN_AUDIO_ZERO
        )


def test_rejects_ambiguous_speed_effect_and_in_out_mismatch(tmp_path):
    clip = _clip("retimed", 0, 30, 0, 15, "a", extra="<filter><effect><name>Time Remapping</name></effect></filter>")
    path = tmp_path / "retimed.xml"
    path.write_text(_xml(clip, duration="30"), encoding="utf-8")

    timeline = parse_motion_timeline(path)

    assert timeline.compatibility == "review"
    assert not timeline.clips[0].source_mapping_supported
    assert any("speed/time-remap" in reason.lower() for reason in timeline.review_reasons)
    with pytest.raises(MotionTimelineError, match="incompatible"):
        sequence_frame_to_media_frame(timeline.clips[0], 10, timeline.sequence_rate)

    duration_mismatch = tmp_path / "duration-mismatch.xml"
    duration_mismatch.write_text(_xml(_clip("mismatch", 0, 30, 0, 15, "a"), duration="30"), encoding="utf-8")
    mismatch_map = parse_motion_timeline(duration_mismatch)
    assert any("durations differ" in reason for reason in mismatch_map.review_reasons)


def test_missing_in_out_is_preserved_as_review_not_guessed(tmp_path):
    clip = '<clipitem id="missing"><start>0</start><end>30</end><rate><timebase>30</timebase></rate><file id="a"/></clipitem>'
    path = tmp_path / "missing-inout.xml"
    path.write_text(_xml(clip, duration="30"), encoding="utf-8")

    timeline = parse_motion_timeline(path)

    assert timeline.compatibility == "review"
    assert timeline.clips[0].media_in_frame is None
    assert any("in/out is missing" in item for item in timeline.clips[0].review_reasons)


def test_detects_transitions_and_nested_sequences(tmp_path):
    clip = _clip("nested", 0, 30, 0, 30, "a", extra="<sequence><media/></sequence>")
    transition = '<transitionitem><start>10</start><end>12</end></transitionitem>'
    path = tmp_path / "nested.xml"
    path.write_text(_xml(clip + transition, duration="30"), encoding="utf-8")

    timeline = parse_motion_timeline(path)

    assert timeline.compatibility == "review"
    assert any("Nested sequences" in reason for reason in timeline.review_reasons)
    assert any("Transitions" in reason for reason in timeline.review_reasons)


def test_drop_frame_xml_maps_labels_without_removing_video_frames(tmp_path):
    path = tmp_path / "drop-frame.xml"
    path.write_text(
        '<xmeml><sequence><duration>30</duration><rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>'
        '<timecode><displayformat>DF</displayformat></timecode><media><video><track/></video></media>'
        '</sequence></xmeml>', encoding="utf-8",
    )
    timeline = parse_motion_timeline(path)
    assert timeline.timecode_convention == "drop_frame"
    assert timeline.compatibility == "review"  # Empty fixture has no active video clips.
    assert not any("Drop-frame" in reason for reason in timeline.review_reasons)


def test_smpte_drop_frame_boundaries_and_inverse():
    rate = FrameRate(30, True)
    cases = {
        1798: "00:00:59;28",
        1800: "00:01:00;02",
        17982: "00:10:00;00",
        107892: "01:00:00;00",
    }
    for frame, label in cases.items():
        assert frame_to_timecode(frame, rate, drop_frame=True) == label
        assert timecode_to_frame(label, rate, drop_frame=True) == frame
    with pytest.raises(ValueError, match="skipped"):
        timecode_to_frame("00:01:00;00", rate, drop_frame=True)
    assert timecode_to_frame("00:01:00:00", rate) == 1800


def test_df_timecode_start_string_is_preserved(tmp_path):
    path = tmp_path / "df-origin.xml"
    path.write_text(
        '<xmeml><sequence><duration>30</duration><rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>'
        '<timecode><string>01:00:00;00</string><displayformat>DF</displayformat></timecode>'
        '<media><video><track/></video></media></sequence></xmeml>', encoding="utf-8",
    )
    timeline = parse_motion_timeline(path)
    assert timeline.timecode_start_frame == 107892
    assert frame_to_timecode(timeline.timecode_start_frame, timeline.sequence_rate, drop_frame=True) == "01:00:00;00"


@pytest.mark.parametrize("xml", [
    '<xmeml><sequence><duration>10</duration><media/></sequence></xmeml>',
    '<xmeml><sequence><duration>nope</duration><rate><timebase>30</timebase></rate></sequence></xmeml>',
    '<xmeml><sequence><duration>10</duration><rate><timebase>0</timebase></rate><media/></sequence></xmeml>',
])
def test_rejects_incomplete_timeline_headers(tmp_path, xml):
    path = tmp_path / "incomplete.xml"
    path.write_text(xml, encoding="utf-8")
    with pytest.raises(MotionTimelineError):
        parse_motion_timeline(path)


def test_current_motion_briefing_fixtures_keep_legacy_parser_compatibility(tmp_path):
    from motion_briefing import _ler_intervalos_tela

    path = tmp_path / "legacy.xml"
    path.write_text(
        '<xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track>'
        '<clipitem><start>60</start><end>90</end><file id="a"/></clipitem></track></video></media>'
        '<file id="a"><name>TELA_CAP02.mp4</name></file></sequence></xmeml>',
        encoding="utf-8",
    )
    fps, sources, intervals = _ler_intervalos_tela(path, "tela_cap02")
    assert fps == 30
    assert sources == ["TELA_CAP02.mp4"]
    assert intervals == [{"start": 2.0, "end": 3.0, "source": "TELA_CAP02.mp4"}]
