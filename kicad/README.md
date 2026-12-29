# KiCad CI

Shared checks for our board repos. Every push runs KiCad's schematic and board checks and exports a schematic PDF, BOM, gerbers, positions and board pictures. Pushing a `v*` tag also makes a release with those files.

A board repo only needs this in `.github/workflows/kicad.yml`:

```yaml
name: KiCad
on:
  push:
    branches: [main]
    tags: ["v*"]
  pull_request:
permissions:
  contents: write
jobs:
  kicad:
    uses: ameriDroid/.github/.github/workflows/kicad.yml@main
```

Errors a board already has are listed in `.github/kicad-baseline.json`. CI only fails when there are more than that. KiCad's board check sometimes finds a different number of the same errors on the same file, so the list keeps the worst of five runs and CI rechecks before it fails. After fixing or accepting errors, update the list from the board repo with `python3 path/to/kicad_ci.py check --update`.

The positions file is KiCad's own output. It has no rotation fixes for JLCPCB, so use the Fabrication Toolkit plugin for assembly orders.
