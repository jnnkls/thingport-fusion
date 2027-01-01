"""Keeps one Thingport model per Fusion design. No Fusion imports, so it runs in plain Python tests."""

import base64
import binascii
import hashlib
import json
import os
import re
import unicodedata

MAX_FILE_BYTES = 24 * 1024 * 1024  # Thingport's limit per MCP call
# The add-in's own files. Found by this ending alone, as Thingport may change the start of a name.
OWN_FILE = re.compile(r".* v([0-9]{1,6}) fusion\.(3mf|step|f3d)", re.IGNORECASE | re.DOTALL)
LINK_LINE = "Fusion link, do not edit:"


class ThingportError(Exception):
    """A problem whose text is meant for the user."""


class Client:
    """`post(url, headers, body) -> (status, text)` does the request."""

    def __init__(self, base_url, token, post):
        self._url = base_url.rstrip("/") + "/api/mcp"
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self._post = post

    def call(self, tool, **arguments):
        body = json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        )
        status, text = self._post(self._url, self._headers, body)
        if status == 401:
            raise ThingportError("Thingport rejected the API token. Run 'Thingport settings' again.")
        try:
            answer = json.loads(text)
            if status != 200 or "error" in answer:
                raise ThingportError(f"Thingport answered {status}: {answer['error']['message']}")
            content = answer["result"]["content"][0]["text"]
            if answer["result"].get("isError"):
                raise ThingportError(f"{tool}: {content}")
            return json.loads(content)
        except (ValueError, KeyError, IndexError, TypeError, RecursionError) as err:
            raise ThingportError(f"Unexpected answer from Thingport (HTTP {status}).") from err


def check_settings(url, token):
    """Returns both cleaned up. They reach the OS secret store's command line, so the characters are limited."""
    url, token = url.strip().rstrip("/"), token.strip()
    if not re.fullmatch(r"https://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?", url):
        raise ThingportError("The address must look like https://thingport.example.com")
    if not re.fullmatch(r"tp_[A-Za-z0-9_-]{1,200}", token):
        raise ThingportError("The API token must start with tp_")
    return url, token


def marker(item_id):
    """One searchable word for the design; the same on every computer and after a rename."""
    return "fusion" + hashlib.sha256(item_id.encode()).hexdigest()[:24]


def file_base(name):
    clean = re.sub(r"[^\w .-]", "_", unicodedata.normalize("NFC", name))
    # Thingport cuts names at 240 bytes, which would lose the version.
    return clean.encode()[:200].decode(errors="ignore").strip(" .") or "design"


def is_model_id(text):
    return bool(re.fullmatch(r"[a-z0-9]{1,64}", text))


def find_model(client, item_id):
    """(id, title) of the model linked to the design, or None."""
    mark = marker(item_id)
    found = [m["id"] for m in client.call("search_models", query=mark, limit=25)["models"]]
    hits = [m for m in (client.call("get_model", id=i) for i in found) if mark in (m["description"] or "")]
    if len(hits) > 1:
        raise ThingportError("Several Thingport models are linked to this design. Remove the link from all but one.")
    return (hits[0]["id"], hits[0]["title"]) if hits else None


def _link_text(item_id, web_url):
    link = f"[Open on Fusion's website]({web_url})\n\n" if re.fullmatch(r"https://[^\s()<>]+", web_url) else ""
    return f"{link}{LINK_LINE} {marker(item_id)}"


def linked_item_id(client, model_id):
    """Fusion's cloud ID of the design a model is linked to, or None. It is a part of the design's web address."""
    description = client.call("get_model", id=model_id)["description"] or ""
    for part in re.findall(r"[A-Za-z0-9_-]{20,}", description):
        try:
            item_id = base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)).decode()
        except (binascii.Error, UnicodeDecodeError):
            continue
        if f"{LINK_LINE} {marker(item_id)}" in description:
            return item_id
    return None


def _plain(text):
    return re.sub(r"[\W_]+", " ", unicodedata.normalize("NFC", text)).strip().casefold()


def all_models(client):
    """(id, title, name of the first file) of every model, newest first."""
    models, more = {}, True
    while more:
        page = client.call("list_models", limit=50, offset=len(models))["models"]
        before = len(models)
        models.update({m["id"]: (m["id"], m["title"], (m["primary_file"] or {}).get("name", "")) for m in page})
        more = len(page) == 50 and len(models) > before
    return list(models.values())


def matching_models(models, text, limit=8):
    """The models whose title has every typed word, or whose link was pasted. Titles starting with the text come first."""
    linked = [m for m in models if re.search(rf"/models/{re.escape(m[0])}\b", text)]
    if linked:
        return linked
    typed = _plain(text)
    hits = [m for m in models if all(word in _plain(m[1]) for word in typed.split())]
    return sorted(hits, key=lambda m: not _plain(m[1]).startswith(typed))[:limit]


def suggest_model(client, models, name, opened_from=""):
    """(id, title) of the model this design probably belongs to: the one it was opened from, else one of its name."""
    if is_model_id(opened_from):
        candidates = [opened_from]
    else:
        names = [(m[0], _plain(m[1]), _plain(os.path.splitext(m[2])[0])) for m in models]
        candidates = [model_id for model_id, *known in names if _plain(name) in known]
    try:
        found = [client.call("get_model", id=i) for i in candidates]
    except ThingportError:  # deleted since, or the id came from another server
        return None
    free = [(m["id"], m["title"]) for m in found if LINK_LINE not in (m["description"] or "")]
    return free[0] if len(free) == 1 else None


def link_model(client, model_id, item_id, web_url):
    description = client.call("get_model", id=model_id)["description"] or ""
    if LINK_LINE in description:
        raise ThingportError("That Thingport model already belongs to another Fusion design.")
    text = f"{description}\n\n{_link_text(item_id, web_url)}".strip()
    client.call("edit_model", model_id=model_id, description=text)


def _own_files(client, model_id):
    """(file, version, extension) of each file the add-in sent."""
    listed = client.call("list_model_files", model_id=model_id)["files"]
    matches = [(f, OWN_FILE.fullmatch(f["name"])) for f in listed]
    return [(f, int(m[1]), m[2].lower()) for f, m in matches if m]


def sync_target(client, models, item_id, name, version):
    """Where a design belongs, as (kind, model_id, title).

    Kinds: "current" (nothing to send), "update", "suggested" (an unlinked model of that name) and "new".
    """
    linked = find_model(client, item_id)
    if linked:
        sent = _own_files(client, linked[0])
        newest = max((v for _, v, _ in sent), default=0)
        if newest > version:
            raise ThingportError(f'"{linked[1]}" in Thingport already has v{newest}, newer than v{version}')
        # A send that broke off left a format out or an older plate in place.
        complete = {ext for _, v, ext in sent if v == version} >= {"3mf", "step", "f3d"}
        old_plates = any(v < version and f["kind"] == "plate" for f, v, _ in sent)
        return ("current" if complete and not old_plates else "update"), *linked
    suggested = suggest_model(client, models, name)
    return ("suggested", *suggested) if suggested else ("new", None, "")


def _encoded(name, data):
    return {"name": name, "base64": base64.b64encode(data).decode()}


def send(client, model_id, item_id, web_url, name, version, files, link=False):
    """Sends `files` ({"3mf": bytes, ...}, 3mf required) as this version and returns the model's id.

    `link` ties an existing, unlinked model to the design first. Safe to repeat: files already there are skipped.
    Nothing is deleted; older plates this add-in sent become supporting files.
    """
    for ext, data in files.items():
        if len(data) > MAX_FILE_BYTES:
            raise ThingportError(f"The {ext.upper()} file is larger than Thingport's 24 MB limit.")

    def filename(ext):
        return f"{file_base(name)} v{version} fusion.{ext}"

    if model_id is None:
        created = client.call(
            "upload_model",
            title=name,
            description=_link_text(item_id, web_url),
            files=[_encoded(filename("3mf"), files["3mf"])],
        )
        model_id = created["model"]["id"]

    sent = _own_files(client, model_id)
    if any(v > version for _, v, _ in sent):
        raise ThingportError("Thingport already has a newer version of this design.")
    if link:
        link_model(client, model_id, item_id, web_url)

    present = {ext for _, v, ext in sent if v == version}
    for ext, data in files.items():
        if ext in present:
            continue
        file = {**_encoded(filename(ext), data), "kind": "plate" if ext == "3mf" else "supporting"}
        answer = client.call("add_model_files", model_id=model_id, files=[file])
        failed = [r["error"] for r in answer["results"] if r.get("error")]
        if failed:
            raise ThingportError(f"{file['name']} could not be saved: {failed[0]}")

    for file, v, _ in _own_files(client, model_id):
        if v < version and file["kind"] == "plate":
            client.call("set_model_file_role", model_id=model_id, file_id=file["id"], role="supporting")
    return model_id
