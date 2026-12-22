// node --test premiere_plugin/test_ripple_delete.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

function clip(start, end, disabled = false) {
  return {
    isDisabled: async () => disabled,
    getType: async () => 1,
    getStartTime: async () => ({ seconds: start }),
    getEndTime: async () => ({ seconds: end }),
    createSetStartAction: (time) => ({ kind: "start", time: time.seconds }),
    createSetEndAction: (time) => ({ kind: "end", time: time.seconds }),
  };
}

function montarContexto(video, audio, mediaAny = 9) {
  const added = [];
  const actions = [];
  const activeSequence = {
    name: "Corte IA",
    getVideoTrackCount: async () => 1,
    getAudioTrackCount: async () => 1,
    getVideoTrack: async () => ({ getTrackItems: async () => video }),
    getAudioTrack: async () => ({ getTrackItems: async () => audio }),
    clearSelection: async () => true,
    getSelection: async () => ({ addItem: (item) => added.push(item) }),
  };
  const project = {
    getActiveSequence: async () => activeSequence,
    lockedAccess: (callback) => callback(),
    executeTransaction: (callback, label) => {
      actions.push({ label });
      callback({ addAction: (action) => actions.push(action) });
      return true;
    },
  };
  const premiere = {
    Project: { getActiveProject: async () => project },
    Markers: { getMarkers: async () => ({ getMarkers: async () => [{
      getName: () => "CORTE: SILÊNCIO",
      getStart: () => ({ seconds: 0 }), getDuration: () => ({ seconds: 1 }),
    }] }) },
    SequenceEditor: { getEditor: () => ({
      createRemoveItemsAction: (selection, ripple, mediaType) => ({ kind: "remove", selection, ripple, mediaType }),
    }) },
    TickTime: { createWithSeconds: (seconds) => ({ seconds }) },
    Constants: { TrackItemType: { EMPTY: 0, CLIP: 1 }, MediaType: { VIDEO: 7, ANY: mediaAny } },
  };
  const button = { disabled: false };
  const context = vm.createContext({
    console, confirm: () => true,
    document: { readyState: "loading", addEventListener() {}, getElementById: (id) => id === "btnAplicarCortes" ? button : null },
    require: (name) => name === "uxp" ? { storage: { localFileSystem: {} } } : premiere,
  });
  vm.runInContext(fs.readFileSync(__dirname + "/main.js", "utf8"), context);
  return { context, actions, added, button };
}

test("remove clipes desativados somente nos intervalos CORTE com ripple", async () => {
  const { context, actions, added, button } = montarContexto(
    [clip(0, 1, true), clip(1, 2, true), clip(2, 3)], [clip(0, 1, true), clip(1, 2)]
  );
  await context.aplicarCortesDesativadosNaSequenciaAtiva();

  const remocao = actions.find((action) => action.kind === "remove");
  assert.equal(added.length, 2);
  assert.equal(remocao.ripple, true);
  assert.equal(remocao.mediaType, 9);
  assert.equal(button.disabled, false);
});

test("respeita MediaType.ANY quando o valor documentado e zero", async () => {
  const { context, actions } = montarContexto([clip(0, 1, true)], [clip(0, 1, true)], 0);
  await context.aplicarCortesDesativadosNaSequenciaAtiva();
  assert.equal(actions.find((action) => action.kind === "remove").mediaType, 0);
});

test("nao remove camera desativada que atravessa audio protegido fora do marcador", async () => {
  const longCamera = clip(0, 2, true);
  const { context, added } = montarContexto([clip(0, 1, true), longCamera], [clip(0, 1, true)]);
  await context.aplicarCortesDesativadosNaSequenciaAtiva();
  assert.equal(added.length, 2);
  assert.ok(!added.includes(longCamera));
});

test("limite manual persiste e nao muda ao trocar preset; configuracao antiga permanece", () => {
  const { context } = montarContexto([], []);
  const inputs = Object.fromEntries(Object.entries({silenceMinMs: '600', desiredPauseMs: '300',
    protectBeforeMs: '120', protectAfterMs: '180', silenceThresholdDbfs: '-36', decupagemPreset: 'equilibrada'})
    .map(([id, value]) => [id, {get value() {return value;}, set value(v) {value=String(v);}}]));
  context.document.getElementById = id => inputs[id] || null;
  let saved = JSON.stringify({preset:'suave', values:{silence_min_ms:1200}});
  context.localStorage = {getItem: () => saved, setItem: (_, value) => saved=value};
  context.restaurarConfiguracaoDecupagem();
  assert.equal(inputs.silenceMinMs.value, '1200');
  assert.equal(inputs.silenceThresholdDbfs.value, '-36');
  inputs.silenceThresholdDbfs.value = '-45';
  context.lerConfiguracaoDecupagem();
  inputs.silenceThresholdDbfs.value = '-36';
  context.restaurarConfiguracaoDecupagem();
  inputs.decupagemPreset.value = 'intensiva';
  inputs.decupagemPreset.onchange();
  assert.equal(context.lerConfiguracaoDecupagem().values.silence_threshold_dbfs, -45);
});

test("le limite numerico do UXP sem interromper a selecao de midias", () => {
  const { context } = montarContexto([], []);
  const inputs = Object.fromEntries(Object.entries({silenceMinMs: 600, desiredPauseMs: 300,
    protectBeforeMs: 120, protectAfterMs: 180, silenceThresholdDbfs: -36, decupagemPreset: 'equilibrada'})
    .map(([id, value]) => [id, {value}]));
  context.document.getElementById = id => inputs[id] || null;
  context.localStorage = {setItem() {}};
  assert.equal(context.lerConfiguracaoDecupagem().values.silence_threshold_dbfs, -36);
  for (const value of [-45, '-36', 0]) {
    inputs.silenceThresholdDbfs.value = value;
    assert.equal(context.lerConfiguracaoDecupagem().values.silence_threshold_dbfs, Number(value));
  }
  for (const value of ['', '  ', null, undefined, NaN, 1, -97]) {
    inputs.silenceThresholdDbfs.value = value;
    assert.throws(() => context.lerConfiguracaoDecupagem(), /Informe um limite/);
  }
});
