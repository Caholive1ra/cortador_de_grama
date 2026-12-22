const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync(__dirname + "/main.js", "utf8");
const html = fs.readFileSync(__dirname + "/index.html", "utf8");

test("botoes FIAP sem desenho nativo preservam teclado e desabilitacao", () => {
  const listeners = {};
  let clicks = 0;
  const control = {
    classList: { add() {} }, attributes: {},
    setAttribute(name, value) { this.attributes[name] = value; },
    addEventListener(name, fn) { listeners[name] = fn; },
    onclick() { clicks++; },
  };
  const body = source.slice(source.indexOf("function prepararBotaoUxP("), source.indexOf("function textoEstadoJob("));
  const context = vm.createContext({ document: {} });
  vm.runInContext(body, context);
  context.prepararBotaoUxP(control);
  assert.equal(control.attributes.role, "button");
  assert.equal(control.tabIndex, 0);
  listeners.keydown({ key: "Enter", preventDefault() {} });
  assert.equal(clicks, 1);
  control.disabled = true;
  assert.equal(control.attributes["aria-disabled"], "true");
  assert.equal(control.tabIndex, -1);
  listeners.keydown({ key: " ", preventDefault() {} });
  assert.equal(clicks, 1);
  assert.match(html, /\.uxp-button \{[^}]*background-color:#ed145b/);
});

test("letterings preserva contexto opcional e Motion usa altura explicita no input", () => {
  assert.match(html, /Identifique termos, siglas e conceitos importantes da aula\./);
  assert.match(html, /id="letteringContext"/);
  assert.match(source, /course_context: contexto \? contexto\.value : ""/);
  assert.match(html, /input\[type="text"\] \{ height:38px; min-height:38px; padding:9px 10px; line-height:18px; overflow:visible; \}/);
  assert.match(html, /id="motionScreenMedia" type="text"/);
});

test("aprendizado envia referencia automaticamente e só confirma cloud após outbox esvaziar", async () => {
  const result = { hidden: true, style: {}, dataset: {}, textContent: "" };
  const elements = {
    btnAprender: { disabled: false }, learningProjectType: { value: "videoaula" },
    generalFeedbackNote: { value: "" }, learningResult: result,
  };
  let sent;
  let callback;
  const context = vm.createContext({
    LEARNING_URL: "http://localhost/learning/compare-xml",
    CLOUD_STATUS_URL: "http://localhost/learning/cloud-status",
    ultimoXmlGeradoPath: null, ultimoDiagnosticoPath: null,
    document: {
      getElementById: (id) => elements[id],
      querySelectorAll: () => [{ value: "cortes_desnecessarios" }],
    },
    selecionarFontes: async () => ["C:/PGM/a_cortado_1.xml"],
    selecionarFonte: async () => "C:/final.xml",
    definirStatus() {}, resumoOperacao: () => "ok", mostrarResumoOperacao() {},
    backendFetch: async (url, options) => {
      if (url.endsWith("/cloud-status")) return { ok: true, json: async () => ({ pending: 0 }) };
      sent = JSON.parse(options.body);
      return { ok: true, json: async () => ({
        comparison: { metrics: { agreement_rate: .8, ai_kept_editor_cut_frames: 3, ai_cut_editor_kept_frames: 2 } },
        learning_summary: { feedback_id: "id1", duplicate: false, diagnostic_found: false },
        cloud_sync: { queued: true, status: { enabled: true, configured: true } },
      }) };
    },
    setTimeout(fn) { callback = fn; },
  });
  vm.runInContext(source.slice(source.indexOf("async function registrarAprendizado()"), source.indexOf("async function bancoRequest(")), context);
  await context.registrarAprendizado();
  assert.equal(sent.dataset_role, "reference");
  assert.equal(sent.general_feedback[0], "cortes_desnecessarios");
  assert.match(result.textContent, /Confirmação do banco ainda pendente/);
  await callback();
  assert.match(result.textContent, /Envio confirmado pelo serviço cloud/);
});
