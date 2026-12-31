Stand-in skills for testing skills that run their own programs, built from
public examples only, so no test needs a real account.

| Path | What it is |
|---|---|
| `acme-tracker/` | A scripts skill: its own Python scripts call the tracker web service |
| `acme-calendar/` | A tool skill: no code, it drives the separate `acmecal` program |
| `acmecal/acmecal.py` | That separate command-line tool, with its own sign-in and profiles |
| `fake_services.py` | The fake tracker and calendar services (`python fake_services.py tracker --token T`) |
| `records.json` | Both skills' reviewed commands, in the `skill-lock.json` format |
| `rule_table.json` | Commands and what must happen to each: runs, asks, or not run |

The scripts read `ACME_TRACKER_URL` and `ACME_TRACKER_HOME`; `acmecal` reads
`ACMECAL_URL` and `ACMECAL_HOME`. In `records.json` and `rule_table.json`,
`{acmecal}` stands for wherever a test installs `acmecal`, `{tracker}` for the
`acme-tracker` folder, and `{workspace}` for the chat's folder.

`tests/unit/test_skill_standins.py` and `cpp/tests/test_skill_standins.cpp`
both read the records and the rule table. Today they check that the table is
whole and consistent with the stand-ins; the gaiacpp shell gate (amd/gaia#10663)
then runs every row against the real gate.
