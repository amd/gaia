# GAIA Python client

Install GAIA and run `gaia agent-program download` to install the native agent.
For a local build set `GAIA_GAIACPP_PATH` to the executable. Use a matching
`amd-gaia` core with `gaia.gaiacpp_client`. Upgrade `gaia-agent-gaia` as well
as the core. An older wheel still supplies its own imports and console scripts,
even when the upgraded core registry runs the native agent.

```python
from gaiapy import GaiaAgent

with GaiaAgent(working_directory=".", enable_web=False) as agent:
    print(agent.process_query("What is in this project?")["result"])
```

The `gaia-agent` and `gaiapy` commands dispatch to the native executable.
Use `gaiapy --help` for transport options. The `gaia_agent` package is an
alias for existing imports. Legacy agent options with no supported native
equivalent raise an error at construction.

The `gaia_reference` directory is a source-only baseline for tests. It is
excluded from the wheel and source distribution.
