"""Keeps each Fusion design in one Thingport model. No Fusion imports, so it runs in plain Python tests."""

import base64
import binascii
import hashlib
import io
import json
import os
import re
import unicodedata
import zipfile

MAX_FILE_BYTES = 24 * 1024 * 1024  # Thingport's limit per MCP call
# The add-in's own files. Found by this ending alone, as Thingport may change the start of a name.
OWN_FILE = re.compile(r".* v([0-9]{1,6}) fusion\.(3mf|step|f3d)(?:\.zip)?", re.IGNORECASE | re.DOTALL)
MAX_DESCRIPTION = 50_000  # Thingport's own limit; a longer one would keep Fusion busy
MAX_PAGES = 400
LINK_LINE = "Fusion link, do not edit:"
# The name a design was last sent under, and its marker.
LINKED_NAME = re.compile(rf"\[Open ([^\]]{{1,300}}) on Fusion's website\]\([^)]{{1,2000}}\)\s+{LINK_LINE} (fusion[0-9a-f]{{24}})")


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
        self._token = token

    def quoted(self, text):
        """Server text for a message box: it may be huge, or repeat the token."""
        return str(text).replace(self._token, "***")[:300]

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
                raise ThingportError(f"Thingport answered {status}: {self.quoted(answer['error']['message'])}")
            content = answer["result"]["content"][0]["text"]
            if answer["result"].get("isError"):
                raise ThingportError(f"{tool}: {self.quoted(content)}")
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


def _link_text(item_id, web_url, name):
    label = f"Open {file_base(name)} on Fusion's website"
    link = f"[{label}]({web_url})\n\n" if re.fullmatch(r"https://[^\s()<>]+", web_url) else ""
    return f"{link}{LINK_LINE} {marker(item_id)}"


def linked_item_id(client, model_id):
    """Fusion's cloud ID of the one design a model is linked to, else None. It is a part of the design's web address."""
    description = client.call("get_model", id=model_id)["description"] or ""
    if len(description) > MAX_DESCRIPTION or description.count(LINK_LINE) != 1:
        return None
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
    models = {}
    for _ in range(MAX_PAGES):
        page = client.call("list_models", limit=50, offset=len(models))["models"]
        before = len(models)
        models.update({m["id"]: (m["id"], m["title"], *_stems([m["primary_file"] or {}])) for m in page})
        if len(page) < 50 or len(models) == before:
            return list(models.values())
    raise ThingportError("Thingport lists more models than this add-in can compare.")


def with_file_names(client, model):
    """The model with the names of all its files, as a design's name often survives only there."""
    found = client.call("get_model", id=model[0])
    return (*model[:2], *_stems([*found["files"], *found["supporting_files"]]))


def _file_names(model):
    return [f["name"] for f in (*model["files"], *model["supporting_files"])]


def _stems(files):
    """File names without their ending, and also without the version Fusion adds, as in "Halter v3.f3d"."""
    stems = [os.path.splitext(f.get("name", ""))[0] for f in files]
    return sorted({n for stem in stems for n in (stem, re.sub(r"[ _]v[0-9]+( fusion)?$", "", stem)) if n})


def matching_models(models, text, limit=8):
    """The models whose title or files have every typed word, or whose pasted link it is, best first."""
    linked = [m for m in models if re.search(rf"/models/{re.escape(m[0])}\b", text)]
    if linked:
        return linked
    typed = _plain(text)
    if text.strip() and not typed:
        return []
    hits = [m for m in models if any(all(w in _plain(name) for w in typed.split()) for name in m[1:])]
    return sorted(hits, key=lambda m: not _plain(m[1]).startswith(typed))[:limit]


def similar_models(models, name, limit=5):
    """Models that share at least half of the name's words, by length, best first."""
    words = {w for w in _plain(name).split() if len(w) > 2 and not w.isdigit()}

    def shared(known):
        others = [w for w in _plain(known).split() if len(w) > 2]
        return sum(len(w) for w in words if any(o.startswith(w) or w.startswith(o) for o in others))

    scored = [(max(map(shared, m[1:])), m) for m in models]
    close = [s for s in scored if s[0] and s[0] * 2 >= sum(map(len, words))]
    return [m for _, m in sorted(close, key=lambda s: -s[0])[:limit]]


def suggest_model(client, models, name, opened_from=""):
    """(id, title) of the model this design probably belongs to: the one it was opened from, else one of its name."""
    if is_model_id(opened_from):
        candidates = [opened_from]
    else:
        candidates = [m[0] for m in models if _plain(name) in map(_plain, m[1:])]
    try:
        found = [client.call("get_model", id=i) for i in candidates]
    except ThingportError:  # deleted since, or the id came from another server
        return None
    # A model can hold several designs, but one that only shares the title is another design's.
    in_files = {m[0] for m in models if _plain(name) in map(_plain, m[2:])}
    free = [
        (m["id"], m["title"])
        for m in found
        if LINK_LINE not in (m["description"] or "")
        or (m["id"] in in_files and not _name_taken(m["description"], _file_names(m), marker(""), name))
    ]
    return free[0] if len(free) == 1 else None


def link_model(client, model_id, item_id, web_url, name, add=True):
    """Links the model if `add`, and records the new name of a linked design that was renamed."""
    description = client.call("get_model", id=model_id)["description"] or ""
    mark, link = marker(item_id), _link_text(item_id, web_url, name)
    if mark not in description:
        text = f"{description}\n\n{link}".strip() if add else description
    else:
        text = LINKED_NAME.sub(lambda m: link if m[2] == mark else m[0], description)
    if text != description:
        client.call("edit_model", model_id=model_id, description=text)


def _name_taken(description, file_names, mark, name):
    """Whether the design would get mixed up with another one in the model: files are told apart by name only."""
    others = description.count(LINK_LINE) - (mark in description)
    if not others:
        return False
    wanted = _plain(file_base(name))
    names = {m[2]: _plain(m[1]) for m in LINKED_NAME.finditer(description)}
    if any(known == wanted for other, known in names.items() if other != mark):
        return True
    # shortcut: a design renamed back to a name it had before is refused too, as those files could be another's.
    mine = names.get(mark, wanted if mark in description else None)
    return mine != wanted and any(OWN_FILE.fullmatch(f) and _own_name(f) == wanted for f in file_names)


def _own_name(file_name):
    return _plain(re.sub(r" v[0-9]+ fusion\.[\w.]+$", "", file_name, flags=re.IGNORECASE))


def _own_files(client, model_id, item_id, name):
    """(file, version, extension) of each file the add-in sent for this design."""
    description = client.call("get_model", id=model_id)["description"] or ""
    shared = description.count(LINK_LINE) > (marker(item_id) in description)
    listed = client.call("list_model_files", model_id=model_id)["files"]
    if _name_taken(description, [f["name"] for f in listed], marker(item_id), name):
        raise ThingportError("That Thingport model already has another Fusion design of this name. Rename one of them.")
    matches = [(f, OWN_FILE.fullmatch(f["name"])) for f in listed]
    # shortcut: in a model with several designs, a renamed one no longer finds its older files, so an old plate stays.
    start = _plain(file_base(name))
    return [
        (f, int(m[1]), m[2].lower())
        for f, m in matches
        if m and (not shared or _own_name(f["name"]) == start)
    ]


def sync_target(client, models, item_id, name, version):
    """Where a design belongs, as (kind, model_id, title).

    Kinds: "current" (nothing to send), "update", "suggested" (an unlinked model of that name) and "new".
    """
    linked = find_model(client, item_id)
    if linked:
        sent = _own_files(client, linked[0], item_id, name)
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


def _zipped(name, data):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, data)
    return buffer.getvalue()


def send(client, model_id, item_id, web_url, name, version, files, link=False):
    """Sends `files` ({"3mf": bytes, ...}, 3mf required) as this version and returns the model's id.

    `link` ties an existing, unlinked model to the design first. Safe to repeat: files already there are skipped.
    Nothing is deleted; older plates this add-in sent become supporting files.
    """
    names = {ext: f"{file_base(name)} v{version} fusion.{ext}" for ext in files}
    # STEP is plain text and shrinks a lot; 3MF and F3D are compressed already.
    if len(files.get("step", b"")) > MAX_FILE_BYTES:
        files = {**files, "step": _zipped(names["step"], files["step"])}
        names["step"] += ".zip"
    for ext, data in files.items():
        if len(data) > MAX_FILE_BYTES:
            zipped = " even as a ZIP" if names[ext].endswith(".zip") else ""
            raise ThingportError(f"The {ext.upper()} file is larger than Thingport's 24 MB limit{zipped}.")

    if model_id is None:
        created = client.call(
            "upload_model",
            title=name,
            description=_link_text(item_id, web_url, name),
            files=[_encoded(names["3mf"], files["3mf"])],
        )
        model_id = created["model"]["id"]

    sent = _own_files(client, model_id, item_id, name)
    if any(v > version for _, v, _ in sent):
        raise ThingportError("Thingport already has a newer version of this design.")
    link_model(client, model_id, item_id, web_url, name, add=link)

    present = {ext for _, v, ext in sent if v == version}
    for ext, data in files.items():
        if ext in present:
            continue
        file = {**_encoded(names[ext], data), "kind": "plate" if ext == "3mf" else "supporting"}
        answer = client.call("add_model_files", model_id=model_id, files=[file])
        failed = [r["error"] for r in answer["results"] if r.get("error")]
        if failed:
            raise ThingportError(f"{file['name']} could not be saved: {client.quoted(failed[0])}")

    for file, v, _ in _own_files(client, model_id, item_id, name):
        if v < version and file["kind"] == "plate":
            client.call("set_model_file_role", model_id=model_id, file_id=file["id"], role="supporting")
    return model_id
