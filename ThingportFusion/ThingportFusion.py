"""Fusion add-in: sends the open design to Thingport."""

import os
import tempfile
import traceback

import adsk.core
import adsk.fusion

from .lib import secret_store, thingport

PANEL_ID = "SolidScriptsAddinsPanel"
TITLE = "Thingport"
ATTRIBUTE_GROUP = "thingport-fusion"
_handlers = []  # Fusion drops handlers nobody references


def _app():
    return adsk.core.Application.get()


def _post(url, headers, body):
    # Fusion's own HTTP client, as its bundled Python may not know the system's certificates.
    request = adsk.core.HttpRequest.create(url, adsk.core.HttpMethods.PostMethod)
    for name, value in headers.items():
        request.setHeader(name, value)
    request.data = body
    response = request.executeSync()
    if not response:
        raise thingport.ThingportError("Thingport could not be reached.")
    return response.statusCode, response.data


def _export(design, folder):
    """Returns the exported files and the formats Fusion could not export."""
    manager = design.exportManager
    path = {ext: os.path.join(folder, f"design.{ext}") for ext in ("3mf", "step", "f3d")}
    options = {
        "3mf": lambda: manager.createC3MFExportOptions(design.rootComponent, path["3mf"]),
        "step": lambda: manager.createSTEPExportOptions(path["step"]),
        "f3d": lambda: manager.createFusionArchiveExportOptions(path["f3d"]),
    }
    files, skipped = {}, []
    for ext, create in options.items():
        try:
            manager.execute(create())
            with open(path[ext], "rb") as file:
                files[ext] = file.read()
        except (RuntimeError, OSError):
            skipped.append(ext.upper())
    if not files.get("3mf"):
        raise thingport.ThingportError("Fusion could not export a 3MF. Does the design contain a visible body?")
    return files, skipped


def _load_settings():
    # One entry for both, so that a token can never end up with another server's address.
    url, _, token = (secret_store.load("settings") or "").partition(" ")
    return url, token


def _send():
    app, ui = _app(), _app().userInterface
    url, token = _load_settings()
    if not token:
        raise thingport.ThingportError("Run 'Thingport settings' first.")
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        raise thingport.ThingportError("Open a design in the Design workspace first.")
    document = app.activeDocument
    if not document.isSaved or document.isModified:
        raise thingport.ThingportError("Save the design first, so that it has a version.")

    cloud = document.dataFile
    client = thingport.Client(url, token, _post)
    model_id = thingport.find_model(client, cloud.id)
    new_link = None
    if model_id is None:
        source = document.attributes.itemByName(ATTRIBUTE_GROUP, "modelId")
        suggested = thingport.suggest_model(client, cloud.name, source.value if source else "")
        origin = "the link that opened this file" if source else "its name"
        question = (
            f"Suggested by {origin}: \"{suggested[1]}\".\n"
            "OK adds the design to that model, an empty field creates a new one:"
            if suggested
            else "This design isn't in Thingport yet.\nLink of an existing model, or leave empty to create one:"
        )
        link, cancelled = ui.inputBox(question, TITLE, f"{url}/models/{suggested[0]}" if suggested else "")
        if cancelled:
            return
        new_link = thingport.model_id_from(link) if link.strip() else None

    with tempfile.TemporaryDirectory() as folder:
        files, skipped = _export(design, folder)
    model_id = thingport.send(
        client,
        model_id or new_link,
        cloud.id,
        cloud.fusionWebURL,
        cloud.name,
        cloud.versionNumber,
        files,
        link=bool(new_link),
    )
    note = f"\nNot exported: {', '.join(skipped)}" if skipped else ""
    ui.messageBox(f"{cloud.name} v{cloud.versionNumber} is in Thingport.{note}\n{url}/models/{model_id}", TITLE)


def _settings():
    ui = _app().userInterface
    url, cancelled = ui.inputBox("Thingport address", TITLE, _load_settings()[0] or "https://")
    if cancelled:
        return
    token, cancelled = ui.inputBox("API token (shown while you type)", TITLE, "")
    if cancelled:
        return
    url, token = thingport.check_settings(url, token)
    thingport.Client(url, token, _post).call("search_models", query="fusion", limit=1)
    secret_store.save("settings", f"{url} {token}")
    ui.messageBox("Connected. The token is stored in this computer's keychain or Credential Manager.", TITLE)


COMMANDS = {
    "thingportSend": ("Send to Thingport", "Send this version as 3MF, STEP and F3D", _send),
    "thingportSettings": ("Thingport settings", "Set the address and API token", _settings),
}


class _Execute(adsk.core.CommandEventHandler):
    def __init__(self, action):
        super().__init__()
        self._action = action

    def notify(self, args):
        try:
            self._action()
        except thingport.ThingportError as err:
            _app().userInterface.messageBox(str(err), TITLE)
        except Exception:
            _app().log(traceback.format_exc())
            _app().userInterface.messageBox("Something went wrong. Details are in Fusion's Text Commands window.", TITLE)


class _Created(adsk.core.CommandCreatedEventHandler):
    def __init__(self, action):
        super().__init__()
        self._action = action

    def notify(self, args):
        handler = _Execute(self._action)
        args.command.execute.add(handler)
        _handlers.append(handler)


class _OpenedFromLink(adsk.core.WebRequestEventHandler):
    """Remembers the Thingport model a file was opened from; the link carries its id as privateInfo."""

    def notify(self, args):
        try:
            document = adsk.core.Document.cast(args.occurrenceOrDocument)
            # Any website can make such a link, so the id is only a suggestion the user confirms when sending.
            if document and thingport.is_model_id(args.privateInfo):
                document.attributes.add(ATTRIBUTE_GROUP, "modelId", args.privateInfo)
        except Exception:
            _app().log(traceback.format_exc())


def _remove_buttons():
    ui = _app().userInterface
    panel = ui.allToolbarPanels.itemById(PANEL_ID)
    for command_id in COMMANDS:
        for item in (panel and panel.controls.itemById(command_id), ui.commandDefinitions.itemById(command_id)):
            if item:
                item.deleteMe()


def run(context):
    _remove_buttons()  # left behind when Fusion crashed
    ui = _app().userInterface
    panel = ui.allToolbarPanels.itemById(PANEL_ID)
    for command_id, (name, tooltip, action) in COMMANDS.items():
        definition = ui.commandDefinitions.addButtonDefinition(command_id, name, tooltip)
        handler = _Created(action)
        definition.commandCreated.add(handler)
        _handlers.append(handler)
        panel.controls.addCommand(definition)
    opened = _OpenedFromLink()
    _app().openedFromURL.add(opened)
    _handlers.append(opened)


def stop(context):
    _remove_buttons()
    for handler in _handlers:
        if isinstance(handler, _OpenedFromLink):
            _app().openedFromURL.remove(handler)
    _handlers.clear()
