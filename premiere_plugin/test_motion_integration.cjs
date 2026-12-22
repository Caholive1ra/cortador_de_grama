const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, 'main.js'), 'utf8');
const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
const handler = source.slice(source.indexOf('async function gerarBriefingMotion()'), source.indexOf('/**', source.indexOf('async function gerarBriefingMotion()')));

function environment(enhanced = true) {
  const nodes = {
    motionEnhanced: { checked: enhanced }, motionConfirmExport: { checked: true },
    motionConfirmTranscript: { checked: false }, motionConfirmTranscriptSequence: { checked: false }, motionScreenMedia: { value: 'screen' },
    btnMotionBriefing: { disabled: false },
  };
  const inputs = enhanced ? ['sequence.xml', 'final.mp4', null, null] : ['sequence.xml', 'speech.json', null];
  const calls = [];
  const context = vm.createContext({
    document: { getElementById: id => nodes[id] },
    selecionarFonte: async (...args) => { calls.push(args); return inputs.shift(); },
    enfileirarTarefa: async (task, payload) => { context.payload = payload; assert.equal(task, 'motion'); return { id: 'existing-job' }; },
    aguardarTarefa: async job => { assert.equal(job.id, 'existing-job'); return { summary: 'REVISAR' }; },
    definirStatus: text => { context.status = text; },
  });
  vm.runInContext(handler, context);
  return { context, calls, nodes };
}

test('enhanced flow allows missing transcript and slides while keeping evidence confirmations separate', async () => {
  const { context, calls, nodes } = environment();
  await context.gerarBriefingMotion();
  assert.equal(context.payload.enhanced, true);
  assert.equal(context.payload.final_mp4_path, 'final.mp4');
  assert.equal(context.payload.transcript_path, null);
  assert.equal(context.payload.slides_path, null);
  assert.equal(context.payload.confirm_sequence_export, true);
  assert.equal(context.payload.confirm_transcript_sequence, false);
  assert.equal(calls[2][1], false);
  assert.equal(nodes.btnMotionBriefing.disabled, false);
  assert.equal(context.status, 'REVISAR');
});

test('sequence-declared transcript can be queued without MP4 evidence', async () => {
  const { context, nodes } = environment();
  nodes.motionConfirmTranscriptSequence.checked = true;
  const originalSelect = context.selecionarFonte;
  const choices = ['sequence.xml', null, 'speech.json', null];
  context.selecionarFonte = async () => choices.shift();
  await context.gerarBriefingMotion();
  assert.equal(context.payload.final_mp4_path, null);
  assert.equal(context.payload.confirm_transcript_final, false);
  assert.equal(context.payload.confirm_transcript_sequence, true);
  assert.equal(nodes.btnMotionBriefing.disabled, false);
  assert.equal(typeof originalSelect, 'function');
});

test('legacy uses existing inputs and errors release the button', async () => {
  const { context, nodes } = environment(false);
  await context.gerarBriefingMotion();
  assert.equal(context.payload.enhanced, false);
  assert.equal(context.payload.final_mp4_path, null);
  assert.equal(context.payload.transcript_path, 'speech.json');
  context.selecionarFonte = async () => { throw new Error('file unavailable'); };
  await assert.rejects(context.gerarBriefingMotion(), /file unavailable/);
  assert.equal(nodes.btnMotionBriefing.disabled, false);
});

test('result is accessible from history, scrolls, escapes material and saves artifacts', async () => {
  const { context } = environment();
  const elements = [];
  function element() {
    return { style: {}, children: [], textContent: '', appendChild(child) { this.children.push(child); } };
  }
  const panel = element();
  context.document = { getElementById: () => panel, createElement: () => { const e = element(); elements.push(e); return e; } };
  context.prepararBotaoUxP = e => e;
  context.JOBS_URL = 'http://localhost:8000/jobs';
  context.backendFetch = async url => { assert.match(url, /existing-job\/motion-artifacts\/json$/); return { ok: true, text: async () => '{"local":true}' }; };
  let saved;
  context.localFileSystem = { getFileForSaving: async () => ({ nativePath: 'saved.json', write: async content => { saved = content; } }) };
  context.mostrarResultadoMotion({ summary: 'REVISAR', json_path: 'C:/briefing.json', event_details: [{ timecode_start: '01:00:00:00', timecode_end: '01:00:01:00', speech: '<script>local</script>', instruction: 'SEM NOVA ARTE', evidence: 'Candidata', review_reason: 'Sem confirmação' }] }, 'existing-job');
  const button = elements.find(e => e.textContent.startsWith('Salvar cópia: JSON'));
  await button.onclick();
  assert.equal(saved, '{"local":true}');
  assert.ok(elements.some(e => e.textContent.includes('<script>local</script>')));
  assert.match(source, /mostrarResultadoMotion\(job.result, job.id\)/);
  assert.match(html, /id="motionResult"[^>]*overflow-y:auto/);
  assert.equal((html.match(/data-workflow="motion"/g) || []).length, 1);
});
