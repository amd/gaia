// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Every asset name the site looks for has to be one the release pipeline
// attaches. A drift here fails no build: the button just disappears, because
// the site renders nothing for a name the release does not carry. So the names
// are read from the files that produce them rather than trusted.

import { readFileSync } from 'node:fs';

import { describe, expect, it } from 'vitest';

import {
  DESKTOP_PLATFORMS,
  INSTALLERS_FOR,
  PLATFORM_ORDER,
  artifactFileName,
  desktopArtifactFileName,
  desktopExtraFileNames,
  type InstallerKey,
} from './download-target';

const read = (url: URL) => readFileSync(url, 'utf8').replace(/\r\n/g, '\n');

const ARTIFACTS_PY = read(new URL('../../../installer/tui/artifacts.py', import.meta.url));
const BUILD_TUI = read(new URL('../../../.github/workflows/build_tui.yml', import.meta.url));
const PUBLISH = read(new URL('../../../.github/workflows/publish.yml', import.meta.url));

const V = '1.2.3';

/** The body of one top-level job in a workflow, up to the next job. */
function job(workflow: string, id: string): string {
  const start = workflow.indexOf(`\n  ${id}:\n`);
  expect(start, `publish.yml has no '${id}' job`).toBeGreaterThan(-1);
  const rest = workflow.slice(start + 1);
  const next = rest.slice(1).search(/\n {2}[a-z][\w-]*:\n/);
  return next === -1 ? rest : rest.slice(0, next + 1);
}

describe('the terminal installers', () => {
  // installer/tui/artifacts.py is the one table the build and the GitHub
  // attach both read; the site's names must be that table's.
  const table = [...ARTIFACTS_PY.matchAll(/\(\s*"([^"]*\{version\}[^"]*)",\s*"([a-z0-9-]+)"\s*\)/g)].map(
    ([, template, key]) => [key, template.replace('{version}', V)] as const,
  );

  it('still finds the installer table', () => {
    expect(table.length, 'no ("<template>", "<key>") pairs found in artifacts.py').toBeGreaterThan(0);
  });

  it('offers exactly the installers artifacts.py builds, under the same names', () => {
    const offered = PLATFORM_ORDER.flatMap((p) => INSTALLERS_FOR[p]).map(
      (key) => [key, artifactFileName(key as InstallerKey, V)] as const,
    );
    expect([...offered].sort()).toEqual([...table].sort());
  });

  it('are attached to the GitHub release', () => {
    // publish.yml attaches them for every tag, final or RC.
    const attach = job(PUBLISH, 'github-release-installers');
    expect(attach).toContain('installer/tui/artifacts.py publish-args');
    expect(attach).toMatch(/gh release upload "\$\{TAG\}"[^\n]*\n[^\n]*--clobber/);
    expect(attach).toContain('name: windows-setup');
    expect(attach).toContain('pattern: tui-installers-{macos,linux}');
    // The site only shows them after a rebuild, so the redeploy waits for the
    // attach to finish.
    expect(job(PUBLISH, 'redeploy-website')).toMatch(
      /needs: \[[^\]]*\bgithub-release-installers\b[^\]]*\]/,
    );
  });

  it('include the Intel Mac package, attached once the release is out', () => {
    // Publishing never waits for the Intel Mac build, so a later job attaches
    // its .pkg and asks for its own redeploy.
    const intel = job(PUBLISH, 'github-release-intel');
    expect(intel).toContain('tui-installers-macos-intel');
    expect(intel).toContain('util/intel_mac_release_assets.py');
    expect(intel).toMatch(/gh_ release upload "\$\{TAG\}"[^\n]*--clobber/);
    expect(intel).toContain('deploy_website.yml');
  });
});

describe('the raw terminal binaries', () => {
  // build_tui.yml names each `gaia-cli-<goos>-<goarch>[.exe]`; publish.yml
  // attaches those files as they are.
  it('are the names the build matrix produces', () => {
    expect(BUILD_TUI).toContain(
      '-o ../bin/gaia-cli-${{ matrix.goos }}-${{ matrix.goarch }}${EXT}',
    );
    const built = [...BUILD_TUI.matchAll(/- goos: (\w+)\n\s+goarch: (\w+)/g)].map(
      ([, os, arch]) => `gaia-cli-${os}-${arch}${os === 'windows' ? '.exe' : ''}`,
    );
    expect(built).toHaveLength(6);
    expect(PLATFORM_ORDER.map((p) => artifactFileName(p, V)).sort()).toEqual(built.sort());
  });
});

describe('the desktop app', () => {
  // publish.yml's release-candidate notes name the files it attaches, one per
  // platform, so a rename that reached electron-builder but not the notes or
  // here shows up as a mismatch rather than a missing button.
  it('looks for the three builds publish.yml attaches', () => {
    const named = [
      ...PUBLISH.matchAll(/`(gaia-agent-ui-@NPM_VERSION@-[^`]+\.(?:exe|dmg|AppImage))`/g),
    ].map(([, name]) => name.replace('@NPM_VERSION@', V));
    const attached = [...new Set(named)];
    expect(attached).toHaveLength(3);
    expect(DESKTOP_PLATFORMS.map((p) => desktopArtifactFileName(p, V)).sort()).toEqual(attached.sort());
  });

  // The .deb and the Flatpak are in the list only; publish.yml refuses to
  // release without either, so both names must be the ones it checks for.
  it('lists the Linux packagings publish.yml requires on the release', () => {
    const required = job(PUBLISH, 'github-release');
    for (const { name } of desktopExtraFileNames('linux-x64', V)) {
      expect(required).toContain(`"${name.replace(V, '${v}')}"`);
      expect(PUBLISH).toContain(`\`${name.replace(V, '@NPM_VERSION@')}\``);
    }
    expect(desktopExtraFileNames('linux-x64', V).map((e) => e.name)).toEqual([
      'gaia-agent-ui-1.2.3-amd64.deb',
      'gaia-agent-ui-1.2.3-x86_64.flatpak',
    ]);
  });
});
