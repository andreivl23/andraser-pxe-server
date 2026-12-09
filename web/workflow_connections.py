import json
import os
from urllib.parse import quote, urlencode
from urllib.request import Request

from .collector import valid_identifier
from .inventory_worker import JsonAPI, lookup_asset
from .workflows import MAX_MESSAGE


def connection(config):
    secret = config["secret"]
    token = os.environ.get(secret) if secret else None
    if secret and not token:
        raise ValueError(f"Connection secret {secret} is unavailable.")
    return JsonAPI(config["url"], token, timeout=100 if config["kind"] == "llm" else 15)


def hardware_fields(asset, config):
    return {
        item["field"]: item.get("value")
        for item in (asset.get("custom_fields") or {}).values()
        if item.get("field") in config["fields"]
    }


def lookup(api, serial):
    if not valid_identifier(serial) or serial in (".", ".."):
        raise ValueError("A hardware serial is required.")
    return lookup_asset(api, serial)


def mcp_call(api, tool, arguments):
    headers = {
        **api.headers, "Accept": "application/json, text/event-stream", "Content-Type": "application/json",
    }

    def rpc(method, params, message_id=None):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if message_id is not None:
            message["id"] = message_id
        post = Request(api.base_url, data=json.dumps(message).encode(), headers=headers)
        with api.opener.open(post, timeout=api.timeout) as response:
            if session := response.headers.get("Mcp-Session-Id"):
                headers["Mcp-Session-Id"] = session
            if message_id is None:
                return None
            if response.headers.get_content_type() == "text/event-stream":
                event_lines = []
                consumed = 0
                while line := response.readline(MAX_MESSAGE + 1):
                    consumed += len(line)
                    if consumed > MAX_MESSAGE:
                        raise ValueError("MCP response is too large.")
                    if line.startswith(b"data:"):
                        event_lines.append(line[5:].strip())
                    elif not line.strip() and event_lines:
                        reply = json.loads(b"\n".join(event_lines))
                        if reply.get("id") == message_id:
                            break
                        event_lines.clear()
                else:
                    raise ValueError("MCP stream ended before the response.")
            else:
                content = response.read(MAX_MESSAGE + 1)
                if len(content) > MAX_MESSAGE:
                    raise ValueError("MCP response is too large.")
                reply = json.loads(content)
        if reply.get("id") != message_id or "error" in reply:
            raise ValueError("MCP request failed.")
        return reply["result"]

    initialized = rpc("initialize", {
        "protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "andRaser Workflows", "version": "1"},
    }, 1)
    if initialized["protocolVersion"] not in ("2025-03-26", "2025-06-18", "2025-11-25"):
        raise ValueError("Unsupported MCP protocol version.")
    headers["MCP-Protocol-Version"] = initialized["protocolVersion"]
    try:
        rpc("notifications/initialized", {})
        result = rpc("tools/call", {"name": tool, "arguments": arguments}, 2)
        if result.get("isError"):
            raise ValueError("MCP tool reported an error.")
        return result
    finally:
        if "Mcp-Session-Id" in headers:
            try:
                with api.opener.open(Request(api.base_url, headers=headers, method="DELETE"), timeout=api.timeout):
                    pass
            except OSError:
                pass


def call(config, operation, arguments):
    api = connection(config)
    kind = config["kind"]
    if kind == "llm" and operation == "chat":
        return api.request("/chat/completions", {
            "model": config["model"], "messages": arguments["messages"], "max_tokens": 1024,
        })["choices"][0]["message"]["content"]
    if kind == "mcp" and operation in config["tools"]:
        return mcp_call(api, operation, arguments)
    if kind == "http" and operation == "get":
        return api.request("?" + urlencode(arguments, doseq=True) if arguments else "")
    if kind == "snipe" and operation == "lookup":
        status, asset = lookup(api, arguments["serial"])
        result = {"status": status, "create_enabled": bool(config["create_model_id"])}
        if asset:
            result["asset"] = {
                "id": asset["id"], "serial": asset["serial"], "asset_tag": asset.get("asset_tag"),
                "model": (asset.get("model") or {}).get("name"), "fields": hardware_fields(asset, config),
            }
        return result
    raise ValueError("This operation is unavailable on the assigned connection.")


def validate_proposal(config, proposal):
    action = proposal.get("action")
    serial = proposal.get("serial")
    changes = proposal.get("changes")
    if (config["kind"] != "snipe" or action not in ("update", "create")
            or not valid_identifier(serial) or serial in (".", "..") or not isinstance(changes, list)):
        raise ValueError("Invalid Snipe-IT proposal.")
    fields = set()
    for change in changes:
        if (not isinstance(change, dict) or change.get("field") not in config["fields"]
                or change["field"] in fields or "before" not in change or "after" not in change
                or (change["before"] is not None and not isinstance(change["before"], (str, int, float)))
                or not isinstance(change["after"], str) or not 0 < len(change["after"]) <= 4096):
            raise ValueError("Invalid Snipe-IT field change.")
        fields.add(change["field"])
    if action == "update" and (type(proposal.get("asset_id")) is not int or proposal["asset_id"] < 1 or not changes):
        raise ValueError("An existing asset and field changes are required.")
    if action == "create" and (
        not config["create_model_id"] or not valid_identifier(proposal.get("asset_tag"))
        or proposal["asset_tag"] in (".", "..") or any(change["before"] is not None for change in changes)
    ):
        raise ValueError("Asset creation needs configured IDs and an asset tag.")


def apply(config, proposal):
    validate_proposal(config, proposal)
    api = connection(config)
    status, asset = lookup(api, proposal["serial"])
    changes = proposal["changes"]
    values = {change["field"]: change["after"] for change in changes}
    if proposal["action"] == "update":
        if status != "matched" or asset["id"] != proposal["asset_id"]:
            return "stale", "The serial no longer identifies the proposed asset."
        current = hardware_fields(asset, config)
        if any(change["field"] not in current or current[change["field"]] != change["before"] for change in changes):
            return "stale", "The inventory values changed. Start a new run with a new report."
        reply = api.request(f"/hardware/{asset['id']}", values, method="PATCH")
    else:
        if status != "no_match":
            return "stale", "The serial is already in inventory or needs review."
        tag = proposal["asset_tag"]
        match = api.request(f"/hardware/bytag/{quote(tag, safe='')}")
        if match.get("status") != "error" or match.get("payload", True) is not None:
            return "stale", "The asset tag is already in use or could not be verified."
        reply = api.request("/hardware", {
            **values, "serial": proposal["serial"], "asset_tag": tag,
            "model_id": config["create_model_id"], "status_id": config["create_status_id"],
        })
    if reply.get("status") == "success":
        return "applied", "Snipe-IT accepted the change."
    if reply.get("status") == "error":
        return "failed", "Snipe-IT rejected the change."
    return "unknown", "Snipe-IT returned an unexpected response. Check inventory before retrying."
