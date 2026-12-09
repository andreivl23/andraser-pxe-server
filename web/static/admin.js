const form = document.querySelector("#upload");
const progress = document.querySelector("#progress");
const statusLine = document.querySelector("#status");
const uploadButton = form.querySelector("button");
const activationButtons = [...document.querySelectorAll(".activate")];

function showStatus(message, error = false) {
  statusLine.textContent = message;
  statusLine.classList.toggle("error", error);
}

async function readChecksum(sidecar, filename) {
  if (!sidecar) return "";
  if (sidecar.size > 4096) throw new Error("The checksum sidecar is too large.");
  const match = (await sidecar.text()).trim().match(/^([a-f0-9]{64})(?: [ *](.+))?$/i);
  if (!match || (match[2] && match[2] !== filename)) {
    throw new Error("Choose a SHA-256 sidecar for the selected ISO.");
  }
  return match[1];
}

function uploadIso(iso, checksum) {
  return new Promise((resolve, reject) => {
    const upload = new XMLHttpRequest();
    upload.open("POST", "/api/import");
    upload.setRequestHeader("Content-Type", "application/octet-stream");
    upload.setRequestHeader("X-PXE-Action", "1");
    upload.setRequestHeader("X-ISO-Name", iso.name);
    if (checksum) upload.setRequestHeader("X-ISO-SHA256", checksum);
    upload.responseType = "json";
    upload.upload.onprogress = (event) => {
      if (event.lengthComputable) progress.value = 100 * event.loaded / event.total;
    };
    upload.upload.onload = () => showStatus("Validating and importing the ISO…");
    upload.onload = () => {
      if (upload.status >= 200 && upload.status < 300) resolve(upload.response);
      else reject(new Error(upload.response?.error || `Upload failed (HTTP ${upload.status}).`));
    };
    upload.onerror = () => reject(new Error("Connection lost during upload."));
    upload.send(iso);
  });
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  uploadButton.disabled = true;
  progress.hidden = false;
  progress.value = 0;
  try {
    const iso = document.querySelector("#iso").files[0];
    const checksum = await readChecksum(document.querySelector("#checksum").files[0], iso.name);
    showStatus("Uploading…");
    const result = await uploadIso(iso, checksum);
    sessionStorage.setItem("importStatus", result.duplicate ? "This ISO is already imported." : "ISO imported. Select Activate to boot it.");
    location.reload();
  } catch (error) {
    showStatus(error.message, true);
    progress.hidden = true;
    uploadButton.disabled = false;
  }
});

for (const button of activationButtons) {
  button.addEventListener("click", async () => {
    activationButtons.forEach((element) => { element.disabled = true; });
    try {
      const response = await fetch("/api/activate", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-PXE-Action": "1" },
        body: JSON.stringify({ key: button.dataset.key }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error);
      for (const element of activationButtons) {
        const active = result.active === element.dataset.key;
        element.hidden = active;
        element.previousElementSibling.hidden = !active;
        const deleteButton = element.parentElement.querySelector(".delete");
        if (deleteButton) deleteButton.hidden = active;
      }
      showStatus("Active image updated for new boots.");
    } catch (error) {
      showStatus(error.message, true);
    } finally {
      activationButtons.forEach((element) => { element.disabled = false; });
    }
  });
}

for (const button of document.querySelectorAll(".delete")) {
  button.addEventListener("click", async () => {
    if (!confirm(`Delete ${button.dataset.name} from the PXE server?`)) return;
    button.disabled = true;
    try {
      const response = await fetch("/api/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-PXE-Action": "1" },
        body: JSON.stringify({ key: button.dataset.key }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error);
      sessionStorage.setItem("importStatus", "Image deleted.");
      location.reload();
    } catch (error) {
      showStatus(error.message, true);
      button.disabled = false;
    }
  });
}

const scriptForm = document.querySelector("#script-editor");
const savedScript = document.querySelector("#saved-script");
const scriptFile = document.querySelector("#script-file");
const scriptName = document.querySelector("#script-name");
const scriptContent = document.querySelector("#script-content");
const deleteScript = document.querySelector("#delete-script");
const scriptStatus = document.querySelector("#script-status");
const maxScriptBytes = Number(scriptForm.dataset.maxBytes);
let editingScript = "";

function showScriptStatus(message, error = false) {
  scriptStatus.textContent = message;
  scriptStatus.classList.toggle("error", error);
}

function showScript(name, content = "") {
  editingScript = name;
  savedScript.value = name;
  scriptName.value = name;
  scriptName.readOnly = Boolean(name);
  scriptContent.value = content;
  deleteScript.hidden = !name;
}

async function scriptRequest(url, options) {
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

async function editScript(action) {
  const controls = [...scriptForm.elements];
  controls.forEach((element) => { element.disabled = true; });
  showScriptStatus("");
  try {
    await action();
  } catch (error) {
    savedScript.value = editingScript;
    showScriptStatus(error.message, true);
  } finally {
    controls.forEach((element) => { element.disabled = false; });
  }
}

savedScript.addEventListener("change", () => editScript(async () => {
  const name = savedScript.value;
  const { content } = name ? await scriptRequest(`/api/scripts/${encodeURIComponent(name)}`) : {};
  showScript(name, content);
}));

scriptFile.addEventListener("change", () => editScript(async () => {
  const [file] = scriptFile.files;
  scriptFile.value = "";
  if (!file) return;
  if (file.size > maxScriptBytes) throw new Error("The script exceeds the 128 KiB limit.");
  try {
    scriptContent.value = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
  } catch {
    throw new Error("Could not read the file as UTF-8 text.");
  }
  if (!editingScript) scriptName.value = file.name;
}));

scriptForm.addEventListener("submit", (event) => {
  event.preventDefault();
  editScript(async () => {
    const { name, content } = await scriptRequest("/api/scripts", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-PXE-Action": "1" },
      body: JSON.stringify({ name: scriptName.value, content: scriptContent.value, create: !editingScript }),
    });
    if (!editingScript) savedScript.add(new Option(name, name));
    showScript(name, content);
    showScriptStatus("Script saved for new PXE boots.");
  });
});

deleteScript.addEventListener("click", () => {
  if (!confirm(`Delete ${editingScript} from the PXE server?`)) return;
  editScript(async () => {
    await scriptRequest(`/api/scripts/${encodeURIComponent(editingScript)}/delete`, {
      method: "POST",
      headers: { "X-PXE-Action": "1" },
    });
    savedScript.remove(savedScript.selectedIndex);
    showScript("");
    showScriptStatus("Script deleted from new PXE boots.");
  });
});

const buildButton = document.querySelector("#build-image");
const buildStatus = document.querySelector("#build-status");
const buildSource = document.querySelector("#build-source");
const buildResult = document.querySelector("#build-result");
const buildDetails = document.querySelector("#build-details");
const buildLog = document.querySelector("#build-log");
let submittingBuild = false;

const buildMessages = {
  queued: "Build queued.",
  building: "Building the andRaser ISO…",
  importing: "Validating and importing the ISO…",
  succeeded: "Image imported. Refresh the boot images to activate it.",
  failed: "Build failed.",
};

async function refreshBuild() {
  const response = await fetch("/api/build");
  if (!response.ok) throw new Error("Unable to read builder status.");
  const { available, job, log } = await response.json();
  if (submittingBuild) return;
  const state = job?.state;
  buildButton.disabled = !available || ["queued", "building", "importing"].includes(state);
  buildStatus.textContent = job?.message || buildMessages[state] ||
    (available ? "Ready to build." : "Builder is disabled. Start the builder profile to build an image.");
  if (!available && buildButton.disabled && ["queued", "building", "importing"].includes(state)) {
    buildStatus.textContent = "Builder stopped. Start it again to recover the job.";
  }
  buildSource.textContent = job?.commit || job?.ref || "";
  buildSource.hidden = !buildSource.textContent;
  buildResult.hidden = state !== "succeeded";
  buildDetails.hidden = !log;
  if (buildLog.textContent !== log) buildLog.textContent = log;
}

async function pollBuild() {
  try {
    await refreshBuild();
  } catch (error) {
    buildButton.disabled = true;
    buildStatus.textContent = error.message;
  } finally {
    setTimeout(pollBuild, 4000);
  }
}

buildButton.addEventListener("click", async () => {
  submittingBuild = true;
  buildButton.disabled = true;
  try {
    const response = await fetch("/api/build", {
      method: "POST",
      headers: { "X-PXE-Action": "1" },
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    buildStatus.textContent = buildMessages.queued;
    buildDetails.hidden = true;
    buildResult.hidden = true;
  } catch (error) {
    buildStatus.textContent = error.message;
  } finally {
    submittingBuild = false;
  }
});

pollBuild();

const updateButton = document.querySelector("#update-server");
const updateStatus = document.querySelector("#update-status");
const busyUpdateStates = ["queued", "checking", "building", "applying"];
const updateMessages = {
  queued: "Update queued.",
  checking: "Checking for a newer server version…",
  building: "Building the new server containers…",
  applying: "Restarting the server services. The page will reconnect automatically.",
  current: "The server is already up to date.",
  updated: "The PXE server was updated. Refresh the page to load the latest UI.",
  failed: "Update failed. Check the host updater log.",
};
let submittingUpdate = false;

async function pollUpdate() {
  try {
    const response = await fetch("/api/update");
    if (!response.ok) throw new Error();
    const update = await response.json();
    if (submittingUpdate) return;
    updateButton.disabled = !update.available || busyUpdateStates.includes(update.state);
    updateStatus.textContent = updateMessages[update.state] ||
      (update.available ? "Ready to check for updates." : "Host updater is unavailable.");
    if (["current", "updated"].includes(update.state) && update.detail) {
      updateStatus.textContent += ` (${update.detail})`;
    } else if (update.state === "failed" && update.detail === "rollback") {
      updateStatus.textContent = "The update failed and the previous services could not be restored. Check the host updater log.";
    }
  } catch {
    updateStatus.textContent = "Waiting to reconnect to the PXE server…";
    updateButton.disabled = true;
  } finally {
    setTimeout(pollUpdate, 4000);
  }
}

updateButton.addEventListener("click", async () => {
  if (!confirm("Update the PXE server? Its services may briefly restart.")) return;
  submittingUpdate = true;
  updateButton.disabled = true;
  try {
    const response = await fetch("/api/update", {
      method: "POST",
      headers: { "X-PXE-Action": "1" },
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    updateStatus.textContent = updateMessages.queued;
  } catch (error) {
    updateStatus.textContent = error.message;
  } finally {
    submittingUpdate = false;
  }
});

pollUpdate();

const importStatus = sessionStorage.getItem("importStatus");
if (importStatus) {
  sessionStorage.removeItem("importStatus");
  showStatus(importStatus);
}
