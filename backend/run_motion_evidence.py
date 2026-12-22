"""Isolated operational runner for experimental Motion evidence (stages 3A-3C).

This CLI is deliberately not imported by the legacy briefing, API, queue, or UI.
It performs local processing only and writes an independent report bundle.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from fractions import Fraction
import json
import os
from pathlib import Path
import sys
import uuid

from motion_evidence_association import associate_motion_evidence
from motion_timeline import frame_to_timecode, parse_motion_timeline
from motion_visual_evidence import _mp4_provenance, analyze_motion_visual_evidence


def _read_json(path: Path) -> dict | list:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Não foi possível ler JSON válido em {path.name}: {exc}") from exc


def _load_transcript(path: Path, provenance_path: Path | None):
    if path.suffix.lower() != ".json":
        return path, _read_json(provenance_path) if provenance_path else None
    payload = _read_json(path)
    if isinstance(payload, dict) and "segments" in payload:
        if provenance_path:
            supplied = _read_json(provenance_path)
            if payload.get("provenance") not in (None, supplied):
                raise ValueError("A proveniência do JSON difere do arquivo --transcript-provenance.")
            return {"segments": payload["segments"], "provenance": supplied}, None
        return payload, None
    segments = payload if isinstance(payload, list) else payload.get("textSegments", []) if isinstance(payload, dict) else []
    provenance = _read_json(provenance_path) if provenance_path else None
    return segments, provenance


def _load_visual_evidence(path: Path, timeline, mp4_path: Path, asserted: bool) -> dict:
    evidence = _read_json(path)
    if not isinstance(evidence, dict) or evidence.get("schema_version") != 1:
        raise ValueError("Artefato visual ausente ou com versão não suportada.")
    if evidence.get("timeline_xml_provenance") != timeline.xml_provenance:
        raise ValueError("A evidência visual foi produzida para outro XML (proveniência divergente).")
    if evidence.get("mp4_provenance") != _mp4_provenance(mp4_path.resolve()):
        raise ValueError("A evidência visual foi produzida para outro MP4 ou versão do arquivo.")
    binding = evidence.get("temporal_binding", {})
    if asserted and not binding.get("caller_asserted_sequence_export"):
        raise ValueError("A evidência salva não registra a confirmação explícita MP4↔sequência.")
    return evidence


def _fraction(value: dict | int | str) -> Fraction:
    if isinstance(value, dict):
        return Fraction(int(value["numerator"]), int(value["denominator"]))
    return Fraction(value)


def _timecode(frame_value: dict | None, timeline, *, boundary: str) -> str:
    if not frame_value:
        return "REVISAR — alinhamento temporal não confirmado"
    frame = _fraction(frame_value)
    if frame.denominator != 1:
        return f"REVISAR — frame fracionário {frame.numerator}/{frame.denominator} ({boundary})"
    if timeline.timecode_convention not in {"non_drop_frame_assumed", "drop_frame"}:
        return f"REVISAR — convenção {timeline.timecode_convention}; frame {frame.numerator}"
    try:
        return frame_to_timecode(int(frame), timeline.sequence_rate,
                                 drop_frame=timeline.timecode_convention == "drop_frame")
    except ValueError:
        return f"REVISAR — frame {frame.numerator}"


def _classification(candidate: dict) -> str:
    matches = candidate.get("slide_candidates", [])
    if not matches:
        return "insuficiente"
    if any(match.get("match_kind") == "strong_lexical" for match in matches):
        return "forte (candidata lexical; não confirma slide)"
    if any(match.get("match_kind") == "thematic_or_weak" for match in matches):
        return "fraca/temática"
    return "insuficiente"


def build_report(timeline, visual: dict, association: dict, *, inputs: dict) -> dict:
    media = [{
        "name": Path(clip.media_path).name if clip.media_path else None,
        "identity": clip.media_identity,
        "sequence_interval_frames": {
            "start": clip.sequence_start_frame, "end_exclusive": clip.sequence_end_frame,
        },
        "source_in_frame": clip.media_in_frame,
        "source_out_frame": clip.media_out_frame,
        "mapping_supported": clip.source_mapping_supported,
    } for clip in timeline.clips]
    report_candidates = []
    for item in association.get("candidates", []):
        interval = item.get("sequence_interval_frames")
        start_frames = interval.get("start") if interval else None
        end_frames = interval.get("end") if interval else None
        speech = item.get("transcript_fragments", [])
        slide_matches = item.get("slide_candidates", [])
        visual_samples = item.get("visual_evidence", [])
        report_candidates.append({
            "timecode_start": _timecode(start_frames, timeline, boundary="inclusivo"),
            "timecode_end": _timecode(end_frames, timeline, boundary="exclusivo"),
            "interval_convention": "[início, fim) — fim é o limite exclusivo do intervalo",
            "sequence_interval_frames": interval,
            "speech": [part.get("text", "") for part in speech],
            "visual_group_id": item.get("visual_group_id"),
            "visual_evidence": visual_samples,
            "slide_candidates": [{
                "document_page_or_slide_number": match.get("document_page_or_slide_number"),
                "title": match.get("document_title"),
                "display_identity": match.get("display_identity", "unverified"),
                "match_kind": match.get("match_kind"),
                "lexical_evidence": match.get("text_evidence"),
            } for match in slide_matches],
            "classification": _classification(item),
            "state": item.get("state", "review_required"),
            # Even a clean lexical candidate does not prove which slide was displayed.
            "human_review_required": True,
            "reason": item.get("reason"),
            "alerts": list(dict.fromkeys(item.get("limitations_and_conflicts", []) + item.get("limitations", []))),
        })
    return {
        "schema_version": 1,
        "mode": "isolated_operational_experimental_3a_3c",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "inputs": inputs,
        "timeline": {
            "provenance": timeline.xml_provenance,
            "rate": timeline.sequence_rate.to_dict(),
            "duration_frames": timeline.sequence_duration_frames,
            "timecode_convention": timeline.timecode_convention,
            "compatibility": timeline.compatibility,
            "clips_and_media_provenance": media,
            "gaps": [gap.to_dict() for gap in timeline.gaps],
            "review_reasons": list(timeline.review_reasons),
        },
        "visual_evidence": visual,
        "association": association,
        "results": report_candidates,
        "policy": "Experimental evidence only. No slide identity or production instruction is confirmed.",
    }


def render_markdown(report: dict) -> str:
    lines = [
        "# Relatório experimental — associação de evidências",
        "",
        "> Evidência candidata para revisão humana. Não é briefing final nem confirmação de slide.",
        "",
        f"- Gerado (UTC): {report['created_at_utc']}",
        f"- XML: `{report['inputs']['xml']}`",
        f"- MP4: `{report['inputs']['mp4']}`",
        f"- Timeline: **{report['timeline']['compatibility']}**; timebase {report['timeline']['rate']['ticks_per_second']}",
        f"- Vínculo MP4↔sequência: **{report['visual_evidence'].get('temporal_binding', {}).get('status', 'indisponível')}**",
        f"- Alinhamento de transcrição: **{report['association'].get('transcript_alignment', 'review_required')}**",
        "",
        "## Candidatos",
    ]
    if not report["results"]:
        lines.extend(["", "Nenhum intervalo visual candidato foi produzido. Confira os alertas gerais."])
    for index, item in enumerate(report["results"], 1):
        start, end = item["timecode_start"], item["timecode_end"]
        lines.extend(["", f"### {index}. {start} → {end}", "",
                      f"- Grupo visual: `{item['visual_group_id'] if item['visual_group_id'] is not None else 'desconhecido'}`",
                      f"- Fala: {' '.join(item['speech']) or 'sem fala alinhada'}"])
        if item["slide_candidates"]:
            for slide in item["slide_candidates"]:
                label = slide["document_page_or_slide_number"] or "página desconhecida"
                title = f" — {slide['title']}" if slide.get("title") else ""
                lines.append(f"- Página/slide candidato: **{label}{title}** ({slide['match_kind']}; exibição não verificada)")
                evidence = slide.get("lexical_evidence") or {}
                lines.append(f"  - Evidência lexical: {', '.join(evidence.get('shared_terms', [])) or ('frase contínua' if evidence.get('phrase_match') else 'nenhuma')}")
        else:
            lines.append("- Página/slide: **REVISAR** — sem correspondência lexical suficiente.")
        lines.extend([f"- Classificação: **{item['classification']}**",
                      f"- Estado: **{item['state']}**; revisão humana: **{'obrigatória' if item['human_review_required'] else 'recomendada'}**"])
        for alert in item["alerts"]:
            lines.append(f"- Alerta: {alert}")
    lines.extend(["", "## Proveniência da mídia", ""])
    for source in report["timeline"]["clips_and_media_provenance"]:
        lines.append(f"- {source['name'] or 'mídia sem caminho'} — identidade `{source['identity'] or 'não verificada'}`, "
                     f"mapeamento {'compatível' if source['mapping_supported'] else 'para revisão'}, "
                     f"sequência [{source['sequence_interval_frames']['start']}, {source['sequence_interval_frames']['end_exclusive']}).")
    if report["timeline"]["gaps"]:
        lines.extend(["", "## Lacunas da timeline"])
        lines.extend(f"- Trilha {gap['track_index']}: frames [{gap['sequence_start_frame']}, {gap['sequence_end_frame']})."
                     for gap in report["timeline"]["gaps"])
    lines.extend(["", "## Alertas gerais"])
    general = list(report["timeline"]["review_reasons"])
    general += report["visual_evidence"].get("temporal_binding", {}).get("reasons", [])
    general += report["association"].get("limitations", [])
    lines.extend(f"- {message}" for message in dict.fromkeys(general))
    if not general:
        lines.append("- Nenhum alerta geral reportado; candidatos continuam experimentais e exigem validação humana.")
    lines.extend(["", "## Limitações", "",
                  "- Mudança visual não prova mudança de slide; não há OCR nem comparação com páginas renderizadas.",
                  "- A página do PDF/PPTX é índice do documento, não ordem comprovada de exibição.",
                  "- Amostras FFmpeg têm seek solicitado em milissegundos; PTS decodificado não é verificado.",
                  "- O vínculo temporal do MP4 exige a confirmação explícita do operador e compatibilidade de duração/FPS.",
                  "- A transcrição só é alinhada com proveniência compatível fornecida explicitamente; o par segmentos/proveniência não é assinado pelo cache.",
                  "- Este executor não altera o Briefing legado, jobs, fila ou interface.", ""])
    return "\n".join(lines)


def run_pipeline(*, xml_path: Path, mp4_path: Path, output_dir: Path,
                 transcript_path: Path | None = None, transcript_provenance_path: Path | None = None,
                 slide_path: Path | None = None, visual_evidence_path: Path | None = None,
                 confirm_mp4_sequence_export: bool = False) -> tuple[Path, Path]:
    xml_path, mp4_path = xml_path.resolve(), mp4_path.resolve()
    if not xml_path.is_file() or not mp4_path.is_file():
        raise ValueError("XML e MP4 devem existir e ser arquivos regulares.")
    timeline = parse_motion_timeline(xml_path)
    if visual_evidence_path:
        visual = _load_visual_evidence(visual_evidence_path.resolve(), timeline, mp4_path,
                                       confirm_mp4_sequence_export)
    else:
        visual = analyze_motion_visual_evidence(
            mp4_path, timeline, validated_sequence_export=confirm_mp4_sequence_export)
    transcript, transcript_provenance = None, None
    if transcript_path:
        transcript_path = transcript_path.resolve()
        if not transcript_path.is_file():
            raise ValueError("O arquivo de transcrição não existe.")
        transcript, transcript_provenance = _load_transcript(
            transcript_path, transcript_provenance_path.resolve() if transcript_provenance_path else None)
    if transcript_provenance_path and not transcript_path:
        raise ValueError("--transcript-provenance requer --transcript.")
    if slide_path:
        slide_path = slide_path.resolve()
        if not slide_path.is_file() or slide_path.suffix.lower() not in {".pdf", ".pptx"}:
            raise ValueError("O material deve ser um PDF ou PPTX existente.")
    association = associate_motion_evidence(
        timeline, visual, transcript_segments=transcript,
        transcript_provenance=transcript_provenance, slide_material_path=slide_path)
    report = build_report(timeline, visual, association, inputs={
        "xml": xml_path.name, "mp4": mp4_path.name,
        "transcript": transcript_path.name if transcript_path else None,
        "slide_material": slide_path.name if slide_path else None,
        "visual_evidence_reused": bool(visual_evidence_path),
    })

    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = output_dir / f"motion_evidence_{stamp}_{uuid.uuid4().hex[:8]}"
    run_dir.mkdir(exist_ok=False)
    json_path, markdown_path = run_dir / "report.json", run_dir / "report.md"
    _atomic_text(run_dir / "timeline.json", json.dumps(timeline.to_dict(), ensure_ascii=False, indent=2) + "\n")
    _atomic_text(run_dir / "visual_evidence.json", json.dumps(visual, ensure_ascii=False, indent=2) + "\n")
    _atomic_text(json_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    _atomic_text(markdown_path, render_markdown(report))
    return json_path, markdown_path


def _atomic_text(path: Path, content: str) -> None:
    temporary = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Executa localmente as evidências experimentais 3A–3C.")
    parser.add_argument("--xml", type=Path, required=True, help="XML FCP da sequência final.")
    parser.add_argument("--mp4", type=Path, required=True, help="MP4 final correspondente à sequência.")
    parser.add_argument("--transcript", type=Path, help="Transcrição JSON (preferencialmente envelope com proveniência) ou SRT.")
    parser.add_argument("--transcript-provenance", type=Path, help="JSON de proveniência correspondente; obrigatório para alinhar transcrição.")
    parser.add_argument("--slides", type=Path, help="Material de referência PDF ou PPTX.")
    parser.add_argument("--visual-evidence", type=Path, help="JSON 3B previamente salvo, se XML e MP4 ainda coincidirem.")
    parser.add_argument("--confirm-mp4-sequence-export", action="store_true",
                        help="Confirma que este MP4 é export da sequência indicada pelo XML; duração/FPS também serão conferidos.")
    parser.add_argument("--output-dir", type=Path, required=True, help="Diretório-base dos relatórios; cada execução cria subdiretório exclusivo.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        json_path, markdown_path = run_pipeline(
            xml_path=args.xml, mp4_path=args.mp4, output_dir=args.output_dir,
            transcript_path=args.transcript, transcript_provenance_path=args.transcript_provenance,
            slide_path=args.slides, visual_evidence_path=args.visual_evidence,
            confirm_mp4_sequence_export=args.confirm_mp4_sequence_export)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Falha no processamento experimental: {exc}", file=sys.stderr)
        return 2
    print(f"JSON: {json_path}")
    print(f"Markdown: {markdown_path}")
    print(f"Intermediários (reutilizável): {json_path.parent}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
