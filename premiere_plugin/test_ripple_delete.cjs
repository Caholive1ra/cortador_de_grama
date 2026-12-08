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

function montarContexto(video, audio) {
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
    SequenceEditor: { getEditor: () => ({
      createRemoveItemsAction: (selection, ripple, mediaType) => ({ kind: "remove", selection, ripple, mediaType }),
    }) },
    TickTime: { createWithSeconds: (seconds) => ({ seconds }) },
    Constants: { TrackItemType: { EMPTY: 0, CLIP: 1 }, MediaType: { VIDEO: 7, ANY: 9 } },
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

test("remove todos os clipes desativados com exclusao de ondulacao", async () => {
  const { context, actions, added, button } = montarContexto(
    [clip(0, 1, true), clip(1, 2)], [clip(0, 1, true), clip(1, 2)]
  );
  await context.aplicarCortesDesativadosNaSequenciaAtiva();

  const remocao = actions.find((action) => action.kind === "remove");
  assert.equal(added.length, 2);
  assert.equal(remocao.ripple, true);
  assert.equal(remocao.mediaType, 9);
  assert.equal(button.disabled, false);
});
