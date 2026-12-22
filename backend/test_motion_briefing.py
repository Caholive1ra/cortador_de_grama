import json
import csv
import sys
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from motion_briefing import gerar_briefing


def _pptx(path):
    with ZipFile(path, "w") as archive:
        archive.writestr("ppt/slides/slide1.xml", '<p:sld xmlns:p="p" xmlns:a="a"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Arquitetura RAG</a:t></a:r></a:p><a:p><a:r><a:t>Retriever documentos LLM</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>')


def test_gera_briefing_local_com_timecode_e_evidencia(tmp_path):
    xml = tmp_path / "final.xml"
    xml.write_text('''<xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track><clipitem><start>60</start><end>150</end><file id="f1"/></clipitem></track></video></media><file id="f1"><name>TELA_CAP02.mp4</name><pathurl>file:///Tela_CAP02.mp4</pathurl></file></sequence></xmeml>''')
    transcript = tmp_path / "transcript.json"
    transcript.write_text(json.dumps([{"start": 2, "end": 4, "text": "O retriever busca documentos relevantes."}]))
    pptx = tmp_path / "aula.pptx"; _pptx(pptx)
    result = gerar_briefing(str(xml), str(transcript), str(pptx), "tela_cap02")
    assert result["events"] == 1
    assert all(Path(result[key]).parent == xml.resolve().parent for key in ("briefing_path", "csv_path", "prompt_path", "json_path"))
    with Path(result["csv_path"]).open(encoding="utf-8-sig", newline="") as csv_file:
        rows = list(csv.DictReader(csv_file))
    assert result["csv_rows"] == len(rows) == 1
    assert rows[0]["fala"] == "O retriever busca documentos relevantes."
    briefing = (tmp_path / "final_briefing_motion.md").read_text()
    prompt = (tmp_path / "final_prompt_motion_ia.md").read_text()
    briefing_json = json.loads((tmp_path / "final_briefing_motion.json").read_text())
    assert "| Timecode | Slide candidato |" in briefing
    assert "00:02 -> 00:04" in briefing
    assert "Retriever" in (tmp_path / "final_timecodes_motion.csv").read_text(encoding="utf-8-sig")
    assert (tmp_path / "final_prompt_motion_ia.md").is_file()
    assert "Responda exclusivamente com uma unica tabela Markdown" in prompt
    assert "| Timecode | Slide | Contexto da fala | Instrucao de Arte/Motion | Nome do arquivo |" in prompt
    assert "03'46" in prompt
    assert "00'02_" in (tmp_path / "final_timecodes_motion.csv").read_text(encoding="utf-8-sig")
    event = briefing_json["events"][0]
    assert briefing_json["version"] == 2
    assert event["start"] == event["timeline_start_seconds"] == 2
    assert event["end"] == event["timeline_end_seconds"] == 4
    assert event["speech"] == "O retriever busca documentos relevantes."
    assert event["matched_elements"] == []
    assert event["production_status"] == "review"
    assert event["asset_filename"] is None


def test_gera_timecodes_sem_material_de_slides_e_marca_revisao(tmp_path):
    xml = tmp_path / "final.xml"
    xml.write_text('''<xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track><clipitem><start>60</start><end>150</end><file id="f1"/></clipitem></track></video></media><file id="f1"><name>TELA_CAP02.mp4</name><pathurl>file:///Tela_CAP02.mp4</pathurl></file></sequence></xmeml>''')
    transcript = tmp_path / "transcript.json"
    transcript.write_text(json.dumps([{"start": 2, "end": 4, "text": "O retriever busca documentos relevantes."}]))

    result = gerar_briefing(str(xml), str(transcript), None, "tela_cap02")

    briefing = (tmp_path / "final_briefing_motion.md").read_text(encoding="utf-8")
    prompt = (tmp_path / "final_prompt_motion_ia.md").read_text(encoding="utf-8")
    payload = json.loads((tmp_path / "final_briefing_motion.json").read_text(encoding="utf-8"))
    event = payload["events"][0]
    assert result["events"] == 1
    assert payload["slides"] == []
    assert payload["slide_material_available"] is False
    assert event["start"] == 2 and event["end"] == 4
    assert event["slide_number"] is None
    assert event["suggested_element"] is None
    assert event["review_reason"]
    assert {item["category"] for item in event["production_suggestions"]} == {"Arte", "Motion"}
    assert all(item["status"] == "sugestao_preliminar" for item in event["production_suggestions"])
    assert "retriever" in event["production_suggestions"][0]["on_screen_text"].lower()
    assert "conteúdo visual não verificado" in event["production_suggestions"][0]["evidence"]
    assert "00:02 -> 00:04" in briefing
    assert "Sem PDF/PPTX" in briefing
    assert "sugestao_preliminar" in briefing
    with (tmp_path / "final_timecodes_motion.csv").open(encoding="utf-8-sig", newline="") as csv_file:
        rows = list(csv.DictReader(csv_file))
    assert len(rows) == 2
    assert {row["categoria"] for row in rows} == {"Arte", "Motion"}
    assert all(row["producao"] and row["status"] == "sugestao_preliminar" for row in rows)
    assert "Nao invente" in prompt
    assert "revisao_necessaria" in prompt
    assert "Siga as instruções deste arquivo" in prompt
    assert "production_suggestions" in prompt
    assert "eventos nem crie intervalos" in prompt
    assert "cite o nome exato do elemento do PDF" not in prompt
    assert "graficos novos" not in prompt


def test_rejeita_xml_com_entidade_externa(tmp_path):
    xml = tmp_path / "bad.xml"; xml.write_text('<!DOCTYPE x [<!ENTITY a SYSTEM "x">]><x/>')
    transcript = tmp_path / "t.json"; transcript.write_text('[]')
    pptx = tmp_path / "a.pptx"; _pptx(pptx)
    with pytest.raises(ValueError, match="entidades"):
        gerar_briefing(str(xml), str(transcript), str(pptx), "tela")


def test_aceita_doctype_simples_do_premiere(tmp_path):
    xml = tmp_path / "final.xml"
    xml.write_text('''<!DOCTYPE xmeml><xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track><clipitem><start>60</start><end>150</end><file id="f1"/></clipitem></track></video></media><file id="f1"><name>TELA_CAP02.mp4</name></file></sequence></xmeml>''')
    transcript = tmp_path / "t.json"
    transcript.write_text(json.dumps([{"start": 2, "end": 4, "text": "O retriever busca documentos relevantes."}]))
    pptx = tmp_path / "a.pptx"; _pptx(pptx)

    result = gerar_briefing(str(xml), str(transcript), str(pptx), "tela")

    assert result["events"] == 1


def test_referencia_vazia_nao_apaga_nome_da_midia_de_tela(tmp_path):
    xml = tmp_path / "final.xml"
    xml.write_text('''<xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track><clipitem><start>60</start><end>150</end><file id="f1"/></clipitem></track></video></media><file id="f1"><name>TELA_CAP02.mp4</name></file><file id="f1"/></sequence></xmeml>''')
    transcript = tmp_path / "t.json"
    transcript.write_text(json.dumps([{"start": 2, "end": 4, "text": "O retriever busca documentos relevantes."}]))
    pptx = tmp_path / "a.pptx"; _pptx(pptx)

    assert gerar_briefing(str(xml), str(transcript), str(pptx), "tela_cap02")["events"] == 1


def test_le_transcricao_com_duration_e_words(tmp_path):
    xml = tmp_path / "final.xml"
    xml.write_text('''<xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track><clipitem><start>60</start><end>150</end><file id="f1"/></clipitem></track></video></media><file id="f1"><name>TELA_CAP02.mp4</name></file></sequence></xmeml>''')
    transcript = tmp_path / "words.json"
    transcript.write_text(json.dumps({"segments": [{"start": 2, "duration": 2, "words": [{"text": "Retriever", "start": 2, "duration": .5}, {"text": "documentos", "start": 2.5, "duration": .5}]}]}))
    pptx = tmp_path / "a.pptx"; _pptx(pptx)

    result = gerar_briefing(str(xml), str(transcript), str(pptx), "tela_cap02")

    assert result["events"] == 1
    assert "Retriever documentos" in (tmp_path / "final_briefing_motion.md").read_text()


def test_le_pdf_de_slides_localmente(tmp_path, monkeypatch):
    """PDFs usam pypdf no computador; nenhuma chamada HTTP participa disso."""
    class Page:
        def extract_text(self):
            return "Arquitetura RAG\nRetriever de documentos"

    class Reader:
        pages = [Page()]

    monkeypatch.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=lambda _: Reader()))
    xml = tmp_path / "final.xml"
    xml.write_text('''<xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track><clipitem><start>60</start><end>150</end><file id="f1"/></clipitem></track></video></media><file id="f1"><name>TELA_CAP02.mp4</name></file></sequence></xmeml>''')
    transcript = tmp_path / "transcript.json"
    transcript.write_text(json.dumps([{"start": 2, "end": 4, "text": "O retriever busca documentos relevantes."}]))
    pdf = tmp_path / "aula.pdf"
    pdf.write_bytes(b"%PDF-1.4\n% arquivo selecionado pelo usuario\n")

    result = gerar_briefing(str(xml), str(transcript), str(pdf), "tela_cap02")

    assert result["events"] == 1
    assert "Arquitetura RAG" in (tmp_path / "final_briefing_motion.md").read_text()


def test_sem_transcricao_temporal_falha_claramente(tmp_path):
    xml = tmp_path / "final.xml"
    xml.write_text('''<xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track><clipitem><start>0</start><end>90</end><file id="f1"/></clipitem></track></video></media><file id="f1"><name>TELA.mp4</name></file></sequence></xmeml>''')
    transcript = tmp_path / "empty.json"; transcript.write_text("[]")
    with pytest.raises(ValueError, match="Transcricao sem segmentos"):
        gerar_briefing(str(xml), str(transcript), None, "tela")


def test_fala_curta_gera_revisao_sem_inventar_conteudo(tmp_path):
    xml = tmp_path / "final.xml"
    xml.write_text('''<xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track><clipitem><start>0</start><end>90</end><file id="f1"/></clipitem></track></video></media><file id="f1"><name>TELA.mp4</name></file></sequence></xmeml>''')
    transcript = tmp_path / "short.json"; transcript.write_text(json.dumps([{"start": 0, "end": 2, "text": "Esse conceito."}]))
    gerar_briefing(str(xml), str(transcript), None, "tela")
    events = json.loads((tmp_path / "final_briefing_motion.json").read_text())["events"]
    assert {item["status"] for item in events[0]["production_suggestions"]} == {"revisao_necessaria"}
    assert all(item["on_screen_text"] is None for item in events[0]["production_suggestions"])


def test_segmento_que_atravessa_corte_fica_separado_em_timecodes(tmp_path):
    xml = tmp_path / "final.xml"
    xml.write_text('''<xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track><clipitem><start>0</start><end>45</end><file id="f1"/></clipitem><clipitem><start>45</start><end>90</end><file id="f1"/></clipitem></track></video></media><file id="f1"><name>TELA.mp4</name></file></sequence></xmeml>''')
    transcript = tmp_path / "cross.json"; transcript.write_text(json.dumps([{"start": 0.5, "end": 2.5, "text": "O conceito central organiza esta explicação."}]))
    gerar_briefing(str(xml), str(transcript), None, "tela")
    events = json.loads((tmp_path / "final_briefing_motion.json").read_text())["events"]
    assert [(event["start"], event["end"]) for event in events] == [(0.5, 1.5), (1.5, 2.5)]


def test_consolida_fragmentos_proximos_sem_repetir_sobreposicao(tmp_path):
    xml = tmp_path / "final.xml"
    xml.write_text('''<xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track><clipitem><start>0</start><end>600</end><file id="f1"/></clipitem></track></video></media><file id="f1"><name>TELA.mp4</name></file></sequence></xmeml>''')
    transcript = tmp_path / "fragments.json"
    transcript.write_text(json.dumps([
        {"start": 1, "end": 2.5, "text": "O Transformer processa a sequência"},
        {"start": 2.4, "end": 4, "text": "a sequência token a token."},
        {"start": 4.2, "end": 5, "text": "Isso permite prever o próximo token."},
    ]))
    gerar_briefing(str(xml), str(transcript), None, "tela")
    events = json.loads((tmp_path / "final_briefing_motion.json").read_text())["events"]
    assert len(events) == 1
    assert (events[0]["start"], events[0]["end"]) == (1, 5)
    assert events[0]["speech"].count("token a token") == 1


def test_nao_consolida_falas_separadas_por_lacuna_longa(tmp_path):
    xml = tmp_path / "final.xml"
    xml.write_text('''<xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track><clipitem><start>0</start><end>1800</end><file id="f1"/></clipitem></track></video></media><file id="f1"><name>TELA.mp4</name></file></sequence></xmeml>''')
    transcript = tmp_path / "gap.json"
    transcript.write_text(json.dumps([
        {"start": 1, "end": 3, "text": "O primeiro conceito apresentado nesta aula."},
        {"start": 10, "end": 12, "text": "Agora vamos discutir outro conceito importante."},
    ]))
    gerar_briefing(str(xml), str(transcript), None, "tela")
    events = json.loads((tmp_path / "final_briefing_motion.json").read_text())["events"]
    assert len(events) == 2


def test_resultado_com_slides_preserva_contrato_legado(tmp_path):
    xml = tmp_path / "final.xml"
    xml.write_text('''<xmeml><sequence><rate><timebase>30</timebase></rate><media><video><track><clipitem><start>60</start><end>150</end><file id="f1"/></clipitem></track></video></media><file id="f1"><name>TELA.mp4</name></file></sequence></xmeml>''')
    transcript = tmp_path / "transcript.json"; transcript.write_text(json.dumps([{"start": 2, "end": 4, "text": "O retriever busca documentos relevantes."}]))
    pptx = tmp_path / "aula.pptx"; _pptx(pptx)
    gerar_briefing(str(xml), str(transcript), str(pptx), "tela")
    event = json.loads((tmp_path / "final_briefing_motion.json").read_text())["events"][0]
    assert event["production_status"] == "review"
    assert event["asset_filename"] is None
    assert event["suggested_element"] == "Arquitetura RAGRetriever documentos LLM"
    assert "production_suggestions" not in event
