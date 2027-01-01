# Thingport for Fusion

Fusion add-in (Python standard library only) that syncs designs to Thingport through its MCP endpoint.

- `ThingportFusion/ThingportFusion.py`: Fusion UI, export, HTTP through `adsk.core.HttpRequest`
- `ThingportFusion/lib/thingport.py`: client and sync rules, no Fusion imports
- `ThingportFusion/lib/secret_store.py`: macOS keychain / Windows Credential Manager
- Tests: `python3 -m unittest discover -s tests`

## Status (2027-01-01)

- Done: 0.1.0 with sending, updating, linking existing models and files opened from Thingport. Sync rules are tested
  against a fake server, the keychain on macOS.
- 0.1.0 sent a design from a real Fusion to a real Thingport. 0.2.0 adds the search list and opening the original
  design from a Thingport link, 0.3.0 syncing all designs, 0.4.0 several designs per
  model and a search per design, 0.5.0 STEP files over 24 MB as ZIP. The sync table opened in a real Fusion; the rest is only tested against a stand-in for Fusion (`tests/test_addin.py`).
- Open: try 0.5.0 inside Fusion, and Windows. Check there whether `HttpRequest` follows
  redirects with the token and whether it times out.
- Breaker and security reviews ran on 0.3.0 and 0.5.0; the findings are fixed.
- Left out: prompt after saving, category and tags when sending.

## Pitfalls

- Never read or write `.env*`, keys or `~/.ssh`.
- Conventional Commits, English, signed, with `Co-Authored-By:` trailer.
- Release: merge the release-please pull request; it sets `version` in `ThingportFusion.manifest`, tags, and CI attaches
  `ThingportFusion.zip`.
- The repo moved from Forgejo (`git.jnnkls.dev/jani/thingport-fusion`, archived) to GitHub on 2027-01-01.
