"""End-to-end synthetic metering -> disabled XML; no remote inference."""
import json
import math
import wave
import xml.etree.ElementTree as ET
from fractions import Fraction

import numpy as np
import pytest

from logic_engine import resolver_configuracao_decupagem
from silence_analysis import inspect_audio, plan_silence, verify_xml, summarize_report
from xml_generator import gerar_fcp_xml, seconds_to_frames, frame_rate_fraction

RATE = 16000


def fixture_audio(path, blocks, channels=1, antiphase=False):
    chunks = []
    for seconds, level in blocks:
        t = np.arange(round(seconds * RATE)) / RATE
        signal = np.zeros(len(t)) if level is None else math.sqrt(2) * 10 ** (level / 20) * np.sin(2*np.pi*1000*t)
        samples = np.trunc(signal * 32768).astype("<i2")
        data = np.stack([samples if i == 0 or not antiphase else -samples for i in range(channels)], axis=1)
        chunks.append(data)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels); wav.setsampwidth(2); wav.setframerate(RATE)
        wav.writeframes(np.concatenate(chunks).tobytes())
    return dict(path=str(path), wav_path=str(path), name=path.name, duration=sum(d for d, _ in blocks),
                fps=30, width=1920, height=1080, offset_seconds=0)


def plan(source, config=None, fps=30, transcript=None, sources=None):
    duration = source["duration"]
    # Known words protect endpoints; their absence in the middle is never the acoustic evidence.
    transcript = transcript if transcript is not None else [dict(start=0, end=.1, text="inicio"), dict(start=duration-.1, end=duration, text="fim")]
    segments = [dict(start=0, end=duration, text="fonte", enabled=True, reason="fala_util")]
    return plan_silence(segments, transcript, sources or [source], duration, fps,
                        resolver_configuracao_decupagem("equilibrada", config), vad=False)


@pytest.mark.parametrize("level", [-60, -45, -37, -36, -35, -25, -10, None])
def test_manual_threshold_measured_and_disabled_xml(tmp_path, level):
    source = fixture_audio(tmp_path / "known.wav", [(2, level)])
    output, _, report = plan(source)
    row = report["intervals"][0]
    if level is not None:
        assert row["max_window_rms_dbfs"] == pytest.approx(level, abs=.3)
    else:
        assert row["max_window_rms_dbfs"] is None and row["digital_silence"]
    quiet = level is None or level <= -36
    assert bool(report["planned_disabled"]) == quiet
    xml = tmp_path / "result.xml"
    gerar_fcp_xml(output, [source], str(xml), 30, 2)
    root = ET.parse(xml)
    verify_xml(report, root, 30)
    assert not report["planned_not_disabled_in_xml"]
    assert not report["unexpected_xml_disabled"]
    assert not report["accidental_gaps"]
    assert root.findtext("./sequence/duration") == "60"
    assert any(c.findtext("enabled") == "FALSE" for c in root.findall(".//clipitem")) == quiet
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("seconds", [1, 2, 5, 10])
def test_long_silence_with_brief_loud_sound_is_not_rejected_wholesale(tmp_path, seconds):
    source = fixture_audio(tmp_path / "split.wav", [(seconds, -45), (.04, -10), (seconds, -45)])
    output, _, report = plan(source)
    assert len(report["planned_disabled"]) == 2
    for a, b in report["planned_disabled"]:
        assert b <= seconds or a >= seconds+.04
    assert all(s["enabled"] for s in output if s["start"] < seconds+.04 and s["end"] > seconds)


def test_manual_threshold_has_no_adaptive_floor_override(tmp_path):
    source = fixture_audio(tmp_path / "floor.wav", [(5, -60), (5, -37)])
    _, _, report = plan(source)
    assert len(report["planned_disabled"]) == 1
    assert report["planned_disabled"][0][1] > 9
    _, _, stricter = plan(source, {"silence_threshold_dbfs": -45})
    assert all(b <= 5 for a, b in stricter["planned_disabled"])


@pytest.mark.parametrize("channels,antiphase", [(1, False), (2, False), (2, True), (4, False)])
def test_channel_energy_never_cancels(tmp_path, channels, antiphase):
    source = fixture_audio(tmp_path / "channels.wav", [(2, -25)], channels, antiphase)
    _, _, report = plan(source)
    assert report["planned_disabled"] == []
    assert report["audio_sources"][0]["channels"] == channels


def test_single_active_stereo_channel_is_protected(tmp_path):
    source = fixture_audio(tmp_path / "one_channel.wav", [(2, -35)], 2)
    with wave.open(source["path"], "rb") as wav:
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").reshape(-1, 2).copy()
    samples[:, 0] = 0
    with wave.open(source["path"], "wb") as wav:
        wav.setnchannels(2); wav.setsampwidth(2); wav.setframerate(RATE); wav.writeframes(samples.tobytes())
    assert not plan(source)[2]["planned_disabled"]


def test_vad_only_adds_protection_and_ambient_noise_does_not_authorize_loud_cuts(tmp_path, monkeypatch):
    source = fixture_audio(tmp_path / "quiet_voice.wav", [(2, -45)])
    import faster_whisper.vad
    monkeypatch.setattr(faster_whisper.vad, "get_vad_model", lambda: lambda samples: np.ones(math.ceil(len(samples)/512)))
    result, _, report = plan_silence([dict(start=0, end=2, enabled=True)], [dict(start=0, end=.1)],
                                    [source], 2, 30, resolver_configuracao_decupagem(), vad=True)
    assert not report["planned_disabled"]
    assert all(s["enabled"] for s in result)
    assert "local_VAD" in report["intervals"][0]["voice_evidence"]


def test_transient_short_words_and_pedagogical_protection(tmp_path):
    source = fixture_audio(tmp_path / "breath.wav", [(5, -45)])
    # Subthreshold speech/breath is explicitly protected by word timestamps.
    transcript = [dict(start=0, end=.1), dict(start=2, end=2.08), dict(start=4.9, end=5)]
    _, _, report = plan(source, transcript=transcript)
    assert len(report["planned_disabled"]) == 2
    assert all(b <= 2 or a >= 2.08 for a, b in report["planned_disabled"])
    segments = [dict(start=0, end=5, enabled=True, reason="direcao_editorial_manter")]
    assert not plan_silence(segments, transcript, [source], 5, 30, resolver_configuracao_decupagem(), vad=False)[2]["planned_disabled"]


def test_repeated_short_islands_never_merge_through_audio(tmp_path):
    source = fixture_audio(tmp_path / "islands.wav", [(d, level) for _ in range(10) for d, level in [(1, -60), (.04, -25)]])
    _, _, report = plan(source)
    assert len(report["planned_disabled"]) == 10
    for a, b in report["planned_disabled"]:
        assert b-a >= .5
        assert not any(a < r["sequence_end"] and b > r["sequence_start"]
                       for r in report["intervals"] if r["acoustic_class"] != "candidate")


@pytest.mark.parametrize("display", ["DF", "NDF"])
def test_ntsc_multicamera_source_coordinates_and_xml_audit(tmp_path, display):
    fps = 29.97
    source = fixture_audio(tmp_path / "ntsc.wav", [(1, -25), (2, -45), (1, -25)])
    output, _, report = plan(source, fps=fps)
    sources = [dict(source, name="PGM", label="PGM", fps=fps),
               dict(source, name="camera", label="camera", fps=25, offset_seconds=.37)]
    xml = tmp_path / f"ntsc_{display}.xml"
    gerar_fcp_xml(output, sources, str(xml), fps, 4, fontes_audio=[source])
    tree = ET.parse(xml)
    # DF/NDF is a display convention; actual time is always rational 30000/1001.
    tc = ET.SubElement(tree.find("sequence"), "timecode")
    ET.SubElement(tc, "displayformat").text = display
    verify_xml(report, tree, fps)
    assert not report["planned_not_disabled_in_xml"]
    assert not report["unexpected_xml_disabled"]
    assert not report["accidental_gaps"]
    assert frame_rate_fraction(fps) == Fraction(30000, 1001)
    assert seconds_to_frames(3600, fps) == 107892
    for a, b in report["planned_disabled"]:
        assert a >= 1 and b <= 3
    tracks = tree.findall("./sequence/media/video/track")
    audio = tree.findall("./sequence/media/audio/track/clipitem")
    assert [(c.findtext("start"), c.findtext("end"), c.findtext("enabled")) for c in tracks[0].findall("clipitem")] == [
        (c.findtext("start"), c.findtext("end"), c.findtext("enabled")) for c in audio]
    for c in audio:
        assert c.findtext("start") == c.findtext("in")
    summary = summarize_report(report, 4)
    assert summary["removed_seconds"] == 0
    assert summary["estimated_final_seconds"] == 4


def test_actual_output_master_overrides_quiet_pgm(tmp_path):
    pgm = fixture_audio(tmp_path / "pgm.wav", [(4, -60)])
    master = fixture_audio(tmp_path / "master.wav", [(4, -25)])
    assert not plan(pgm, sources=[master])[2]["planned_disabled"]
    _, _, report = plan(master, sources=[pgm, master])
    assert not report["planned_disabled"]  # audio follows camera: protect every possible active source


@pytest.mark.parametrize("value", [-120, 1, float("nan"), float("inf"), True])
def test_reject_invalid_manual_threshold(value):
    with pytest.raises(ValueError):
        resolver_configuracao_decupagem(custom={"silence_threshold_dbfs": value})


def test_missing_analysis_is_not_silence_and_cached_silence_is_revalidated():
    segments = [dict(start=0, end=5, enabled=False, reason="silencio")]
    output, _, report = plan_silence(segments, [dict(start=0, end=.1)], [], 5, 30,
                                   resolver_configuracao_decupagem(), vad=False)
    assert all(s["enabled"] for s in output)
    assert report["missing_master_coverage"] == [(0., 5)]


def test_ffmpeg_extraction_preserves_channels_and_manual_gain(tmp_path, monkeypatch):
    from silence_analysis import analyze_output_audio
    import faster_whisper.vad
    monkeypatch.setattr(faster_whisper.vad, "get_vad_model", lambda: lambda samples: np.zeros(math.ceil(len(samples)/512)))
    source = fixture_audio(tmp_path / "external_master.wav", [(1, -35), (2, -45), (1, -25)], 2, True)
    output, _, report = analyze_output_audio(
        [dict(start=0, end=4, enabled=True)], [dict(start=0, end=.1), dict(start=3.9, end=4)],
        [source], 4, 30, resolver_configuracao_decupagem())
    assert not report["source_failures"]
    assert report["audio_sources"][0]["channels"] == 2
    assert report["audio_sources"][0]["path"] == source["path"]
    assert report["intervals"][0]["max_window_rms_dbfs"] == pytest.approx(-35, abs=.1)
    assert len(report["planned_disabled"]) == 1
    assert all(a >= 1 and b <= 3 for a, b in report["planned_disabled"])
    xml = tmp_path / "extracted.xml"
    gerar_fcp_xml(output, [source], str(xml), 30, 4)
    verify_xml(report, ET.parse(xml), 30)
    assert not report["planned_not_disabled_in_xml"]
    assert all(not r["xml_disabled"] for r in report["intervals"] if r["acoustic_class"] != "candidate")


def test_transient_guard_and_breath_noise_levels(tmp_path):
    source = fixture_audio(tmp_path / "noise.wav", [(2, None)])
    rng = np.random.default_rng(42)
    # Synthetic breath-shaped noise: its changing envelope does not supersede metering.
    samples = rng.uniform(-1, 1, 2*RATE) * np.linspace(.2, 1, 2*RATE)
    samples *= 10**(-45/20) / np.sqrt(np.mean(samples*samples))
    samples[RATE] = .1  # 1-sample transient: window RMS remains below -36, peak is protected.
    with wave.open(source["path"], "wb") as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(RATE)
        wav.writeframes(np.trunc(samples*32768).astype("<i2").tobytes())
    _, _, report = plan(source)
    guard = [r for r in report["intervals"] if r["acoustic_class"] == "transient_guard"]
    assert guard and not any(r["planned_disabled"] for r in guard)
    assert report["planned_disabled"]


def test_residual_audit_uses_actual_xml_not_only_plan(tmp_path):
    source = fixture_audio(tmp_path / "residual.wav", [(5, -45)])
    _, _, report = plan(source)
    xml = tmp_path / "not_applied.xml"
    gerar_fcp_xml([dict(start=0, end=5, enabled=True)], [source], str(xml), 30, 5)
    verify_xml(report, ET.parse(xml), 30)
    assert report["planned_not_disabled_in_xml"]
    assert report["intervals"][0]["residual_candidates"] == [[0., 5.]]
    assert "planned_but_not_disabled_in_xml" in report["intervals"][0]["preservation_reasons"]


def test_process_payload_to_external_master_and_diagnostic(tmp_path, monkeypatch):
    import main
    import faster_whisper.vad
    from audio_sync import SyncResult
    pgm = fixture_audio(tmp_path / "pgm.wav", [(4, -60)])
    master = fixture_audio(tmp_path / "master.wav", [(1, -35), (2, -45), (1, -25)])
    monkeypatch.setattr(main, "obter_metadados", lambda path: dict(pgm))
    monkeypatch.setattr(main, "obter_metadados_audio", lambda path: dict(master))
    monkeypatch.setattr(main, "sincronizar_audio", lambda *args, **kwargs: SyncResult(0, .99, 0, 5))
    monkeypatch.setattr(main, "get_or_transcribe", lambda *args: ([
        dict(start=0, end=.1, text="inicio"), dict(start=3.9, end=4, text="fim")], False))
    monkeypatch.setattr(faster_whisper.vad, "get_vad_model", lambda: lambda samples: np.zeros(math.ceil(len(samples)/512)))
    response = main.process_media(main.MediaRequest(pgm_path=pgm["path"], audio_path=master["path"],
        silence_config={"silence_threshold_dbfs": -40}))
    report = json.loads(open(response["silence_diagnostic_path"], encoding="utf-8").read())["silence_diagnostics"]
    assert report["config"]["silence_threshold_dbfs"] == -40
    assert report["audio_sources"][0]["path"] == master["path"]
    assert report["planned_disabled"] and not report["planned_not_disabled_in_xml"]
    assert all(a >= 1 and b <= 3 for a, b in report["planned_disabled"])
    assert response["silence_audit"]["removed_seconds"] == 0
