// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState, type ReactNode } from 'react';
import { AccessibilityInfo, Keyboard, useWindowDimensions, View } from 'react-native';
import { useKeyboardState } from 'react-native-keyboard-controller';
import Animated, { FadeInDown, FadeOut, FadeOutDown, useReducedMotion } from 'react-native-reanimated';

import { isolate, pluralKey, type MessageKey, type Say } from '@webui/i18n/registry';
import type { GaiaNotification } from '@webui/types/agent';
import {
    alwaysScopeWith,
    chatOnlyScope,
    exactCommandRef,
    COMMAND_SUMMARY_TOOLS,
    EXACT_SUMMARY_TOOLS,
    formatCountdown,
    offeredScope,
    outsideFolderPath,
    PATH_ACCESS_TOOL,
    permissionPromptText,
    PROJECT_TRUST_TOOL,
    PROMPT_CODE_PREVIEW_LINES,
    shortScope,
    splitCommandSummary,
    summarize,
} from '@webui/utils/permissionPrompts.core';
import { calendarFacts, CALENDAR_WRITE_TOOLS, visibleCommand, visibleStrict, visibleText } from '@webui/utils/calendarApproval.core';
import { CHANGE_PREVIEW_LINES, fileChange, fileText, fileUnseen } from '@webui/utils/permissionChange.core';

import { askedFiles, askedFilesText, askedFilesUnseen, askedPaths, FILES_SHOWN, type AskedFile, type AskedFiles } from '@webui/utils/permissionFiles.core';

import { useT } from '@/i18n/useT';
import { Button, Disclosure, HScroll, Icon, Notice, Pressable, Row, ScrollBox, Stack, Surface, Text } from '@/ui';
import { ShieldQuestion } from '@/ui/icons';

import { commandFacts, type CommandFacts } from './commandFacts';
import { useDeadline } from './useCountdown';

export type PermissionChoice = 'once' | 'always' | 'always_changes' | 'deny';

export interface PermissionPromptProps {
    prompt: GaiaNotification;
    /** Earlier allows of this same call; above zero, Always becomes the suggested answer. */
    repeats?: number;
    busy?: boolean;
    error?: string | null;
    fullAccessPending?: boolean;
    onWindows?: boolean;
    onAnswer(choice: PermissionChoice): void;
    onExpired?(): void;
}

/** What an added skill's card asks, by what its command does; one its review doesn't list is said to be that. */
const SKILL_HEADING: Record<'read' | 'change' | 'irreversible' | 'unlisted', MessageKey> = {
    read: 'skill.ask.read',
    change: 'skill.ask.change',
    irreversible: 'skill.ask.irreversible',
    unlisted: 'skill.ask.unlisted',
};

// Width where the buttons may sit side by side.
const SIDE_BY_SIDE_MIN_WIDTH = 600;

// The body scrolls inside this share of the window, so Allow, Deny and the composer stay on screen.
const BODY_HEIGHT_SHARE = 0.35;
const MIN_BODY_HEIGHT = 96;

const mark = (text: string): string => isolate(text, 'ltr');

type CodeTone = 'primary' | 'secondary' | 'success' | 'danger';

/** Code, a path or a diff: left to right and left-aligned in any UI language; a long line scrolls sideways inside the box. */
function CodeBox({ lines, testID }: { lines: { text: string; tone?: CodeTone }[]; testID?: string }) {
    return (
        <Surface tone="recessed" radius="sm" padding="sm" border>
            <HScroll dir="ltr" hint testID={testID}>
                <View style={{ minWidth: '100%', direction: 'ltr' }}>
                    {lines.map((line, i) => (
                        <Text key={i} role="caption" mono dir="ltr" selectable tone={line.tone}>
                            {line.text}
                        </Text>
                    ))}
                </View>
            </HScroll>
        </Surface>
    );
}

/** Code or JSON, collapsed past the web's line count. */
function Collapsible({ text, limit = PROMPT_CODE_PREVIEW_LINES }: { text: string; limit?: number }) {
    const t = useT();
    const [expanded, setExpanded] = useState(false);
    const lines = text.replace(/^\n+|\n+$/g, '').split('\n');
    const long = lines.length > limit;
    const shown = long && !expanded ? lines.slice(0, limit) : lines;
    return (
        <Stack gap="xs">
            <CodeBox lines={shown.map((text) => ({ text }))} />
            {long ? (
                <Pressable
                    onPress={() => setExpanded((v) => !v)}
                    accessibilityState={{ expanded }}
                    accessibilityLabel={expanded ? t('prompt.showLess') : t('prompt.showAllLines', { n: lines.length })}
                >
                    <Text role="label" tone="accent" weight="medium">
                        {expanded ? t('prompt.showLess') : t('prompt.showAllLines', { n: lines.length })}
                    </Text>
                </Pressable>
            ) : null}
        </Stack>
    );
}

/** The lines an edit changes, or the text a write saves, as they will land. */
function ChangePreview({ args }: { args: Record<string, unknown> }) {
    const t = useT();
    const [expanded, setExpanded] = useState(false);
    const change = fileChange(args);
    if (!change) return null;
    const hidden = change.kind === 'edit' ? fileUnseen(args.old_content) || fileUnseen(args.new_content) : fileUnseen(change.text);
    const long = change.kind === 'edit' && change.lines.length > CHANGE_PREVIEW_LINES;
    const lines = change.kind === 'edit' ? (long && !expanded ? change.lines.slice(0, CHANGE_PREVIEW_LINES) : change.lines) : [];
    const more = t('prompt.showAllLines', { n: change.kind === 'edit' ? change.lines.length : 0 });
    return (
        <Stack gap="xs" testID="perm-change">
            <Text role="label" weight="medium">
                {t(change.kind === 'edit' ? 'prompt.willChange' : change.kind === 'append' ? 'prompt.willAppend' : 'prompt.willWrite')}
            </Text>
            {change.kind === 'edit' ? (
                <Stack gap="xs">
                    <CodeBox
                        testID="perm-change-scroll"
                        lines={lines.map((line) => ({
                            text: fileText(line, true),
                            tone: line.startsWith('+') ? 'success' : line.startsWith('-') ? 'danger' : 'secondary',
                        }))}
                    />
                    {long ? (
                        <Button variant="secondary" size="sm" label={expanded ? t('prompt.showLess') : more} onPress={() => setExpanded((v) => !v)} />
                    ) : null}
                </Stack>
            ) : change.text ? (
                <Collapsible text={fileText(change.text, true)} limit={CHANGE_PREVIEW_LINES} />
            ) : (
                <Text role="caption" tone="secondary">
                    {t('prompt.emptyFile')}
                </Text>
            )}
            {hidden ? (
                <Text role="caption" tone="warning" testID="perm-change-unseen">
                    {t('prompt.unseenChars')}
                </Text>
            ) : null}
        </Stack>
    );
}

/** Title, time, account and people of a calendar change, as the web card lists them. */
function CalendarDetails({ tool, args }: { tool: string; args: Record<string, unknown> }) {
    const t = useT();
    const { rows, peopleLabel, people, unseenNote } = calendarFacts(tool, args, t);
    const when = (v: (typeof rows)[number]['value']) =>
        v.kind === 'text' ? v.text : v.when.raw ?? (v.when.allDay ? `${v.when.text} (${t.bare('permission.calendar.allDay')})` : v.when.text);
    return (
        <Stack gap="xs" testID="perm-calendar">
            {rows.map(({ label, value }) => (
                <Stack key={label} gap="xs">
                    <Text role="caption" tone="muted">
                        {label}
                    </Text>
                    <Text role="label" dir="auto">
                        {when(value)}
                    </Text>
                </Stack>
            ))}
            <Text role="caption" tone="muted">
                {peopleLabel}
            </Text>
            {people.map((person) => (
                <Text key={person} role="label" dir="auto">
                    {person}
                </Text>
            ))}
            {unseenNote ? (
                <Text role="caption" tone="warning" testID="perm-calendar-unseen">
                    {unseenNote}
                </Text>
            ) : null}
        </Stack>
    );
}

/** One file of a list, its content behind its name. */
function FileRow({ file }: { file: AskedFile }) {
    const t = useT();
    const [open, setOpen] = useState(false);
    return (
        <Disclosure title={mark(file.name)} open={open} onToggle={() => setOpen((v) => !v)} testID="perm-file">
            {file.append ? (
                <Text role="caption" tone="secondary">
                    {t('prompt.files.added')}
                </Text>
            ) : null}
            {file.content ? (
                <Collapsible text={fileText(file.content, true)} limit={CHANGE_PREVIEW_LINES} />
            ) : (
                <Text role="caption" tone="secondary">
                    {t('prompt.emptyFile')}
                </Text>
            )}
        </Disclosure>
    );
}

/** A list whose first few rows show, with the rest one tap away and counted. */
function FoldedList<T>({ items, row, testID }: { items: T[]; row: (item: T, i: number) => ReactNode; testID: string }) {
    const t = useT();
    const [all, setAll] = useState(false);
    const long = items.length > FILES_SHOWN;
    const label = all ? t('prompt.showLess') : t('prompt.files.showAll', { n: items.length });
    return (
        <Stack gap="xs" testID={testID}>
            {(long && !all ? items.slice(0, FILES_SHOWN) : items).map(row)}
            {long ? <Button variant="secondary" size="sm" label={label} onPress={() => setAll((v) => !v)} testID="perm-files-all" /> : null}
        </Stack>
    );
}

/** Where the files go, what they hold, and exactly what saving them covers. */
function FilesDetails({ asked, args, newIn }: { asked: AskedFiles; args: Record<string, unknown>; newIn?: string }) {
    const t = useT();
    const many = asked.files.length > 1;
    return (
        <Stack gap="sm" testID="perm-files">
            <Text role="caption" tone="secondary">
                {t(asked.outside ? 'prompt.files.inOutside' : 'prompt.files.in', { folder: mark(asked.folder) })}
            </Text>
            {asked.exists ? (
                <Text role="caption" tone="warning" testID="perm-files-exists">
                    {t(asked.files[0].append ? 'prompt.files.existsAdd' : 'prompt.files.exists')}
                </Text>
            ) : null}
            {many ? <FoldedList items={asked.files} row={(file, i) => <FileRow key={i} file={file} />} testID="perm-file-list" /> : <ChangePreview args={args} />}
            {many && askedFilesUnseen(asked) ? (
                <Text role="caption" tone="warning" testID="perm-change-unseen">
                    {t('prompt.unseenChars')}
                </Text>
            ) : null}
            <Text role="caption" tone="secondary" testID="perm-files-covers">
                {t.plural('prompt.files.covers', asked.files.length)}
                {asked.outside && !asked.exists ? ` ${t('prompt.files.readBack')}` : ''}
                {newIn ? ` ${t('prompt.files.folderCovers', { folder: mark(newIn) })}` : ''}
            </Text>
        </Stack>
    );
}

/** The call in plain words, and the switch that shows the command behind them. */
function InWords({ words, canFold, open, onToggle }: { words: NonNullable<GaiaNotification['inWords']>; canFold: boolean; open: boolean; onToggle(): void }) {
    const t = useT();
    const text = visibleText(words.text, false);
    return (
        <Stack gap="xs">
            <Text role="label" dir="auto" testID="perm-in-words">
                {words.by === 'model' ? `${t('prompt.inWords.model')} \u2068${text}\u2069` : text}
            </Text>
            {canFold ? <Disclosure title={t('prompt.inWords.show')} open={open} onToggle={onToggle} headerTestID="perm-show-command" /> : null}
        </Stack>
    );
}

/** What the command really runs, where its own text hides it. */
function CommandReadings({ facts, folded }: { facts: CommandFacts; folded: boolean }) {
    const t = useT();
    return (
        <>
            {facts.decoded ? (
                <Stack gap="xs" testID="perm-decoded">
                    <Text role="caption">{t('prompt.decodedCommand')}</Text>
                    <Collapsible text={visibleCommand(facts.decoded)} />
                </Stack>
            ) : null}
            {facts.reading && !folded ? (
                <Stack gap="xs" testID="perm-cmd-reading">
                    <Text role="caption">{t('prompt.cmdReading')}</Text>
                    <Collapsible text={visibleCommand(facts.reading)} />
                </Stack>
            ) : null}
            {facts.hidden ? (
                <Text role="caption" tone="warning" testID="perm-hidden-note">
                    {t('prompt.hiddenChars')}
                </Text>
            ) : null}
        </>
    );
}

/** What the call does, in the order the web card shows it. */
function CallDetails({ prompt, facts, folded }: { prompt: GaiaNotification; facts: CommandFacts; folded: boolean }) {
    const t = useT();
    const tool = prompt.tool ?? '';
    const args = prompt.toolArgs ?? {};
    const asked = askedFiles(prompt);
    const paths = askedPaths(args);
    const chatOnly = chatOnlyScope(offeredScope(prompt));
    const detail = asked ? '' : summarize(prompt).text;
    const riskNote = typeof args._risk_note === 'string' && !asked ? args._risk_note : '';
    const outsidePath = outsideFolderPath(riskNote);
    const folder = riskNote && typeof args.working_directory === 'string' ? args.working_directory : '';
    const code = typeof args.code === 'string' && args.code.trim() ? args.code : '';
    const exactText =
        typeof args._exact_text === 'string'
            ? args._exact_text
            : EXACT_SUMMARY_TOOLS.has(tool)
              ? (prompt.summary ?? '')
              : '';
    const hasArgs = Object.keys(args).length > 0;
    const calendar = CALENDAR_WRITE_TOOLS.has(tool);
    const [showArgs, setShowArgs] = useState(false);
    const relayed = !hasArgs && COMMAND_SUMMARY_TOOLS.has(tool) ? splitCommandSummary(prompt.summary ?? '') : null;
    // The question already names the path of a folder or trust prompt.
    const own = tool === PATH_ACCESS_TOOL || tool === PROJECT_TRUST_TOOL;
    const shownDetail = own || folded ? '' : facts.command && detail === facts.command ? visibleCommand(detail) : visibleText(detail, true);
    const inFolder = (path: string) => (
        <Text role="caption" tone="secondary">
            {t.bare('prompt.in')} <Text mono>{mark(visibleStrict(path))}</Text>
        </Text>
    );

    return (
        <Stack gap="sm">
            {shownDetail && riskNote ? <Collapsible text={shownDetail} /> : null}
            {shownDetail && !riskNote ? (
                <View style={{ direction: 'ltr' }}>
                    <Text role="label" tone="secondary" mono dir="ltr">
                        {shownDetail}
                    </Text>
                </View>
            ) : null}
            {folder ? inFolder(folder) : null}
            {riskNote ? (
                <Text role="caption" tone="warning" accessibilityRole="text">
                    {outsidePath ? t('prompt.outsideFolders', { path: mark(outsidePath) }) : riskNote}
                </Text>
            ) : null}
            {code ? <Collapsible text={visibleText(code, true)} /> : null}
            {exactText ? <Collapsible text={exactText} /> : null}
            {relayed && !folded ? <Collapsible text={visibleCommand(relayed.command)} /> : null}
            <CommandReadings facts={facts} folded={folded} />
            {relayed?.folder && !folded ? inFolder(relayed.folder) : null}
            {relayed?.extras ? (
                <Text role="caption" tone="secondary">
                    {visibleText(relayed.extras, false)}
                </Text>
            ) : null}
            {relayed?.note ? (
                <Text role="caption" tone="warning">
                    {relayed.note}
                </Text>
            ) : null}
            {calendar && hasArgs ? <CalendarDetails tool={tool} args={args} /> : null}
            {calendar && !hasArgs && prompt.summary ? <Collapsible text={prompt.summary} /> : null}
            {!detail && !asked && !paths.length && !code && !exactText && !relayed && !calendar && prompt.summary ? (
                <Text role="caption" tone="secondary">
                    {prompt.summary}
                </Text>
            ) : null}
            {paths.length ? (
                <FoldedList
                    items={paths}
                    row={(path) => (
                        <Text key={path} role="caption" mono dir="ltr">
                            {path}
                        </Text>
                    )}
                    testID="perm-paths"
                />
            ) : null}
            {chatOnly?.kind === 'reading' ? (
                <Text role="caption" tone="secondary" testID="perm-files-covers">
                    {t('prompt.files.readingCovers', { folder: mark(shortScope(` ${chatOnly.folder}`).trim()) })}
                </Text>
            ) : null}
            {asked ? (
                <FilesDetails asked={asked} args={args} newIn={chatOnly ? shortScope(` ${chatOnly.folder}`).trim() : undefined} />
            ) : (
                <ChangePreview args={args} />
            )}
            {hasArgs && !exactText && !folded ? (
                <Disclosure
                    title={t(fileChange(args) || asked ? 'prompt.technicalDetails' : 'prompt.details')}
                    open={showArgs}
                    onToggle={() => setShowArgs((v) => !v)}
                    testID="perm-details"
                >
                    <Collapsible text={JSON.stringify(args, null, 2)} />
                </Disclosure>
            ) : null}
        </Stack>
    );
}

/**
 * GAIA's permission question, inline above the composer. It is not dismissible and the
 * back gesture never answers it: only a button here does, and `busy` disables all of them.
 * The caller keys it by `prompt.id`, because the deadline is fixed when it mounts.
 */
export function PermissionPrompt({
    prompt,
    repeats = 0,
    busy = false,
    error = null,
    fullAccessPending = false,
    onWindows = true,
    onAnswer,
    onExpired,
}: PermissionPromptProps) {
    const t = useT();
    const { width, height } = useWindowDimensions();
    // While the person types a queued message, only the question and its answers fit above the keyboard.
    const typing = useKeyboardState((k) => k.isVisible);
    const reduced = useReducedMotion();
    const { left, expired } = useDeadline(prompt, onExpired);

    useEffect(() => {
        Keyboard.dismiss();
    }, [prompt.id]);

    const skill = prompt.skill;
    const general = permissionPromptText(prompt, t, (s) => mark(visibleStrict(s)));
    const heading = skill ? t(SKILL_HEADING[(skill.label && skill.kind) || 'unlisted'], { name: skill.name }) : general.heading;
    const question = skill ? '' : general.question;
    const words = prompt.inWords;
    const facts = commandFacts(prompt, onWindows);
    const [showCommand, setShowCommand] = useState(false);
    const folded = facts.canFold && !showCommand;
    useEffect(() => {
        AccessibilityInfo.announceForAccessibility(heading);
    }, [heading]);

    const scope = offeredScope(prompt);
    const chatOnly = chatOnlyScope(scope);
    const asked = askedFiles(prompt);
    const changes = prompt.changesScope ? { ...prompt, alwaysScope: prompt.changesScope } : null;
    const [showMore, setShowMore] = useState(false);
    // Isolate the file or folder name so an LTR name can't reorder the Arabic around it.
    const scopeOf = (n: GaiaNotification) => (say: Say) => (exactCommandRef(n) ? say('prompt.always.exactCommand') : null) ?? alwaysScopeWith(n, say, (name) => `\u2068${shortScope(` ${name}`).trim()}\u2069`) ?? n.alwaysLabel ?? n.alwaysScope ?? '';
    const scopeIn = scopeOf(prompt);
    const suggestAlways = !!scope && repeats > 0;
    const allowLabel = asked ? askedFilesText(asked, t, mark).save : t(
        prompt.tool === PROJECT_TRUST_TOOL ? 'prompt.trust.allow' : prompt.tool === PATH_ACCESS_TOOL ? 'prompt.allowForChat' : 'prompt.allowOnce',
    );
    const wide = width >= SIDE_BY_SIDE_MIN_WIDTH;
    const bodyMax = Math.max(MIN_BODY_HEIGHT, Math.round(height * BODY_HEIGHT_SHARE));

    const buttons = (
        <>
            <Button
                label={allowLabel}
                variant={suggestAlways ? 'secondary' : 'primary'}
                full={!wide}
                wrap
                disabled={busy}
                onPress={() => onAnswer('once')}
                testID="perm-allow"
            />
            {scope ? (
                <Button
                    label={skill
                        ? t(skill.kind === 'irreversible' ? 'skill.ask.alwaysIrreversible' : 'skill.ask.always')
                        : chatOnly
                        ? t(chatOnly.kind === 'new' ? 'prompt.files.allowFolder' : 'prompt.files.allowReading', { folder: mark(shortScope(` ${chatOnly.folder}`).trim()) })
                        : t.compose((say) => say('prompt.alwaysAllow', { scope: shortScope(scopeIn(say)) }))}
                    variant={suggestAlways ? 'primary' : 'secondary'}
                    full={!wide}
                    wrap
                    disabled={busy}
                    onPress={() => onAnswer('always')}
                    testID="perm-always"
                />
            ) : null}
            <Button label={t('prompt.deny')} variant="secondary" full={!wide} wrap disabled={busy} onPress={() => onAnswer('deny')} testID="perm-deny" />
        </>
    );

    // No entering under reduced motion: its single frame can be dropped on Android (Reanimated 4.7.1), leaving the view at opacity 0.
    return (
        <Animated.View entering={reduced ? undefined : FadeInDown} exiting={reduced ? FadeOut : FadeOutDown}>
            <Surface tone="card" radius="lg" padding="lg" border="accent" role="alertdialog" accessibilityLabel={heading} testID="perm-card">
                <Stack gap="md">
                    <Row gap="sm" align="start">
                        <Icon icon={ShieldQuestion} size="md" tone="accent" />
                        <Stack flex={1} gap="xs">
                            <Text role="ui" weight="semibold" accessibilityRole="header">
                                {heading}
                            </Text>
                            {question ? (
                                <Text role="label" tone="secondary">
                                    {question}
                                </Text>
                            ) : null}
                            {/* The details are hidden now, and the heading names only the skill. */}
                            {typing && skill && (words || facts.command) ? (
                                <Text role="label" mono={!words} dir="auto" testID="perm-skill-action">
                                    {words ? visibleText(words.text, false) : visibleCommand(facts.command)}
                                </Text>
                            ) : null}
                        </Stack>
                    </Row>
                    {typing ? null : (
                        <ScrollBox maxHeight={bodyMax} testID="perm-details-scroll">
                            <Stack gap="md">
                                {words ? <InWords words={words} canFold={facts.canFold} open={showCommand} onToggle={() => setShowCommand((v) => !v)} /> : null}
                                <CallDetails prompt={prompt} facts={facts} folded={folded} />
                                {fullAccessPending ? <Notice tone="info" message={t('perm.fullPendingNote')} testID="perm-full-pending" /> : null}
                                {suggestAlways && !skill && !chatOnly && !expired ? (
                                    <Text role="caption" tone="secondary">
                                        {t.compose(
                                            (say) =>
                                                `${say(pluralKey('prompt.repeated', repeats), { n: repeats })} ${say('prompt.alwaysHint', { scope: scopeIn(say) })}`,
                                        )}
                                    </Text>
                                ) : null}
                            </Stack>
                        </ScrollBox>
                    )}
                    {expired ? (
                        <Text role="label" tone="secondary" testID="perm-expired">
                            {t('prompt.expired')}
                        </Text>
                    ) : (
                        <Stack gap="sm">
                            {wide ? (
                                <Row gap="sm" wrap>
                                    {buttons}
                                </Row>
                            ) : (
                                <Stack gap="sm">{buttons}</Stack>
                            )}
                            {changes && !typing ? (
                                <Disclosure title={t('prompt.files.more')} open={showMore} onToggle={() => setShowMore((v) => !v)} testID="perm-more">
                                    <Button
                                        label={skill ? t('skill.ask.alwaysAll', { name: skill.name }) : t.compose((say) => say('prompt.alwaysAllow', { scope: shortScope(scopeOf(changes)(say)) }))}
                                        variant="secondary"
                                        full
                                        wrap
                                        disabled={busy}
                                        onPress={() => onAnswer('always_changes')}
                                        testID="perm-always-changes"
                                    />
                                </Disclosure>
                            ) : null}
                            {left !== null && !typing ? (
                                <Text role="caption" tone="muted" testID="perm-timer">
                                    {isolate(formatCountdown(left), 'ltr')} {'·'} {t('prompt.timer')}
                                </Text>
                            ) : null}
                        </Stack>
                    )}
                    {error ? <Notice tone="danger" message={error} /> : null}
                </Stack>
            </Surface>
        </Animated.View>
    );
}
