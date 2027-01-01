// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * Which program answers as the GAIA agent here, and the state of an installed
 * `gaiacpp`. Mirrors the daemon: `gaia.harnesses.default_harness`,
 * `gaia.daemon.sidecars.fetch.native_flagship` and `gaiacpp_fetch.download`.
 */

import { execFile } from "node:child_process";
import fsp from "node:fs/promises";
import fs from "node:fs";
import path from "node:path";
import { promisify } from "node:util";

import { BinaryNotFoundError, ConfigError } from "./errors.js";
import { expandPath, gaiaHome } from "./home.js";
import { currentPlatformKey } from "./platform.js";

/** `gaia.daemon.sidecars.fetch.NATIVE_INSTALL_RECORD_NAME`. */
export const GAIACPP_RECORD_NAME = "gaiacpp.install.json";
/** `gaia.daemon.sidecars.fetch.NATIVE_FLAGSHIP_PATH_ENV`: the user's own build. */
export const GAIACPP_PATH_ENV = "GAIA_GAIACPP_PATH";

/** Where the daemon looks for a downloaded gaiacpp: `<GAIA home>/bin`. */
export function gaiacppDir(): string {
  return path.join(gaiaHome(), "bin");
}

/** The config file GAIA reads, by `gaia.config`'s precedence. */
function configPath(): string {
  const file = process.env.GAIA_CONFIG_FILE?.trim();
  if (file) return expandPath(file);
  const dir = process.env.GAIA_CONFIG_DIR?.trim();
  return path.join(dir ? expandPath(dir) : gaiaHome(), "config.json");
}

/** The saved `flagship_agent`, or undefined when the user never chose one. */
export function savedAgentProgram(): string | undefined {
  const file = configPath();
  const damaged = (why: string): ConfigError =>
    new ConfigError(
      `cannot tell which GAIA agent to install: ${file} ${why}. ` +
        "Fix the file, or run `gaia repair settings`, then try again.",
    );
  let text: string;
  try {
    text = fs.readFileSync(file, "utf8");
  } catch (e) {
    if ((e as NodeJS.ErrnoException).code === "ENOENT") return undefined;
    throw damaged(`could not be read (${(e as Error).message})`);
  }
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch (e) {
    throw damaged(`is not valid JSON (${(e as Error).message})`);
  }
  if (typeof data !== "object" || data === null || Array.isArray(data)) {
    throw damaged("is not a JSON object");
  }
  const value = (data as Record<string, unknown>)["flagship_agent"];
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "string" || !value.trim()) {
    throw damaged(`has a flagship_agent that is not a name (${JSON.stringify(value)})`);
  }
  return value.trim().toLowerCase();
}

/** Mirror default_harness and canonical_harness. A missing build is an install error. */
export function agentProgramFor(saved: string | undefined): string {
  return saved === undefined || saved === "gaiapy" ? "gaiacpp" : saved;
}

interface Version {
  core: number[];
  rc: number;
}

function parseVersion(text: string): Version | undefined {
  const m = /^(\d+)\.(\d+)\.(\d+)(?:-rc\.(\d+))?$/.exec(text);
  if (!m) return undefined;
  return {
    core: [Number(m[1]), Number(m[2]), Number(m[3])],
    rc: m[4] === undefined ? Infinity : Number(m[4]),
  };
}

/** True when gaiacpp version `a` is `b` or newer; undefined when either is not a version. */
export function atLeast(a: string, b: string): boolean | undefined {
  const [x, y] = [parseVersion(a), parseVersion(b)];
  if (!x || !y) return undefined;
  for (let i = 0; i < 3; i++) {
    if (x.core[i] !== y.core[i]) return x.core[i]! > y.core[i]!;
  }
  return x.rc >= y.rc;
}

export interface GaiacppRecord {
  version: string;
  sha256: string;
  tag: string;
}

/** The record beside a gaiacpp: undefined when there is none, null when it is unusable. */
export async function readGaiacppRecord(dir: string): Promise<GaiacppRecord | null | undefined> {
  let text: string;
  try {
    text = await fsp.readFile(path.join(dir, GAIACPP_RECORD_NAME), "utf8");
  } catch (e) {
    if ((e as NodeJS.ErrnoException).code === "ENOENT") return undefined;
    throw e;
  }
  try {
    const data = JSON.parse(text) as Partial<GaiacppRecord> | null;
    return typeof data?.sha256 === "string" && typeof data.version === "string"
      ? (data as GaiacppRecord)
      : null;
  } catch {
    return null; // the daemon refuses this copy too, so the caller replaces it
  }
}

/**
 * Write the record the daemon checks gaiacpp against, and return an undo.
 * Written before the program: one installed without a record would run unchecked.
 */
export async function writeGaiacppRecord(
  dir: string,
  record: GaiacppRecord,
): Promise<() => Promise<void>> {
  const file = path.join(dir, GAIACPP_RECORD_NAME);
  const tmp = `${file}.tmp.${process.pid}`;
  let previous: Buffer | undefined;
  try {
    previous = await fsp.readFile(file);
  } catch (e) {
    if ((e as NodeJS.ErrnoException).code !== "ENOENT") throw e;
  }
  const replace = async (data: string | Buffer): Promise<void> => {
    try {
      await fsp.writeFile(tmp, data);
      await fsp.rename(tmp, file);
    } catch (e) {
      await fsp.rm(tmp, { force: true });
      throw new Error(
        `could not write the gaiacpp install record at ${file}: ${(e as Error).message}. ` +
          `Check write permissions on ${dir}, then try again.`,
        { cause: e },
      );
    }
  };
  await replace(`${JSON.stringify(record, null, 2)}\n`);
  return async () => {
    if (previous === undefined) await fsp.rm(file, { force: true });
    else await replace(previous);
  };
}

/** The version `gaiacpp --version` prints, or undefined when it does not print one. */
export async function gaiacppStamp(binaryPath: string): Promise<string | undefined> {
  try {
    const { stdout } = await promisify(execFile)(binaryPath, ["--version"], {
      timeout: 20_000,
      windowsHide: true,
    });
    return /^gaiacpp (\d+\.\d+\.\d+(?:-rc\.\d+)?)\s*$/.exec(stdout)?.[1];
  } catch {
    return undefined; // the caller warns: a copy that can't say its version is left alone
  }
}

function isRunnable(file: string): boolean {
  if (!fs.statSync(file, { throwIfNoEntry: false })?.isFile()) return false;
  if (process.platform === "win32") return true;
  try {
    fs.accessSync(file, fs.constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

/** The user's own build named by `GAIA_GAIACPP_PATH`, or undefined when it is unset. */
export function ownGaiacpp(): string | undefined {
  const file = process.env[GAIACPP_PATH_ENV]?.trim();
  if (!file) return undefined;
  if (!isRunnable(file)) {
    throw new BinaryNotFoundError(
      `${GAIACPP_PATH_ENV} names ${file}, which is not an executable file. ` +
        `Correct the path or build gaiacpp there, or unset ${GAIACPP_PATH_ENV} ` +
        "to use the gaiacpp this package installs.",
    );
  }
  return file;
}

export function gaiacppExecutableName(platformKey: string = currentPlatformKey()): string {
  return platformKey.startsWith("win32") ? "gaiacpp.exe" : "gaiacpp";
}
