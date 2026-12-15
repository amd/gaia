// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { RESULT_MAX_LINES, commandFromPromptLine, resultFile, resultText, runnableCommand } from '../shellCommand';

describe('runnableCommand', () => {
    it('takes a one-line block in a shell language', () => {
        expect(runnableCommand('bash', 'npm install\n')).toBe('npm install');
        expect(runnableCommand('PowerShell', 'Get-ChildItem')).toBe('Get-ChildItem');
    });

    it('drops the "$ " some answers put in front of a command', () => {
        expect(runnableCommand('sh', '$ ls -la')).toBe('ls -la');
    });

    it('takes an unlabelled block only when it starts with a known command', () => {
        expect(runnableCommand('', 'git clone https://github.com/amd/gaia.git C:\\Users\\me\\Work\\gaia'))
            .toBe('git clone https://github.com/amd/gaia.git C:\\Users\\me\\Work\\gaia');
        expect(runnableCommand('', 'winget.exe install Git.Git')).toBe('winget.exe install Git.Git');
        expect(runnableCommand('', 'total = price * 2')).toBeNull();
        expect(runnableCommand('', '{"name": "gaia"}')).toBeNull();
    });

    it('leaves code in other languages alone', () => {
        expect(runnableCommand('python', 'print("hi")')).toBeNull();
        expect(runnableCommand('json', 'git')).toBeNull();
    });

    it('never takes more than one line, since a line break would run the first', () => {
        expect(runnableCommand('bash', 'cd Work\ngit status')).toBeNull();
        expect(runnableCommand('bash', 'echo a\recho b')).toBeNull();
    });

    it('refuses a control character that would act on the shell', () => {
        expect(runnableCommand('bash', 'echo \x1b[2J')).toBeNull();
        expect(runnableCommand('bash', 'echo a\tb')).toBeNull();
        expect(runnableCommand('bash', 'echo a\u0085b')).toBeNull();
        expect(runnableCommand('bash', 'echo a\u2028b')).toBeNull();
    });

    it('refuses an empty block and one too long to be a command', () => {
        expect(runnableCommand('bash', '   ')).toBeNull();
        expect(runnableCommand('bash', `echo ${'x'.repeat(2000)}`)).toBeNull();
    });
});

describe('commandFromPromptLine', () => {
    it('drops the prompt of the shells GAIA starts', () => {
        expect(commandFromPromptLine('PS C:\\Users\\me> git status')).toBe('git status');
        expect(commandFromPromptLine('me@pc:~/work$ ls')).toBe('ls');
        expect(commandFromPromptLine('me@mac work % npm test')).toBe('npm test');
    });

    it('keeps a line it finds no prompt in', () => {
        expect(commandFromPromptLine('git status')).toBe('git status');
    });
});

describe('what GAIA is sent', () => {
    const base = { promptLine: 'PS C:\\Users\\me> git --version', shellName: 'PowerShell' };

    it('says who ran it, how it ended and what it printed', () => {
        expect(resultText({ ...base, output: ['git version 2.56.0'], exitCode: 0 })).toBe([
            "I ran this myself in GAIA's terminal (PowerShell):",
            '',
            'PS C:\\Users\\me> git --version',
            '',
            'Exit code: 0',
            '',
            'Output:',
            'git version 2.56.0',
            '',
        ].join('\n'));
    });

    it('says so when nothing was printed or the shell gave no exit code', () => {
        const text = resultText({ ...base, output: [], exitCode: null });
        expect(text).toContain('Exit code: not reported by this shell');
        expect(text).toContain('(nothing printed)');
    });

    it('keeps the end of a long run and says how much was left out', () => {
        const output = Array.from({ length: RESULT_MAX_LINES + 50 }, (_, i) => `line ${i + 1}`);
        const text = resultText({ ...base, output, exitCode: 1 });
        expect(text).toContain(`Output (last ${RESULT_MAX_LINES} of ${RESULT_MAX_LINES + 50} lines):`);
        expect(text).not.toContain('line 50\n');
        expect(text).toContain('line 51\n');
        expect(text.trimEnd().endsWith(`line ${RESULT_MAX_LINES + 50}`)).toBe(true);
    });

    it('is a text file named for when it was made', async () => {
        const file = resultFile({ ...base, output: ['ok'], exitCode: 0 }, new Date('2026-11-13T20:47:25Z'));
        expect(file.name).toBe('terminal-2026-11-13-20-47-25.txt');
        expect(file.type).toBe('text/plain');
        expect(await file.text()).toContain('git --version');
    });
});
