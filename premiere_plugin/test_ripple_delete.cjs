// node --test premiere_plugin/test_ripple_delete.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

test("exclui todos os clipes desativados da sequencia ativa com ondulacao", async () => {
  const added = [];
  const transactions = [];
  const activeSequence = {
    name: "Corte IA",
    getVideoTrackCount: async () => 1,
    getAudioTrackCount: async () => 1,
    getVideoTrack: async () => ({ getTrackItems: async () => [
      { isDisabled: async () => true }, { isDisabled: async () => false },
    ] }),
    getAudioTrack: async () => ({ getTrackItems: async () => [
      { isDisabled: async () => true },
    ] }),
    clearSelection: async () => true,
    getSelection: async () => ({ addItem: (item) => added.push(item) }),
  };
  const project = {
    getActiveSequence: async () => activeSequence,
    lockedAccess: (callback) => callback(),
    executeTransaction: (callback, label) => {
      transactions.push(label);
      callback({ addAction: (action) => transactions.push(action) });
      return true;
    },
  };
  const premiere = {
    Project: { getActiveProject: async () => project },
    SequenceEditor: { getEditor: () => ({
      createRemoveItemsAction: (selection, ripple, mediaType) => ({ selection, ripple, mediaType }),
    }) },
    Constants: { TrackItemType: { CLIP: 1 }, MediaType: { VIDEO: 7 } },
  };
  const button = { disabled: false };
  const context = vm.createContext({
    console, confirm: () => true,
    document: { readyState: "loading", addEventListener() {}, getElementById: (id) => id === "btnAplicarCortes" ? button : null },
    require: (name) => name === "uxp" ? { storage: { localFileSystem: {} } } : premiere,
  });
  vm.runInContext(fs.readFileSync(__dirname + "/main.js", "utf8"), context);
  await context.aplicarCortesDesativadosNaSequenciaAtiva();

  assert.equal(added.length, 2);
  assert.equal(transactions[0], "Excluir clipes desativados e fechar lacunas");
  assert.equal(transactions[1].ripple, true);
  assert.equal(transactions[1].mediaType, 7);
  assert.equal(button.disabled, false);
});
