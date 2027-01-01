# Thingport for Fusion

Fusion add-in for Windows and macOS. **Send to Thingport** exports the saved version of the open design as 3MF
(plate), STEP and F3D (supporting files). A Thingport model can hold one or several designs.

## Install

1. Download `ThingportFusion.zip` from the [latest release](https://github.com/jnnkls/thingport-fusion/releases/latest),
   unpack it to a place it can stay, then in Fusion open **Utilities → Add-Ins → Scripts and Add-Ins**, press **+** and pick the
   `ThingportFusion` folder. Run it. The two buttons are in the **Add-Ins** menu.
2. In Thingport, under **Profile → gear next to the API token → MCP permissions**, allow `search_models`, `list_models`,
   `get_model`, `list_model_files`, `upload_model`, `add_model_files`, `set_model_file_role` and `edit_model`. No delete right is needed.
3. Run **Thingport settings** and enter the address (`https://…`) and API token.

## How it behaves

- The link to a design is a line in the Thingport model's description, derived from Fusion's cloud ID. It works from
  every computer and survives renaming. Keep that line.
- A new version is added as `Name v8 fusion.3mf`. Older plates this add-in sent become supporting files. Nothing is
  deleted, and all other files, such as slicer projects, are left alone.
- Sending a version again only adds what is missing.
- The token is in the macOS keychain or Windows Credential Manager. Programs running as you can read it there.
- Limit: 24 MB per file. A larger STEP is sent as `….step.zip`, which usually shrinks it several times. Unpack it before
  opening it. 3MF and F3D are compressed already, so a larger one is refused with a message.

## All designs at once

**Sync all designs** reads every project of the active team and compares it with Thingport. A table then shows what would
happen to each design: update its model, add it to an unlinked model of the same name, create a new one, or skip it.
Nothing is sent before you press **Send**. Designs that are up to date aren't listed.

- Each design is opened, exported and closed again, so Fusion is busy meanwhile. Designs you have open stay open, and
  ones with unsaved changes are left out.
- You can cancel. Run it again for the rest; finished designs are skipped.
- Drawings and other file types are not sent. For another team, switch to it in Fusion and run it again.
- Designs are matched by title and by the names of all files. If there are only similar models, the design starts as
  **Skip** with those models in its list. Type in the middle column to find any other model.
- Several designs can go into one model, except two of the same name.

## Files you already have

**Design already in Fusion, model already in Thingport:** send the design. If exactly one unlinked model has the same
title or file name, it is preselected; otherwise type part of its title, or paste its link, and pick it from the
list. The model keeps its files, tags and description.

**File only in Thingport (F3D, STEP, STL):** under **Configuration → Send to**, add a **Custom link** for the file types
`f3d`, `step`, `stp`, `stl`, `3mf`:

```text
fusion360://host/?command=open&file={file_url}&privateInfo={model_id}
```

It opens the file as a new Fusion design that remembers its model. Save it, then send it: the add-in suggests that
model. Fusion can't open 3MF files this way, except as below.

**Design already linked:** the same button opens the original design in Fusion, whichever file you send, so you carry on
in its history. In a model with several designs it opens the file as a copy. The add-in must be running. The link in the model's description leads to Fusion's website instead, as
Thingport only allows web links there.

## Test

`python3 -m unittest discover -s tests`

## License

[MIT](LICENSE). Not affiliated with Autodesk or the Thingport project.
