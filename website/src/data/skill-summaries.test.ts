// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { existsSync, readdirSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { skillSummary, SUMMARIZED_SKILLS } from './skill-summaries';

const SKILLS = new URL('../../../hub/skills/', import.meta.url);

describe('skill summaries', () => {
  it('covers every skill in hub/skills, and no others', () => {
    const shipped = readdirSync(SKILLS).filter((d) => existsSync(new URL(`${d}/SKILL.md`, SKILLS)));
    expect([...SUMMARIZED_SKILLS].sort()).toEqual(shipped.sort());
  });

  it('keeps each one to a short sentence', () => {
    for (const id of SUMMARIZED_SKILLS) {
      expect(skillSummary(id, ''), id).toMatch(/^[A-Z][^.]*\.$/);
      expect(skillSummary(id, '').length, id).toBeLessThanOrEqual(100);
    }
  });

  it('falls back to the first sentence for a skill it does not know', () => {
    expect(skillSummary('new-skill', 'Does a thing. Use when asked.')).toBe('Does a thing.');
  });
});
