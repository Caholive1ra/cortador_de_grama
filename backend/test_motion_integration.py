import csv
import json
from pathlib import Path

import pytest

from motion_briefing import gerar_briefing
from test_motion_evidence_association import _timeline, _visual, _provenance
from transcription_cache import transcript_content_binding, get_or_transcribe, get_cached_transcription, TIMESTAMP_ORIGIN_AUDIO_ZERO


def setup_run(tmp_path, monkeypatch, *, segments=None, tamper=False, final=False):
    timeline, source = _timeline(tmp_path, clips=[(0, 60, 0, 60), (90, 120, 90, 120)])
    mp4 = tmp_path / 'final.mp4'
    mp4.write_bytes(b'final export')
    monkeypatch.setattr('media_utils.obter_metadados', lambda _: {'duration': 4, 'fps': 30, 'video_start': 0})
    visual = _visual(timeline, groups=[(0, 0), (1, 0), (2, 0), (3, 0)], transitions=False)
    monkeypatch.setattr('motion_visual_evidence.analyze_motion_visual_evidence', lambda *a, **k: visual)
    provenance = _provenance(mp4 if final else source)
    segments = segments or [{'start': 0, 'end': 4, 'text': 'O valor é 20 por cento do total.'}]
    bundle = {'segments': segments, 'provenance': provenance,
              'content_binding': transcript_content_binding(segments, provenance)}
    if tamper:
        bundle['segments'][0]['text'] = 'Conteúdo adulterado'
    transcript = tmp_path / 'transcript.json'
    transcript.write_text(json.dumps(bundle), encoding='utf-8')
    return dict(xml_path=str(tmp_path / 'sequence.xml'), transcript_path=str(transcript),
                slides_path=None, screen_media_hint='', enhanced=True,
                final_mp4_path=str(mp4), confirm_sequence_export=True)


@pytest.mark.parametrize('final', [True, False])
def test_integrated_generator_maps_source_and_final_and_preserves_cuts(tmp_path, monkeypatch, final):
    args = setup_run(tmp_path, monkeypatch, final=final)
    result = gerar_briefing(**args)
    payload = json.loads(Path(result['json_path']).read_text(encoding='utf-8'))
    assert result['mode'] == 'enhanced_local'
    assert payload['association']['transcript_alignment'] == 'compatible'
    assert [(x['start'], x['end']) for x in payload['events']] == [('0', '2'), ('3', '4')]
    assert all('20 por cento' in x['instruction'] for x in payload['events'])
    assert all(x['status'] == 'CANDIDATA' for x in payload['events'])
    assert result['review_events'] == sum(x['status'] == 'REVISAR' for x in payload['events']) == 0
    with Path(result['csv_path']).open(encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == result['events'] == 2
    assert rows[1]['inicio'] == '00:00:03:00'
    assert rows[1]['producao']
    assert all(Path(result[key]).is_file() for key in ('csv_path', 'json_path', 'briefing_path', 'prompt_path'))
    assert gerar_briefing(**args)['json_path'] != result['json_path']


def test_tampered_content_is_not_reused(tmp_path, monkeypatch):
    result = gerar_briefing(**setup_run(tmp_path, monkeypatch, tamper=True))
    assert result['status'] == 'blocked'
    assert any('integridade' in x for x in result['warnings'])
    assert result['event_details'] == []
    assert 'briefing_path' not in result


def test_missing_optional_inputs_and_visual_failure_are_explicit(tmp_path, monkeypatch):
    args = setup_run(tmp_path, monkeypatch)
    args['transcript_path'] = None
    monkeypatch.setattr('transcription_cache.get_cached_transcription', lambda *a, **k: None)
    def fail(*a, **k):
        raise RuntimeError('FFmpeg indisponível')
    monkeypatch.setattr('motion_visual_evidence.analyze_motion_visual_evidence', fail)
    result = gerar_briefing(**args)
    assert result['status'] == 'blocked'
    assert result['mode'] == 'enhanced_local'
    assert result['events'] == 0
    assert any('FFmpeg' in x for x in result['warnings'])


def test_plain_transcript_requires_explicit_origin_confirmation(tmp_path, monkeypatch):
    args = setup_run(tmp_path, monkeypatch)
    Path(args['transcript_path']).write_text(json.dumps([{'start': 0, 'end': 1, 'text': 'Destaque o conceito de arquitetura.'}]))
    assert gerar_briefing(**args)['status'] == 'blocked'
    result = gerar_briefing(**args, confirm_transcript_final=True)
    assert result['event_details'][0]['speech']
    payload = json.loads(Path(result['json_path']).read_text(encoding='utf-8'))
    assert payload['transcript_operator_asserted'] is True


def test_adobe_premiere_native_transcript_json_words_speakers_and_empty_records(tmp_path, monkeypatch):
    args = setup_run(tmp_path, monkeypatch)
    speaker_id = '631fbbc0-9c02-47c4-bb8c-732c020fa24f'
    word_texts = ['O', 'valor', 'é', '20', 'por', 'cento.']
    words = []
    for index, word in enumerate(word_texts):
        words.append({'confidence': 0.98, 'duration': 0.2, 'eos': index == len(word_texts) - 1,
                      'start': index * 0.2, 'tags': [], 'text': word, 'type': 'word'})
    native = {
        'language': 'pt-br',
        'speakers': [{'id': speaker_id, 'name': 'Professora'}],
        'segments': [
            {'duration': 0, 'language': 'pt-br', 'speaker': speaker_id, 'start': 0, 'words': []},
            {'duration': 1.2, 'language': 'pt-br', 'speaker': speaker_id, 'start': 0, 'words': words},
            {'duration': 1, 'language': 'pt-br', 'speaker': speaker_id, 'start': 1.2, 'words': [
                {'confidence': 0.9, 'duration': 0.2, 'eos': False, 'tags': [], 'text': 'sem', 'type': 'word'}]},
        ],
    }
    Path(args['transcript_path']).write_text(json.dumps(native), encoding='utf-8')
    result = gerar_briefing(**args, confirm_transcript_final=True)
    assert result['status'] == 'partial'
    assert len(result['event_details']) == 1
    event = result['event_details'][0]
    assert event['speech'] == 'O valor é 20 por cento.'
    assert event['speakers'] == ['Professora']
    assert event['editorial_category'] == 'Dado'
    assert 'registros vazios' in result['warnings'][0]
    payload = json.loads(Path(result['json_path']).read_text(encoding='utf-8'))
    assert payload['association']['transcript_payload_binding'] == 'sha256_content_and_provenance'
    assert payload['transcript_operator_asserted'] is True


def test_adobe_json_fixture_scale_51_segments_3582_words_after_silence():
    from fractions import Fraction
    from motion_briefing import _normalizar_json_transcricao
    first, last_end, count = Fraction('7.71'), Fraction('1881.55'), 3582
    step = (last_end - first) / count
    base, extra = divmod(count, 51)
    segments, cursor = [], 0
    for segment_index in range(51):
        amount = base + (1 if segment_index < extra else 0)
        words = []
        for _ in range(amount):
            start = first + cursor * step
            words.append({'start': float(start), 'duration': float(step), 'text': 'palavra', 'type': 'word'})
            cursor += 1
        segments.append({'speaker': 'speaker-1', 'start': words[0]['start'],
                         'duration': words[-1]['start'] + words[-1]['duration'] - words[0]['start'],
                         'words': words})
    native = {'language': 'pt-BR', 'speakers': [{'id': 'speaker-1', 'name': 'Docente'}], 'segments': segments}
    normalized, info = _normalizar_json_transcricao(native)
    assert len(segments) == info['valid_segment_count'] == 51
    assert sum(len(segment['words']) for segment in native['segments']) == 3582
    assert normalized[0]['start'] == Fraction('7.71')
    assert normalized[-1]['end'] <= Fraction('1881.55') + Fraction(1, 100000)


def test_native_premiere_scale_and_sequence_declared_transcript_survive_silence_and_mp4_mismatch(tmp_path, monkeypatch):
    args = setup_run(tmp_path, monkeypatch)
    source = tmp_path / 'source.mov'
    xml = Path(args['xml_path'])
    xml.write_text(
        '<xmeml><sequence><duration>56511</duration><rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>'
        '<timecode><string>00:00:00;00</string><displayformat>DF</displayformat></timecode>'
        '<media><video><track><clipitem id="full"><enabled>TRUE</enabled><start>0</start><end>56511</end>'
        '<in>0</in><out>56511</out><rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate><file id="m"/></clipitem>'
        '</track></video></media><file id="m"><name>source.mov</name><pathurl>' + source.as_uri() +
        '</pathurl><rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate></file></sequence></xmeml>', encoding='utf-8')
    native = {'language': 'pt-BR', 'speakers': [{'id': 'p1', 'name': 'Professora'}], 'segments': [
        {'speaker': 'p1', 'start': 7.71, 'duration': 0.7985, 'words': [
            {'start': 7.71, 'duration': 0.7985, 'text': 'Destaque o dado 20 por cento.', 'type': 'word'}]}]}
    Path(args['transcript_path']).write_text(json.dumps(native), encoding='utf-8')
    monkeypatch.setattr('motion_visual_evidence.analyze_motion_visual_evidence', lambda *a, **k: {
        'temporal_binding': {'status': 'inconclusive', 'reasons': [
            'Duração da sequência: 1885.583700s; duração da faixa de vídeo: 1886.851633s; diferença: 1.267933s; tolerância: 0.033367s.']},
        'frames': []})

    result = gerar_briefing(**{**args, 'confirm_sequence_export': True, 'confirm_transcript_final': True},
                            confirm_transcript_sequence=True)
    assert result['status'] == 'partial'
    assert result['events'] == 1
    event = result['event_details'][0]
    assert event['start'] == '771/100'  # The 7.71 s first word does not redefine sequence time zero.
    assert event['timecode_start'] == '00:00:07;21'
    assert event['timecode_end'] == '00:00:08;15'
    assert event['status'] == 'REVISAR'
    assert 'imagem não foi alinhada' in event['review_reason']
    assert any('1.267933s' in warning for warning in result['warnings'])
    assert Path(result['editorial_package_path']).is_file()
    package = json.loads(Path(result['editorial_package_path']).read_text(encoding='utf-8'))
    assert package['run_id'] == result['run_id']
    assert package['evidence_status']['transcript_sequence'] == 'declared_by_editor_and_xml_fingerprint_checked'


def test_sequence_transcript_can_process_without_mp4_but_unconfirmed_source_stays_blocked(tmp_path, monkeypatch):
    args = setup_run(tmp_path, monkeypatch)
    Path(args['transcript_path']).write_text(json.dumps([
        {'start': 0, 'end': 1, 'text': 'Destaque o conceito de arquitetura.'}]), encoding='utf-8')
    args['final_mp4_path'] = None
    result = gerar_briefing(**args, confirm_transcript_sequence=True)
    assert result['status'] == 'partial'
    assert result['events'] == 1
    assert result['evidence_status']['xml_mp4'] == 'unavailable'

    blocked = gerar_briefing(**args)
    assert blocked['status'] == 'blocked'
    assert blocked['events'] == 0
    assert 'editorial_package_path' not in blocked


@pytest.mark.parametrize(('segment', 'message'), [
    ({'text': 'fala sem hora'}, 'timestamps ausentes'),
    ({'start': 2, 'duration': -1, 'text': 'intervalo ruim'}, 'intervalos inválidos'),
])
def test_transcript_diagnostics_identify_missing_and_invalid_times(tmp_path, monkeypatch, segment, message):
    args = setup_run(tmp_path, monkeypatch)
    Path(args['transcript_path']).write_text(json.dumps({'segments': [segment]}), encoding='utf-8')
    result = gerar_briefing(**args, confirm_transcript_final=True)
    assert result['status'] == 'blocked'
    assert any(message in item for item in result['warnings'])
    assert 'briefing_path' not in result


def test_timecode_includes_sequence_origin(tmp_path, monkeypatch):
    args = setup_run(tmp_path, monkeypatch)
    xml = Path(args['xml_path'])
    xml.write_text(xml.read_text().replace('<sequence>', '<sequence><timecode><frame>108000</frame><displayformat>NDF</displayformat></timecode>'))
    result = gerar_briefing(**args)
    assert result['event_details'][0]['timecode_start'] == '01:00:00:00'


def test_cache_content_binding_rejects_changed_segments(tmp_path, monkeypatch):
    media = tmp_path / 'media.mp4'
    media.write_bytes(b'media')
    cache = tmp_path / 'cache'
    monkeypatch.setattr('transcription_cache.CACHE_DIR', cache)
    metadata = {'duration': 2, 'fps': 30, 'video_start': 0}
    get_or_transcribe(str(media), metadata, 'unused', lambda _: [{'start': 0, 'end': 1, 'text': 'Original'}])
    record_path = next(cache.glob('*.json'))
    record = json.loads(record_path.read_text(encoding='utf-8'))
    record['segments'][0]['text'] = 'Changed'
    record_path.write_text(json.dumps(record), encoding='utf-8')
    assert get_cached_transcription(str(media), metadata, expected_timestamp_origin=TIMESTAMP_ORIGIN_AUDIO_ZERO) is None


def test_enhanced_missing_mp4_does_not_silently_fallback(tmp_path, monkeypatch):
    args = setup_run(tmp_path, monkeypatch)
    args['final_mp4_path'] = None
    result = gerar_briefing(**args)
    assert result['status'] == 'blocked'
    assert result['mode'] == 'enhanced_local'
    assert 'briefing_path' not in result


def test_api_integrates_enhanced_and_artifacts_with_existing_queue(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import main
    args = setup_run(tmp_path, monkeypatch, final=True)
    client = TestClient(main.app)
    response = client.post('/create-motion-briefing', json={
        'revised_xml_path': args.pop('xml_path'), **args})
    assert response.status_code == 200
    result = response.json()
    assert result['mode'] == 'enhanced_local'
    job = {'task': 'motion', 'status': 'succeeded', 'result': result}
    monkeypatch.setattr(main.JOB_QUEUE, 'get', lambda _: job)
    for kind in ('markdown', 'csv', 'json', 'editorial', 'prompt'):
        artifact = client.get('/jobs/local/motion-artifacts/' + kind)
        assert artifact.status_code == 200
        assert artifact.content
    assert client.get('/jobs/local/motion-artifacts/secrets').status_code == 404
    job['task'] = 'audit'
    assert client.get('/jobs/local/motion-artifacts/json').status_code == 404
    job['task'] = 'motion'
    job['result'] = {'status': 'blocked', 'briefing_path': result['briefing_path']}
    assert client.get('/jobs/local/motion-artifacts/markdown').status_code == 404


def test_cancellation_prevents_artifacts(tmp_path, monkeypatch):
    from job_queue import JobExecutionError
    args = setup_run(tmp_path, monkeypatch)
    with pytest.raises(JobExecutionError):
        gerar_briefing(**args, is_cancelled=lambda: True)
    assert not list(tmp_path.glob('sequence_motion_*'))


def test_ambiguous_pages_remain_candidates_and_casual_speech_creates_no_motion(tmp_path, monkeypatch):
    from zipfile import ZipFile
    args = setup_run(tmp_path, monkeypatch, segments=[
        {'start': 0, 'end': 4, 'text': 'Kanban limita trabalho em andamento'}])
    deck = tmp_path / 'slides.pptx'
    with ZipFile(deck, 'w') as archive:
        for i in (1, 2):
            archive.writestr(f'ppt/slides/slide{i}.xml', '<p:sld xmlns:p="p" xmlns:a="a"><p:txBody><a:t>Kanban limita trabalho em andamento</a:t></p:txBody></p:sld>')
    result = gerar_briefing(**{**args, 'slides_path': str(deck)})
    assert result['event_details'] == []
    report = json.loads(Path(result['json_path']).read_text(encoding='utf-8'))
    candidate = report['association']['candidates'][0]
    assert len(candidate['slide_candidates']) == 2
    assert result['status'] == 'completed'


def test_final_render_cache_is_reused_without_transcribing(tmp_path, monkeypatch):
    args = setup_run(tmp_path, monkeypatch, final=True)
    bundle = json.loads(Path(args['transcript_path']).read_text(encoding='utf-8'))
    args['transcript_path'] = None
    monkeypatch.setattr('transcription_cache.get_cached_transcription', lambda *a, **k: bundle)
    result = gerar_briefing(**args)
    assert result['transcription_cache_hit'] is True
    assert result['event_details'][0]['speech']


def test_fractional_visual_boundary_is_never_rounded_into_timecode(tmp_path, monkeypatch):
    from test_motion_evidence_association import _visual
    from motion_timeline import parse_motion_timeline
    args = setup_run(tmp_path, monkeypatch)
    timeline = parse_motion_timeline(args['xml_path'])
    visual = _visual(timeline)
    visual['change_candidates'][0]['candidate_time_seconds'] = {'numerator': 1001, 'denominator': 1000}
    monkeypatch.setattr('motion_visual_evidence.analyze_motion_visual_evidence', lambda *a, **k: visual)
    result = gerar_briefing(**args)
    event = result['event_details'][0]
    assert event['sequence_interval_frames']['end'] == {'numerator': 3003, 'denominator': 100}
    assert event['timecode_end'] == '00:00:01:01'
    assert event['timecode_frame_bounds']['end_exclusive'] == '31'
    assert 'Limite subframe' in event['review_reason']
    assert event['end'] == '1001/1000'
