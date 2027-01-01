"""Fusion add-in: sends designs to Thingport."""

import html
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
SYNC_EVENT = "thingportFusionSync"
_handlers = []  # Fusion drops handlers nobody references
_sync_jobs = []


def _app():
    return adsk.core.Application.get()


def _show(text):
    # Names come from elsewhere and the box may render markup.
    _app().userInterface.messageBox(text.replace("<", "\u2039"), TITLE)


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


def _connect():
    url, token = _load_settings()
    if not token:
        raise thingport.ThingportError("Run 'Thingport settings' first.")
    return thingport.Client(url, token, _post), url


def _start_send(command):
    """Runs when the button is pressed. Returns what OK does; without inputs Fusion presses OK by itself."""
    app = _app()
    client, url = _connect()
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        raise thingport.ThingportError("Open a design in the Design workspace first.")
    document = app.activeDocument
    if not document.isSaved or document.isModified:
        raise thingport.ThingportError("Save the design first, so that it has a version.")

    cloud = document.dataFile
    linked = thingport.find_model(client, cloud.id)
    if linked:
        return lambda: _send(client, url, design, cloud, *linked)

    source = document.attributes.itemByName(ATTRIBUTE_GROUP, "modelId")
    models = thingport.all_models(client)
    suggested = thingport.suggest_model(client, models, cloud.name, source.value if source else "")
    picker = _ModelPicker(command, models, suggested)
    return lambda: _send(client, url, design, cloud, *picker.model(), link=True)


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
        others = [m for m in thingport.matching_models(models, "") if not suggested or m[0] != suggested[0]]
        self._show(([suggested] if suggested else []) + others, selected=1 if suggested else 0)
        command.inputChanged.add(self)
        _handlers.append(self)

    def _show(self, models, selected):
        self._shown = [(None, "Create a new model"), *models]
        self._list.listItems.clear()
        for index, model in enumerate(self._shown):
            self._list.listItems.add(model[1], index == selected)

    def model(self):
        """(id, title), with None as the id of a new one."""
        # By position, as two models can have the same title.
        items = self._list.listItems
        return next(self._shown[i][:2] for i in range(items.count) if items.item(i).isSelected)

    def notify(self, args):
        if args.input.id == "search":
            hits = thingport.matching_models(self._models, self._search.value)
            self._show(hits, selected=1 if hits and self._search.value.strip() else 0)


def _upload(client, design, cloud, model_id, link):
    """Returns the model's id and a note on formats that are missing."""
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
    return model_id, f"\nNot exported: {', '.join(skipped)}" if skipped else ""


def _send(client, url, design, cloud, model_id, title, link=False):
    new = model_id is None
    model_id, note = _upload(client, design, cloud, model_id, link)
    where = "a new model" if new else f'"{title}"'
    _show(f"{cloud.name} v{cloud.versionNumber} is in Thingport, in {where}.{note}\n{url}/models/{model_id}")


def _items(collection):
    return [collection.item(i) for i in range(collection.count)]


class _Progress:
    """Fusion's progress window; looping over `steps` ends early when the user cancels."""

    def __init__(self, text, steps):
        self._steps = steps
        self._dialog = _app().userInterface.createProgressDialog()
        self._dialog.show(TITLE, text, 0, max(len(steps), 1))

    def cancelled(self):
        adsk.doEvents()
        return self._dialog.wasCancelled

    def __iter__(self):
        try:
            for done, step in enumerate(self._steps):
                if self.cancelled():
                    return
                self._dialog.progressValue = done
                yield step
        finally:
            self._dialog.hide()


def _designs_in(folder, cancelled):
    if cancelled():
        return []
    found = [f for f in _items(folder.dataFiles) if f.fileExtension.lower() == "f3d"]
    for sub in _items(folder.dataFolders):
        found += _designs_in(sub, cancelled)
    return found


def _start_sync(command):
    client, _ = _connect()
    designs, rows, problems = [], [], []
    listing = _Progress("Reading Thingport model %v of %m", thingport.all_models(client))
    models = [thingport.with_file_names(client, model) for model in listing]
    if listing.cancelled():
        return None
    reading = _Progress("Reading project %v of %m", _items(_app().data.dataProjects))
    for project in reading:
        try:
            designs += [(project.name, file) for file in _designs_in(project.rootFolder, reading.cancelled)]
        except Exception:
            _app().log(traceback.format_exc())
            problems.append("A project could not be read completely")
    if reading.cancelled():
        return None
    comparing = _Progress("Comparing design %v of %m", designs)
    current = failed = 0  # failed: in a row
    for project, file in comparing:
        name = "A design"
        try:
            name = file.name
            target = thingport.sync_target(client, models, file.id, name, file.versionNumber)
            failed = 0
        except Exception as err:
            _app().log(traceback.format_exc())
            reason = str(err) if isinstance(err, thingport.ThingportError) else "could not be compared"
            problems.append(f"{name}: {reason}")
            failed += 1
            if failed == 3:
                raise thingport.ThingportError(f"Stopped after three failures in a row.\n{problems[-1]}") from err
            continue
        if target[0] == "current":
            current += 1
        else:
            rows.append((project, file, target))
    if comparing.cancelled():
        return None
    if problems:
        _report("Not everything could be compared:", problems)
    if not rows:
        _show(f"Nothing to send. {current} designs are up to date in Thingport.")
        return None
    review = _SyncReview(command, rows, current, models)

    def start():
        # Documents can't be closed while a command runs, so the work starts after it.
        _sync_jobs[:] = review.jobs()
        _app().fireCustomEvent(SYNC_EVENT)

    return start


class _SyncReview(adsk.core.InputChangedEventHandler):
    """A table of what would be sent, with a model search and a choice per design."""

    def __init__(self, command, rows, current, models):
        super().__init__()
        self._models = models
        command.isExecutedWhenPreEmpted = False
        command.okButtonText = "Send"
        command.setDialogInitialSize(900, 600)
        inputs = command.commandInputs
        inputs.addTextBoxCommandInput(
            "info",
            "",
            f"{len(rows)} designs to check, {current} already up to date. Type in the middle column to find a model. "
            "Skip with similar models in the list means: please choose.",
            2,
            True,
        )
        inputs.addBoolValueInput("new", "Create models for new designs", True, "", True)
        table = inputs.addTableCommandInput("designs", "Designs", 3, "3:2:3")
        table.maximumVisibleRows = 15
        # Two designs of one name can't share a model, so neither gets it without a choice.
        names = [(target[1], file.name.casefold()) for _, file, target in rows if target[0] == "suggested"]
        self._rows, self._create_new = [], True
        for number, (project, file, (kind, model_id, title)) in enumerate(rows):
            similar = [] if kind == "update" else thingport.similar_models(models, file.name)
            new = ("Create a new model", None, False)
            selected = 1
            if kind == "update":
                options = [(f"Update to v{file.versionNumber}: {title}", model_id, False)]
            elif kind == "suggested":
                others = [m for m in similar if m[0] != model_id]
                options = [self._add_to((model_id, title)), *map(self._add_to, others), new]
                selected = int(names.count((model_id, file.name.casefold())) == 1)
            else:
                options = [new, *map(self._add_to, similar)]
                selected = int(not similar)
            name = inputs.addTextBoxCommandInput(
                f"name{number}", "", html.escape(f"{file.name} v{file.versionNumber} ({project})"), 1, True
            )
            table.addCommandInput(name, number, 0)
            if kind != "update":
                search = inputs.addStringValueInput(f"search{number}", "")
                search.tooltip = "Part of the model's title or of a file name, or its link"
                table.addCommandInput(search, number, 1)
            choice = inputs.addDropDownCommandInput(
                f"choice{number}", "", adsk.core.DropDownStyles.TextListDropDownStyle
            )
            table.addCommandInput(choice, number, 2)
            row = {"file": file, "choice": choice, "default": (options, selected), "new": kind == "new" and not similar}
            self._fill(row, options, selected)
            self._rows.append(row)
        command.inputChanged.add(self)
        _handlers.append(self)

    @staticmethod
    def _add_to(model):
        return f"Add to: {model[1]}", model[0], True

    @staticmethod
    def _fill(row, options, selected):
        row["options"] = options
        row["choice"].listItems.clear()
        for index, label in enumerate(["Skip", *(o[0] for o in options)]):
            row["choice"].listItems.add(label, index == selected)

    def jobs(self):
        """(file, model_id, link) of each design to send."""
        picked = [(row, row["choice"].selectedItem) for row in self._rows]
        return [(row["file"], *row["options"][item.index - 1][1:]) for row, item in picked if item and item.index > 0]

    def notify(self, args):
        if args.input.id == "new":
            self._create_new = args.input.value
            for row in self._rows:
                # A model picked through the search stays.
                if row["new"] and row["options"] is row["default"][0]:
                    row["choice"].listItems.item(int(args.input.value)).isSelected = True
        elif args.input.id.startswith("search"):
            row = self._rows[int(args.input.id.removeprefix("search"))]
            text = args.input.value
            if not text.strip():
                options, selected = row["default"]
                self._fill(row, options, selected if self._create_new or not row["new"] else 0)
                return
            hits = thingport.matching_models(self._models, text)
            self._fill(row, [*map(self._add_to, hits), ("Create a new model", None, False)], int(bool(hits)))


def _report(text, problems):
    for problem in problems:
        _app().log(f"{TITLE}: {problem}")
    shown = "\n".join(problems[:15])
    more = "\nAll of them are in Fusion's Text Commands window." if len(problems) > 15 else ""
    _show(f"{text}\n\n{shown}{more}" if problems else text)


def _sync_one(client, file, model_id, link):
    """Returns a note on missing formats."""
    documents = _app().documents
    opened = next((d for d in _items(documents) if d.isSaved and d.dataFile.id == file.id), None)
    if opened and opened.isModified:
        raise thingport.ThingportError("has unsaved changes")
    if opened and opened.dataFile.versionNumber != file.versionNumber:
        raise thingport.ThingportError("is open in another version")
    document = opened or documents.open(file)
    try:
        design = adsk.fusion.Design.cast(document.products.itemByProductType("DesignProductType"))
        if not design:
            raise thingport.ThingportError("is not a design")
        return _upload(client, design, document.dataFile, model_id, link)[1]
    finally:
        if not opened:
            document.close(False)


def _sync():
    client, _ = _connect()
    jobs, sent, problems = list(_sync_jobs), 0, []
    _sync_jobs.clear()
    sending = _Progress("Sending design %v of %m", jobs)
    for file, model_id, link in sending:
        try:
            note = _sync_one(client, file, model_id, link)
            sent += 1
            if note:
                problems.append(f"{file.name}: {note.strip()}")
        except thingport.ThingportError as err:
            problems.append(f"{file.name}: {err}")
        except Exception:
            _app().log(traceback.format_exc())
            problems.append(f"{file.name}: Fusion could not open or export it")
    stopped = " Stopped; run it again for the rest." if sending.cancelled() else ""
    _report(f"{sent} of {len(jobs)} designs sent.{stopped}", problems)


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
    _show("Connected. The token is stored in this computer's keychain or Credential Manager.")


# The last entry runs when the button is pressed and returns what OK does.
COMMANDS = {
    "thingportSend": ("Send to Thingport", "Send this version as 3MF, STEP and F3D", _start_send),
    "thingportSync": ("Sync all designs", "Send what Thingport is missing from this team's projects", _start_sync),
    "thingportSettings": ("Thingport settings", "Set the address and API token", lambda command: _settings),
}


def _guarded(action):
    """Runs `action` and shows its errors. None when it failed."""
    try:
        return action()
    except thingport.ThingportError as err:
        _show(str(err))
    except Exception:
        _app().log(traceback.format_exc())
        _show("Something went wrong. Details are in Fusion's Text Commands window.")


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
            # Any website can make such a link. At most it opens a design this user has access to.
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


class _SyncAfterCommand(adsk.core.CustomEventHandler):
    def notify(self, args):
        _guarded(_sync)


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
    for event_id in (OPEN_EVENT, SYNC_EVENT):
        _app().unregisterCustomEvent(event_id)
    for event, handler in (
        (_app().openingFromURL, _OpeningFromLink()),
        (_app().openedFromURL, _OpenedFromLink()),
        (_app().registerCustomEvent(OPEN_EVENT), _OpenOriginal()),
        (_app().registerCustomEvent(SYNC_EVENT), _SyncAfterCommand()),
    ):
        event.add(handler)
        _handlers.append(handler)


def stop(context):
    _remove_buttons()
    for event_id in (OPEN_EVENT, SYNC_EVENT):
        _app().unregisterCustomEvent(event_id)
    for handler in _handlers:
        if isinstance(handler, _OpeningFromLink):
            _app().openingFromURL.remove(handler)
        if isinstance(handler, _OpenedFromLink):
            _app().openedFromURL.remove(handler)
    _handlers.clear()
