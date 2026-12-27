// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/** Judge a measurement against eval/ux_gates.json, as util/ux_gates.py does for Python. */

import * as fs from 'node:fs';
import * as path from 'node:path';

interface Row { id: string; feels: string; why: string; unit: string; check: string; limits: Record<string, number> }
interface Table { checks: Record<string, { rerun: string }>; metrics: Row[] }

const TABLE = path.resolve(import.meta.dirname, '../../../../../eval/ux_gates.json');

/** Record `value` for `metric` and throw when it is past its limit for `name`. */
export function uxGate(metric: string, name: string, value: number): void {
    const table = JSON.parse(fs.readFileSync(TABLE, 'utf8')) as Table;
    const row = table.metrics.find((r) => r.id === metric);
    if (!row) throw new Error(`no metric ${metric} in ${TABLE}`);
    const limit = row.limits[name] ?? row.limits['*'];
    if (limit === undefined) throw new Error(`${metric} has no limit for ${name} in ${TABLE}`);
    if (!Number.isFinite(value) || value < 0 || !Number.isFinite(limit)) {
        throw new Error('Invalid measurement or limit for ' + metric);
    }
    console.log(`${metric} [${name}]: ${value} ${row.unit} (limit ${limit})`);
    if (process.env.UX_GATES_OUT) {
        fs.appendFileSync(process.env.UX_GATES_OUT, `${JSON.stringify({ metric, case: name, value, limit })}\n`);
    }
    if (value > limit) {
        throw new Error([
            `${metric} [${name}] is ${value} ${row.unit}, past its limit of ${limit} ${row.unit}.`,
            `  What the user feels: ${row.feels}`,
            `  Why this limit: ${row.why}`,
            `  Run it again: ${table.checks[row.check].rerun}`,
            '  Limits live in eval/ux_gates.json; raise one only with a reason in the PR.',
        ].join('\n'));
    }
}
