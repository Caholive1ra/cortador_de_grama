const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync(__dirname + "/main.js", "utf8");
const html = fs.readFileSync(__dirname + "/index.html", "utf8");
const start = source.indexOf("async function capturarCortesNativosPgm(");
const end = source.indexOf("/** Envia requisições diretamente", start);
const functionSource = source.slice(start, end);

function harness({ available = true, operationResult = true, sourceMarkerWrite = false } = {}) {
  const calls = [];
  const marker = (seconds) => ({
    guid: "m" + seconds, getName: () => "scene", getType: () => "Comment",
    getStart: () => ({ seconds, ticks: String(seconds * 254016000000) }),
    getDuration: () => ({ seconds: 0 }), getComments: () => "",
  });
  const originalMarker = marker(9);
  let activeSelection = false;
  const sourceItem = { kind: "clip", sourcePath: "C:/Media/pgm.mov", markers: [originalMarker] };
  const trackItem = { id: "isolated-pgm-track-item" };
  const temporarySequence = {
    getVideoTrack: async () => ({ getTrackItems: () => [trackItem] }),
    getTimebase: async () => "254016000000",
    getZeroPoint: async () => ({ ticks: "0" }),
  };
  const originalSequence = {
    getPlayerPosition: async () => ({ seconds: 42 }),
    getSelection: async () => ({ id: "original-selection" }),
    setPlayerPosition: async (position) => { calls.push(["restore-playhead", position.seconds]); return true; },
    setSelection: async (selection) => { calls.push(["restore-selection", selection.id]); return true; },
  };
  const project = {
    getActiveSequence: async () => originalSequence,
    getRootItem: async () => ({ kind: "folder", children: [sourceItem] }),
    createSequenceFromMedia: async (name, items) => {
      calls.push(["create-sequence", name, items[0].source === sourceItem]);
      return temporarySequence;
    },
    deleteSequence: async (sequence) => { calls.push(["delete-sequence", sequence === temporarySequence]); return true; },
    setActiveSequence: async (sequence) => { calls.push(["restore-active-sequence", sequence === originalSequence]); return true; },
    executeTransaction: (callback) => callback({
      addAction(action) {
        const index = sourceItem.markers.indexOf(action.item);
        if (index >= 0) sourceItem.markers.splice(index, 1);
      },
    }),
  };
  const premiere = {
    Project: { getActiveProject: async () => project },
    FolderItem: { cast: (item) => {
      if (item.kind !== "folder") throw new Error("not a folder");
      return { getItems: async () => item.children };
    } },
    ClipProjectItem: { cast: (item) => {
      if (item.kind !== "clip") throw new Error("not a clip");
      return { getMediaFilePath: async () => item.sourcePath, source: item };
    } },
    Constants: { TrackItemType: { CLIP: 1 }, ContentType: { SEQUENCE: 1 } },
    SequenceUtils: available ? {
      SEQUENCE_OPERATION_CREATEMARKER: "CreateMarkers",
      performSceneEditDetectionOnSelection: (operation, selection) => {
        calls.push(["detect", operation, selection.item === trackItem, activeSelection]);
        if (operationResult) {
          temporarySequence.markers = [marker(1.25), marker(3.5)];
          if (sourceMarkerWrite) sourceItem.markers.push(marker(2));
        }
        return Promise.resolve(operationResult);
      },
    } : {},
    TrackItemSelection: {
      createEmptySelection: (callback) => {
        activeSelection = true;
        callback({ addItem: (item) => { calls.push(["select-pgm", item === trackItem]); this.item = item; selection.item = item; return true; } });
        activeSelection = false;
        return true;
      },
    },
    Markers: {
      getMarkers: async (owner) => ({
        getMarkers: () => owner.source === sourceItem ? sourceItem.markers : (owner.markers || []),
        createRemoveMarkerAction: (item) => ({ item }),
      }),
    },
  };
  // TrackItemSelection callback owns the ephemeral selection object.
  const selection = {};
  premiere.TrackItemSelection.createEmptySelection = (callback) => {
    activeSelection = true;
    const ephemeral = { addItem: (item) => { calls.push(["select-pgm", item === trackItem]); ephemeral.item = item; return true; } };
    callback(ephemeral);
    activeSelection = false;
    return true;
  };
  const context = vm.createContext({
    require: (name) => name === "premierepro" ? premiere : {},
    console: { warn() {}, error() {} },
  });
  vm.runInContext(functionSource + "this.capture = capturarCortesNativosPgm;", context);
  return { capture: context.capture, calls, originalMarker, sourceItem, temporarySequence };
}

test("SED usa sequência temporária só com o PGM e restaura estado/marcadores do projeto", async () => {
  const h = harness({ sourceMarkerWrite: true });
  const result = await h.capture("C:\\Media\\pgm.mov");
  assert.equal(result.status, "ok");
  assert.deepEqual(Array.from(result.cuts_seconds), [1.25, 2, 3.5]);
  assert.equal(result.sequence_timebase, "254016000000");
  assert.ok(h.calls.some((call) => call[0] === "detect" && call[1] === "CreateMarkers" && call[2] && call[3]));
  assert.ok(h.calls.some((call) => call[0] === "create-sequence" && call[2]));
  assert.ok(h.calls.some((call) => call[0] === "delete-sequence" && call[1]));
  assert.ok(h.calls.some((call) => call[0] === "restore-active-sequence" && call[1]));
  assert.ok(h.calls.some((call) => call[0] === "restore-playhead" && call[1] === 42));
  assert.ok(h.calls.some((call) => call[0] === "restore-selection" && call[1] === "original-selection"));
  assert.deepEqual(h.sourceItem.markers, [h.originalMarker]);
});

test("falha ou falta da API nativa retorna comparação indisponível sem falhar o corte", async () => {
  for (const options of [{ available: false }, { operationResult: false }]) {
    const h = harness(options);
    const result = await h.capture("C:/Media/pgm.mov");
    assert.equal(result.status, "unavailable");
    assert.deepEqual(h.sourceItem.markers, [h.originalMarker]);
    if (options.available !== false) {
      assert.ok(h.calls.some((call) => call[0] === "restore-active-sequence" && call[1]));
    }
  }
});

test("referência visual começa desativada e só é enviada na opção de videocast", () => {
  assert.match(html, /id="sceneReferenceCompare" type="checkbox"/);
  assert.doesNotMatch(html.match(/<input id="sceneReferenceCompare"[^>]*>/)[0], /checked/);
  assert.match(source, /scene_reference_compare: Boolean\(document\.getElementById\("sceneReferenceCompare"\)\?\.checked\)/);
  assert.match(source, /fontes\.project_type === "videocast" && fontes\.scene_reference_compare/);
});
