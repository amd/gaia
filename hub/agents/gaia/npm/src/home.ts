// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * GAIA's home folder, resolved as the GAIA CLI and its daemon resolve it
 * (`gaia.home.gaia_home()`), so what this package installs is where they look.
 * Expansion is held to tests/fixtures/gaia_home_expand_cases.json, the cases
 * shared with Python, gaiacpp, the TUI and the desktop app.
 */

import os from "node:os";
import path from "node:path";

export interface ExpandOptions {
  env?: Record<string, string | undefined>;
  homedir?: string;
  platform?: NodeJS.Platform;
}

const POSIX_VAR = /\$\{([^}]*)\}|\$\{[^}]*$|\$(\w+)/g;
// Windows also takes %VAR% and '-' in a name, and leaves single-quoted text alone.
const WINDOWS_VAR = /'[^']*'?|\$\{([^}]*)\}|\$\{[^}]*$|\$([-\w]+)|%([^%]+)%|%[^%]+$|\$\$|%%/g;

/** Python's `os.path.expandvars(os.path.expanduser(raw))`. */
export function expandPath(
  raw: string,
  { env = process.env, homedir = os.homedir(), platform = process.platform }: ExpandOptions = {},
): string {
  const windows = platform === "win32";
  const tilde = raw === "~" || raw.startsWith("~/") || (windows && raw.startsWith("~\\"));
  const expanded = tilde ? homedir + raw.slice(1) : raw;
  return expanded.replace(windows ? WINDOWS_VAR : POSIX_VAR, (whole: string, ...groups: unknown[]) => {
    if (whole === "$$" || whole === "%%") return whole.charAt(0);
    const name = groups.slice(0, 3).find((g): g is string => typeof g === "string");
    return (name === undefined ? undefined : env[name]) ?? whole;
  });
}

/** `GAIA_HOME`, else `GAIA_CONFIG_DIR`, else `~/.gaia`; a blank value is unset. */
export function gaiaHome(): string {
  for (const raw of [process.env.GAIA_HOME, process.env.GAIA_CONFIG_DIR]) {
    const value = raw?.trim();
    if (value) return expandPath(value);
  }
  return path.join(os.homedir(), ".gaia");
}
