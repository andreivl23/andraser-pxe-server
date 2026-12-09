const connectionForm = document.querySelector("#workflow-connection");
const definitionForm = document.querySelector("#workflow-definition");
const workflowStatus = document.querySelector("#workflow-status");
const workflowTabs = [...document.querySelectorAll(".workflow-tabs [role=tab]")];
const runsTab = document.querySelector("#runs-tab");
const testForm = document.querySelector("#workflow-test");
const savedConnections = document.querySelector("#saved-connections");
const savedWorkflows = document.querySelector("#saved-workflows");
const assignedConnections = document.querySelector("#workflow-connections");
const runList = document.querySelector("#workflow-runs");
let settings = { connections: {}, workflows: {} };

async function workflowRequest(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-PXE-Action": "1" },
    body: JSON.stringify(body),
  };
  const response = await fetch(`/api/workflows${path}`, options);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.error || `Request failed (HTTP ${response.status}).`);
  }
  return response.json();
}

function reportWorkflowError(error) {
  workflowStatus.classList.add("error");
  workflowStatus.textContent = error.message;
}

function workflowMessage(message) {
  workflowStatus.classList.remove("error");
  workflowStatus.textContent = message;
}

function activateWorkflowTab(active) {
  for (const tab of workflowTabs) {
    const selected = tab === active;
    tab.setAttribute("aria-selected", selected);
    tab.tabIndex = selected ? 0 : -1;
    document.getElementById(tab.getAttribute("aria-controls")).hidden = !selected;
  }
}

for (const tab of workflowTabs) {
  tab.addEventListener("click", () => {
    activateWorkflowTab(tab);
    if (tab === runsTab) loadRuns().catch(reportWorkflowError);
  });
  tab.addEventListener("keydown", (event) => {
    const index = workflowTabs.indexOf(tab);
    const last = workflowTabs.length - 1;
    const target = {
      ArrowLeft: index === 0 ? last : index - 1,
      ArrowRight: index === last ? 0 : index + 1,
      Home: 0,
      End: last,
    }[event.key];
    if (target === undefined) return;
    event.preventDefault();
    workflowTabs[target].focus();
    workflowTabs[target].click();
  });
}

function updateLibrarySelection(list, name) {
  for (const button of list.querySelectorAll("button")) {
    button.setAttribute("aria-pressed", button.dataset.name === name);
  }
}

function renderLibrary(list, entries, selected, emptyMessage, open, describe) {
  list.replaceChildren();
  for (const [name, entry] of Object.entries(entries)) {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.name = name;
    const title = document.createElement("strong");
    title.textContent = name;
    const detail = document.createElement("small");
    detail.textContent = describe(entry);
    button.append(title, detail);
    button.addEventListener("click", () => open(name));
    item.append(button);
    list.append(item);
  }
  if (!list.children.length) {
    const item = document.createElement("li");
    item.textContent = emptyMessage;
    list.append(item);
  }
  updateLibrarySelection(list, selected);
}

function renderAssignments(selected) {
  assignedConnections.replaceChildren();
  for (const name of Object.keys(settings.connections)) {
    const label = document.createElement("label");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.name = "connections";
    checkbox.value = name;
    checkbox.checked = selected.includes(name);
    label.append(checkbox, name);
    assignedConnections.append(label);
  }
  if (!assignedConnections.children.length) {
    assignedConnections.textContent = "Add a connection to assign it here.";
  }
}

function editingName(form) {
  return form.elements.name.readOnly ? form.elements.name.value : "";
}

async function loadWorkflowSettings() {
  settings = await workflowRequest("");
  renderLibrary(savedConnections, settings.connections, editingName(connectionForm),
    "No saved connections.", fillConnection, (entry) =>
      Array.from(connectionForm.elements.kind.options).find((option) => option.value === entry.kind)?.text || entry.kind);
  renderLibrary(savedWorkflows, settings.workflows, editingName(definitionForm),
    "No saved workflows.", fillWorkflow, (entry) => entry.event_type);
  renderAssignments(new FormData(definitionForm).getAll("connections"));
}

function showConnectionFields() {
  for (const fields of connectionForm.querySelectorAll("[data-connection-kind]")) {
    fields.hidden = fields.dataset.connectionKind !== connectionForm.elements.kind.value;
  }
}

function fillConnection(name) {
  const profile = settings.connections[name];
  connectionForm.elements.name.value = name;
  connectionForm.elements.name.readOnly = true;
  document.querySelector("#connection-editor-title").textContent = `Edit ${name}`;
  updateLibrarySelection(savedConnections, name);
  for (const field of ["kind", "url", "secret", "model", "tools", "fields", "create_model_id", "create_status_id"]) {
    connectionForm.elements[field].value = profile[field] ?? "";
  }
  showConnectionFields();
}

function fillWorkflow(name) {
  const workflow = settings.workflows[name];
  definitionForm.reset();
  definitionForm.elements.name.value = name;
  definitionForm.elements.name.readOnly = true;
  document.querySelector("#workflow-editor-title").textContent = `Edit ${name}`;
  updateLibrarySelection(savedWorkflows, name);
  testForm.reset();
  testForm.hidden = false;
  definitionForm.elements.source.value = workflow.source;
  definitionForm.elements.event_type.value = workflow.event_type;
  definitionForm.elements.trigger.value = workflow.automatic ? "automatic" : workflow.client_enabled ? "client" : "manual";
  renderAssignments(workflow.connections);
}

connectionForm.elements.kind.addEventListener("change", showConnectionFields);
document.querySelector("#new-connection").addEventListener("click", () => {
  connectionForm.reset();
  connectionForm.elements.name.readOnly = false;
  document.querySelector("#connection-editor-title").textContent = "New connection";
  updateLibrarySelection(savedConnections, "");
  showConnectionFields();
  connectionForm.elements.name.focus();
});
document.querySelector("#new-workflow").addEventListener("click", () => {
  definitionForm.reset();
  definitionForm.elements.name.readOnly = false;
  document.querySelector("#workflow-editor-title").textContent = "New workflow";
  updateLibrarySelection(savedWorkflows, "");
  renderAssignments([]);
  testForm.hidden = true;
  definitionForm.elements.name.focus();
});
document.querySelector("#workflow-file").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  if (file.size > 128 * 1024) {
    reportWorkflowError(new Error("Workflow script exceeds 128 KiB."));
    return;
  }
  try {
    definitionForm.elements.source.value = await file.text();
  } catch (error) {
    reportWorkflowError(error);
  }
});

connectionForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(connectionForm));
  const split = (value) => value.split(",").map((part) => part.trim()).filter(Boolean);
  for (const field of ["tools", "fields"]) data[field] = split(data[field]);
  for (const field of ["create_model_id", "create_status_id"]) data[field] = data[field] ? Number(data[field]) : null;
  try {
    if (!editingName(connectionForm) && Object.hasOwn(settings.connections, data.name)) {
      throw new Error("Select the saved connection to edit it, or use a different name.");
    }
    await workflowRequest(`/connections/${encodeURIComponent(data.name)}`, data);
    await loadWorkflowSettings();
    fillConnection(data.name);
    workflowMessage("Connection saved.");
  } catch (error) {
    reportWorkflowError(error);
  }
});

definitionForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = new FormData(definitionForm);
  const name = data.get("name");
  try {
    if (!editingName(definitionForm) && Object.hasOwn(settings.workflows, name)) {
      throw new Error("Select the saved workflow to edit it, or use a different name.");
    }
    await workflowRequest(`/definitions/${encodeURIComponent(name)}`, {
      source: data.get("source"),
      event_type: data.get("event_type"),
      connections: data.getAll("connections"),
      client_enabled: data.get("trigger") === "client",
      automatic: data.get("trigger") === "automatic",
    });
    await loadWorkflowSettings();
    fillWorkflow(name);
    workflowMessage("Workflow saved.");
  } catch (error) {
    reportWorkflowError(error);
  }
});

testForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = definitionForm.elements.name.value;
  try {
    await workflowRequest(`/definitions/${encodeURIComponent(name)}/test`, {
      event_id: new FormData(event.currentTarget).get("event_id"),
    });
    activateWorkflowTab(runsTab);
    runsTab.focus();
    await loadRuns();
    workflowMessage("Dry run queued.");
  } catch (error) {
    reportWorkflowError(error);
  }
});

function renderRun(run) {
  const li = document.createElement("li");
  const title = document.createElement("strong");
  title.textContent = `${run.workflow} · ${run.state}${run.dry_run ? " · dry run" : ""}`;
  li.append(title);
  const output = document.createElement("pre");
  output.textContent = [run.event_id, run.output?.summary, run.output?.message,
    run.output?.proposal && JSON.stringify(run.output.proposal, null, 2)].filter(Boolean).join("\n");
  li.append(output);
  if (run.state === "waiting") {
    for (const decision of ["apply", "skip"]) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = decision === "apply" ? "Apply proposed change" : "Skip";
      if (decision === "skip") button.classList.add("workflow-secondary");
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          await workflowRequest(`/runs/${run.id}/response`, { decision });
          await loadRuns();
        } catch (error) {
          reportWorkflowError(error);
          button.disabled = false;
        }
      });
      li.append(button);
    }
  }
  return li;
}

async function loadRuns() {
  const { runs } = await workflowRequest("/runs");
  runList.replaceChildren(...runs.map(renderRun));
  if (!runs.length) {
    const empty = document.createElement("li");
    empty.textContent = "No workflow runs yet.";
    runList.append(empty);
  }
}

document.querySelector("#refresh-workflows").addEventListener("click", () => loadRuns().catch(reportWorkflowError));
loadWorkflowSettings().catch(reportWorkflowError);
