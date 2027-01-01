# Thingport for Fusion

Fusion add-in for Windows and macOS. **Send to Thingport** exports the saved version of the open design as 3MF
(plate), STEP and F3D (supporting files) and keeps one Thingport model per design.

## Install

1. Unpack, then in Fusion open **Utilities → Add-Ins → Scripts and Add-Ins**, press **+** and pick the
   `ThingportFusion` folder. Run it. The two buttons are in the **Add-Ins** menu.
2. In Thingport, under **Profile → gear next to the API token → MCP permissions**, allow `search_models`, `get_model`,
   `list_model_files`, `upload_model`, `add_model_files`, `set_model_file_role` and `edit_model`. No delete right is needed.
3. Run **Thingport settings** and enter the address (`https://…`) and API token.

## How it behaves

- The link to a design is a line in the Thingport model's description, derived from Fusion's cloud ID. It works from
  every computer and survives renaming. Keep that line.
- A new version is added as `Name v8 fusion.3mf`. Older plates this add-in sent become supporting files. Nothing is
  deleted, and all other files, such as slicer projects, are left alone.
- Sending a version again only adds what is missing.
- The token is in the macOS keychain or Windows Credential Manager. Programs running as you can read it there.
- Limit: 24 MB per file.

## Files you already have

**Design already in Fusion, model already in Thingport:** send the design. If exactly one unlinked model has the same
title or file name, it is suggested; otherwise paste the model's link. The model keeps its files, tags and description.

**File only in Thingport (F3D, STEP, STL):** under **Configuration → Send to**, add a **Custom link** for the file types
`f3d`, `step`, `stp`, `stl`:

```text
fusion360://host/?command=open&file={file_url}&privateInfo={model_id}
```

It opens the file as a new Fusion design that remembers its model. Save it, then send it: the add-in suggests that
model. Fusion can't open 3MF or F3Z files this way.

**Design already linked:** **Open in Fusion** in the model's description leads to the original on Fusion's web page.

## Test

`python3 -m unittest discover -s tests`
