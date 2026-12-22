// node --test premiere_plugin/test_job_panel.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync(__dirname + "/main.js", "utf8");
const html = fs.readFileSync(__dirname + "/index.html", "utf8");
const queueSource = source.slice(source.indexOf("function mensagemErroFila("), source.indexOf("/** Envia uma tarefa pesada"));

function node() {
  const classes = new Set();
  const element = {
    children: [], dataset: {}, style: {}, hidden: false, className: "", attributes: {}, offsetHeight: 0, clientHeight: 0,
    classList: {
      contains: (name) => classes.has(name), add: (name) => classes.add(name),
      toggle(name, force) { if (force === undefined ? !classes.has(name) : force) classes.add(name); else classes.delete(name); },
    },
    setAttribute(name, value) { this.attributes[name] = value; },
    listeners: {},
    addEventListener(name, handler) { this.listeners[name] = handler; },
    appendChild(child) { if (child.parentNode) child.parentNode.removeChild(child); this.children.push(child); child.parentNode = this; return child; },
    insertBefore(child, reference) { if (child.parentNode) child.parentNode.removeChild(child); const index = reference ? this.children.indexOf(reference) : -1; this.children.splice(index < 0 ? this.children.length : index, 0, child); child.parentNode = this; return child; },
    removeChild(child) { this.children.splice(this.children.indexOf(child), 1); child.parentNode = null; return child; },
    get firstChild() { return this.children[0] || null; },
    get textContent() { return this._text || ""; },
    set textContent(value) { this._text = String(value); this.children.forEach((child) => { child.parentNode = null; }); this.children = []; },
  };
  return element;
}

function setup() {
  const elements = Object.fromEntries(["activeJobs", "historyJobs", "btnAlternarHistorico", "centralTarefas", "workspaceColumns", "tituloFila", "jobList"].map((id) => [id, node()]));
  elements.historyJobs.classList.add("expandida");
  const card = node(); card.offsetHeight = 420;
  elements.workspaceColumns.clientHeight = 600;
  const document = {
    getElementById: (id) => elements[id],
    createElement: () => node(),
    querySelectorAll: (selector) => selector === ".tab-panel" ? [card] : [],
  };
  const context = vm.createContext({ document, backendFetch: async () => ({ ok: true }), JOBS_URL: "/jobs", atualizacaoFilaEmAndamento: false, definirStatus() {} });
  vm.runInContext("const elementosJobsPorId = new Map(); const rolagemFilaPorTela = Object.create(null);", context);
  vm.runInContext(source.slice(source.indexOf("const NOME_TAREFA ="), source.indexOf("let ultimaSolicitacaoDeProcessamento")), context);
  vm.runInContext(queueSource, context);
  return { elements, card, context };
}

test("fila renderiza 0, 1, 10 e 100 tarefas, com ativas no topo e historico visivel", () => {
  const { elements, context } = setup();
  for (const count of [0, 1, 10, 100]) {
    const jobs = Array.from({ length: count }, (_, i) => ({
      id: String(i), task: "process", title: "midia_" + i + "_nome_extremamente_longo.wav",
      status: i === 0 ? "running" : i === 1 ? "queued" : i % 2 ? "failed" : "succeeded",
      queue_position: i, finished_at: `2026-01-01T00:00:${String(i % 60).padStart(2, "0")}`,
    }));
    context.renderizarFila(jobs);
    assert.equal(elements.activeJobs.children.length, Math.min(count, 2));
    assert.equal(elements.historyJobs.children.length, Math.max(0, count - 2));
    assert.equal(elements.historyJobs.classList.contains("expandida"), true);
    if (count) {
      assert.match(elements.activeJobs.children[0].className, /running/);
      const title = elements.activeJobs.children[0].children[1];
      assert.equal(title.title, title.textContent);
      assert.equal(elements.activeJobs.children[0].children[0].textContent, "Corte");
      assert.equal(elements.activeJobs.children[0].children[3].children[0].textContent, "Solicitar cancelamento");
    }
    if (count >= 10) assert.equal(elements.historyJobs.children.find((item) => item.className.includes("failed")).children.find((child) => child.className === "job-acoes").children[0].textContent, "Repetir");
  }
  assert.match(elements.btnAlternarHistorico.textContent, /Histórico \(98\)/);
  assert.equal((html.match(/id="jobList"/g) || []).length, 1);
  assert.match(html, /\.job-titulo \{[^}]*overflow-wrap:anywhere;/);
});

test("altura da fila e controlada pelo layout responsivo, sem medicões e estilos inline", () => {
  const { elements, context } = setup();
  for (const count of [0, 1, 10, 100]) {
    context.renderizarFila(Array.from({ length: count }, (_, i) => ({ id: String(i), task: "process", status: "succeeded" })));
    assert.equal(elements.centralTarefas.style.height, undefined);
  }
  assert.match(html, /\.job-lista \{[^}]*overflow:hidden;/);
  assert.match(html, /#activeJobs \{[^}]*overflow-x:hidden; overflow-y:auto;/);
  assert.match(html, /\.fila-resumo \{[^}]*overflow:hidden;/);
  assert.match(html, /\.historico-lista \{[^}]*overflow-x:hidden; overflow-y:auto;/);
  assert.match(html, /#activeJobs \{[^}]*min-height:0/);
  assert.match(html, /\.historico-lista \{[^}]*min-height:0/);
});

test("polling atualiza apenas o cartao alterado e reutiliza os demais elementos", () => {
  const { elements, context } = setup();
  const jobs = [
    { id: "a", task: "process", title: "Primeiro arquivo", status: "running", progress: { stage: "Audio", percent: 10 } },
    { id: "b", task: "process", title: "Segundo arquivo", status: "queued", queue_position: 1 },
  ];
  context.renderizarFila(jobs);
  const primeiro = elements.activeJobs.children[0];
  const segundo = elements.activeJobs.children[1];
  jobs[0] = { ...jobs[0], progress: { stage: "Analise", percent: 55 } };
  context.renderizarFila(jobs);
  assert.equal(elements.activeJobs.children[0], primeiro);
  assert.equal(elements.activeJobs.children[1], segundo);
  assert.match(primeiro.children[2].textContent, /Analise 55%/);
});

test("redimensionamento nao fixa altura da fila por JavaScript", () => {
  const { elements } = setup();
  assert.equal(elements.centralTarefas.style.height, undefined);
  assert.doesNotMatch(source, /addEventListener\("resize"/);
});

test("erros de resposta estruturada sao legiveis, sem [object Object]", () => {
  const { context } = setup();
  assert.equal(context.mensagemErroFila({ detail: { message: "Arquivo indisponível" } }), "Arquivo indisponível");
  assert.equal(context.mensagemErroFila({ detail: [{ loc: ["body"], msg: "Campo inválido" }] }), "Campo inválido");
  assert.equal(context.mensagemErroFila({ detail: { inesperado: true } }), "Detalhes indisponíveis");
  assert.equal(context.mensagemErroFila({ detail: "Arquivo inválido", code: "SOURCE_422" }), "Arquivo inválido (SOURCE_422)");
  assert.match(context.textoEstadoJob({ status: "failed", error: { detail: { message: "Falha segura" } } }), /Falha segura/);
  assert.doesNotMatch(context.textoEstadoJob({ status: "failed", error: { detail: { code: "x" } } }), /\[object Object\]/);
});

test("cards do historico incluem resultado e ordenam datas numericas descendentemente", () => {
  const { elements, context } = setup();
  context.renderizarFila([
    { id: "old", task: "process", title: "Aula antiga", status: "succeeded", created_at: 1700000000, result: { message: "XML importado" } },
    { id: "new", task: "process", title: "Aula recente", status: "failed", created_at: 1800000000, error: { detail: { message: "Falha técnica", code: "E42" } } },
    { id: "cancel", task: "process", title: "Cancelada", status: "cancelled", created_at: 1750000000 },
    { id: "stopped", task: "process", title: "Interrompida", status: "interrupted", created_at: 1760000000 },
  ]);
  assert.deepEqual(elements.historyJobs.children.map((item) => item.dataset.jobId), ["new", "stopped", "cancel", "old"]);
  assert.match(elements.historyJobs.children[0].children[2].textContent, /Falha técnica \(E42\)/);
  assert.match(elements.historyJobs.children[3].children[3].textContent, /XML importado/);
  for (const id of ["new", "stopped", "cancel"]) {
    const card = elements.historyJobs.children.find((item) => item.dataset.jobId === id);
    assert.equal(card.children.find((child) => child.className === "job-acoes").children[0].textContent, "Repetir");
  }
});

test("historico vazio e persistencia de rolagem ativa e historica", () => {
  const { elements, context } = setup();
  context.renderizarFila([]);
  assert.match(elements.activeJobs.textContent, /Nenhuma tarefa ativa/);
  assert.match(elements.historyJobs.textContent, /Nenhum registro recente/);
  assert.match(elements.btnAlternarHistorico.textContent, /Histórico \(0\)/);
  elements.activeJobs.scrollTop = 38;
  elements.historyJobs.scrollTop = 72;
  elements.activeJobs.listeners.scroll({});
  elements.historyJobs.listeners.scroll({});
  context.renderizarFila([{ id: "x", task: "process", status: "running" }]);
  assert.equal(elements.activeJobs.scrollTop, 38);
  assert.equal(elements.historyJobs.scrollTop, 72);
});

test("cada tela usa somente o identificador real de tarefa, inclusive em jobs historicos", () => {
  const { elements, context } = setup();
  const main = fs.readFileSync(__dirname + "/../backend/main.py", "utf8");
  const mapping = [
    ["cortar", "process", "Corte", "Corte"], ["abertura", "opening", "Abertura", "Abertura"],
    ["letterings", "lettering", "Lettering", "Lettering"], ["motion", "motion", "Motion", "Briefing Motion"],
    ["audio", "audio_leveling", "Normalização", "Normalização"], ["auditar", "audit", "Auditoria", "Auditoria"],
  ];
  for (const [, task] of mapping) assert.match(main, new RegExp('"' + task + '":'));
  const jobs = mapping.flatMap(([, task], index) => [
    { id: task + "-active", task, title: "Outro tipo no título: " + index, status: "running" },
    { id: task + "-old", task, title: "Job histórico antigo", status: "succeeded" },
  ]);
  jobs.push({ id: "unknown", task: "tipo_antigo_desconhecido", title: "Corte: nome enganoso", status: "failed" });
  for (const [screen, task, label, prefix] of mapping) {
    vm.runInContext('telaAtiva = "' + screen + '"', context);
    context.renderizarFila(jobs);
    assert.match(elements.tituloFila.textContent, new RegExp(label));
    assert.equal(elements.activeJobs.children.length, 1);
    assert.equal(elements.historyJobs.children.length, 1);
    assert.equal(elements.activeJobs.children[0].children[0].textContent, prefix);
    assert.equal(elements.historyJobs.children[0].children[1].textContent, "Job histórico antigo");
  }
  vm.runInContext('telaAtiva = "aprender"', context);
  context.renderizarFila(jobs);
  assert.equal(elements.activeJobs.children.length, 0);
  assert.equal(elements.historyJobs.children.length, 0);
  assert.match(elements.activeJobs.textContent, /não utiliza a fila/);
});

test("fila inicia recolhida em painel estreito, expande sob demanda e deixa o resize ao CSS", () => {
  const { elements, context } = setup();
  const painel = node();
  elements.workspaceColumns.querySelector = () => painel;
  elements.btnAlternarFila = node();
  elements.btnAlternarHistorico = node();
  const listeners = [];
  context.window = { innerWidth: 320, addEventListener(name, handler) { listeners.push([name, handler]); } };
  const start = source.indexOf("  const fila = document.getElementById(\"centralTarefas\");", source.indexOf("function iniciarPainel()"));
  const end = source.indexOf("  document.getElementById(\"projectType\")", start);
  vm.runInContext("(function() {" + source.slice(start, end) + "})()", context);
  assert.equal(elements.centralTarefas.classList.contains("recolhida"), true);
  assert.equal(elements.btnAlternarFila.attributes["aria-expanded"], "false");
  elements.btnAlternarFila.onclick();
  assert.equal(elements.centralTarefas.classList.contains("recolhida"), false);
  assert.equal(elements.workspaceColumns.classList.contains("fila-expandida"), true);
  assert.equal(elements.centralTarefas.style.height, undefined);
  assert.equal(listeners.length, 0);
  elements.btnAlternarFila.onclick();
  assert.equal(painel.classList.contains("fila-recolhida"), true);
  assert.equal(elements.centralTarefas.style.height, undefined);
  assert.match(html, /@media \(max-width:700px\)/);
});

test("polling preserva uma unica requisicao por atualizacao, sem limite de seis cards", async () => {
  const { elements, context } = setup();
  let chamadas = 0;
  context.backendFetch = async (url) => { chamadas++; assert.equal(url, "/jobs?task=process&limit=500"); return { ok: true, json: async () => ({ jobs: Array.from({ length: 10 }, (_, i) => ({ id: String(i), task: "process", status: "running" })) }) }; };
  await context.atualizarCentralDeTarefas();
  assert.equal(chamadas, 1);
  assert.equal(elements.activeJobs.children.length, 10);
  assert.equal((source.match(/setInterval\(atualizarCentralDeTarefas, 2000\)/g) || []).length, 1);
});

test("falha de consulta nao parece historico vazio e recupera cards apos resposta valida", async () => {
  const { elements, context } = setup();
  context.backendFetch = async () => { throw new Error("conexao indisponivel"); };
  await context.atualizarCentralDeTarefas();
  assert.match(elements.activeJobs.textContent, /Central indisponível/);
  assert.match(elements.historyJobs.textContent, /Histórico indisponível/);
  context.backendFetch = async () => ({ ok: true, json: async () => ({ jobs: [
    { id: "recuperado", task: "process", status: "succeeded", title: "aula.mov" },
  ] }) });
  await context.atualizarCentralDeTarefas();
  assert.equal(elements.historyJobs.children.length, 1);
  assert.equal(elements.historyJobs.children[0].children[1].textContent, "aula.mov");
});
