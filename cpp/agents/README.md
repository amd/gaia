<!--
Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
SPDX-License-Identifier: MIT
-->

# C++ agent packaging manifests

Each subdirectory here holds a `gaia-agent.yaml` packaging manifest for a native
(C++) agent. The manifests are the contract between the C++ sources in
[`../examples/`](../examples) and the Agent Hub: they declare identity, target
platforms, and the packaged binary filename per platform. `gaia` keeps its
sources here too.

| id | source | platforms |
|----|--------|-----------|
| `health` | `examples/health_agent.cpp` | win-x64 |
| `wifi` | `examples/wifi_agent.cpp` | win-x64 |
| `process` | `examples/process_agent.cpp` | win-x64 |
| `security-demo` | `examples/security_demo.cpp` | win-x64, linux-x64, darwin-arm64 |
| `vlm` | `examples/vlm_agent.cpp` | win-x64, linux-x64, darwin-arm64 |
| `gaia` | `agents/gaiacpp/` (binary `gaiacpp`) | win-x64, linux-x64, darwin-arm64 |
| `gaiacode` | `agents/gaiacode/` (binary `gaiacode`) | none yet: built and tested, not packaged until it is offered |

`health`, `wifi`, and `process` use Windows-only APIs (`windows.h`, `psapi`,
`netsh`/PowerShell), so they are built only on the `win-x64` matrix leg.
`security-demo`, `vlm`, and `gaia` are portable and prove the Linux and
macOS legs. `gaia` is `gaiacpp`, the general-purpose GAIA agent (multi-file, in
`agents/`); the others are single-file demos in `examples/`.

`gaiacpp` and `gaiacode` share one base class, `GaiaAgent` in
[`../apps/`](../apps): the folders the tools may touch, the file and shell tools
kept to them, the checks a call passes before it runs, skills, and the switches
an app sets per chat. `AssistantAgent` (gaiacpp) and `CodeAgent` (gaiacode)
derive from it and add their own tools, prompt and answer checks. The sidecar
and stdio servers in `../apps/` drive either through `GaiaAgent`, so a tool that
belongs to one program is never built into the other.

`gaiacpp` is also packaged for Lemonade's agent host, as a release archive with
a pinned checksum, by [`packaging/package_lemonade.py`](../packaging/package_lemonade.py).

## How packaging works

[`.github/workflows/build_agents.yml`](../../.github/workflows/build_agents.yml)
builds the binaries with **static linking** (`BUILD_SHARED_LIBS=OFF`, vcpkg
`*-static` triplets, static MSVC runtime) so the artifacts have no runtime
DLL/`.so` dependency. Then [`packaging/package_agents.py`](../packaging/package_agents.py)
produces, per agent:

```
dist/<id>/
  <id>-<platform>[.exe]   # the binary, renamed to match cpp.binaries
  gaia-agent.yaml          # this manifest
  checksums.sha256         # SHA-256 of the binary
```

The packaged binary filename must match the `cpp.binaries.<platform>` value in
the manifest — the packaging script fails loudly otherwise.

## Mapping a manifest to its CMake target

The manifest `id` maps to a CMake executable target via the `TARGET_BY_ID`
table in [`packaging/package_agents.py`](../packaging/package_agents.py). When
you add a new C++ agent, add an entry there and a matching manifest directory.
