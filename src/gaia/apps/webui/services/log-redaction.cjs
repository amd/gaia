// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Masks credentials in a log before it goes into a file made to be shared.
 * Mirrors gaia.log_reader, which can't run when the backend is down; pinned to
 * it by tests/unit/test_webui_log_redaction_drift.py.
 */

"use strict";

const REDACTED = "[redacted]";

/** [pattern, flags, replacement], in Python's order. */
const REDACTIONS = [
  [String.raw`(authorization\s*[:=]\s*)(?:(?:bearer|basic)\s+)?[^\s,;"']+`, "gi", `$1${REDACTED}`],
  [String.raw`\b(bearer\s+)[A-Za-z0-9._~+/=-]{6,}`, "gi", `$1${REDACTED}`],
  [String.raw`(--(?:api-key|api_key|token|hf-token|password)(?:=|\s+))\S+`, "gi", `$1${REDACTED}`],
  [
    String.raw`((?<![a-z0-9])(?:api[_-]?key|(?:access|auth|refresh|id|api|hf)[_-]?token` +
      String.raw`|client[_-]?secret|secret[_-]?key|password|passwd)["']?\s*[:=]\s*["']?)` +
      String.raw`(?![{\[\s])[^\s"',}&]+`,
    "gi",
    `$1${REDACTED}`,
  ],
  [String.raw`\b(token=)[^\s"',}&]+`, "gi", `$1${REDACTED}`],
  [String.raw`([?&](?:code|state|code_verifier|session_state)=)[^\s&"'#]+`, "gi", `$1${REDACTED}`],
  [String.raw`\bhf_[A-Za-z0-9]{16,}\b`, "g", REDACTED],
  [String.raw`\bsk-[A-Za-z0-9_-]{16,}\b`, "g", REDACTED],
  [String.raw`\bgh[pousr]_[A-Za-z0-9]{20,}\b`, "g", REDACTED],
  [String.raw`\bxox[abprs]-[A-Za-z0-9-]{10,}\b`, "g", REDACTED],
];

const COMPILED = REDACTIONS.map(([pattern, flags, replacement]) => [new RegExp(pattern, flags), replacement]);

const SECRET_ENV_PATTERN = "key|token|secret|pass(word|wd)?|credential";
const SECRET_ENV_RE = new RegExp(SECRET_ENV_PATTERN, "i");

/** Stock keys for local servers; each is also a word in paths and module names. */
const PLACEHOLDER_KEYS = ["changeme", "lemonade", "ollama", "placeholder"];

function isSecretValue(value) {
  return value.length >= 6 && !PLACEHOLDER_KEYS.includes(value.toLowerCase());
}

/** Values of this process's secret-named environment variables. */
function envSecrets(env = process.env) {
  return Object.entries(env)
    .filter(([name]) => SECRET_ENV_RE.test(name))
    .map(([, value]) => (value || "").trim())
    .filter(isSecretValue);
}

/** `text` with every known secret, and anything shaped like one, masked line by line. */
function redact(text, secrets = []) {
  let known = text;
  for (const secret of secrets) {
    if (isSecretValue(secret)) known = known.split(secret).join(REDACTED);
  }
  return known
    .split("\n")
    .map((line) => COMPILED.reduce((out, [pattern, replacement]) => out.replace(pattern, replacement), line))
    .join("\n");
}

module.exports = { PLACEHOLDER_KEYS, REDACTED, REDACTIONS, SECRET_ENV_PATTERN, envSecrets, redact };
