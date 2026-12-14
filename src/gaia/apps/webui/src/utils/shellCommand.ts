// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Which code blocks are a command for the terminal panel, and what a finished one sends to GAIA. */

const SHELL_LANGS = new Set([
    'bash', 'sh', 'zsh', 'shell', 'console', 'terminal', 'powershell', 'pwsh', 'ps1', 'cmd', 'bat', 'batch',
]);

/** First words that make an unlabelled one-line block a command rather than code or data. */
const COMMAND_WORDS = new Set([
    'apt', 'apt-get', 'brew', 'cargo', 'cd', 'choco', 'code', 'conda', 'curl', 'dir', 'docker', 'dotnet',
    'gaia', 'gh', 'git', 'go', 'ls', 'make', 'mkdir', 'node', 'npm', 'npx', 'pip', 'pip3', 'pnpm', 'py',
    'python', 'python3', 'scoop', 'ssh', 'sudo', 'uv', 'wget', 'winget', 'yarn',
]);

/** The longest command the panel will type for you; longer ones are a script, not a command. */
const MAX_COMMAND_CHARS = 2000;

/**
 * The command a code block holds, or null when it isn't one the terminal can take.
 *
 * Only a single line qualifies: a line break typed into a shell runs what came
 * before it, and the panel never runs anything on the user's behalf.
 */
export function runnableCommand(lang: string, code: string): string | null {
    const command = code.trim();
    if (!command || command.length > MAX_COMMAND_CHARS) return null;
    // Control characters include the line breaks and the escape that would act on the shell.
    // eslint-disable-next-line no-control-regex
    if (/[\x00-\x1f\x7f-\x9f\u2028\u2029]/.test(command)) return null;
    const language = lang.toLowerCase();
    if (SHELL_LANGS.has(language)) return command.replace(/^\$\s+/, '');
    if (language) return null;
    const first = command.split(/\s+/, 1)[0].toLowerCase().replace(/\.exe$/, '');
    return COMMAND_WORDS.has(first) ? command : null;
}

/** How many lines of output go to GAIA; the end of a long run is where the result is. */
export const RESULT_MAX_LINES = 200;

export interface CommandResult {
    /** The prompt line as the terminal showed it, command included. */
    promptLine: string;
    /** What the command printed. */
    output: string[];
    /** Null when the shell doesn't report one. */
    exitCode: number | null;
    shellName: string;
}

/** The command without the shell's prompt in front, for a label. */
export function commandFromPromptLine(line: string): string {
    const match = /^.*?[>$%#]\s+(.*)$/.exec(line);
    return (match ? match[1] : line).trim();
}

/** The text GAIA reads: what was run, how it ended, and the end of what it printed. */
export function resultText({ promptLine, output, exitCode, shellName }: CommandResult): string {
    const kept = output.slice(-RESULT_MAX_LINES);
    const dropped = output.length - kept.length;
    const lines = [
        // english: GAIA reads this text, the user doesn't
        `I ran this myself in GAIA's terminal (${shellName}):`,
        '',
        promptLine,
        '',
        // english: GAIA reads this text, the user doesn't
        exitCode === null ? 'Exit code: not reported by this shell' : `Exit code: ${exitCode}`,
        '',
        // english: GAIA reads this text, the user doesn't
        dropped > 0 ? `Output (last ${kept.length} of ${output.length} lines):` : 'Output:',
        ...(kept.length > 0 ? kept : ['(nothing printed)']),
    ];
    return `${lines.join('\n')}\n`;
}

/** A text file for the composer's attachments. */
export function resultFile(result: CommandResult, now = new Date()): File {
    const stamp = now.toISOString().slice(0, 19).replace(/[T:]/g, '-');
    return new File([resultText(result)], `terminal-${stamp}.txt`, { type: 'text/plain', lastModified: now.getTime() });
}
