const $ = (id) => document.getElementById(id);
const tokenStorageKey = "vllm_mcp_manager_token";
const labels = {
  analyze_image: "Analyze Image", compare_images: "Compare Images", analyze_ui: "Analyze UI",
  extract_text: "Extract Text", identify_components: "Identify Components", ask_vision: "Ask Vision",
  review_code: "Review Code", analyze_error: "Analyze Error", suggest_css: "Suggest CSS",
  compare_ui: "Compare UI", check_accessibility: "Check Accessibility",
  get_model_info: "Get Model Info", test_connection: "Test Connection",
};
const fields = {
  image: {label: "Bild", type: "file"}, first_image: {label: "Bild 1", type: "file"},
  second_image: {label: "Bild 2", type: "file"}, reference_image: {label: "Referenz", type: "file"},
  implementation_image: {label: "Nachbau", type: "file"}, question: {label: "Frage", type: "text"},
  goal: {label: "Ziel", type: "text"}, code: {label: "Quellcode", type: "textarea"},
  language: {label: "Sprache", type: "text"}, error: {label: "Fehlermeldung", type: "textarea"},
  context: {label: "Kontext", type: "text"},
};
const toolFields = {
  analyze_image: ["image"], compare_images: ["first_image", "second_image"],
  analyze_ui: ["image"], extract_text: ["image"], identify_components: ["image"],
  ask_vision: ["image", "question"], review_code: ["code", "language"],
  analyze_error: ["error", "context"], suggest_css: ["image", "goal"],
  compare_ui: ["reference_image", "implementation_image"], check_accessibility: ["image"],
  get_model_info: [], test_connection: [],
};
let token = sessionStorage.getItem(tokenStorageKey) || "";
let savedConfig = null;
let draftConfig = null;
let groups = {};
let refreshTimer = null;

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;",
  }[char]));
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {"Authorization": `Bearer ${token}`, "Content-Type": "application/json", ...options.headers},
  });
  let body;
  try { body = await response.json(); } catch { body = {}; }
  if (!response.ok) {
    if (response.status === 401) showLogin();
    throw new Error(body.detail || `HTTP ${response.status}`);
  }
  return body;
}

function showNotice(message, error = false) {
  const notice = $("notice");
  notice.textContent = message;
  notice.style.borderColor = error ? "#9b554e" : "#427453";
  notice.style.background = error ? "#332522" : "#193626";
  notice.classList.remove("hidden");
  clearTimeout(showNotice.timer);
  showNotice.timer = setTimeout(() => notice.classList.add("hidden"), 6000);
}

function showLogin() {
  token = "";
  sessionStorage.removeItem(tokenStorageKey);
  $("authOverlay").classList.remove("hidden");
  clearInterval(refreshTimer);
}

function setBadge(text, kind = "") {
  $("connectionBadge").textContent = text;
  $("connectionBadge").className = `status-badge ${kind}`;
}

function renderStats(stats) {
  $("statCalls").textContent = Number(stats.calls || 0).toLocaleString("de-DE");
  $("statTokens").textContent = Number(stats.tokens || 0).toLocaleString("de-DE");
  $("statErrors").textContent = Number(stats.errors || 0).toLocaleString("de-DE");
}

function renderTools() {
  $("toolGroups").innerHTML = Object.entries(groups).map(([groupName, names]) => `
    <div class="tool-group">
      <h3>${escapeHtml(groupName)}</h3>
      <div class="tool-grid">${names.map((name) => `
        <label class="tool-row">
          <span>${escapeHtml(labels[name] || name)}</span>
          <input type="checkbox" data-tool="${escapeHtml(name)}" ${draftConfig.enabled_tools[name] ? "checked" : ""}>
        </label>
      `).join("")}</div>
    </div>
  `).join("");
  updateToolCount();
}

function updateToolCount() {
  const count = Object.values(draftConfig?.enabled_tools || {}).filter(Boolean).length;
  $("toolCount").textContent = `${count} aktiv`;
}

function renderToolSelect() {
  const previous = $("testToolSelect").value;
  const names = Object.values(groups).flat();
  $("testToolSelect").innerHTML = names.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(labels[name] || name)}</option>`).join("");
  $("testToolSelect").value = names.includes(previous) ? previous : names[0] || "";
  renderTestFields();
}

function renderTestFields() {
  const selected = $("testToolSelect").value;
  $("testFields").innerHTML = (toolFields[selected] || []).map((name) => {
    const field = fields[name];
    if (field.type === "file") return `
      <label class="test-field">${field.label}
        <input data-input="${name}" type="file" accept="image/png,image/jpeg,image/webp">
        <img class="image-preview" alt="Bildvorschau">
      </label>`;
    if (field.type === "textarea") return `<label class="test-field">${field.label}<textarea data-input="${name}" spellcheck="false"></textarea></label>`;
    return `<label class="test-field">${field.label}<input data-input="${name}" type="text"></label>`;
  }).join("");
  $("testResult").textContent = "Noch kein Test ausgefuehrt.";
  $("testState").textContent = "Bereit";
}

function fillConfig(config) {
  savedConfig = structuredClone(config);
  draftConfig = structuredClone(config);
  $("baseUrlInput").value = config.base_url;
  $("modelSelect").innerHTML = config.model
    ? `<option value="${escapeHtml(config.model)}">${escapeHtml(config.model)}</option>`
    : '<option value="">Modellliste laden</option>';
  renderTools();
}

async function loadModels(showSuccess = false) {
  const base_url = $("baseUrlInput").value.trim();
  setBadge("Pruefe Verbindung");
  const result = await api("/api/models", {method: "POST", body: JSON.stringify({base_url})});
  const current = $("modelSelect").value || draftConfig.model;
  const models = result.models.map((item) => item.id);
  $("modelSelect").innerHTML = [
    '<option value="">Modell waehlen</option>',
    ...models.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`),
  ].join("");
  if (current && !models.includes(current)) {
    $("modelSelect").insertAdjacentHTML("beforeend", `<option value="${escapeHtml(current)}">${escapeHtml(current)} (nicht verfuegbar)</option>`);
  }
  $("modelSelect").value = current || "";
  setBadge(`${models.length} Modell(e) erreichbar`, "ready");
  if (showSuccess) showNotice(`Verbindung OK: ${models.length} Modell(e) gefunden.`);
}

async function loadLogs() {
  const data = await api("/api/logs");
  $("logOutput").textContent = data.lines.length ? data.lines.slice(-5).join("\n") : "Keine Eintraege.";
}

async function refreshStats() {
  if (!token) return;
  try {
    const data = await api("/api/status");
    renderStats(data.stats);
    await loadLogs();
  } catch (error) {
    if (token) setBadge(error.message, "error");
  }
}

async function initialize() {
  const data = await api("/api/status");
  groups = data.groups;
  fillConfig(data.config);
  renderToolSelect();
  renderStats(data.stats);
  $("mcpUrl").textContent = `${location.origin}/mcp`;
  $("authOverlay").classList.add("hidden");
  await loadLogs();
  try { await loadModels(); } catch (error) { setBadge("vLLM nicht erreichbar", "error"); }
  clearInterval(refreshTimer);
  refreshTimer = setInterval(refreshStats, 15000);
}

async function fileToDataUri(file) {
  if (!file) throw new Error("Bild fehlt");
  if (!(["image/png", "image/jpeg", "image/webp"].includes(file.type)) || file.size > 12_000_000) {
    throw new Error("PNG, JPEG oder WebP bis 12 MB waehlen");
  }
  const image = await createImageBitmap(file);
  try {
    if (image.width * image.height > 20_000_000) throw new Error("Bildaufloesung zu hoch");
    if (file.type === "image/png" && file.size <= 1_300_000 && Math.max(image.width, image.height) <= 1600) {
      return await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(new Error("Bild konnte nicht gelesen werden"));
        reader.readAsDataURL(file);
      });
    }
    const scale = Math.min(1, 1600 / Math.max(image.width, image.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(image.width * scale));
    canvas.height = Math.max(1, Math.round(image.height * scale));
    const context = canvas.getContext("2d");
    context.fillStyle = "#ffffff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    const encode = (quality) => new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
    let blob = await encode(.85);
    if (blob?.size > 1_300_000) blob = await encode(.7);
    if (!blob || blob.size > 1_300_000) throw new Error("Bild nach Verkleinerung noch zu gross");
    return await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error("Bild konnte nicht gelesen werden"));
      reader.readAsDataURL(blob);
    });
  } finally {
    image.close();
  }
}

async function runToolTest() {
  const name = $("testToolSelect").value;
  if (!name) return;
  if ($("baseUrlInput").value.trim() !== savedConfig.base_url || $("modelSelect").value !== savedConfig.model
      || JSON.stringify(draftConfig.enabled_tools) !== JSON.stringify(savedConfig.enabled_tools)) {
    showNotice("Zuerst Aenderungen speichern.", true);
    return;
  }
  $("runTestBtn").disabled = true;
  $("testState").textContent = "Laeuft";
  $("testResult").textContent = "Anfrage an vLLM laeuft...";
  try {
    const args = {};
    for (const input of $("testFields").querySelectorAll("[data-input]")) {
      const value = input.type === "file" ? await fileToDataUri(input.files[0]) : input.value;
      args[input.dataset.input] = value;
    }
    const data = await api("/api/test", {method: "POST", body: JSON.stringify({tool: name, arguments: args})});
    $("testResult").textContent = data.result;
    $("testState").textContent = "Fertig";
    renderStats(data.stats);
    await loadLogs().catch(() => {});
  } catch (error) {
    $("testResult").textContent = error.message;
    $("testState").textContent = "Fehler";
    await refreshStats().catch(() => {});
  } finally {
    $("runTestBtn").disabled = false;
  }
}

$("authForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  token = $("tokenInput").value.trim();
  $("authError").textContent = "";
  try {
    await initialize();
    sessionStorage.setItem(tokenStorageKey, token);
    $("tokenInput").value = "";
  } catch (error) {
    $("authError").textContent = error.message;
    token = "";
  }
});
$("logoutBtn").addEventListener("click", showLogin);
$("toolGroups").addEventListener("change", (event) => {
  const name = event.target.dataset.tool;
  if (!name || !draftConfig) return;
  draftConfig.enabled_tools[name] = event.target.checked;
  updateToolCount();
});
$("testToolSelect").addEventListener("change", renderTestFields);
$("testFields").addEventListener("change", (event) => {
  const input = event.target;
  if (input.type !== "file") return;
  const preview = input.parentElement.querySelector(".image-preview");
  if (preview.dataset.url) URL.revokeObjectURL(preview.dataset.url);
  preview.dataset.url = input.files[0] ? URL.createObjectURL(input.files[0]) : "";
  preview.src = preview.dataset.url;
  preview.classList.toggle("visible", !!preview.dataset.url);
});
$("testConnectionBtn").addEventListener("click", async () => {
  $("testConnectionBtn").disabled = true;
  try { await loadModels(true); } catch (error) { setBadge("vLLM nicht erreichbar", "error"); showNotice(error.message, true); }
  finally { $("testConnectionBtn").disabled = false; }
});
$("saveBtn").addEventListener("click", async () => {
  $("saveBtn").disabled = true;
  try {
    draftConfig.base_url = $("baseUrlInput").value.trim();
    draftConfig.model = $("modelSelect").value;
    const data = await api("/api/config", {method: "POST", body: JSON.stringify(draftConfig)});
    savedConfig = structuredClone(data.config);
    draftConfig = structuredClone(data.config);
    showNotice("Konfiguration gespeichert.");
  } catch (error) { showNotice(error.message, true); }
  finally { $("saveBtn").disabled = false; }
});
$("copyUrlBtn").addEventListener("click", async () => {
  const value = $("mcpUrl").textContent;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value);
    } else {
      const field = document.createElement("textarea");
      field.value = value;
      field.style.position = "fixed";
      field.style.opacity = "0";
      document.body.appendChild(field);
      field.select();
      const copied = document.execCommand("copy");
      field.remove();
      if (!copied) throw new Error("Kopieren nicht moeglich");
    }
    showNotice("MCP-URL kopiert.");
  } catch { showNotice("MCP-URL oben markieren und kopieren.", true); }
});
$("runTestBtn").addEventListener("click", runToolTest);
$("refreshLogsBtn").addEventListener("click", () => loadLogs().catch((error) => showNotice(error.message, true)));
$("resetStatsBtn").addEventListener("click", async () => {
  if (!confirm("Statistik wirklich auf 0 setzen?")) return;
  const button = $("resetStatsBtn");
  button.disabled = true;
  try {
    const data = await api("/api/stats/reset", {method: "POST"});
    renderStats(data.stats);
    showNotice("Statistik zurueckgesetzt.");
  } catch (error) {
    showNotice(error.message, true);
  } finally {
    button.disabled = false;
  }
});
$("resetLogsBtn").addEventListener("click", async () => {
  if (!confirm("Aktivitaetsprotokoll wirklich leeren?")) return;
  const button = $("resetLogsBtn");
  button.disabled = true;
  try {
    await api("/api/logs/reset", {method: "POST"});
    await loadLogs();
    showNotice("Aktivitaet zurueckgesetzt.");
  } catch (error) {
    showNotice(error.message, true);
  } finally {
    button.disabled = false;
  }
});

if (token) initialize().catch(() => showLogin());
