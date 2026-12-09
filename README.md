# andRaser PXE server

Boot the amd64 andRaser live image from an isolated Ethernet LAN. dnsmasq
leases addresses on the selected interface and serves the BIOS and UEFI iPXE
loaders over TFTP. iPXE loads the kernel and initramfs over HTTP, then Debian
live-boot downloads the SquashFS into client RAM and starts andRaser.

## Set up the LAN

Use a Linux host with Docker Engine and Docker Compose. Connect the host and the
PXE clients to a dedicated Ethernet switch or an isolated VLAN. Set a static IPv4
address on the host's PXE interface and bring the link up. Keep this LAN unrouted
and use this deployment as its only DHCP server. DHCP leases omit a default
gateway and DNS server.

Copy the example configuration:

```sh
cp .env.example .env
```

| Variable | Value |
| --- | --- |
| `PXE_INTERFACE` | Host interface connected to the isolated LAN |
| `PXE_ADDRESS` | Static IPv4 address already assigned to that interface, without a prefix |
| `DHCP_START`, `DHCP_END` | Inclusive lease pool in the same subnet, excluding the host address and other static addresses |
| `PXE_IMAGE` | Optional fallback for existing CLI imports. Use the name printed by the ISO importer. |
| `PXE_ADMIN_PASSWORD` | Password for the `admin` user when the optional `admin` profile is enabled |

The example uses a host address of `192.168.77.1/24` and leases
`192.168.77.100` through `192.168.77.199`. dnsmasq uses Linux host networking
for DHCP broadcasts and limits DHCP and TFTP to `PXE_INTERFACE`. HTTP listens on
`PXE_ADDRESS:8080`. Allow DHCP (UDP 67), TFTP (UDP 69 and the negotiated
transfer ports), and HTTP (TCP 8080) on the PXE LAN if the host has a firewall.
On a multi-homed host, restrict access to those services from other interfaces.

## Manage boot images in the browser

Set `PXE_ADMIN_PASSWORD` in `.env` to a random password of at least 24
characters. You can generate one with `openssl rand -hex 24`. Restrict this
file with `chmod 600 .env` and start the admin profile:

```sh
docker compose --profile admin up -d --build
```

Connect your workstation to the isolated PXE LAN and open
`http://192.168.77.1:8081/`, using your configured `PXE_ADDRESS` in place of
the example address. Sign in as `admin` with the password from `.env`.
The admin service binds TCP 8081 to both `PXE_ADDRESS` and `PXE_INTERFACE`.
If the server has a firewall, allow TCP 8081 on the PXE interface. The UI
uses plain HTTP on the isolated LAN, so use a password dedicated to this UI.

Upload an andRaser ISO up to 4 GiB, with its optional `.sha256` sidecar.
Uploads are staged on disk and validated before the extracted files become
available. Select **Activate** to use an image for new boots. Select a
previous image to roll back. Clients that already fetched their boot script
keep using its original release URLs.

The `releases` Docker volume stores browser imports and the active selection
across normal container restarts and rebuilds. Back up this volume to retain
the selection and releases. An existing `PXE_IMAGE` in `.env` serves as the
initial selection until you activate a release. Existing CLI imports still
appear in the UI and remain available for rollback.

Use **Delete** next to an inactive image imported through the UI or built by the
server. A 15-minute grace period after activation keeps previous boot URLs
available for clients already downloading the image. Existing command-line
imports stay in `images/` and are managed from the command line.

## Manage custom scripts

In the admin UI, open **Custom scripts**. Choose **New script**, enter a
filename ending in `.sh`, and paste the script or load a local file. Select
**Save script**. To update or delete a script, select it from the list.
The server accepts up to 32 UTF-8 scripts, each up to 128 KiB.

Saved scripts apply to all andRaser images booted through this PXE server.
The next boot receives the current scripts. On the client, open
**Advanced → Custom scripts** and select a script to run it. Scripts run
with root privileges when selected. Keep credentials and other secrets
out of scripts because PXE clients download them over plain HTTP.

Scripts are stored in the same `releases` Docker volume as browser imports
and remain available when you activate a different image or rebuild the
server. A client that's already running keeps its boot-time copies.

## Collect data from client scripts

The PXE HTTP service accepts `POST /api/v1/events` on port 8080. Rebuild the
server with `docker compose up -d --build` to enable it. Clients can submit
events as soon as the HTTP service is running. The endpoint accepts unauthenticated
writes over plain HTTP, so keep port 8080 on the trusted, isolated PXE LAN.
Device IDs are supplied by clients.

Send an `application/json` body up to 128 KiB with these fields.

| Field | Value |
| --- | --- |
| `event_id` | Generate a UUID for each new report or sample. Reuse it if you retry the same event. |
| `type` | Name such as `battery.sample` or `system.info`. Use up to 64 lowercase letters, digits, dots, underscores or hyphens, starting with a letter or digit. |
| `device_id` | Stable ID such as an asset tag or unique hardware serial, up to 128 characters. |
| `run_id` | Optional ID shared by all events in one test run, up to 128 characters. |
| `data` | JSON object with the fields your script collects. |

A successful write returns HTTP `201` with `id` and `event_id`. Retrying the
same event returns `200` with the same IDs. Using that UUID with different content
returns `409`. Storage failures return `503`.

For an HTTP 405 on upload, check the running service from the client. Replace
the example address with `PXE_ADDRESS`.

```sh
curl -i -X OPTIONS http://192.168.77.1:8080/api/v1/events
```

The `Allow` header should include `POST`. An older PXE image can return
`200` to this probe with only `GET`, `HEAD`, and `OPTIONS` because its
artifact route matches the same path. Verify that the client targets port 8080
and rebuild the HTTP service on the PXE host with
`docker compose up -d --build http`. Repeat the probe before retrying the upload.

### Send events from an andRaser custom script

Start the script with this setup. It takes the collector address from the
PXE boot command line, or from `PXE_COLLECTOR_SERVER` if you set it to
`http://PXE_ADDRESS:8080`. The examples use `jq` and either `wget` or
`busybox wget`. Set `device_id` to your asset tag if the firmware serial is
missing or shared across devices.

```sh
#!/bin/sh
set -eu

server=${PXE_COLLECTOR_SERVER:-$(awk '{
    for (i=1; i<=NF; i++) if ($i ~ /^fetch=http:\/\//) {
        split($i, url, "/"); print "http://" url[3]; exit
    }
}' /proc/cmdline)}
: "${server:?Set PXE_COLLECTOR_SERVER to http://PXE_ADDRESS:8080 when running outside PXE}"
device_id=$(cat /sys/class/dmi/id/product_serial)

send_event() {
    set -- -qO- --header='Content-Type: application/json' \
        --post-data="$1" "$server/api/v1/events"
    if command -v wget >/dev/null 2>&1; then
        timeout 4 wget --tries=1 "$@"
    else
        timeout 4 busybox wget "$@"
    fi
}
```

Append this to your battery test script to sample `BAT0` about every ten
seconds until the script stops or the client powers off. Adjust the battery
path for your hardware. Each successful POST saves the sample immediately,
so earlier samples remain available even if the client loses power.

```sh
run_id=$(cat /proc/sys/kernel/random/uuid)
battery=/sys/class/power_supply/BAT0

while [ -r "$battery/capacity" ] && [ -r "$battery/status" ]; do
    event=$(jq -cn --arg event_id "$(cat /proc/sys/kernel/random/uuid)" \
        --arg device_id "$device_id" --arg run_id "$run_id" \
        --argjson capacity "$(cat "$battery/capacity")" --arg status "$(cat "$battery/status")" \
        '{event_id:$event_id, type:"battery.sample", device_id:$device_id,
          run_id:$run_id, data:{capacity_percent:$capacity, status:$status}}')
    sleep 10 &
    timer=$!
    send_event "$event" || echo "Could not save battery sample" >&2
    wait "$timer"
done
```

For a one-time system report, append this instead. Add any additional fields
your system-info script already collects to `data`.

```sh
event=$(jq -cn --arg event_id "$(cat /proc/sys/kernel/random/uuid)" \
    --arg device_id "$device_id" --arg model "$(cat /sys/class/dmi/id/product_name)" \
    --arg serial "$(cat /sys/class/dmi/id/product_serial)" --arg kernel "$(uname -r)" \
    '{event_id:$event_id, type:"system.info", device_id:$device_id,
      data:{serial:$serial, model:$model, kernel:$kernel}}')
send_event "$event"
```

### Read collected events on the server

After the first successful upload, view the latest records on the PXE host.

```sh
docker compose exec -T http python3 - <<'PY'
import sqlite3

with sqlite3.connect("file:/var/lib/andraser-collector/events.sqlite3?mode=ro", uri=True) as db:
    for row in db.execute(
        "SELECT id, event_id, received_at, type, device_id, run_id, data FROM events ORDER BY id DESC LIMIT 10"
    ):
        print(*row, sep="\t")
PY
```

The `collector-data` Docker volume persists across normal rebuilds and restarts.
It grows as clients submit events. A future worker can read the stored JSON
in ID order and use `type` and `run_id` to group related events. The collector
only stores records, so the worker can choose its own integrations.

## Run uploaded workflows

Enable the admin UI and workflow services on the PXE host.

```sh
docker compose --profile admin --profile workflows up -d --build
```

Open **Workflows → Connections** in the admin UI. For the inventory example,
save these two profiles.

| Name | Type | Settings |
| --- | --- | --- |
| `local-qwen` | OpenAI-compatible LLM | URL `http://192.168.88.3:8080/v1`, model ID `Qwen4-35B-A3B` |
| `inventory` | Snipe-IT | URL ending in `/api/v1`, the allowed custom field API keys, and the token variable `WORKFLOW_SECRET_INVENTORY` |

Store the token in `.workflow-secrets.env` next to `compose.yaml`, using
`WORKFLOW_SECRET_INVENTORY=your-token` on a line of its own. Restrict the
file with `chmod 600 .workflow-secrets.env` and recreate the `workflows`
service after editing the file. The Compose worker loads the file as raw
values. Use a Snipe-IT token with asset-view permission for checks, and grant
asset-update or asset-create permission if you enable those operations.

Under **Workflow scripts**, load [the inventory workflow](examples/snipe-inventory.py)
and name it `inventory-check`. Replace the example `FIELD_MAP` values
with the actual Snipe-IT field API keys and add those keys to the connection.
Assign both profiles, set the event type to `system.info`, and save it.
Start in **Dry runs only** mode. Paste the UUID of an existing
`system.info` event from the collector query and select **Dry run selected
workflow**. View the outcome in **Recent workflow runs**. Creation proposals
are enabled by setting a model ID and status ID on the Snipe-IT connection.
Use those IDs only for a workflow whose input belongs to that model.

### Start and observe a workflow from a client

Switch the workflow to **On request from a PXE client** and save it. After your
system-info script uploads the report, pass its collector `event_id` to
[the client helper](examples/run-workflow.sh). It requires Bash, `jq`, and
either `curl` or `wget` with POST support.

```sh
bash run-workflow.sh inventory-check "$event_id"
```

The helper also accepts a path to a complete collector event JSON file and
uploads it first. It discovers the server from the PXE boot command line, or
uses `PXE_COLLECTOR_SERVER` if set. It shows the result or the proposed
inventory changes. Operators can skip a proposal from the client. To apply
from the client, set a dedicated random `WORKFLOW_OPERATOR_TOKEN` of at
least 24 characters in the server's `.env` and recreate the HTTP service.
The helper prompts for this token. Keep it out of PXE scripts. An admin can
also apply or skip from the browser while the client waits. The PXE HTTP
listener uses plain HTTP, so only send an operator token over the isolated
trusted PXE LAN or through a TLS endpoint.

The client API uses these requests. Each sends `Authorization: Bearer TOKEN`,
where `TOKEN` is a client-generated 64-character lowercase hex secret reused
for that run. Share event UUIDs only with the intended clients.

| Request | Purpose |
| --- | --- |
| `POST /api/v1/workflows/<name>/runs` | Submit `{"event_id":"…"}` and receive the run ID. Repeating the request with the same token returns the existing run. |
| `GET /api/v1/workflows/runs/<id>` | Poll the state and read the output or proposal. |
| `POST /api/v1/workflows/runs/<id>/response` | Submit `{"decision":"skip"}` or `{"decision":"apply"}`. Client apply also requires the `X-Workflow-Operator` header. |

A proposal expires after 15 minutes. Before applying, the worker rechecks
asset identity and the proposed fields, or checks serial and tag for a new
asset. A stale proposal stops without a write. If a Snipe-IT call is
interrupted during a write, check the inventory before submitting a fresh
report. The worker does not replay a write with an unknown outcome.

For an unattended workflow, choose **On new matching collector events**.
It starts with events collected after enabling that trigger. Its runs appear
in the admin UI, where an operator can act on any pending proposal.

### Write a workflow script

Upload a trusted Python script implementing `plan(event, connections)`.
`event` has the collector's metadata and parsed `data`. Return a
`{"summary": "..."}` dictionary with an optional `proposal` as shown in
the inventory example. Script execution is bounded and takes place in a
network-disabled container. The broker supplies only the assigned connections.

| Connection | Call from the script |
| --- | --- |
| OpenAI-compatible LLM | `connections.call(name, "chat", messages=[...])` |
| Streamable HTTP MCP | `connections.call(name, "allowed_tool", key=value)` |
| JSON HTTP | `connections.call(name, "get", key=value)` to send query parameters to the configured endpoint |
| Snipe-IT | `connections.call(name, "lookup", serial=serial)` |

The planner can use the LLM's response to decide which allowed reads to make.
Configure MCP tools and HTTP endpoints for read access during planning,
including during dry runs. Inventory writes use the structured Snipe-IT
proposal and the same approval path in the client and GUI. The
`workflows-data` volume stores connection profiles, workflow definitions, and
run history. Keep it paired with the collector data when restoring backups.

## Check collected devices with the fixed inventory worker

The optional `worker` profile provides a predefined inventory check. It reads saved `system.info` events, looks up the
hardware serial in Snipe-IT, and asks an OpenAI-compatible model for a review of
the reported hardware. The Snipe-IT operation is a read-only lookup. The worker
records the match status and the model's review locally. It accepts both the
collector's single-row `data.csv` format with a `Serial` column and JSON reports
with `data.serial`.

Set these connections once in the PXE server's `.env`. The URLs must be reachable
from the worker container.

| Variable | Value |
| --- | --- |
| `WORKER_LLM_API_URL` | OpenAI-compatible API base, such as `http://192.168.88.3:8080/v1` for llama.cpp |
| `WORKER_LLM_MODEL` | Model ID advertised by the server's `/v1/models` endpoint, such as `Qwen4-35B-A3B` |
| `WORKER_LLM_TOKEN` | Optional bearer token if the model endpoint requires one |
| `SNIPE_IT_API_URL` | Snipe-IT base through `/api/v1`, such as `https://inventory.example.com/api/v1` |
| `SNIPE_IT_TOKEN` | API token for a Snipe-IT user with permission to view assets |

Restrict `.env` with `chmod 600 .env`. Use HTTPS for Snipe-IT to protect its
token in transit. To confirm the model identifier on a llama.cpp server
without API authentication, run `curl -fsS http://192.168.88.3:8080/v1/models`.

Start just the worker alongside the running PXE services.

```sh
docker compose up -d --build worker
docker compose logs -f worker
```

The first run checks existing reports in arrival order. The worker resumes
from the last stored check after a restart. API failures retry the current
event after 30 seconds. A missing or ambiguous serial match is stored for
review. Keep the `worker-data` volume paired with its `collector-data` volume
when backing up or restoring the service.

View the latest checks from the server.

```sh
docker compose exec -T worker python3 - <<'PY'
import sqlite3

with sqlite3.connect("file:/var/lib/andraser-worker/inventory.sqlite3?mode=ro", uri=True) as db:
    for row in db.execute(
        "SELECT id, received_at, status, asset_id, review FROM checks ORDER BY id DESC LIMIT 10"
    ):
        print(*row, sep="\t")
PY
```

Client scripts collect data. Server-side workflows own the prompt and choose
which named connections and operations they use. For future GUI configuration,
store reusable endpoint and model settings in connection profiles and keep
tokens in server-side secret storage. A workflow can then select its model,
API or MCP connections and allowed operations by name. This worker uses HTTP
for both integrations. The model receives selected hardware fields and the
matched inventory model name, and has no access to credentials or API tools.

## Update the PXE server from the browser

On a systemd Docker host, install the host updater once from the root-owned
production checkout. The checkout needs internet access and a clean `main`
branch tracking this repository as `origin`.

```sh
sudo bash scripts/update-server.sh install
docker compose --profile admin up -d --build admin
```

Open the admin UI and select **Update PXE server**. The host updater checks
`origin/main`, builds the new service images before replacing the running
containers, and applies fast-forward updates. It keeps the previously running
profiles and tries to restore the previous service images if startup fails.
Schedule an update between PXE boots to avoid interrupting downloads.

The host timer consumes a fixed update request from the admin UI. It runs Git
and Docker on the host. The UI shares only the request and status directory
with the updater. Check failures with
`journalctl -u andraser-pxe-update.service`.

## Build a new image from Git

On an amd64 Linux Docker host with outbound access to Codeberg and Debian,
enable both profiles.

```sh
docker compose --profile admin --profile builder up -d --build
```

Open the admin UI and select **Build image**. The builder fetches the configured
`ANDRASER_BUILD_REF` from the official andRaser repository. It defaults to
`refs/heads/main`. Set the reference in `.env` to a trusted tag or commit to
build a specific revision. The UI shows the resolved commit, build status,
and the latest build log. One job can run at a time.

A successful build appears under **Boot images** after refreshing the list.
Select **Activate** when ready to use it for new boots. The current release
serves clients throughout the build and stays selected until you activate a
release. You can stop the builder independently with `docker compose stop builder`.

Debian and its build tools live in the builder image. The builder runs in
privileged mode for live-build's mounts and chroots. Enable it only on a host
where you trust the configured andRaser revision. Its network is separate from
the PXE listener and it does not expose a port or mount the Docker socket.

## Import a build from the command line

Install `bsdtar` (`libarchive-tools` on Debian). Copy the amd64 ISO from the
andRaser build's `dist/` directory and keep its `.sha256` sidecar alongside
it when available. Run this from the PXE repository:

```sh
sh scripts/import-iso.sh ~/Projects/andraser/dist/andraser-v1.0.0-amd64.iso
```

Use the actual ISO filename. The importer checks the sidecar when present and
extracts the matching kernel and initramfs plus the live filesystem to
`images/<iso-basename>/`. When using Compose without the admin profile, set
`PXE_IMAGE` in `.env` to the basename printed by the importer and run
`docker compose up -d` to apply the updated fallback. A selection made in the UI
takes precedence over `PXE_IMAGE`.

## Start and boot

```sh
docker compose up -d --build
docker compose ps
docker compose logs -f dhcp
```

Select IPv4 network boot on an amd64 client. Legacy BIOS uses iPXE directly.
x86-64 UEFI uses the signed iPXE loader and supports Secure Boot when the
client firmware trusts the Microsoft third-party UEFI CA and the andRaser
build uses a Debian-signed kernel. iPXE uses Debian's signed shim to start
that kernel when Secure Boot is enabled. Previously imported images with a
Debian-signed kernel can be used as-is.

The TFTP server offers `snponly-shim.efi` first. Some UEFI clients, including
the HP EliteDesk 800 G4, then request `ipxe.efi`. The server provides the same
signed loader at both `ipxe.efi` and `snponly.efi`.

Build the Compose image with internet access to Debian and GitHub to fetch the
bootloaders. At boot time the client fetches the boot files from the PXE server
on the isolated LAN. It needs RAM for the full SquashFS download, initramfs,
and running live system.

UEFI Secure Boot verifies the executable boot chain. The live initramfs and
SquashFS are delivered over plain HTTP, so only connect trusted devices to the
PXE LAN. See the [iPXE Secure Boot documentation](https://ipxe.org/secboot).

Keep published image directories intact while clients may still be booting
from them.
