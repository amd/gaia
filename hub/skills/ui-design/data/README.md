# Design data (third-party)

The seven `.csv` files in this folder are copied, unmodified, from the
**ui-ux-pro-max-skill** project, which is under the MIT License. The licence
text and copyright notice are in [`LICENSE`](LICENSE) beside this file and must
stay with the data.

- **Upstream:** https://github.com/nextlevelbuilder/ui-ux-pro-max-skill
- **Copyright:** Copyright (c) 2024 Next Level Builder
- **Commit copied from:** `968fb3156775cd86f2b2be8652fa25971b9ecacd` (2026-11-28)
- **Upstream path:** `src/ui-ux-pro-max/data/`
- **Files:** `styles.csv`, `colors.csv`, `typography.csv`, `ux-guidelines.csv`,
  `charts.csv`, `landing.csv`, `products.csv`

Only these tables were taken. The upstream search scripts, `SKILL.md`,
reference files, icon and font catalogues and per-framework tables were not.
The rest of this skill (`SKILL.md`, `references/`, `tools.py`,
`design_data.py`) is written for GAIA.

## Updating

Copy the same seven files from a newer upstream commit, change the commit line
above, bump `version:` in `SKILL.md`, and run
`python -m pytest tests/unit/test_ui_design_tools.py`: the tests check that
every column the code reads is still there and that the tables still join.
Do not edit a row here; change it upstream.
