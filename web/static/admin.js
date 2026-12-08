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
      }
      showStatus("Active image updated for new boots.");
    } catch (error) {
      showStatus(error.message, true);
    } finally {
      activationButtons.forEach((element) => { element.disabled = false; });
    }
  });
}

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

const importStatus = sessionStorage.getItem("importStatus");
if (importStatus) {
  sessionStorage.removeItem("importStatus");
  showStatus(importStatus);
}
