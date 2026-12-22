const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const js = fs.readFileSync(path.join(__dirname, 'main.js'), 'utf8');
const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');

test('nivelamento usa arquivo completo e não aplica WAV na timeline', () => {
  assert.doesNotMatch(js, /audioDialogueOnly|audioStart|audioEnd|audioPreset|audioCustom/);
  assert.match(js, /selecionarFonte\("o áudio de diálogo ou render de diálogo da timeline"/);
  assert.match(js, /enfileirarTarefa\("audio_leveling"/);
  assert.match(js, /projeto\.importFiles\(\[dados\.output_path\]/);
  const body = js.slice(js.indexOf('async function nivelarAudioSelecionado()'), js.indexOf('function configurarAbas()'));
  assert.doesNotMatch(body, /createInsertProjectItemAction|createOverwriteItemAction|createRemoveItemsAction/);
  assert.match(html, /data-workflow="audio"/);
  assert.match(js, /Se houver cortes ou efeitos na timeline, exporte antes um WAV do diálogo editado/);
});

test('perfil padrao e arquivo completo nao dependem de campos removidos', async () => {
  const body = js.slice(js.indexOf('function formatarMedidaAudio('), js.indexOf('function configurarAbas()'));
  const values = {
    audioLevelingResult: { textContent: '' }, audioMode: { value: 'analyze' },
  };
  let payload;
  const context = vm.createContext({
    document: { getElementById: (id) => values[id] },
    selecionarFonte: async () => 'C:/dialogue.wav',
    enfileirarTarefa: async (_tipo, recebido) => { payload = recebido; return 'job'; },
    aguardarTarefa: async () => ({ before: {}, after: {}, cache_hit: false }),
    definirStatus() {}, confirm() { return false; },
  });
  vm.runInContext(body, context);
  await context.nivelarAudioSelecionado();
  assert.equal(payload.start_seconds, null);
  assert.equal(payload.end_seconds, null);
  assert.equal(payload.custom, null);
  assert.equal(payload.preset, 'graduacao');
  assert.doesNotMatch(values.audioLevelingResult.textContent, /NaN/);
  assert.equal(context.formatarMedidaAudio('NaN', 'LUFS'), 'indisponível');
  for (const id of ['audioStart', 'audioEnd', 'audioPreset', 'audioDialogueOnly']) assert.doesNotMatch(html, new RegExp('id="' + id + '"'));
});
