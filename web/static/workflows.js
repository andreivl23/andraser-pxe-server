const connectionForm = document.querySelector("#workflow-connection");
const definitionForm = document.querySelector("#workflow-definition");
const workflowStatus = document.querySelector("#workflow-status");
const historyPanel = document.querySelector("#workflow-history");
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

function optionsFor(element, values, selected = []) {
  element.replaceChildren(...values.map((value) => new Option(value, value, false, selected.includes(value))));
}

async function loadWorkflowSettings() {
  settings = await workflowRequest("");
  const names = Object.keys(settings.connections);
  const selected = new FormData(definitionForm).getAll("connections");
  optionsFor(document.querySelector("#connection-names"), names);
  optionsFor(document.querySelector("#workflow-connections"), names, selected);
  optionsFor(document.querySelector("#workflow-names"), Object.keys(settings.workflows));
}

function showConnectionFields() {
  for (const fields of connectionForm.querySelectorAll("[data-connection-kind]")) {
    fields.hidden = fields.dataset.connectionKind !== connectionForm.elements.kind.value;
  }
}

function fillConnection() {
  const profile = settings.connections[connectionForm.elements.name.value];
  if (!profile) return;
  for (const field of ["kind", "url", "secret", "model", "tools", "fields", "create_model_id", "create_status_id"]) {
    connectionForm.elements[field].value = profile[field] ?? "";
  }
  showConnectionFields();
}

function fillWorkflow() {
  const workflow = settings.workflows[definitionForm.elements.name.value];
  if (!workflow) return;
  definitionForm.elements.source.value = workflow.source;
  definitionForm.elements.event_type.value = workflow.event_type;
  definitionForm.elements.trigger.value = workflow.automatic ? "automatic" : workflow.client_enabled ? "client" : "manual";
  optionsFor(document.querySelector("#workflow-connections"), Object.keys(settings.connections), workflow.connections);
}

connectionForm.elements.kind.addEventListener("change", showConnectionFields);
connectionForm.elements.name.addEventListener("change", fillConnection);
definitionForm.elements.name.addEventListener("change", fillWorkflow);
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
    await workflowRequest(`/connections/${encodeURIComponent(data.name)}`, data);
    await loadWorkflowSettings();
    workflowMessage("Connection saved.");
  } catch (error) {
    reportWorkflowError(error);
  }
});

definitionForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = new FormData(definitionForm);
  try {
    await workflowRequest(`/definitions/${encodeURIComponent(data.get("name"))}`, {
      source: data.get("source"),
      event_type: data.get("event_type"),
      connections: data.getAll("connections"),
      client_enabled: data.get("trigger") === "client",
      automatic: data.get("trigger") === "automatic",
    });
    await loadWorkflowSettings();
    workflowMessage("Workflow saved.");
  } catch (error) {
    reportWorkflowError(error);
  }
});

document.querySelector("#workflow-test").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = definitionForm.elements.name.value;
  try {
    await workflowRequest(`/definitions/${encodeURIComponent(name)}/test`, {
      event_id: new FormData(event.currentTarget).get("event_id"),
    });
    historyPanel.open = true;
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
historyPanel.addEventListener("toggle", () => {
  if (historyPanel.open) loadRuns().catch(reportWorkflowError);
});
loadWorkflowSettings().catch(reportWorkflowError);
