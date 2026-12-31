# Agent guide

Shared by every Karya Labs repository: composite actions (`actions/`, see its
README), the brand (`brand/`), the organization profile (`profile/`) and the
Mac runner cleanup (`runner/macos/`).

## Commands

| To | Run |
| --- | --- |
| test the downstream bump | `python3 -I actions/bump-downstream/test_bump.py` |

`.github/workflows/ci.yml` also parses every action and workflow and runs the
actions that need no secrets, on Linux, macOS and Windows.

## Rules

- Other repositories use these actions from the `v1` branch, so a merge to
  `main` changes nothing until `v1` moves (`actions/README.md`). A breaking
  change starts `v2`.
- Brand files are drawn by `brand/src/final.py`. Change the script, not the
  files it writes.
