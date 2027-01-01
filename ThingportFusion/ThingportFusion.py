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
OPEN_EVENT = "thingportFusionOpenOriginal"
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


def _start_send(command):
    """Runs when the button is pressed. Returns what OK does; without inputs Fusion presses OK by itself."""
    app = _app()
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
    if model_id:
        return lambda: _send(client, url, design, cloud, model_id)

    source = document.attributes.itemByName(ATTRIBUTE_GROUP, "modelId")
    suggested = thingport.suggest_model(client, cloud.name, source.value if source else "")
    picker = _ModelPicker(command, thingport.all_models(client), suggested)
    return lambda: _send(client, url, design, cloud, picker.model_id(), link=True)


class _ModelPicker(adsk.core.InputChangedEventHandler):
    """A search field with the matching models below it, updated while typing."""

    def __init__(self, command, models, suggested):
        super().__init__()
        self._models = models
        # Otherwise starting another command would send the design.
        command.isExecutedWhenPreEmpted = False
        command.okButtonText = "Send"
        inputs = command.commandInputs
        self._search = inputs.addStringValueInput("search", "Search model")
        self._search.tooltip = "Part of the title, or the model's link"
        self._list = inputs.addRadioButtonGroupCommandInput("model", "Add to")
        others = [m for m in thingport.matching_models(models, "") if m != suggested]
        self._show(([suggested] if suggested else []) + others, selected=1 if suggested else 0)
        command.inputChanged.add(self)
        _handlers.append(self)

    def _show(self, models, selected):
        self._shown = [(None, "Create a new model"), *models]
        self._list.listItems.clear()
        for index, (_, title) in enumerate(self._shown):
            self._list.listItems.add(title, index == selected)

    def model_id(self):
        # By position, as two models can have the same title.
        items = self._list.listItems
        return next(self._shown[i][0] for i in range(items.count) if items.item(i).isSelected)

    def notify(self, args):
        if args.input.id == "search":
            hits = thingport.matching_models(self._models, self._search.value)
            self._show(hits, selected=1 if hits and self._search.value.strip() else 0)


def _send(client, url, design, cloud, model_id, link=False):
    with tempfile.TemporaryDirectory() as folder:
        files, skipped = _export(design, folder)
    model_id = thingport.send(
        client,
        model_id,
        cloud.id,
        cloud.fusionWebURL,
        cloud.name,
        cloud.versionNumber,
        files,
        link=link and model_id is not None,
    )
    note = f"\nNot exported: {', '.join(skipped)}" if skipped else ""
    _app().userInterface.messageBox(
        f"{cloud.name} v{cloud.versionNumber} is in Thingport.{note}\n{url}/models/{model_id}", TITLE
    )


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


# The last entry runs when the button is pressed and returns what OK does.
COMMANDS = {
    "thingportSend": ("Send to Thingport", "Send this version as 3MF, STEP and F3D", _start_send),
    "thingportSettings": ("Thingport settings", "Set the address and API token", lambda command: _settings),
}


def _guarded(action):
    """Runs `action` and shows its errors. None when it failed."""
    try:
        return action()
    except thingport.ThingportError as err:
        _app().userInterface.messageBox(str(err), TITLE)
    except Exception:
        _app().log(traceback.format_exc())
        _app().userInterface.messageBox("Something went wrong. Details are in Fusion's Text Commands window.", TITLE)


class _Execute(adsk.core.CommandEventHandler):
    def __init__(self, action):
        super().__init__()
        self._action = action

    def notify(self, args):
        _guarded(self._action)


class _Created(adsk.core.CommandCreatedEventHandler):
    def __init__(self, start):
        super().__init__()
        self._start = start

    def notify(self, args):
        action = _guarded(lambda: self._start(args.command))
        if action:
            handler = _Execute(action)
            args.command.execute.add(handler)
            _handlers.append(handler)


class _OpeningFromLink(adsk.core.WebRequestEventHandler):
    """Opens the original design instead of a copy, when the link's model is linked to one."""

    def notify(self, args):
        try:
            url, token = _load_settings()
            # Any website can make such a link. At most it opens a design the user linked themselves.
            if not token or not thingport.is_model_id(args.privateInfo):
                return
            item_id = thingport.linked_item_id(thingport.Client(url, token, _post), args.privateInfo)
            if item_id and _app().data.findFileById(item_id):
                args.isCanceled = True
                # Opened once Fusion is done with this request.
                _app().fireCustomEvent(OPEN_EVENT, item_id)
        except Exception:  # Fusion then opens the file as a copy
            _app().log(traceback.format_exc())


class _OpenOriginal(adsk.core.CustomEventHandler):
    def notify(self, args):
        _guarded(lambda: _app().documents.open(_app().data.findFileById(args.additionalInfo)))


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
    for command_id, (name, tooltip, start) in COMMANDS.items():
        definition = ui.commandDefinitions.addButtonDefinition(command_id, name, tooltip)
        handler = _Created(start)
        definition.commandCreated.add(handler)
        _handlers.append(handler)
        panel.controls.addCommand(definition)
    _app().unregisterCustomEvent(OPEN_EVENT)
    for event, handler in (
        (_app().openingFromURL, _OpeningFromLink()),
        (_app().openedFromURL, _OpenedFromLink()),
        (_app().registerCustomEvent(OPEN_EVENT), _OpenOriginal()),
    ):
        event.add(handler)
        _handlers.append(handler)


def stop(context):
    _remove_buttons()
    _app().unregisterCustomEvent(OPEN_EVENT)
    for handler in _handlers:
        if isinstance(handler, _OpeningFromLink):
            _app().openingFromURL.remove(handler)
        if isinstance(handler, _OpenedFromLink):
            _app().openedFromURL.remove(handler)
    _handlers.clear()
