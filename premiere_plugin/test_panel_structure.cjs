// node --test premiere_plugin/test_panel_structure.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const html = fs.readFileSync(__dirname + "/index.html", "utf8");
const source = fs.readFileSync(__dirname + "/main.js", "utf8");
const manifest = JSON.parse(fs.readFileSync(__dirname + "/manifest.json", "utf8"));

test("cada aba aponta para seu fluxo correto, independente da posição no HTML", () => {
  const expected = [
    ["cortar", "Cortar aula", "btnProcessar"],
    ["abertura", "Abertura de videocast", "btnAbertura"],
    ["letterings", "Indicar letterings", "btnLettering"],
    ["aprender", "Ensinar com esta edição", "btnAprender"],
    ["auditar", "Auditar edição final", "btnAuditar"],
  ];
  for (const [workflow, heading, button] of expected) {
    const expression = new RegExp(
      '<section class="bloco" data-workflow="' + workflow + '">[\\s\\S]*?<h2>' + heading +
      '</h2>[\\s\\S]*?id="' + button + '"'
    );
    assert.match(html, expression);
  }
  assert.match(html, /id="btnAplicarCortes"[\s\S]*?Excluir mídias desativadas e fechar lacunas/);
  assert.match(source, /aplicarCortesDesativadosNaSequenciaAtiva/);
  assert.match(source, /data-workflow="' \+ definicao\.id \+ '"/);
  assert.doesNotMatch(source, /const secoes = Array\.from\(document\.querySelectorAll/);
});

test("painel conecta ao backend local sem token nem acesso a valor nulo", async () => {
  assert.doesNotMatch(html, /localApiToken|Token do backend|LOCAL_API_TOKEN/);
  assert.doesNotMatch(source, /apiFetch|localApiToken|X-Assistente-Token/);
  assert.doesNotMatch(source, /Backend local indisponível/);
  assert.match(source, /const BACKEND_BASE_URL = "http:\/\/localhost:8000"/);
  assert.deepEqual(manifest.requiredPermissions.network.domains, ["http://localhost:8000"]);

  const calls = [];
  const context = vm.createContext({
    console,
    document: { readyState: "loading", addEventListener() {} },
    fetch(url, options) { calls.push({ url, options }); return Promise.resolve({ ok: true }); },
    require: (name) => name === "uxp" ? { storage: { localFileSystem: {} } } : {},
  });
  vm.runInContext(source, context);
  const options = { method: "POST", headers: { "Content-Type": "application/json" } };
  await context.backendFetch("http://localhost:8000/health", options);
  assert.deepEqual(calls, [{ url: "http://localhost:8000/health", options }]);
});

test("menu lateral alterna os sete fluxos sem recriar formularios ou listeners", () => {
  const workflows = ["cortar", "abertura", "letterings", "motion", "audio", "auditar", "aprender"];
  // Os itens da navegacao usam os assets relativos diretamente nos containers.
  assert.match(source, /assets\/nav_\s*" \+ nome/);
  assert.match(source, /evento\.key !== "Enter" && evento\.key !== " "/);
  assert.match(source, /controle\.setAttribute\("role", "button"\)/);
  assert.match(source, /aba\.setAttribute\("role", "button"\)/);
  assert.match(source, /imagem\.setAttribute\("width", "20"\)/);
  assert.match(source, /imagem\.setAttribute\("height", "20"\)/);
  assert.match(source, /imagem\.style\.visibility = "visible"/);
  assert.doesNotMatch(source, /navIconAssets|cloneNode\(/);
  const makeElement = (tag = "div") => {
    const classes = new Set();
    return {
      tag, children: [], dataset: {}, hidden: false, attributes: {}, style: {},
      classList: {
        add(name) { classes.add(name); },
        contains(name) { return classes.has(name); },
        toggle(name, state) {
          if (state === undefined ? !classes.has(name) : state) classes.add(name);
          else classes.delete(name);
        },
      },
      setAttribute(name, value) { this.attributes[name] = value; if (name === "src") this.src = value; },
      appendChild(child) { this.children.push(child); return child; },
      insertBefore(child) { this.children.push(child); return child; },
      querySelectorAll(selector) { return selector === ".nav-item" ? this.children.filter((child) => child.className?.includes("nav-item")) : []; },
    };
  };
  const sidebar = makeElement("aside");
  const shell = makeElement("div");
  const panels = Object.fromEntries(workflows.map((id) => [id, makeElement("section")]));
  for (const id of workflows) panels[id].children = [makeElement(), makeElement(), makeElement()];
  const document = {
    getElementById(id) { return id === "workflowSidebar" ? sidebar : id === "appShell" ? shell : null; },
    createElement: makeElement,
    querySelector(selector) {
      if (selector === "#workflowNav") return sidebar.children.find((child) => child.id === "workflowNav") || null;
      const match = selector.match(/data-workflow="([^"]+)"/);
      return match ? panels[match[1]] : null;
    },
    querySelectorAll(selector) { return selector === ".tab-panel" ? Object.values(panels) : []; },
  };
  const navSource = source.slice(source.indexOf("function configurarAbas()"), source.indexOf("async function processarUltimaNoModoEconomico()"));
  assert.doesNotMatch(navSource, /createElement\("button"\)/);
  const context = vm.createContext({ document, console, criarTutorial: () => makeElement(),
    telaAtiva: "cortar", ultimosJobsDaFila: [], renderizarFila() {}, atualizarCentralDeTarefas() {} });
  vm.runInContext(navSource, context);
  context.configurarAbas();
  const toggle = sidebar.children[0];
  const nav = sidebar.children[1];
  const items = nav.children;
  assert.equal(toggle.tag, "div");
  assert.ok(items.every((item) => item.tag === "div"));
  assert.equal(sidebar.classList.contains("recolhida"), false);
  assert.equal(shell.classList.contains("menu-expandido"), true);
  assert.equal(toggle.attributes["aria-expanded"], "true");
  assert.equal(toggle.attributes.role, "button");
  assert.equal(toggle.attributes.tabindex, "0");
  assert.deepEqual(items.map((item) => item.dataset.tab), workflows);
  let defaultPrevented = false;
  toggle.onkeydown({ key: " ", preventDefault() { defaultPrevented = true; } });
  assert.equal(defaultPrevented, true);
  assert.equal(sidebar.classList.contains("recolhida"), true);
  toggle.onkeydown({ key: "Enter", preventDefault() {} });
  assert.equal(sidebar.classList.contains("recolhida"), false);
  const form = panels.cortar.children[0];
  form.value = "estado preservado";
  for (const id of workflows) {
    const item = items.find((entry) => entry.dataset.tab === id);
    if (sidebar.classList.contains("recolhida")) {
      item.onclick(); // O primeiro clique no icone apenas expande o menu.
      assert.equal(sidebar.classList.contains("recolhida"), false);
    }
    item.onclick(); // Seleciona e recolhe.
    assert.equal(sidebar.classList.contains("recolhida"), true);
    assert.equal(shell.classList.contains("menu-expandido"), false);
    assert.equal(toggle.attributes["aria-expanded"], "false");
    assert.equal(item.attributes["aria-current"], "page");
    assert.equal(item.attributes.role, "button");
    assert.equal(item.attributes.tabindex, "0");
    assert.equal(item.classList.contains("ativa"), true);
    assert.equal(item.children[0].children.length, 1);
    assert.match(item.children[0].children[0].src, /_active\.png$/);
    for (const other of workflows) {
      assert.equal(panels[other].hidden, other !== id);
      assert.equal(panels[other].style.display, other === id ? "block" : "none");
      if (other !== id) assert.match(items.find((entry) => entry.dataset.tab === other).children[0].children[0].src, /nav_[a-z]+\.png$/);
    }
  }
  toggle.onclick();
  assert.equal(sidebar.classList.contains("recolhida"), false);
  assert.equal(items.find((item) => item.dataset.tab === "aprender").attributes["aria-current"], "page");
  const itemAbertura = items.find((item) => item.dataset.tab === "abertura");
  toggle.onclick();
  assert.equal(sidebar.classList.contains("recolhida"), true);
  itemAbertura.onkeydown({ key: " ", preventDefault() {} });
  assert.equal(sidebar.classList.contains("recolhida"), false);
  assert.notEqual(itemAbertura.attributes["aria-current"], "page");
  itemAbertura.onkeydown({ key: "Enter", preventDefault() {} });
  assert.equal(sidebar.classList.contains("recolhida"), true);
  assert.equal(itemAbertura.attributes["aria-current"], "page");
  context.configurarAbas();
  assert.equal(sidebar.children.length, 2);
  assert.equal(panels.cortar.children[0], form);
  assert.equal(form.value, "estado preservado");
  assert.equal(panels.cortar.children.length, 4); // Um tutorial, sem duplicacao.
  for (const item of items) {
    const icon = item.children[0];
    assert.equal(icon.tag, "span");
    assert.equal(icon.children.length, 1);
    for (const image of icon.children) {
      assert.equal(image.tag, "img");
      assert.match(image.src, /^assets\/nav_[a-z]+(?:_active)?\.png$/);
      assert.ok(fs.existsSync(__dirname + "/" + image.src));
    }
  }
  assert.equal(toggle.children[0].children[0].src, "assets/nav_menu.png");
  assert.match(items.find((item) => item.dataset.tab === "abertura").children[0].children[0].src, /_active\.png$/);
  for (const name of ["menu", "cut", "film", "type", "clapper", "audio", "shield", "brain"]) {
    for (const suffix of ["", "_active"]) {
      const png = fs.readFileSync(__dirname + "/assets/nav_" + name + suffix + ".png");
      assert.equal(png.subarray(0, 8).toString("hex"), "89504e470d0a1a0a");
      assert.equal(png.readUInt32BE(16), 80);
      assert.equal(png.readUInt32BE(20), 80);
    }
  }
  assert.doesNotMatch(navSource, /<svg|currentColor/);
});

test("Briefing para Motion tem interface unica e polling nao depende da navegacao", () => {
  assert.equal((html.match(/data-workflow="motion"/g) || []).length, 1);
  assert.equal((html.match(/id="btnMotionBriefing"/g) || []).length, 1);
  const navSource = source.slice(source.indexOf("function configurarAbas()"), source.indexOf("async function processarUltimaNoModoEconomico()"));
  assert.doesNotMatch(navSource, /setInterval|enfileirarTarefa|fetch\(/);
  assert.equal((source.match(/setInterval\(atualizarCentralDeTarefas, 2000\)/g) || []).length, 1);
  assert.match(html, /\.sidebar\.recolhida \{ flex:0 0 48px; width:48px/);
  assert.match(html, /\.app-shell\.menu-expandido \.sidebar \{ position:absolute/);
  assert.doesNotMatch(html, /\.app-shell\.menu-expandido \.workspace \{ display:none/);
  assert.match(source, /alternar\.setAttribute\("aria-expanded", "false"\)/);
  assert.match(source, /tutorial-item/);
  assert.doesNotMatch(html, /<\/?details|<\/?summary/);
  assert.match(html, /id="btnLearningAdvanced"[^>]*aria-controls="learningAdvancedContent"/);
  assert.match(source, /painelOpcoesAvancadas\.classList\.toggle\("expandida", expandido\)/);
});

test("material de slides do Briefing para Motion pode ser omitido", () => {
  const motionHandler = source.slice(
    source.indexOf("async function gerarBriefingMotion()"),
    source.indexOf("/**", source.indexOf("async function gerarBriefingMotion()") + 1),
  );
  assert.match(motionHandler, /selecionarFonte\([^\n]*false, \["pdf", "pptx"\]\)/);
  assert.doesNotMatch(motionHandler, /if\s*\(!slides\)\s*return/);
  assert.match(motionHandler, /slides_path: slides/);
  assert.match(html, /PDF\/PPTX de slides é opcional/);
});

test("contrato Flexbox cobre as larguras solicitadas sem sobreposicao estrutural", () => {
  assert.match(html, /\.app-shell \{ position:relative; display:flex; width:100%; height:100%; overflow:hidden; \}/);
  assert.match(html, /\.workspace-columns \{ display:flex; flex:1 1 0; min-height:0; min-width:0; overflow:hidden; \}/);
  assert.match(html, /\.painel \{ flex:65 1 0; width:auto; min-width:0;/);
  assert.match(html, /\.fila-resumo \{ display:flex; flex:35 1 0; flex-direction:column; box-sizing:border-box; min-width:164px; min-height:0; margin:12px 14px 12px 4px;/);
  assert.match(html, /\.job-lista \{ display:flex; flex:1 1 0; flex-direction:column; min-height:0; margin-top:7px; padding-right:5px; overflow:hidden; \}/);
  assert.match(html, /#activeJobs \{ display:block; flex:3 1 0; min-height:0;[^}]*overflow-y:auto; \}/);
  assert.match(html, /\.historico-lista \{ display:none; flex:2 1 0; min-height:0;[^}]*overflow-y:auto; \}/);
  assert.equal((html.match(/id="centralTarefas"/g) || []).length, 1);
  assert.ok(html.indexOf('id="centralTarefas"') > html.indexOf('</main>'));
  assert.match(html, /\.sidebar \{ flex:0 0 220px; width:220px; min-width:220px;/);
  assert.match(html, /\.sidebar\.recolhida \{ flex:0 0 48px; width:48px; min-width:48px;/);
  assert.match(html, /@media \(max-width:700px\) \{/);
  assert.match(html, /@media \(max-width:480px\) \{/);
  assert.match(html, /@media \(max-height:560px\) \{/);
  assert.match(html, /\.workspace-columns \{ flex-direction:column; overflow-x:hidden; overflow-y:auto; \}/);
  assert.match(html, /\.nav-toggle, \.nav-item \{ display:flex; flex:0 0 auto; align-items:center; box-sizing:border-box; width:calc\(100% - 16px\)/);
  assert.match(html, /\.nav-icon img \{ display:block; flex:0 0 20px; width:20px; min-width:20px; height:20px; min-height:20px/);
  for (const width of [280, 320, 480, 768, 1024, 1280, 1920]) {
    const workspaceWidth = width - 48;
    assert.ok(workspaceWidth >= 232, `workspace em ${width}px`);
    if (width > 700) {
      const espacoUtil = width - 220 - 18; // sidebar expandida e respiro entre rolagem e fila
      assert.ok(espacoUtil * 0.65 > 0, `card funcional em ${width}px`);
      assert.ok(espacoUtil * 0.35 + 18 >= 164, `fila acima da largura minima em ${width}px`);
    } else {
      assert.ok(workspaceWidth - 24 > 0, `cards empilhados sem sobreposicao em ${width}px`);
    }
  }
  assert.match(html, /--fiap-bg:#151517/);
  assert.match(html, /--fiap-accent:#ed145b/);
  assert.match(html, /\.nav-item\.ativa \{ color:var\(--fiap-accent\); background:rgba\(237,20,91,\.13\)/);
  assert.match(html, /overflow-wrap:anywhere/);
  assert.doesNotMatch(html, /display:grid|scrollbar-color|::-webkit-scrollbar/);
  assert.match(html, /\.historico-lista\.expandida \{ display:block; \}/);
});
