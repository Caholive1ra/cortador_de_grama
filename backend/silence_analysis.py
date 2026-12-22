"""Local silence proposals. Source/sequence coordinates stay unchanged (disabled only)."""
import math
import wave
from contextlib import ExitStack
from fractions import Fraction

import numpy as np

from xml_generator import frame_rate_fraction, seconds_to_frames

VERSION = "manual-dbfs-v2"
WINDOW_SECONDS = .02


def dbfs(value):
    # JSON null denotes digital silence, not an invented finite measurement.
    return 20 * math.log10(value) if value > 0 else None


def merge(intervals):
    result = []
    for a, b in sorted(intervals):
        if b <= a:
            continue
        if result and a <= result[-1][1] + 1e-9:
            result[-1] = (result[-1][0], max(b, result[-1][1]))
        else:
            result.append((a, b))
    return result


def subtract(intervals, protected):
    result = []
    protected = merge(protected)
    j = 0
    for a, b in intervals:
        while j < len(protected) and protected[j][1] <= a:
            j += 1
        cursor, k = a, j
        while k < len(protected) and protected[k][0] < b:
            x, y = protected[k]
            if x > cursor + 1e-9:
                result.append((cursor, min(x, b)))
            cursor = max(cursor, y)
            k += 1
        if cursor < b - 1e-9:
            result.append((cursor, b))
    return result


def inspect_audio(source, threshold, vad=True):
    """20 ms RMS per channel; never downmix. Transient guard: peak > limit + 12 dB."""
    runs, voices = [], []
    status = "disabled_for_fixture" if not vad else "available"
    model = None
    if vad:
        try:
            from faster_whisper.vad import get_vad_model
            model = get_vad_model()  # Bundled ONNX, no downloads.
        except Exception as exc:
            status = "unavailable: " + type(exc).__name__
    with wave.open(str(source["wav_path"]), "rb") as wav:
        rate, channels = wav.getframerate(), wav.getnchannels()
        if wav.getsampwidth() != 2 or rate != 16000:
            raise ValueError("Silence analysis requires PCM16 / 16000 Hz, with channels preserved.")
        size = round(rate * WINDOW_SECONDS)
        offset = float(source.get("offset_seconds", 0))
        cursor = 0
        while raw := wav.readframes(rate * 60):
            data = np.frombuffer(raw, dtype="<i2").reshape(-1, channels).astype(np.float64) / 32768
            if model is not None:
                try:
                    for channel in range(channels):
                        samples = data[:, channel].astype(np.float32)
                        scores = np.asarray(model(np.pad(samples, (0, (-len(samples)) % 512)))).reshape(-1)
                        for i in np.flatnonzero(scores >= .35):
                            a = offset + (cursor + int(i) * 512) / rate
                            b = offset + (cursor + min(len(samples), (int(i) + 1) * 512)) / rate
                            voices.append((a, b))
                except Exception as exc:
                    status = "unavailable: " + type(exc).__name__
                    model = None
            for start in range(0, len(data), size):
                block = data[start:start + size]
                rms = float(np.sqrt(np.mean(block * block, axis=0)).max())
                peak = float(np.abs(block).max())
                level, peak_level = dbfs(rms), dbfs(peak)
                quiet = (level is None or level <= threshold) and (peak_level is None or peak_level <= threshold + 12)
                reason = "candidate" if quiet else "above_manual_threshold" if level is not None and level > threshold else "transient_guard"
                a = offset + (cursor + start) / rate
                b = offset + (cursor + start + len(block)) / rate
                if runs and runs[-1]["reason"] == reason:
                    runs[-1]["end"] = b
                    runs[-1]["rms"] = max(runs[-1]["rms"], rms)
                    runs[-1]["peak"] = max(runs[-1]["peak"], peak)
                else:
                    runs.append(dict(start=a, end=b, reason=reason, rms=rms, peak=peak))
            cursor += len(data)
    return runs, merge(voices), dict(
        path=source.get("path"), name=source.get("name"), stream="0:a:0",
        channels=channels, sample_rate=rate, offset_seconds=offset,
        analysis_gain_db=0, normalization=False, channel_policy="maximum_RMS_no_downmix",
        filters="timestamp alignment; resample 16000 Hz; PCM16", vad=status,
    )


def plan_silence(segments, transcript, sources, duration, fps, config, cameras=None, vad=True):
    """Revalidate cached/semantic silence proposals against actual output audio sources."""
    threshold = config["silence_threshold_dbfs"]
    reports, audio_protected, voice_protected, coverage = [], [], [], []
    analyses = []
    rate = frame_rate_fraction(fps)
    for index, source in enumerate(sources):
        original_offset = float(source.get("offset_seconds", 0.))
        source = dict(source, offset_seconds=float(seconds_to_frames(original_offset, fps) / rate))
        runs, voices, identity = inspect_audio(source, threshold, vad=vad)
        identity["requested_offset_seconds"] = original_offset
        analyses.append(identity)
        voice_protected.extend(voices)
        for run in runs:
            a, b = max(0., run["start"]), min(duration, run["end"])
            if b <= a:
                continue
            if index == 0:
                coverage.append((a, b))
            if run["reason"] != "candidate":
                audio_protected.append((a, b))
            reports.append(dict(
                source_index=index, source_start=a - identity["offset_seconds"],
                source_end=b - identity["offset_seconds"], sequence_start=a, sequence_end=b,
                original_seconds=b-a, max_window_rms_dbfs=dbfs(run["rms"]),
                peak_dbfs=dbfs(run["peak"]), digital_silence=run["rms"] == 0,
                metric="maximum channel RMS", window_ms=20, threshold_dbfs=threshold,
                acoustic_class=run["reason"], planned_disabled=[], xml_disabled=[],
                actually_removed=None, voice_evidence=[], preservation_reasons=[],
            ))
    missing = subtract([(0., duration)], merge(coverage))
    words = []
    for segment in transcript:
        for word in segment.get("words") or [segment]:
            words.append((float(word["start"]), float(word["end"])))
    if not transcript:
        words = [(0., duration)]
    # Explicit pedagogical/review protection survives acoustic detection.
    editorial = [(float(s["start"]), float(s["end"])) for s in segments
                 if s.get("enabled", True) and (s.get("reason") == "direcao_editorial_manter"
                 or (s.get("review") and s.get("reason") == "fala_util"))]
    semantic = [(float(s["start"]), float(s["end"])) for s in segments
                if not s.get("enabled", True) and s.get("reason") != "silencio"]
    # No bridging over a protected window, however short it is.
    candidates = subtract([(0., duration)], merge(audio_protected + missing))
    safe = subtract(candidates, merge(words + voice_protected + editorial + semantic))
    rate = frame_rate_fraction(fps)
    after, before = config["protect_after_ms"] / 1000, config["protect_before_ms"] / 1000
    extra = max(0., config["desired_pause_ms"] / 1000 - after - before) / 2
    cuts, decisions = [], []
    for a, b in safe:
        # Inward quantization: neither endpoint can expand into protected audio.
        x = math.ceil(Fraction(str(a + after + extra)) * rate)
        y = math.floor(Fraction(str(b - before - extra)) * rate)
        reason = "silence_disabled"
        if b - a + 1e-9 < config["silence_min_ms"] / 1000:
            reason = "below_minimum_duration"
        elif y - x < 2:
            reason = "margins_or_frame_guard"
        else:
            cuts.append((float(x / rate), float(y / rate)))
        decisions.append(dict(sequence_start=a, sequence_end=b, reason=reason,
                              margins_before_ms=before * 1000, margins_after_ms=after * 1000,
                              preserved_pause_ms=config["desired_pause_ms"],
                              planned_disabled=list(cuts[-1]) if reason == "silence_disabled" else None))
    cuts = merge(cuts)
    output, new_cameras = [], [] if cameras is not None else None
    # Split only at real proposal boundaries. Keep every source coordinate.
    for i, original in enumerate(segments):
        s = dict(original)
        if s.get("reason") == "silencio":
            s.update(enabled=True, track="V2", reason="silence_revalidated", review=False)
        a, b = float(s["start"]), float(s["end"])
        boundaries = sorted({a, b, *(t for x, y in cuts for t in (x, y) if a < t < b)})
        for x, y in zip(boundaries, boundaries[1:]):
            item = dict(s, start=x, end=y)
            if any(c <= x + 1e-9 and d >= y - 1e-9 for c, d in cuts):
                item.update(enabled=False, track="V1", reason="silencio", review=False)
            output.append(item)
            if new_cameras is not None:
                new_cameras.append(cameras[i])
    for row in reports:
        a, b = row["sequence_start"], row["sequence_end"]
        row["planned_disabled"] = [[max(a, x), min(b, y)] for x, y in cuts if x < b and y > a]
        row["voice_evidence"] = [label for spans, label in ((words, "transcript"), (voice_protected, "local_VAD"))
                                 if any(x < b and y > a for x, y in spans)]
        row["preservation_reasons"] = ([row["acoustic_class"]] if row["acoustic_class"] != "candidate" else [])
        for spans, label in ((words, "transcript_protection"), (voice_protected, "VAD_protection"),
                             (editorial, "editorial_protection"), (missing, "missing_master_coverage"),
                             (audio_protected, "protected_other_channel_or_source"), (semantic, "separate_editorial_proposal")):
            if any(x < b and y > a for x, y in spans):
                row["preservation_reasons"].append(label)
        row["decisions"] = [d for d in decisions if d["sequence_start"] < b and d["sequence_end"] > a]
        row["residual_candidates"] = [list(span) for span in subtract([(a, b)], cuts)
                                      if row["acoustic_class"] == "candidate" and span[1]-span[0] + 1e-9 >= config["silence_min_ms"] / 1000]
        if row["residual_candidates"] and not row["preservation_reasons"]:
            row["preservation_reasons"].append("margins_minimum_duration_or_frame_guard")
    report = dict(version=VERSION, mode="disabled_only_original_coordinates", config=config,
                  audio_sources=analyses, intervals=reports, decisions=decisions,
                  planned_disabled=[list(c) for c in cuts], actual_removals_verified=False,
                  audit_basis="XML disabled state; final rendered audio unavailable",
                  missing_master_coverage=missing,
                  other_editorial_disabled=[list(c) for c in semantic])
    return output, new_cameras, report


def analyze_output_audio(segments, transcript, sources, duration, fps, config, cameras=None):
    from media_utils import extrair_audio_silencio
    failures = []
    with ExitStack() as stack:
        extracted = []
        for source in sources:
            try:
                path = stack.enter_context(extrair_audio_silencio(
                    source["path"], source.get("video_start", source.get("audio_start", 0.))))
                extracted.append(dict(source, wav_path=path))
            except Exception as exc:
                failures.append(dict(path=source["path"], error=str(exc)))
        if failures:
            extracted = []  # No evidence can authorize silence disablings on a failed source.
        result, mapped_cameras, report = plan_silence(
            segments, transcript, extracted, duration, fps, config, cameras=cameras)
    report["source_failures"] = failures
    report["transcript_source"] = "PGM (additional protection only)"
    report["source_selection"] = "output master; union of possible active sources when audio follows camera"
    return result, mapped_cameras, report


def verify_xml(report, xml_tree, fps):
    """Compare interval coverage, not just total duration; leave Premiere removal unverified."""
    rate = float(frame_rate_fraction(fps))
    clips = [(int(c.findtext("start"))/rate, int(c.findtext("end"))/rate,
              c.findtext("enabled", "TRUE").upper() != "FALSE")
             for c in xml_tree.findall(".//clipitem")]
    duration = int(xml_tree.findtext("./sequence/duration", "0")) / rate
    edges = sorted({0., duration, *(t for a, b, _ in clips for t in (a, b))})
    disabled, gaps = [], []
    for a, b in zip(edges, edges[1:]):
        covering = [enabled for x, y, enabled in clips if x <= a and y >= b]
        if not covering:
            gaps.append((a, b))
        elif not any(covering):
            disabled.append((a, b))
    disabled = merge(disabled)
    for row in report["intervals"]:
        a, b = row["sequence_start"], row["sequence_end"]
        row["xml_disabled"] = [[max(a, x), min(b, y)] for x, y in disabled if x < b and y > a]
        row["residual_candidates"] = [list(span) for span in subtract([(a, b)], disabled)
                                      if row["acoustic_class"] == "candidate" and
                                      span[1]-span[0] + 1e-9 >= report["config"]["silence_min_ms"] / 1000]
        if subtract(row["planned_disabled"], disabled):
            row["preservation_reasons"].append("planned_but_not_disabled_in_xml")
    report["xml_disabled"] = disabled
    report["planned_not_disabled_in_xml"] = subtract(report["planned_disabled"], disabled)
    report["unexpected_xml_disabled"] = subtract(disabled, merge(report["planned_disabled"] + report["other_editorial_disabled"]))
    report["accidental_gaps"] = gaps
    report["xml_verified"] = True
    return report


def summarize_report(report, duration):
    planned = sum(b-a for a, b in report["planned_disabled"])
    residual = [dict(source_index=r["source_index"], sequence_start=a, sequence_end=b,
                     reasons=r["preservation_reasons"])
                for r in report["intervals"] for a, b in r["residual_candidates"]]
    reasons = {}
    for item in residual:
        for reason in item["reasons"]:
            reasons[reason] = reasons.get(reason, 0) + 1
    return dict(
        audit_basis="xml_disabled_only; final_render_unavailable", original_seconds=duration,
        estimated_final_seconds=duration, estimated_if_all_approved_seconds=round(duration-planned, 3),
        removed_seconds=0, silences_removed=0, pauses_reduced=0, reduction_percent=0,
        planned_disabled_seconds=round(planned, 3), planned_silence_intervals=len(report["planned_disabled"]),
        silences_identified=sum(r["acoustic_class"] == "candidate" for r in report["intervals"]),
        residual_silences=len(residual), preservation_reasons=reasons, preserved_intervals=len(residual),
        residual_intervals_in_result_sequence=residual,
        plan_xml_divergence_seconds=(round(sum(b-a for a, b in report.get("planned_not_disabled_in_xml", [])), 6)
                                     if report.get("xml_verified") else None),
        planned_source_to_sequence_mapping="identity (disabled only)",
        configuration=report["config"],
    )
