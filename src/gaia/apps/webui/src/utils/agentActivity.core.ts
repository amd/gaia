// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The agent activity timeline's pure logic, shared by the Agent UI and the phone app. */

import { isMessageKey, ref, type MessageKey, type MessageRef } from '../i18n/registry';
import { tEn, type Translate } from '../i18n/translator';
import type { AgentStep, Message, StageStatus } from '../types';
import { markStrayDirection, visibleName } from './calendarApproval.core';
import { TOOL_ACTION_ALIASES, localizeNarration } from './liveStatus';

export const SKILL_USE_TOOLS = new Set(['load_skill', 'use_skill']);

// Silent memory reads stay in the background unless they fail; memory writes always show.
const BACKGROUND_TOOLS = new Set(['recall']);

export function isBackgroundStep(step: AgentStep): boolean {
    return step.type === 'tool' && step.success !== false && BACKGROUND_TOOLS.has(step.tool ?? '');
}

export const say = (t: Translate, m: MessageRef) => t(m.ref, m.params);

/** Which connector an MCP call went to, as the server names it. */
type McpIdentity = Pick<AgentStep, 'mcpServerLabel' | 'mcpTool' | 'detail' | 'reusedWindow' | 'desktopObservation'>;

function desktopArgs(detail = ''): Record<string, unknown> {
    if (!detail.trimStart().startsWith('{'))
        return Object.fromEntries(argRows(detail).map(({ key, value }) => [key, value]));
    try {
        const args = JSON.parse(detail);
        if (args && typeof args === 'object' && !Array.isArray(args)) return args;
    } catch { /* A partial streaming call has no reliable target yet. */ }
    return {};
}

/** Only operation names become UI labels. App content, text to type and opaque IDs stay out of them. */
export function desktopOperation(detail = ''): string {
    return operationKey(desktopArgs(detail));
}

const WINDOW_PREFIX = /^window ([^|]+)\|\s*/i;

function windowQuery(query: unknown): string {
    return typeof query === 'string' ? query.trim().replace(WINDOW_PREFIX, '') : '';
}

function primaryScreen(args: Record<string, unknown>): boolean {
    return typeof args.app === 'string' && args.app.toLowerCase() === 'primary display';
}

function visualLookup(args: Record<string, unknown>): boolean {
    return args.operation === 'controls' && (primaryScreen(args)
        || /^visual (?:label|icon|menu|overview|question)(?:\s|$)/i.test(windowQuery(args.query)));
}

function slideField(detail = ''): 'body' | 'title' | undefined {
    const args = desktopArgs(detail);
    if (args.operation !== 'type' || knownApp(args.app) !== 'LibreOffice Impress') return;
    // Qwen can echo the lookup query. gaiacpp resolves the reference from
    // this turn, while the activity stream retains the original arguments.
    if (args.control === undefined) {
        if (args.query === 'slide title') return 'title';
        if (args.query === 'slide body') return 'body';
    }
    if (typeof args.control !== 'string') return;
    const label = /^Click to add (Title|Text) \[[0-9a-f]{12}\]$/i.exec(args.control);
    if (label) return label[1].toLowerCase() === 'title' ? 'title' : 'body';
}

function slideInsertion(detail = ''): boolean {
    const args = desktopArgs(detail);
    return args.operation === 'press' && knownApp(args.app) === 'LibreOffice Impress'
        && typeof args.control === 'string' && /^New Slide(?: Ctrl\+M)? \[[0-9a-f]{12}\]$/i.test(args.control);
}

function templateDismissal(detail = ''): boolean {
    const args = desktopArgs(detail);
    return args.operation === 'dismiss' && knownApp(args.app) === 'LibreOffice Impress'
        && typeof args.control === 'string' && /^Select a Template \[[0-9a-f]{12}\]$/.test(args.control);
}

export function desktopVisualRead(detail = ''): boolean {
    const args = desktopArgs(detail);
    // Local models can pass the literal dialog question instead of the visual query tag.
    return visualLookup(args) || (args.operation === 'controls'
        && /^(?:please )?(?:what|which) (?:dialog(?: box)?|popup) is (?:open|visible) in /i.test(windowQuery(args.query)));
}

function operationKey(args: Record<string, unknown>): string {
    const op = args.operation;
    if (op === 'launch') return '_open';
    return typeof op === 'string' && ['find', 'open', 'refresh', 'controls', 'press', 'select', 'click', 'type', 'drag', 'scroll', 'reorder', 'dismiss', 'calculate', 'expand', 'collapse'].includes(op)
        ? '_' + op : '';
}

/** Keep successful desktop setup in the trace without interrupting its headline. */
export function desktopSetup(row: ActivityRow): boolean {
    if (row.type !== 'tool' || !row.success || row.active || row.skipped || row.declined ||
        row.refused || row.timedOut || row.autoDeclined) return false;
    if (row.tool === 'search_tools') return true;
    if (!SKILL_USE_TOOLS.has(row.tool ?? '')) return false;
    const detail = row.detail?.trim() ?? '';
    if (detail.startsWith('{')) {
        try { return JSON.parse(detail).name === 'computer-use'; } catch { return false; }
    }
    return detail === 'computer-use' || detail === 'name: computer-use' || skillName(row) === 'computer-use';
}

// The relay saves these summaries in both live and reopened turns. Only
// translate known receipts from our connector, never arbitrary tool output.
export function desktopConnectorFailure(step: AgentStep | undefined, t: Translate): string | undefined {
    if (!step || step.type !== 'tool' || step.success !== false || step.active || step.skipped ||
        step.declined || step.refused || step.timedOut || step.autoDeclined) return;
    switch (step.tool) {
        case 'pc_app':
            if ([
                'No unique visible window matches that title. Check the title or bring the document into view.',
                'No unique exact app match. Use find and ask which app to open.',
                'More than one window matches. Choose a single window.',
                'Choose one visible desktop app for the window overview.',
            ].includes(step.result?.replace(/^error: /, '') ?? ''))
                return t('activity.windowUnclear');
            if (step.result?.replace(/^error: /, '') === 'More than one visible area can scroll in that window.'
                || step.result?.replace(/^error: /, '') === 'Cannot identify a separate scroll area on that side.')
                return t('activity.paneUnclear');
            if (step.result?.replace(/^error: /, '') === 'No unique visible menu matches that label.')
                return t('activity.menuUnclear');
            break;
        case 'mcp_gaia-computer_pc_wait':
            if (step.result === 'Condition not met') return t('activity.desktopCondition');
            break;
        case 'mcp_gaia-computer_pc_set':
        case 'mcp_gaia-computer_pc_act':
        case 'mcp_gaia-computer_pc_restore':
            if (step.result === 'Change not confirmed') return t('activity.desktopUnconfirmed');
            break;
        case 'mcp_gaia-computer_pc_batch': {
            if (step.result === 'Condition not met') return t('activity.desktopCondition');
            if (step.result === 'Steps not confirmed') return t('activity.desktopStepsUnconfirmed');
            const stopped = /^Stopped after (\d+) of (\d+) steps$/.exec(step.result ?? '');
            if (stopped && Number(stopped[1]) < Number(stopped[2])) {
                return t('activity.desktopStopped', { n: Number(stopped[1]) + 1, total: stopped[2] });
            }
        }
    }
}

function notepadMenu(args: Record<string, unknown>) {
    return knownApp(args.app) === 'Notepad' && typeof args.control === 'string'
        ? /^(File|Edit|View) \[[0-9a-f]{12}\]$/.exec(args.control)?.[1] : undefined;
}

function desktopTargetFailure(step: AgentStep, t: Translate): string | undefined {
    if (step.tool !== 'pc_app' || step.success !== false || step.active
        || step.skipped || step.declined || step.refused || step.timedOut || step.autoDeclined) return;
    const text = step.result?.trim().replace(/^error: /, '');
    const op = desktopOperation(step.detail);
    if (text === "I couldn't verify an active dialog in this window.") {
        const app = desktopAppName(step.detail ?? '');
        if (app) return t('activity.desktopDialogUnconfirmed', { app });
    }
    if (text === 'Argument validation failed: Use the requested window and image query once.') {
        const app = desktopAppName(step.detail ?? '');
        if (app) return t('activity.desktopScreenFailed', { text: app });
    }
    if (op === '_click' && !desktopUnconfirmed(step)) {
        if (text === 'No unique enabled tab.' || text === 'Exact screenshot label not found.')
            return t('activity.desktopTargetMissing');
        if (text === 'GAIA covers the target. Did not click.'
            || text === 'The menu is covered or moved.'
            || text?.startsWith('Something covers that control, so a click would land elsewhere.')
            || text?.startsWith('Did not click: another window is in front of the control or has taken the focus.'))
            return t('activity.desktopClickCovered');
        if (text?.endsWith('The visual label changed or moved. Find it again.'))
            return t('activity.desktopClickMoved');
        const menu = notepadMenu(desktopArgs(step.detail));
        if (menu) return t('activity.notepadMenuFailed', { menu });
    }
    if (op !== '_reorder') return;
    if (text === 'A tab is covered or the pointer would hit another control.') return t('activity.desktopTabCovered');
    if (text === 'Choose two tabs in the same window.') return t('activity.desktopTabsSeparate');
}

function desktopUnconfirmed(step: AgentStep): boolean {
    return step.tool === 'pc_app' && !step.active && !step.skipped &&
        !step.declined && !step.refused && !step.timedOut && !step.autoDeclined &&
        (step.desktopObservation === 'unconfirmed' || step.success === false &&
            /^(?:error: )?Desktop change not confirmed\. Check the app before continuing\.$/.test(step.result?.trim() ?? ''));
}

export function desktopPaused(step: AgentStep): boolean {
    return step.tool === 'pc_app' && step.success === false && !step.active &&
        /^(?:error: )?(?:Cannot verify the paused Calculator state\. No buttons clicked\.|The user is active\. Pause until they ask to resume\.|User input interrupted the action\.|The user resumed control\.)/.test(step.result?.trim() ?? '');
}

// Match gaiacpp's pause receipt as well as the last tool event. Quoted
// text, an earlier interruption or a later successful call cannot resume.
export function desktopPauseReply(message: Message): boolean {
    if (message.role !== 'assistant' || message.failed || message.stopState
        || message.content.trim() !== "Paused for your input. Say or type resume when you're ready.") return false;
    const last = message.agentSteps?.slice().reverse().find(step => step.type === 'tool' && !step.skipped);
    return !!last && desktopPaused(last);
}

// Use known app names only. Never echo typed values, window titles or control IDs.
const desktopApps = new Map(Object.entries({
    chrome: 'Chrome', managedchrome: 'Chrome', googlechrome: 'Chrome', msedge: 'Edge',
    time: 'Clock', clock: 'Clock', settings: 'Settings', systemsettings: 'Settings', slack: 'Slack', claude: 'Claude', blender: 'Blender',
    charmap: 'Character Map', charactermap: 'Character Map',
    paint: 'Paint', mspaint: 'Paint', microsoftpaint: 'Paint',
    calculator: 'Calculator', calculatorapp: 'Calculator', notepad: 'Notepad', outlook: 'Outlook',
    excel: 'Excel', powerpoint: 'PowerPoint', teams: 'Teams', microsoftteams: 'Teams',
    microsoftedge: 'Edge', firefox: 'Firefox', claudecode: 'Claude Code',
    spotify: 'Spotify', discord: 'Discord', visualstudiocode: 'Visual Studio Code',
    libreofficeimpress: 'LibreOffice Impress', simpress: 'LibreOffice Impress',
    libreofficecalc: 'LibreOffice Calc', scalc: 'LibreOffice Calc',
    libreofficewriter: 'LibreOffice Writer', swriter: 'LibreOffice Writer',
    libreofficedraw: 'LibreOffice Draw', sdraw: 'LibreOffice Draw',
    libreofficebase: 'LibreOffice Base', sbase: 'LibreOffice Base',
    libreofficemath: 'LibreOffice Math', smath: 'LibreOffice Math',
}));

function knownApp(target: unknown) {
    return typeof target === 'string'
        ? desktopApps.get(target.toLowerCase().replace(/^app:/, '').replace(/ /g, '')) : undefined;
}

function desktopAppName(detail: string) {
    return knownApp(desktopArgs(detail).app);
}

// Never derive a headline from free-form text. Match only a known action on
// an exact Settings control. This works for live JSON and saved argument rows.
function settingsStep({ operation, app, query, control }: Record<string, unknown>) {
    if (operation === 'open' && knownApp(query ?? app) === 'Settings') return 'open';
    if (knownApp(app) !== 'Settings') return;
    const target = operation === 'controls' ? query : control;
    if (typeof target !== 'string') return;
    const name = target.replace(/ \[[0-9a-f]{12}\]$/, '').toLowerCase();
    if (name === 'volume' && (operation === 'type' || operation === 'controls')) return 'volume';
    if (name === 'night light' && (operation === 'toggle' || operation === 'controls')) return 'nightLight';
}

function settingsLabels(target: 'volume' | 'nightLight', changed = true): ToolLabels {
    if (!changed) return target === 'volume'
        ? { label: ref('activity.volumeChecked'), activeLabel: ref('activity.volumeChecking') }
        : { label: ref('activity.nightLightChecked'), activeLabel: ref('activity.nightLightChecking') };
    return target === 'volume'
        ? { label: ref('activity.volumeChanged'), activeLabel: ref('activity.volumeChanging') }
        : { label: ref('activity.nightLightChanged'), activeLabel: ref('activity.nightLightChanging') };
}

// Keep one outcome per known control, in action order. Preserve the ordinary
// breakdown on repeated changes, unrelated lookups or other applications.
// Stop on the first unrelated action, so long app runs stay cheap to render.
function settingsOutcomes(rows: ActivityRow[]): ActivityRow[] | undefined {
    const outcomes = new Map<string, ActivityRow>();
    const changed = new Set<string>();
    let found = false;
    for (const [index, row] of rows.entries()) {
        const args = desktopArgs(row.detail);
        if (index === 0 && args.operation === 'find' && knownApp(args.query) === 'Settings') {
            found = true;
            continue;
        }
        const step = settingsStep(args);
        if (step === 'open' || (args.operation === 'launch' && knownApp(args.app) === 'Settings')) {
            if (index !== (found ? 1 : 0) || (row.count ?? 1) !== 1) return;
            continue;
        }
        if (!step) return;
        if (args.operation === 'controls') {
            if (!outcomes.has(step)) outcomes.set(step, { ...row, count: 1 });
        } else {
            if (changed.has(step) || (row.count ?? 1) !== 1) return;
            changed.add(step);
            outcomes.delete(step);
            outcomes.set(step, row);
        }
    }
    if (outcomes.size) return [...outcomes.values()];
}

// A person taking over is expected. Don't turn an unrelated failure or
// declined action into a pause just because the last row was interrupted.
export function pausedDesktopRun(rows: ActivityRow[]): boolean {
    let paused = false;
    for (const row of rows) {
        if (row.type === 'thinking') continue;
        if (paused || row.type !== 'tool' || row.active || row.skipped || row.declined
            || row.refused || row.timedOut || row.autoDeclined) return false;
        if (desktopSetup(row)) continue;
        if (row.tool !== 'pc_app') return false;
        if (desktopPaused(row)) paused = true;
        else if (row.success !== true) return false;
    }
    return paused;
}

// Keep page content, user text and the opaque control reference out of summaries.
function flightSummary(step: AgentStep, previous?: MessageKey): MessageKey | undefined {
    const args = desktopArgs(step.detail);
    // Native calls can name the app directly. Keep the dock and saved
    // transcript consistent with the query form after gaiacpp normalizes it.
    if (args.operation === 'open' && (args.query ?? args.app) === 'Google Flights')
        return 'activity.flightOpen';
    if (!args.app && args.operation === 'controls' && step.desktopObservation === 'pending')
        return 'activity.flightPending';
    if (args.app !== 'app:managedchrome' && args.app !== 'Managed Chrome') return;
    if (args.operation === 'refresh') return step.active ? 'activity.desktop_refresh.active' : 'activity.desktop_refresh.done';
    if (step.desktopObservation === 'pending') return 'activity.flightPending';
    const result = step.result ?? '';
    const grid = step.desktopObservation === 'grid' || step.desktopObservation === 'prices'
        || /^Result with keys: (?:\w+, )*calendar(?:, |$)/.test(result);
    // A narration can split the grid and Cancel into separate activity groups.
    const search = step.desktopObservation === 'search' || /"flight_search"\s*:/.test(result)
        || /^Result with keys: (?:\w+, )*flight_search(?:, |$)/.test(result);
    if (args.operation === 'controls') {
        if (typeof args.query === 'string' && /^Cheapest(?: tab)?$/i.test(args.query))
            return 'activity.flightCheck';
        // Saved calls often retain only "Found N result(s)". Recognize the
        // same managed-grid lookups in the dock and the restored transcript.
        if (!search && typeof args.query === 'string' && (
            /^(?:Scroll(?: right| left| up| down)?|Cancel|Close)$/i.test(args.query)
            || /^[$€£](?:\d{1,6}|\d{1,3},\d{3})$/.test(args.query)
            || /^(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?:[1-9]|[12]\d|3[01])$/i.test(args.query)
        )) return 'activity.flightGrid';
        // A pending grid returns navigation controls while prices populate.
        // Keep those reads with the grid, including in restored chats.
        if (!search && previous === 'activity.flightGrid' && typeof args.query === 'string'
            && /^(?:calendar|date grid)$/i.test(args.query)) return previous;
        if (grid || /"calendar"\s*:/.test(result) || (typeof args.query === 'string'
            && /^[A-Z][a-z]{2} \d{1,2} to [A-Z][a-z]{2} \d{1,2}$/.test(args.query))) return 'activity.flightGrid';
        if (typeof args.query === 'string'
            && /^(?:(?:Departure|Return) )?(?:(?:next|previous) day )?arrows?$/i.test(args.query))
            return step.active ? 'activity.flightArrows' : 'activity.flightCheck';
        if (args.query === 'Date grid' || args.query === 'flight_search' || search) return 'activity.flightCheck';
    }
    if (args.operation === 'select' && typeof args.control === 'string'
        && /^Cheapest (?:\(loading\)|from [\d,]+ US dollars(?: Learn more about ranking)?) \[[0-9a-f]{12}\]$/.test(args.control))
        return 'activity.flightCheck';
    if (args.operation !== 'click' || typeof args.control !== 'string') return;
    const control = args.control.replace(/ \[[0-9a-f]{12}\]$/, '');
    // Active scrolls can start a new group after narration. They move the
    // calendar viewport without selecting different travel dates.
    if (step.active) {
        if (control === 'Scroll right') return 'activity.flightViewLaterDepartures';
        if (control === 'Scroll left') return 'activity.flightViewEarlierDepartures';
        if (control === 'Scroll down') return 'activity.flightViewLaterReturns';
        if (control === 'Scroll up') return 'activity.flightViewEarlierReturns';
    }
    const arrow = /^(Departure|Return) (previous|next) day arrow$/.exec(control);
    if (arrow) {
        if (!step.active && step.success === true &&
            /^Result with keys: (?:\w+, )*compared_listings(?:, |$)/.test(result))
            return 'activity.flightCompared';
        const earlier = arrow[2] === 'previous';
        if (arrow[1] === 'Departure') return !step.active ? 'activity.flightDepartureChanged'
            : earlier ? 'activity.flightEarlierDeparture' : 'activity.flightLaterDeparture';
        return !step.active ? 'activity.flightReturnChanged'
            : earlier ? 'activity.flightEarlierReturn' : 'activity.flightLaterReturn';
    }
    // gaiacpp resolves bare Cancel only against the live flight grid.
    // A referenced Cancel can belong to a different dialog.
    if (control === 'Cancel' && ((step.active && args.control === 'Cancel') || search
        || previous === 'activity.flightGrid' || previous === 'activity.flightPending' || previous === 'activity.flightPreview'))
        return step.active ? 'activity.flightClosing' : 'activity.flightClosed';
    // Dismissing the baggage popover during a grid lookup is part of the
    // same flight check. A standalone dialog has no such context.
    if (control === 'Close dialog' && (search || previous === 'activity.flightCheck'
        || previous === 'activity.flightClosed'))
        return 'activity.flightCheck';
    if (control === 'Date grid' || (/^Scroll (right|left|up|down)$/.test(control)
        && (grid || previous === 'activity.flightGrid' || previous === 'activity.flightPending'
            || /"(calendar|calendar_status|visible_dates)"\s*:/.test(result)))) return 'activity.flightGrid';
    if (/^[$€£][\d,]+, (?:\w+ price, )?[A-Z][a-z]{2} \d{1,2} to [A-Z][a-z]{2} \d{1,2}$/.test(control))
        return 'activity.flightPreview';
    if (control === 'OK' && (search || previous === 'activity.flightPreview')) return 'activity.flightApply';
}

// The query indicates the kind of work. It may contain a private record
// number or a window title, neither of which belongs in the status line.
function desktopReadLabels(args: Record<string, unknown>): ToolLabels | undefined {
    if (args.operation !== 'controls') return;
    const query = windowQuery(args.query).toLowerCase();
    if (query === 'visible document')
        return { label: ref('activity.checkedPage'), activeLabel: ref('activity.readingPage') };
    if (query === 'tabs')
        return { label: ref('activity.checkedTabs'), activeLabel: ref('activity.checkingTabs') };
    if (/^visible table key .+$/.test(query))
        return { label: ref('activity.checkedTable'), activeLabel: ref('activity.lookingUpRecord') };
    if (query === 'visual table' || /^visible table(?: row [1-9]\d*| keys .+)?$/.test(query))
        return { label: ref('activity.checkedTable'), activeLabel: ref('activity.readingVisibleRows') };
}

export function desktopProgress(rows: ActivityRow[], waiting: boolean, t: Translate = tEn) {
    const calls = rows.filter(r => r.type === 'tool' && r.tool === 'pc_app');
    const last = calls[calls.length - 1];
    if (!last || rows.some(r => r.type !== 'thinking' && r.tool !== 'pc_app' && !desktopSetup(r))) return null;
    const paused = desktopPaused(last);
    const urgent = waiting || paused || last.success === false;
    if (waiting) return { label: t('activity.desktopPermission'), urgent };
    if (urgent) return { label: toolRowText(last, t), urgent };
    const read = desktopReadLabels(desktopArgs(last.detail));
    if (read && (last.active || last.success === true) && !last.skipped && !last.refused && !last.declined &&
        !last.autoDeclined && !last.timedOut && !desktopUnconfirmed(last)) return {
        label: t(last.active ? read.activeLabel.ref : read.label.ref),
        urgent, readingSince: last.active ? last.timestamp : undefined,
    };
    if (last.active && desktopVisualRead(last.detail)) {
        if (primaryScreen(desktopArgs(last.detail)))
            return { label: t('activity.primaryScreen'), urgent, readingSince: last.timestamp };
        const app = desktopAppName(last.detail ?? '');
        return { label: t('activity.desktopScreen') + (app ? ' · ' + app : ''), urgent, readingSince: last.timestamp };
    }
    if (desktopArgs(last.detail).operation === 'compose_slide')
        return { label: last.active ? t('activity.composingSlide') : toolRowText(last, t), urgent };
    const field = slideField(last.detail);
    if (last.active && field) return {
        label: t(field === 'title' ? 'activity.settingSlideTitle' : 'activity.settingSlideBody'), urgent,
    };
    if (last.active && slideInsertion(last.detail)) return { label: t('activity.addingSlide'), urgent };
    if (last.active && templateDismissal(last.detail)) return { label: t('activity.closingTemplatePicker'), urgent };
    const op = desktopOperation(last.detail);
    const route = desktopRoute(last.detail);
    if (route) return { label: last.active ? t('activity.desktopRead', { app: route }) : toolRowText(last, t), urgent };
    const section = desktopSection(last.detail);
    if (section)
        return { label: last.active ? t('activity.checkingSection', { target: sectionTarget(section, t) }) : toolRowText(last, t), urgent };
    if (op === '_click') {
        const app = desktopAppName(last.detail ?? '');
        const args = desktopArgs(last.detail);
        const menu = notepadMenu(args);
        if (menu && last.active) return { label: t('activity.notepadMenuClicking', { menu }), urgent };
        const query = args.query;
        // The icon operation spends most of its time locating the target.
        // Only report a click once the worker supplies a receipt.
        if (typeof query === 'string' && query.startsWith('visual icon ')) {
            if (!last.active) return { label: toolRowText(last, t), urgent };
            const target = desktopPermissionTarget(args);
            return {
                label: target ? t('activity.checkingSection', { target }) : t('activity.desktopScreen'),
                urgent, readingSince: last.timestamp,
            };
        }
        if (typeof query === 'string' && query.startsWith('visual label ')) {
            const active = app ? t('activity.desktopClickingIn', { app }) : t('activity.desktopLabelSearch');
            return { label: last.active ? active : toolRowText(last, t), urgent };
        }
    }
    if (op === '_reorder' && last.success && !last.active && last.desktopObservation === 'transferred')
        return { label: t('activity.desktopTransferred'), urgent };
    if (op === '_find') {
        const query = desktopArgs(last.detail).query;
        if (query === 'desktop layout')
            return { label: t(last.active ? 'activity.desktopLayout' : 'activity.desktopLayoutDone'), urgent };
        const app = knownApp(query);
        return { label: app ? t('activity.desktopLookingFor', { app }) : t('activity.desktopFind'), urgent };
    }
    const prior = calls[calls.length - 2];
    // A grid read establishes what Cancel closes, then Close dialog can
    // dismiss a second popover. Keep that context across both clicks.
    const earlier = calls[calls.length - 3];
    const previous = prior?.success === true
        ? flightSummary(prior, earlier?.success === true ? flightSummary(earlier) : undefined)
        : undefined;
    const context = flightSummary(last, previous);
    if (last.active && context && (context.startsWith('activity.flightView')
        || context === 'activity.flightArrows' || context === 'activity.flightClosing'
        || context === 'activity.flightEarlierDeparture' || context === 'activity.flightLaterDeparture'
        || context === 'activity.flightEarlierReturn' || context === 'activity.flightLaterReturn'))
        return { label: t(context), urgent };
    if (last.active && context === 'activity.flightOpen') return { label: t('activity.flightOpening'), urgent };
    if (last.active && context === 'activity.flightCheck') return { label: t('activity.flightChecking'), urgent };
    if (last.active && context === 'activity.flightGrid') return { label: t('activity.flightReading'), urgent };
    if (last.active && context === 'activity.flightPreview') return { label: t('activity.flightPreviewing'), urgent };
    const flight = !last.active && last.success === true ? context : undefined;
    if (flight === 'activity.flightPending') return { label: t('activity.flightWaiting'), urgent };
    if (flight && last.desktopObservation === 'prices') return { label: t('activity.desktopPrices'), urgent };
    const pricedClick = flight === 'activity.flightGrid' && last.result?.includes('"lowest_first"');
    if (flight && !pricedClick && (op !== '_controls' || flight === 'activity.flightGrid')) return { label: t(flight), urgent };
    if (op !== '_controls' && !pricedClick) {
        const action = toolRowText(last, t);
        // Keep the app visible between a confirmed click and the next read.
        // Control references may include private notification text.
        if (op === '_click' && !last.active && last.success === true && action === t('activity.desktop_click.done')) {
            const app = desktopAppName(last.detail ?? '');
            if (app && app !== 'Chrome') return { label: t('activity.desktopClickedIn', { app }), urgent };
        }
        const known = /(?:^|[" :])(Date grid|Departure|Return|Price graph) \[[0-9a-f]{12}\]/.exec(last.detail ?? '');
        return { label: known ? action + ' · ' + known[1] : action, urgent };
    }

    const observation = settingsStep(desktopArgs(last.detail));
    if (observation === 'volume' || observation === 'nightLight') {
        const label = observation === 'volume' ? 'activity.volumeChecking' : 'activity.nightLightChecking';
        return { label: t(label), urgent };
    }
    const app = desktopAppName(last.detail ?? '');
    const reviewing = !last.active && last.success === true;
    // Show only a strictly formatted date/amount from the latest observation.
    const snapshot = last.result ?? '';
    const firstPrice = /"lowest_first"\s*:\s*\[\s*"([$€£]\d{1,6}), ([A-Z][a-z]{2} \d{1,2}) to ([A-Z][a-z]{2} \d{1,2})"/.exec(snapshot);
    const prices = app === 'Chrome' && /[$€£]\d+[^\n]{0,32}\b[A-Z][a-z]{2} \d{1,2} to [A-Z][a-z]{2} \d{1,2}\b/.test(snapshot);
    if (prices && firstPrice) {
        const [, amount, from, to] = firstPrice;
        return { label: t('activity.desktopPrices') + ' · ' + from + ' – ' + to + ' · ' + amount, urgent };
    }
    const label = prices ? t('activity.desktopPrices')
        : app ? t(reviewing ? 'activity.desktopReview' : 'activity.desktopRead', { app })
        : t('activity.desktopScreen');
    return { label, urgent };
}

export interface ToolLabels {
    /** "Read file"; a message, so each language says it its own way. */
    label: MessageRef;
    /** "Reading file", also the stem of "Reading file failed". */
    activeLabel: MessageRef;
}

const DEFAULT_TOOL_LABELS: ToolLabels = { label: ref('tool.default.done'), activeLabel: ref('tool.default.active') };

const named = (what: string): ToolLabels => ({
    label: ref('tool.named.done', { what }), activeLabel: ref('tool.named.active', { what }),
});

export function getToolLabels(toolName?: string, mcp?: McpIdentity): ToolLabels {
    if (!toolName) return DEFAULT_TOOL_LABELS;
    if (toolName.startsWith('mcp_')) {
        const server = mcp?.mcpServerLabel;
        if (server) return named(mcp?.mcpTool ? `${server}: ${mcp.mcpTool}` : server);
        // Saved turns from before the server named the connector.
        return { label: ref('tool.mcp.done'), activeLabel: ref('tool.mcp.active') };
    }
    // A skill's tool is "skill/tool"; its labels and fallback name the tool alone.
    if (toolName === 'pc_app') {
        const args = desktopArgs(mcp?.detail);
        if (args.operation === 'compose_slide') return {
            label: ref('activity.composedSlide'), activeLabel: ref('activity.composingSlide'),
        };
        const field = slideField(mcp?.detail);
        if (field === 'body') return {
            label: ref('activity.setSlideBody'), activeLabel: ref('activity.settingSlideBody'),
        };
        if (field === 'title') return {
            label: ref('activity.setSlideTitle'), activeLabel: ref('activity.settingSlideTitle'),
        };
        if (slideInsertion(mcp?.detail)) return {
            label: ref('activity.addedSlide'), activeLabel: ref('activity.addingSlide'),
        };
        if (templateDismissal(mcp?.detail)) return {
            label: ref('activity.closedTemplatePicker'), activeLabel: ref('activity.closingTemplatePicker'),
        };
        if (visualLookup(args)) {
            if (primaryScreen(args)) return {
                label: ref('activity.primaryScreenDone'), activeLabel: ref('activity.primaryScreen'),
            };
            const app = knownApp(args.app);
            return {
                label: app ? ref('activity.desktopChecked', { app }) : ref('activity.desktop_controls.done'),
                activeLabel: ref('activity.desktopScreen'),
            };
        }
        const op = operationKey(args);
        const read = desktopReadLabels(args);
        if (read) return read;
        if (op === '_controls') {
            const app = knownApp(args.app);
            // Chrome and Settings have dedicated task summaries.
            if (app && app !== 'Chrome' && app !== 'Settings') return {
                label: ref('activity.desktopChecked', { app }),
                activeLabel: ref('activity.desktopRead', { app }),
            };
        }
        if (op === '_find') {
            if (args.query === 'desktop layout') return {
                label: ref('activity.desktopLayoutDone'), activeLabel: ref('activity.desktopLayout'),
            };
            const app = knownApp(args.query);
            if (app) return {
                label: ref('activity.desktopLookedFor', { app }),
                activeLabel: ref('activity.desktopLookingFor', { app }),
            };
        }
        if (op === '_reorder' && mcp?.desktopObservation === 'transferred') return {
            label: ref('activity.desktopTransferred'),
            activeLabel: ref('activity.desktop_reorder.active'),
        };
        if (op === '_drag' && knownApp(args.app) !== 'Paint') return {
            label: ref('activity.desktopPointerDrag.done'),
            activeLabel: ref('activity.desktopPointerDrag.active'),
        };
        const menuClick = op === '_click'
            && (mcp?.desktopObservation === 'expanded' || mcp?.desktopObservation === 'collapsed');
        if (op === '_click' && !menuClick) {
            const app = knownApp(args.app);
            if (app && app !== 'Chrome' && app !== 'Settings') return {
                label: ref('activity.desktop_click.done'),
                activeLabel: ref('activity.desktopClickingIn', { app }),
            };
        }
        if (op === '_expand' || op === '_collapse' || menuClick) {
            const app = knownApp(args.app);
            const expand = menuClick ? mcp?.desktopObservation === 'expanded' : op === '_expand';
            const confirmed = mcp?.desktopObservation === (expand ? 'expanded' : 'collapsed');
            const menu = notepadMenu(args);
            if (confirmed && menu) return {
                label: ref(expand ? 'activity.notepadMenuOpened' : 'activity.notepadMenuClosed', { menu }),
                activeLabel: ref(expand ? 'activity.desktopExpanding' : 'activity.desktopCollapsing'),
            };
            return {
                label: confirmed && app
                    ? ref(expand ? 'activity.desktopExpandedIn' : 'activity.desktopCollapsedIn', { app })
                    : ref(expand ? 'activity.desktopExpandSent' : 'activity.desktopCollapseSent'),
                activeLabel: ref(expand ? 'activity.desktopExpanding' : 'activity.desktopCollapsing'),
            };
        }
        if (op === '_open' && mcp?.reusedWindow) {
            const app = knownApp(args.query);
            return {
                label: app ? ref('activity.desktopReused', { app }) : ref('activity.desktopExisting'),
                activeLabel: ref('activity.desktop_open.active'),
            };
        }
        const target = settingsStep(args);
        if (target && target !== 'open') return settingsLabels(target, op !== '_controls');
        const key = op ? 'activity.desktop' + op : 'tool.pc_app';
        return { label: ref((key + '.done') as MessageKey), activeLabel: ref((key + '.active') as MessageKey) };
    }
    const bare = bareToolName(toolName);
    if (isMessageKey(`tool.${bare}.done`) && isMessageKey(`tool.${bare}.active`)) {
        return {
            label: ref(`tool.${bare}.done` as MessageKey),
            activeLabel: ref(`tool.${bare}.active` as MessageKey),
        };
    }
    // A tool with no entry still says what it was, not a bare "Used tool".
    const words = bare.replace(/[_-]+/g, ' ').trim();
    return words ? named(words) : DEFAULT_TOOL_LABELS;
}

/** A skill's "skill/tool" id as the tool alone. */
export function bareToolName(toolName: string): string {
    return toolName.slice(toolName.lastIndexOf('/') + 1);
}

/** Native gaiacpp tool names mapped to their flagship locale-key counterparts. */
const NATIVE_TOOL_ALIASES: Record<string, string> = {
    bash_execute: 'run_shell_command',
    file_read: 'read_file',
    file_write: 'write_file',
    file_edit: 'edit_file',
    file_search: 'glob_files',
};

/** Plain-language, localized action phrase for a tool ID (e.g. "run_shell_command" -> "running command"). */
export function toolActionLabel(
    toolName: string,
    sayFn: (key: MessageKey, params?: MessageRef['params']) => string,
): string {
    const trimmed = toolName.trim();
    if (!trimmed) return trimmed;
    const canonical = NATIVE_TOOL_ALIASES[trimmed] ?? trimmed;
    const meta = getToolLabels(canonical);
    const label = sayFn(meta.activeLabel.ref, meta.activeLabel.params);
    return /^[A-Z][a-z]/.test(label) ? label[0].toLowerCase() + label.slice(1) : label;
}

/** Steps GAIA takes itself, not the model: their own label is in the UI's language, unlike a narration. */
const GAIA_WRITTEN_TOOLS = new Set(['index_documents']);

/** Tools that run a command or script; their rows read "Running command: <it>", then "Ran command: <it>". */
const COMMAND_TOOLS = new Set(['run_shell_command', 'run_python', 'execute_python_file', 'wait_for_condition']);

/** The fallback line for a tool row that arrived without a narration (older saved turns). */
function toolFallbackLabel(step: AgentStep, t: Translate): string {
    const meta = getToolLabels(step.tool, step);
    // The done-label ("Wrote file") would claim a failed, denied or stopped call succeeded.
    const unfinished = step.success == null && !step.result;
    return step.active
        ? say(t, meta.activeLabel)
        : step.skipped ? t('tool.notSaved')
        : step.timedOut ? t('tool.timedOut', { label: meta.activeLabel })
        : step.autoDeclined ? t('tool.autoDeclined', { label: meta.activeLabel })
        : step.declined ? t('tool.declined', { label: meta.activeLabel })
        : step.refused ? t('tool.refused', { label: meta.activeLabel })
        : step.success === false ? t('tool.failed', { label: meta.activeLabel })
        : unfinished ? t('tool.unfinished', { label: meta.activeLabel }) : say(t, meta.label);
}

/** The detail of a narration that only spells out the tool's id ("Running calculators/show tip calculator"), or null. */
function nameOnlyNarration(step: AgentStep): { detail?: string } | null {
    if (!step.narration || !step.tool) return null;
    // Mirrors _humanize_tool in event_narration.py for a tool whose name opens with no known verb.
    const guess = `Running ${step.tool.split(/[_\-.\s]+/).filter(Boolean).join(' ').toLowerCase()}`;
    if (step.narration === guess) return {};
    return step.narration.startsWith(`${guess}: `) ? { detail: step.narration.slice(guess.length + 2) } : null;
}

const MEMORY_WRITE_ROWS = new Set(['remember', 'update_memory', 'forget']);

/** PRIVATE_MEMORY_PLACEHOLDER in event_narration.py: the server never sends a sensitive memory's text. */
const PRIVATE_MEMORY_PLACEHOLDER = '[private]';

/** "Saving to memory: <fact>" once the save succeeded: "Saved to memory: <fact>". Null for any other row. */
function finishedMemoryRow(step: AgentStep, bare: string | undefined, t: Translate): string | null {
    if (step.active || step.success !== true || !step.narration || !bare || !MEMORY_WRITE_ROWS.has(bare)) return null;
    const activeKey = `tool.${bare}.active` as MessageKey;
    const doneKey = `tool.${bare}.done` as MessageKey;
    const prefix = `${tEn(activeKey)}: `;
    if (!step.narration.startsWith(prefix)) return null;
    const detail = step.narration.slice(prefix.length);
    if (bare === 'forget' && detail === PRIVATE_MEMORY_PLACEHOLDER) return t('tool.forget.donePrivate');
    return t.bare('live.toolAction', { action: t(doneKey), detail });
}

const PRIVATE_MEMORY_RESULTS: MessageKey[] = ['tool.remember.resultPrivate', 'tool.update_memory.resultPrivate', 'tool.forget.resultPrivate'];

/** What an opened step says came back. GAIA's own fixed sentence for a private memory is shown in the UI's language. */
export function stepResultText(result: string, t: Translate): string {
    const key = PRIVATE_MEMORY_RESULTS.find((k) => tEn(k) === result);
    return key ? t(key) : result;
}

/** Keep a successful search's detail and use the past tense for the action in both apps. */
export function finishedToolNarration(step: AgentStep, t: Translate, bare: string): string | null {
    if (!step.narration || step.modelTitle) return null;
    const active = `tool.${bare}.active` as MessageKey;
    const done = `tool.${bare}.done` as MessageKey;
    const present = tEn(active);
    const alias = TOOL_ACTION_ALIASES.get(active);
    for (const said of alias && alias !== present ? [present, alias] : [present]) {
        if (step.narration === said) return t(done);
        if (step.narration.startsWith(`${said}: `)) {
            const detail = markStrayDirection(step.narration.slice(said.length + 2));
            return t.bare('live.toolAction', { action: t(done), detail: compactDetail(detail) });
        }
    }
    return null;
}

function visualMatchLabel(step: ActivityRow, t: Translate): string | undefined {
    const index = step.windowRegion;
    if (index == null || !Number.isInteger(index) || index < 0 || index >= 9 || (step.count ?? 1) > 1) return;
    const args = desktopArgs(step.detail);
    const app = knownApp(args.app);
    const region = 'activity.desktopRegion' + index;
    // The harness may supply the visual query after the model emitted its arguments.
    // windowRegion is set only for a single verified window image result.
    if (args.operation === 'click' && isMessageKey(region)
        && step.success === true && !step.active && step.desktopObservation !== 'unconfirmed'
        && typeof args.query === 'string') {
        const section = desktopSection(step.detail);
        if (section) return t('activity.clickedSection', { target: sectionTarget(section, t) });
        if (args.query.startsWith('visual label ') || (app && args.query.startsWith('visual icon ')))
            return (app ? t('activity.desktopClickedIn', { app }) : t('activity.desktopLabelClick')) + ' · ' + t(region);
    }
    if (app && args.operation === 'controls' && isMessageKey(region))
        return t('activity.desktopMatched', { app, region: t(region) });
}

function desktopRoute(detail?: string): string | undefined {
    return desktopRouteLabel(desktopArgs(detail));
}

export function desktopRouteLabel(args: Record<string, unknown>): string | undefined {
    if (args.operation === 'settings_search') return 'Windows Settings · Search';
    if (args.operation !== 'navigate' || typeof args.query !== 'string') return;
    const steps = args.query.split(' > ');
    if (steps.length < 2 || steps.length > 4 ||
        !steps.every(step => /^(Slack (Home|Files|Activity|DMs)|Claude (Chats|Code))$/.test(step))) return;
    return steps.map(step => step.replace(' ', ' · ')).join(' → ');
}

// The section names come from the finite app-specific list below.
function sectionTarget(section: { app: string; label: string }, t: Translate): string {
    return section.app === 'Clock' && section.label === 'World clock'
        ? section.label : t('activity.sectionInApp', { ...section });
}

function desktopSection(detail?: string): { app: string; label: string } | undefined {
    return knownSection(desktopArgs(detail));
}

export function desktopPermissionTarget(args: Record<string, unknown>): string | undefined {
    const section = knownSection(args);
    if (args.operation === 'click' && !args.control && typeof args.query === 'string'
        && /^visual icon [a-z0-9 -]{1,48}$/i.test(args.query)) {
        const app = knownApp(args.app);
        if (app === 'Clock' && /^visual icon (?:three[- ]line )?navigation menu$/i.test(args.query))
            return 'Clock · Navigation menu';
        return app;
    }
    return section ? section.app + ' · ' + section.label : desktopRouteLabel(args);
}

function knownSection(args: Record<string, unknown>) {
    if (args.operation !== 'click' || args.control || typeof args.query !== 'string') return;
    const app = knownApp(args.app);
    if ((app === 'Clock' && /^(Navigation menu|World clock|Timer|Alarm|Stopwatch)$/.test(args.query))
        || (app === 'Claude' && /^(Chats|Code)$/.test(args.query))
        || (app === 'Slack' && /^(Home|Files|Activity|DMs)$/i.test(args.query)))
        return { app, label: args.query };
}

/** The one plain line a tool row shows by default, and the live line while it runs. */
export function toolRowText(step: AgentStep, t: Translate = tEn): string {
    const failure = desktopTargetFailure(step, t) ?? desktopConnectorFailure(step, t);
    if (failure) return failure;
    if (desktopUnconfirmed(step)) return desktopOperation(step.detail) === '_click'
        ? t('activity.desktopClickUnconfirmed') : t('activity.desktopUnconfirmed');
    if (desktopPaused(step)) return t('activity.desktopPaused');
    if (step.tool === 'pc_app') {
        if (desktopArgs(step.detail).operation === 'compose_slide' && !step.active && !step.skipped
            && !step.declined && !step.refused && !step.autoDeclined && !step.timedOut)
            return t(step.success ? 'activity.composedSlide' : 'activity.desktopStepsUnconfirmed');
        if (desktopRoute(step.detail) && step.success === false && !step.active &&
            !step.skipped && !step.declined && !step.refused && !step.timedOut && !step.autoDeclined)
            return t('activity.desktopStepsUnconfirmed');
        // A single completed tool row bypasses the grouped summary.
        if (step.success === true && !step.active && !step.skipped && !step.declined
            && !step.refused && !step.timedOut && !step.autoDeclined) {
            const route = desktopRoute(step.detail);
            if (route) return t('activity.desktopChecked', { app: route });
            const section = desktopSection(step.detail);
            if (section && step.desktopObservation === 'clicked_tab')
                return t('activity.clickedSection', { target: sectionTarget(section, t) });
            if (section && step.windowRegion == null && step.desktopObservation !== 'unconfirmed')
                return t('activity.desktopChecked', { app: sectionTarget(section, t) });
            const argsForImage = desktopArgs(step.detail);
            if (operationKey(argsForImage) === '_open' && !step.reusedWindow) {
                const opened = knownApp(argsForImage.query ?? argsForImage.app);
                if (opened) return t('activity.cmdDone.open', { target: opened });
            }
            const imageApp = knownApp(argsForImage.app);
            if (imageApp && argsForImage.operation === 'controls' &&
                /^visual (?:overview$|question(?:\s|$))/i.test(windowQuery(argsForImage.query)))
                return t('activity.desktopChecked', { app: imageApp });
            const match = visualMatchLabel(step, t);
            if (!match && step.windowRegion == null) {
                const args = desktopArgs(step.detail);
                const app = knownApp(args.app);
                if (args.operation === 'click' && app && step.desktopObservation !== 'unconfirmed'
                    && typeof args.query === 'string' && /^visual (label|icon) /.test(args.query))
                    return t('activity.desktopChecked', { app });
            }
            if (match) return match;
            const context = flightSummary(step);
            if (context) return t(context);
        }
        return toolFallbackLabel(step, t);
    }
    // The server only knew the tool's id; GAIA's own label says it in the chosen language.
    const guessed = nameOnlyNarration(step);
    if (guessed) {
        const label = toolFallbackLabel(step, t);
        return guessed.detail ? t.bare('live.toolAction', { action: label, detail: compactDetail(guessed.detail) }) : label;
    }
    // Narration can only humanize the prefixed tool id; the connector's own name says more.
    if (step.mcpServerLabel) return toolFallbackLabel(step, t);
    // GAIA writes this row itself, so it can say it in the UI's language.
    if (step.tool === 'use_skill' && step.detail) return t('activity.usingSkill', { name: visibleName(step.detail) });
    if (GAIA_WRITTEN_TOOLS.has(step.tool ?? '')) return toolFallbackLabel(step, t);
    // A present-tense narration would read as if a call that never ran had run.
    if ((step.declined || step.timedOut || step.refused || step.autoDeclined || step.skipped) && !step.active) return toolFallbackLabel(step, t);
    // A bare present-tense label from tool_start ("Listing automations") switches to past tense once finished.
    const bare = step.tool ? bareToolName(step.tool) : undefined;
    if (!step.active && bare && isMessageKey(`tool.${bare}.done`) && isMessageKey(`tool.${bare}.active`)) {
        const present = tEn(`tool.${bare}.active` as MessageKey);
        if (step.narration === present) return toolFallbackLabel(step, t);
        // A command row names what it ran, and says "Ran" once it has.
        if (COMMAND_TOOLS.has(bare) && step.narration?.startsWith(`${present}: `)) {
            const detail = markStrayDirection(step.narration.slice(present.length + 2));
            return t.bare('live.toolAction', { action: toolFallbackLabel(step, t), detail: compactDetail(detail) });
        }
        if ((bare === 'query_documents' || bare === 'search_indexed_chunks') &&
            (step.success === true || (step.success == null && step.result))) {
            const finished = finishedToolNarration(step, t, bare);
            if (finished) return finished;
        }
    }
    const saved = finishedMemoryRow(step, bare, t);
    if (saved) return saved;
    return step.narration ? localizeNarration(t, compactNarration(markStrayDirection(step.narration)), bare) : toolFallbackLabel(step, t);
}

const COMPACT_DETAIL_CHARS = 48;

/** Lines of an MCP tool's output shown before "Show all". */
export const MCP_OUTPUT_PREVIEW_LINES = 5;

/** Below this many call rows the list is short enough to scan without a filter. */
export const FILTER_MIN_TOOL_ROWS = 6;

export type StepStatusFilter = 'all' | 'success' | 'error';

/** Whether a row survives the steps filter: only tool rows are sifted, by name (or row text) and by outcome. */
export function matchesStepFilter(row: AgentStep, nameFilter: string, statusFilter: StepStatusFilter, t: Translate = tEn): boolean {
    if (row.type !== 'tool' || (!nameFilter && statusFilter === 'all')) return true;
    const needle = nameFilter.toLowerCase();
    if (needle && !row.tool?.toLowerCase().includes(needle) && !toolRowText(row, t).toLowerCase().includes(needle)) return false;
    if (statusFilter === 'success' && row.success !== true) return false;
    if (statusFilter === 'error' && row.success !== false) return false;
    return true;
}

const FETCH_HTTP_STATUS = /(?:^Error fetching page:\s*|\bHTTP\s+)(\d{3})\b/;

/** What a failed page fetch shows on its row; the tool's own error stays in the opened step. */
export function failureText(step: AgentStep, t: Translate): string {
    const result = step.result ?? '';
    if (step.tool === 'search_web') {
        return t('tool.failed', { label: ref('tool.search_web.active') });
    }
    if (step.tool !== 'fetch_page') return result;
    const code = FETCH_HTTP_STATUS.exec(result)?.[1];
    if (code && ['401', '403', '429'].includes(code)) return t('activity.fetchBlocked', { code });
    return t('activity.fetchFailed');
}

/**
 * Shorten the detail of "Reading file: <long path>" to the part that differs
 * between similar rows (a path's tail, a URL's host and page) instead of
 * letting the row cut off at a shared prefix.
 */
export function compactNarration(text: string): string {
    const split = /^([^:\n]{1,40}): (.+)$/.exec(text);
    if (!split) return text;
    const [, base, detail] = split;
    const short = compactDetail(detail);
    return short === detail ? text : `${base}: ${short}`;
}

/** A URL as host and page, and a long path as its last two parts. */
function compactDetail(detail: string): string {
    if (/^https?:\/\//i.test(detail)) {
        const bare = detail.replace(/^https?:\/\/(www\.)?/i, '').replace(/\/$/, '');
        const segments = bare.split('/').filter(Boolean);
        return bare.length > COMPACT_DETAIL_CHARS && segments.length > 2
            ? `${segments[0]}/…/${segments[segments.length - 1]}`
            : bare;
    }
    if (detail.length > COMPACT_DETAIL_CHARS && /[\\/]/.test(detail) && !/\s/.test(detail)) {
        const sep = detail.includes('\\') ? '\\' : '/';
        const segments = detail.split(/[\\/]/).filter(Boolean);
        if (segments.length > 2) return `…${sep}${segments.slice(-2).join(sep)}`;
    }
    return detail;
}

export type PlanItemStatus = 'done' | 'running' | 'failed' | 'stopped' | 'pending';

/** A display row: an agent step, plus how many identical calls it stands for. */
export interface ActivityRow extends AgentStep {
    /** Identical tool calls merged into this row (absent for a single call). */
    count?: number;
    /** Per-plan-step status, parallel to planSteps (plan rows with a known current step). */
    planStatuses?: PlanItemStatus[];
    /** The finished reasoning that led to this call, opened from the call's row. */
    thought?: ActivityRow;
}

/**
 * Fold each finished thought into the call it led to, so the list reads as steps
 * instead of "Thought" between every one. A thought still streaming, or one that
 * led to a note, a plan or the answer, keeps its own row.
 */
export function foldThoughts(rows: ActivityRow[]): ActivityRow[] {
    const out: ActivityRow[] = [];
    let pending: ActivityRow | undefined;
    for (const row of rows) {
        if (row.type === 'thinking' && !row.active && (row.detail || '').trim()) {
            if (pending) out.push(pending);
            pending = row;
            continue;
        }
        if (pending && row.type === 'tool') {
            out.push({ ...row, thought: pending });
            pending = undefined;
            continue;
        }
        if (pending) out.push(pending);
        pending = undefined;
        out.push(row);
    }
    if (pending) out.push(pending);
    return out;
}

/** The agent's own bookkeeping lines while it walks a plan; the checklist already says this. */
const PLAN_BOOKKEEPING_RE = /^(?:Executing step \d+ of the plan\.?|Following the plan to [\s\S]*)$/;

function samePlan(a?: string[], b?: string[]): boolean {
    return !!a && !!b && a.length === b.length && a.every((s, i) => s === b[i]);
}

function sameCall(a: AgentStep, b: AgentStep): boolean {
    return a.tool === b.tool && (a.detail ?? '') === (b.detail ?? '') && a.mcpServer === b.mcpServer;
}

/** Status of each plan step, from the step being executed and the calls made since. */
export function planStatuses(
    stepCount: number,
    current: number | undefined,
    callsSince: AgentStep[],
    isActive: boolean,
): PlanItemStatus[] | undefined {
    if (current == null || current < 0) return undefined;
    const last = callsSince[callsSince.length - 1];
    let currentStatus: PlanItemStatus;
    if (last?.active) currentStatus = 'running';
    else if (last?.success === false) currentStatus = 'failed';
    else if (last && (last.success === true || last.result)) currentStatus = 'done';
    else if (isActive) currentStatus = 'running';
    // A call with no outcome after the turn ended was cut short (Stop, timeout).
    else currentStatus = last ? 'stopped' : 'pending';
    return Array.from({ length: stepCount }, (_, i) =>
        i < current ? 'done' : i === current ? currentStatus : 'pending');
}

/** A call with no outcome once the turn ended was cut short (Stop, timeout). */
export function cutShort(calls: AgentStep[]): boolean {
    const last = calls[calls.length - 1];
    return !!last && !last.active && last.success == null && !last.result;
}

/**
 * The model's stage list as the checklist shows it. Once the turn is over a stage is
 * done if the model ticked it off, work ran under it (`worked`), or it was the one under
 * way when the answer came (the answer closes it); the rest were never started. A list
 * the model posted once and never ticked (`neverTicked`) says nothing about which stages
 * it did, so an answer closes all of them. A failed stage shows failed, and the stage a
 * turn stopped on shows stopped.
 */
export function stageItemStatuses(
    statuses: StageStatus[],
    running: boolean,
    stoppedShort: boolean,
    failedIndices?: boolean[],
    worked?: boolean[],
    neverTicked = false,
): PlanItemStatus[] {
    const activeIndex = stageUnderWay(statuses);
    const anyFailed = !running && Boolean(failedIndices?.some(Boolean));
    return statuses.map((s, i) => {
        if (!running && failedIndices?.[i]) return 'failed';
        if (s === 'completed') return 'done';
        if (running) return s === 'in_progress' ? 'running' : 'pending';
        if (neverTicked && !stoppedShort && !anyFailed) return 'done';
        if (i === activeIndex && !anyFailed) return stoppedShort ? 'stopped' : 'done';
        return worked?.[i] ? 'done' : 'pending';
    });
}

/** The stage a list has under way: the one in progress, else the first not done, else its last. */
export function stageUnderWay(marks: StageStatus[]): number {
    const at = marks.indexOf('in_progress');
    const next = at >= 0 ? at : marks.findIndex((m) => m !== 'completed');
    return next >= 0 ? next : marks.length - 1;
}

/**
 * Fold the raw step stream into display rows: merge runs of thinking/status,
 * keep one row per plan (the agent re-sends it before every step), and merge
 * identical tool calls into one ×N row.
 */
export function consolidateSteps(steps: AgentStep[], isActive: boolean): ActivityRow[] {
    const result: ActivityRow[] = [];
    // Per plan row: raw index of its latest copy, and where the next different plan starts.
    const planSpan = new Map<number, { anchor: number; end: number }>();
    let lastPlan: ActivityRow | undefined;
    let seenPlan = false;

    steps.forEach((step, rawIdx) => {
        if (isBackgroundStep(step)) return;
        const prev = result[result.length - 1];

        if (seenPlan && (step.type === 'thinking' || step.type === 'status')) {
            if (PLAN_BOOKKEEPING_RE.test((step.detail || step.label || '').trim())) return;
        }

        if (step.type === 'plan') {
            seenPlan = true;
            // Only a re-send of the latest plan folds in; a replan gets its own checklist.
            if (lastPlan && samePlan(lastPlan.planSteps, step.planSteps)) {
                if (step.currentStep != null) lastPlan.currentStep = step.currentStep;
                if (step.planNarrations) lastPlan.planNarrations = step.planNarrations;
                if (step.stageStatuses) lastPlan.stageStatuses = step.stageStatuses;
                planSpan.get(lastPlan.id)!.anchor = rawIdx;
                return;
            }
            if (lastPlan) planSpan.get(lastPlan.id)!.end = rawIdx;
            lastPlan = { ...step };
            result.push(lastPlan);
            planSpan.set(step.id, { anchor: rawIdx, end: steps.length });
            return;
        }

        if (step.type === 'tool') {
            // Look back past thinking/status only: a plan or error between two calls keeps them apart.
            let j = result.length - 1;
            while (j >= 0 && (result[j].type === 'thinking' || result[j].type === 'status')) j--;
            const prevTool = j >= 0 ? result[j] : undefined;
            if (prevTool && prevTool.type === 'tool' && !prevTool.active && sameCall(prevTool, step)
                && (step.active || (prevTool.success === step.success && sameOutcome(prevTool, step)))) {
                result[j] = { ...step, id: prevTool.id, count: (prevTool.count ?? 1) + 1 };
                return;
            }
            result.push({ ...step });
            return;
        }

        // Merge consecutive thinking steps; concatenate so accumulated text survives. A step
        // that has a duration ends a thought; saved token pieces have none until their last.
        if (step.type === 'thinking' && prev && prev.type === 'thinking') {
            const gap = prev.latencyMs != null && /\S$/.test(prev.detail || '') && /^\S/.test(step.detail || '') ? '\n\n' : '';
            const merged = (prev.detail || '') + gap + (step.detail || '');
            result[result.length - 1] = { ...step, timestamp: prev.timestamp, detail: merged || prev.detail };
            return;
        }
        // Merge consecutive status steps, never over a warning
        if (step.type === 'status' && prev && prev.type === 'status' && prev.success !== false && step.active !== false && !prev.kept && !step.kept) {
            result[result.length - 1] = { ...step, label: step.label || prev.label };
            return;
        }
        // Absorb thinking into adjacent status — keep thinking detail
        if (step.type === 'thinking' && prev && prev.type === 'status' && prev.active !== false) {
            result[result.length - 1] = { ...prev, type: 'thinking', detail: step.detail || prev.detail, active: step.active };
            return;
        }
        // Absorb status into adjacent thinking — preserve thinking detail
        if (step.type === 'status' && step.success !== false && !step.kept && prev && prev.type === 'thinking') {
            result[result.length - 1] = { ...prev, label: step.label || prev.label, active: step.active ?? prev.active };
            return;
        }
        result.push({ ...step });
    });

    // Older saved steps have only the arguments and outcome. Carry a verified
    // grid/preview across narration, but never past a failed or unrelated tool.
    let previousFlight: MessageKey | undefined;
    for (const row of result) {
        if (row.type === 'tool') {
            previousFlight = row.tool === 'pc_app' && row.success === true && !row.active
                ? flightSummary(row, previousFlight) : undefined;
            if (!row.desktopObservation && (previousFlight === 'activity.flightApply'
                || previousFlight === 'activity.flightClosed')) row.desktopObservation = 'search';
            if (!row.desktopObservation && previousFlight === 'activity.flightGrid') row.desktopObservation = 'grid';
        } else if (row.type === 'error' || row.type === 'policy_alert') previousFlight = undefined;
        const span = planSpan.get(row.id);
        if (row.type !== 'plan' || !row.planSteps || !span) continue;
        const callsSince = steps.slice(span.anchor + 1, span.end).filter((s) => s.type === 'tool');
        // A plan the agent replaced is no longer running, whatever the turn is doing.
        const running = isActive && row === lastPlan;
        row.planStatuses = row.stageStatuses
            ? stageItemStatuses(row.stageStatuses, running, !running && cutShort(callsSince))
            : planStatuses(row.planSteps.length, row.currentStep, callsSince, running);
    }
    return result;
}

/** `8` -> "8s", `125` -> "2m 05s". */
export function formatElapsed(seconds: number): string {
    const s = Math.max(0, Math.floor(seconds));
    if (s < 60) return `${s}s`;
    return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`;
}

/** One stretch of the turn: a note the agent wrote, or the steps between two notes. */
export type TimelineItem =
    | { kind: 'note'; row: ActivityRow }
    | { kind: 'steps'; id: number; rows: ActivityRow[] };

function isBrowserTool(tool?: string): boolean {
    if (typeof tool !== 'string') return false;
    const bare = tool.slice(tool.lastIndexOf('/') + 1);
    return bare.startsWith('browser_');
}

function isPreBrowserCommentary(rows: ActivityRow[], index: number): boolean {
    for (let i = index + 1; i < rows.length; i++) {
        const candidate = rows[i];
        if (candidate.type === 'status' || candidate.type === 'thinking' || candidate.type === 'commentary') {
            continue;
        }
        return candidate.type === 'tool' && isBrowserTool(candidate.tool);
    }
    return false;
}

/**
 * Split display rows at the agent's notes, so the turn reads note, steps, note, steps.
 * Pre-tool browser commentary folds into the steps group rather than cluttering the chat thread.
 * A note the answer opens with is left out: text written beside a closing call leads the answer.
 */
export function toTimeline(rows: ActivityRow[], answer = ''): TimelineItem[] {
    const items: TimelineItem[] = [];
    const pushStep = (row: ActivityRow) => {
        const last = items[items.length - 1];
        if (last?.kind === 'steps') last.rows.push(row);
        else items.push({ kind: 'steps', id: row.id, rows: [row] });
    };
    rows.forEach((row, index) => {
        if (row.type === 'commentary') {
            const text = row.detail?.trim();
            if (!text || answer.trimStart().startsWith(text)) return;
            if (isPreBrowserCommentary(rows, index)) pushStep(row);
            else items.push({ kind: 'note', row });
            return;
        }
        pushStep(row);
    });
    return items;
}

/** The skill a skill pickup's narration names. */
export function skillName(row: ActivityRow): string | undefined {
    if (!SKILL_USE_TOOLS.has(row.tool ?? '')) return undefined;
    return /:\s*(.+)$/.exec(row.narration ?? '')?.[1]?.trim() || undefined;
}

/** Most kinds of step named in a folded run before "and N more". */
const SUMMARY_KINDS = 3;

/** Whether two settled calls ended the same way: a refused save never folds into a kept one as "×2". */
function sameOutcome(a: AgentStep, b: AgentStep): boolean {
    const flags = (s: AgentStep) => [s.skipped, s.declined, s.refused, s.autoDeclined, s.timedOut].map(Boolean).join();
    return flags(a) === flags(b);
}

/** Summarize verified launches and table reads without hiding a partial outcome. */
function desktopTaskSummary(rows: ActivityRow[], t: Translate): string | undefined {
    const work = rows.filter(r => r.type !== 'thinking' && !desktopSetup(r));
    if (!work.length || work.some(r => r.type !== 'tool' || r.tool !== 'pc_app' || r.success !== true ||
        r.active || r.skipped || r.refused || r.declined || r.autoDeclined || r.timedOut || desktopUnconfirmed(r))) return;
    const args = work.map(r => desktopArgs(r.detail));
    if (work.length === 2 && work.every((r, i) => operationKey(args[i]) === '_open' &&
        !r.reusedWindow && (r.count ?? 1) === 1)) {
        const [first, second] = args.map(a => knownApp(a.query ?? a.app));
        if (first && second && first !== second) return t('activity.openedPair', { first, second });
        return;
    }
    let app: string | undefined;
    let selectedWindow: string | undefined;
    let tabs = false;
    let page = false;
    let table = false;
    let switched = false;
    let readAfterSwitch = false;
    for (let i = 0; i < work.length; i++) {
        const call = args[i];
        if (i === 0 && call.operation === 'find' && call.query === 'running') continue;
        if (typeof call.app !== 'string' || !call.app.trim()) return;
        const target = knownApp(call.app) ?? call.app;
        if (app && app !== target) return;
        // An explicit selection persists across unqualified calls in this turn.
        // Compare titles here only. Never copy them into the activity label.
        const scope = typeof call.query === 'string' ? WINDOW_PREFIX.exec(call.query.trim()) : null;
        if (scope) {
            const title = scope[1].trim().toLowerCase();
            if (!title || (app && selectedWindow !== title)) return;
            selectedWindow = title;
        }
        app = target;
        const labels = desktopReadLabels(call);
        if (labels) {
            if (labels.label.ref === 'activity.checkedPage') {
                if (tabs || table || switched) return;
                page = true;
                continue;
            }
            if (page) return;
            tabs = labels.label.ref === 'activity.checkedTabs';
            if (!tabs) {
                table = true;
                if (switched) readAfterSwitch = true;
            }
        } else if (tabs && call.operation === 'click' && work[i].desktopObservation === 'clicked_tab'
            && (work[i].count ?? 1) === 1) {
            switched = true;
            tabs = false;
        } else return;
    }
    if (switched) return readAfterSwitch ? t('activity.switchedAndRead') : undefined;
    if (page) return t('activity.checkedPage');
    if (table) return t('activity.checkedTable');
    if (tabs) return t('activity.checkedTabs');
}

/** Summarize desktop actions and their follow-up reads without exposing window text. */
function desktopActionSummary(rows: ActivityRow[], t: Translate): string | undefined {
    // Opening Slide and inspecting its commands are part of the same edit.
    if (rows.some(row => slideInsertion(row.detail))) {
        let added = false;
        for (const row of rows) {
            if (row.type === 'thinking' || desktopSetup(row)) continue;
            const args = desktopArgs(row.detail);
            if (row.tool !== 'pc_app' || row.active || !row.success || row.skipped || row.refused
                || desktopUnconfirmed(row) || knownApp(args.app) !== 'LibreOffice Impress') return;
            if (args.operation === 'controls') continue;
            if (added || (row.count ?? 1) !== 1) return;
            if (args.operation === 'expand' && typeof args.control === 'string'
                && /^Slide \[[0-9a-f]{12}\]$/.test(args.control)) continue;
            if (!slideInsertion(row.detail)) return;
            added = true;
        }
        if (added) return t('activity.addedSlide');
    }
    // Let the verified menu summary name the resulting state.
    if (rows.some(row => row.desktopObservation === 'expanded' || row.desktopObservation === 'collapsed')) return;
    let app: string | undefined;
    let located = false;
    let performed: 'click' | 'dismiss' | undefined;
    let rejected: 'click' | 'dismiss' | undefined;
    let imageRequired = false;
    let unnamed: string | undefined;
    let typed = false;
    let searched = false;
    let unavailablePress = false;
    let launched = false;
    let visualTarget = false;
    let screenChecked = false;
    let clicks = 0;
    let dragRejected = false;
    let checked = false;
    let failures = 0;
    for (const row of rows) {
        if (row.type === 'thinking' || desktopSetup(row)) continue;
        if (row.type !== 'tool' || row.tool !== 'pc_app' || row.active || row.skipped || row.refused
            || row.timedOut || row.declined || row.autoDeclined || desktopPaused(row) || desktopUnconfirmed(row)) return;
        const args = desktopArgs(row.detail);
        // Collapse a launch and a series of confirmed keypad clicks, but
        // keep each inspection and individual button in the expanded view.
        const keypad = args.operation === 'open' && !performed && !app && !unnamed
            && knownApp(args.query) === 'Calculator' && row.success && (row.count ?? 1) === 1
            && rows.some(r => r.type === 'tool' && desktopArgs(r.detail).operation === 'click');
        if (keypad) {
            app = 'Calculator';
            continue;
        }
        const reused = args.operation === 'open' && row.reusedWindow && !performed;
        const launch = args.operation === 'open' && !reused && !app && !unnamed && !performed
            && row.success && (row.count ?? 1) === 1 && rows.some(r => desktopArgs(r.detail).operation === 'type');
        if (launch) launched = true;
        const lookup = args.operation === 'find' || reused || launch;
        if (args.operation === 'find' && !performed && row.success && args.query === 'running') continue;
        const target = lookup ? args.query : args.app;
        const name = knownApp(target);
        if (!name) {
            // Match a single app across saved and live calls. Never render this key.
            if (app || typeof target !== 'string') return;
            const key = target.toLowerCase().replace(/^app:/, '');
            if (!/^[a-z0-9_.+ -]{1,100}$/.test(key) || !key.trim() || (unnamed && unnamed !== key)) return;
            unnamed = key;
        } else {
            if (unnamed || (app && app !== name)) return;
            app = name;
        }
        // The worker rejected an unavailable press before sending input.
        // Only count it as recovered after a fresh read and one Search click.
        if (typed && !performed && !unavailablePress && args.operation === 'press'
            && row.success === false && (row.count ?? 1) === 1
            && /^(?:error: )?Find the app's controls again and choose an available action\.$/.test(row.result?.trim() ?? '')) {
            unavailablePress = true;
            located = false;
            continue;
        }
        if (typed && args.operation !== 'click' && args.operation !== 'controls') return;
        if (args.operation === 'scroll' && row === rows[rows.length - 1]
            && located && !performed && !rejected && !failures && !dragRejected
            && row.success === true && (row.count ?? 1) === 1 && row.desktopObservation !== 'unconfirmed')
            return t('activity.desktop_scroll.done');
        if (args.operation === 'reorder' && row === rows[rows.length - 1]
            && located && !performed && !rejected && !failures && !dragRejected
            && row.success === true && (row.count ?? 1) === 1) {
            return t(row.desktopObservation === 'transferred'
                ? 'activity.desktopTransferred' : 'activity.desktop_reorder.done');
        }
        // A rejected, missing reference sent no mouse input. Fold it only
        // after another inspection and a confirmed drag in the same app.
        if (args.operation === 'drag' && app === 'Paint' && row.success === false
            && row.latencyMs === 0 && !dragRejected
            && /^(?:error: )?Argument validation failed: Use the app: address from controls and the full control reference\.$/.test(row.result ?? '')) {
            dragRejected = true;
            located = false;
            continue;
        }
        if (dragRejected && args.operation !== 'controls' && args.operation !== 'drag') return;
        if (dragRejected && args.operation === 'controls' && row.success) located = true;
        if (args.operation === 'drag' && row === rows[rows.length - 1] && app === 'Paint'
            && located && !rejected && !failures && row.success === true
            && (!performed || (performed === 'click' && clicks === 1 && checked))) {
            return t('activity.desktop_drag.done');
        }
        // The worker refuses a non-image target before dispatch, even though
        // the round trip has latency. Only fold it after a fresh visual lookup.
        if (!performed && !rejected && located && args.operation === 'click' && row.success === false
            && (row.count ?? 1) === 1
            && /^(?:error: )?This target came from app controls\. The user requested the window image\./.test(row.result ?? '')) {
            imageRequired = true;
            located = false;
            continue;
        }
        // Argument validation happens before dispatch. Keep the rejected call
        // in details without counting it as another physical action.
        if (!performed && (args.operation === 'dismiss' || args.operation === 'click')
            && row.success === false && row.latencyMs === 0
            && /^(?:error: )?Argument validation failed: Inspect this app with controls first\. Use a control from this turn\.$/.test(row.result ?? '')) {
            if (rejected && rejected !== args.operation) return;
            rejected = args.operation;
            located = false;
            continue;
        }
        if (args.operation === 'type' && !typed && !performed && located && row.success
            && !failures && !rejected && (row.count ?? 1) === 1) {
            typed = true;
            located = false;
            continue;
        }
        if (args.operation === 'controls') {
            if (row.success === false && !performed && visualLookup(args)) {
                failures += row.count ?? 1;
                continue;
            }
            if (!row.success) return;
            if (performed) {
                checked = true;
                if (visualLookup(args)) screenChecked = true;
            } else {
                visualTarget = visualLookup(args);
                located = !imageRequired || visualTarget;
            }
        } else if (lookup && !performed && row.success) {
            located = false;
        } else if ((args.operation === 'click' || args.operation === 'dismiss') && located
            && (!performed || (checked && performed === 'click' && args.operation === 'click'))
            && (!rejected || rejected === args.operation) && row.success && (row.count ?? 1) === 1) {
            performed = args.operation;
            if (performed === 'click') {
                clicks++;
                searched = typed && typeof args.control === 'string'
                    && /^(search|find)(?: \[[a-f0-9]{12}\])?$/i.test(args.control);
            }
            checked = false;
        } else return;
    }
    if (dragRejected) return;
    if (typed) {
        const field = slideField(rows.find(row => row.success && slideField(row.detail))?.detail);
        if (field && !performed && !launched && !failures && !rejected && !checked
            && !rows.some(row => row.desktopObservation === 'unconfirmed'))
            return t(field === 'title' ? 'activity.setSlideTitle' : 'activity.setSlideBody');
        if (clicks === 1 && !failures && !rejected && !imageRequired
            && !rows.some(row => row.desktopObservation === 'unconfirmed')) {
            if (unavailablePress) {
                if (searched && app) return t('activity.desktopSearchRecovered', { app });
                return;
            }
            if (searched && app) return t('activity.desktopSearchIn', { app });
            if (!launched) return t(checked ? 'activity.desktopTypedChecked' : 'activity.desktopTypedClicked');
        }
        return;
    }
    if (unnamed && clicks === 1 && checked && (!visualTarget || screenChecked) && !failures && !rejected
        && !rows.some(row => row.desktopObservation === 'unconfirmed'))
        return t('activity.desktopScreenClickChecked');
    if (!app) return;
    if (!performed && located && !rejected && failures === 1) {
        return t('activity.desktopScreenFailed', { text: t('activity.desktopChecked', { app }) });
    }
    if (performed === 'dismiss' && !failures && !rejected
        && rows.some(row => row.success && templateDismissal(row.detail))
        && !rows.some(row => row.desktopObservation === 'unconfirmed'))
        return t('activity.closedTemplatePicker');
    if (app === 'Calculator' && !checked && clicks > 1 && !failures && !rejected && !imageRequired)
        return t('activity.desktopClicks', { app, count: clicks });
    // A single image match has a measured region. Retain it after the
    // click without exposing the captured label or claiming a setting changed.
    if (app === 'Settings' && performed === 'click' && visualTarget && clicks === 1
        && !checked && !failures && !rejected && !imageRequired) {
        const tools = rows.filter(row => row.type === 'tool');
        if (tools.length === 2 && tools[1].desktopObservation !== 'unconfirmed' && visualMatchLabel(tools[0], t)) {
            const key = 'activity.desktopRegion' + tools[0].windowRegion;
            if (isMessageKey(key)) return t('activity.desktopClickedIn', { app }) + ' · ' + t(key);
        }
    }
    if (!checked && clicks === 1 && !failures && !rejected && app !== 'Chrome' && app !== 'Settings'
        && !rows.some(row => row.desktopObservation === 'unconfirmed'))
        return t('activity.desktopClickedIn', { app });
    if (!checked) return;
    const text = performed === 'dismiss'
        ? t('activity.desktopDismissedIn', { app })
        : clicks > 1 ? t('activity.desktopClicksChecked', { app, count: clicks })
        : t('activity.desktopClickedChecked', { app });
    if (failures === 1) return t('activity.desktopScreenFailed', { text });
    return failures ? t('activity.someFailed', { text, n: failures }) : text;
}

/** The one line a folded run of steps shows: what it did, in order. */
export function stepsSummary(rows: ActivityRow[], t: Translate = tEn): string {
    for (let i = rows.length - 1; i >= 0; i--) {
        if (rows[i].type === 'thinking') continue;
        const failure = desktopTargetFailure(rows[i], t) ?? desktopConnectorFailure(rows[i], t);
        if (failure) return failure;
        if (desktopUnconfirmed(rows[i])) return toolRowText(rows[i], t);
        if (rows[i].tool === 'pc_app' && rows[i].active) return toolRowText(rows[i], t);
        break;
    }
    if (pausedDesktopRun(rows)) return t('activity.desktopPaused');
    if (rows.length === 1 && rows[0].tool === 'pc_app' && desktopOperation(rows[0].detail) === '_click'
        && desktopAppName(rows[0].detail ?? '') && typeof desktopArgs(rows[0].detail).query === 'string')
        return toolRowText(rows[0], t);
    if (rows.length === 1 && rows[0].tool === 'pc_app'
        && (desktopArgs(rows[0].detail).operation === 'compose_slide' || desktopOperation(rows[0].detail) === '_open'
            || desktopSection(rows[0].detail) || desktopRoute(rows[0].detail)))
        return toolRowText(rows[0], t);
    const desktopTask = desktopTaskSummary(rows, t);
    if (desktopTask) return desktopTask;
    const desktopAction = desktopActionSummary(rows, t);
    if (desktopAction) return desktopAction;
    // A rejected scroll followed by a fresh read is still one grid check.
    // Preserve the failure count and the individual attempts in the details.
    const failed = rows.filter(r => r.type === 'tool' && r.success === false);
    if (failed.length && rows.every(r => r.type === 'thinking' || (r.type === 'tool' && r.tool === 'pc_app'
        && !r.active && !r.skipped && !r.declined && !r.refused && !r.timedOut && !r.autoDeclined
        && !desktopPaused(r) && r.success !== undefined))) {
        // A stale reference sent no input. Fold only a verified retry of
        // that same menu, leaving every attempt in the expanded log.
        const menu = notepadMenu(desktopArgs(failed[0].detail));
        if (menu) {
            const clicks = rows.filter(r => r.type === 'tool' && desktopOperation(r.detail) === '_click');
            const retry = clicks[clicks.length - 1];
            if (retry?.success && (retry.count ?? 1) === 1
                && (retry.desktopObservation === 'expanded' || retry.desktopObservation === 'collapsed')
                && clicks.length === failed.length + 1 && rows.every(row => {
                    if (row.type === 'thinking') return true;
                    const args = desktopArgs(row.detail);
                    if (args.operation === 'click') return notepadMenu(args) === menu && (row === retry
                        || (row.success === false && !!row.result?.endsWith('The visual label changed or moved. Find it again.')));
                    return row.success && (args.operation === 'find' ? knownApp(args.query) === 'Notepad'
                        : args.operation === 'controls' && knownApp(args.app) === 'Notepad');
                })) return toolRowText(retry, t);
        }
        // A refused route followed by read-only discovery is still one
        // unfinished task. Keep individual attempts in the expanded log.
        const route = desktopRoute(failed[0].detail);
        if (route && desktopArgs(failed[0].detail).operation === 'navigate'
            && rows.every(row => {
                if (row.type === 'thinking') return true;
                const { operation } = desktopArgs(row.detail);
                return operation === 'find' || operation === 'controls'
                    || (operation === 'navigate' && row.success === false && desktopRoute(row.detail) === route);
            })) return t('activity.desktopStepsUnconfirmed') + ' · ' + route;
        let last: MessageKey | undefined;
        let verified: MessageKey | undefined;
        for (const row of rows) {
            if (row.type !== 'tool') continue;
            last = flightSummary(row, last);
            verified = undefined;
            if (!last || (row.success === false && last !== 'activity.flightGrid'
                && last !== 'activity.flightDepartureChanged' && last !== 'activity.flightReturnChanged')) break;
            // After a rejected date click the final read can verify the listing.
            // It cannot establish that the attempted change succeeded.
            if (row.success && last === 'activity.flightCheck' && row.desktopObservation === 'search')
                verified = 'activity.flightCheck';
            if (row.success && last === 'activity.flightGrid' && row.desktopObservation === 'prices')
                verified = 'activity.flightGrid';
            if (row.success && last === 'activity.flightPending' && row.desktopObservation === 'pending')
                verified = 'activity.flightPending';
        }
        const summary = verified;
        if (summary)
            return t.compose(say => say('activity.someFailed', {
                text: say(summary), n: failed.reduce((n, r) => n + (r.count ?? 1), 0),
            }));
    }
    // A single completed task gets one headline. Preserve the regular breakdown
    // if anything failed, was interrupted or came from an unrelated operation.
    if (rows.every(r => r.type === 'thinking' || (r.type === 'tool' && r.tool === 'pc_app'
        && !r.active && r.success === true && !r.skipped && !r.declined && !r.refused && !r.timedOut && !r.autoDeclined))) {
        let last: MessageKey | undefined;
        let compared = false;
        for (const row of rows) {
            if (row.type !== 'tool') continue;
            last = flightSummary(row, last);
            if (!last) break;
            // Returning to one of the two trips is part of the comparison.
            // A fresh arrow lookup can separate the two clicks.
            if (last === 'activity.flightCompared') compared = true;
            else if (last !== 'activity.flightCheck' && last !== 'activity.flightDepartureChanged'
                && last !== 'activity.flightReturnChanged') compared = false;
        }
        if (compared && (last === 'activity.flightDepartureChanged' || last === 'activity.flightReturnChanged'))
            return t('activity.flightCompared');
        if (last) return t(last);
        const reads = rows.filter(r => r.type === 'tool');
        // Fold discovery and checks around one confirmed change in the same app.
        const section = reads.find(row => row.desktopObservation === 'expanded' || row.desktopObservation === 'collapsed');
        if (section && (section.count ?? 1) === 1) {
            const app = desktopAppName(section.detail ?? '');
            const changeIndex = reads.indexOf(section);
            if (app && reads.every((row, index) => {
                const args = desktopArgs(row.detail);
                if (row === section) return args.operation === 'click' || args.operation === (section.desktopObservation === 'expanded' ? 'expand' : 'collapse');
                if (row.reusedWindow && args.operation === 'open') return knownApp(args.query) === app;
                if (args.operation === 'find' && args.query === 'running')
                    return index < changeIndex;
                return args.operation === 'find' ? knownApp(args.query) === app
                    : args.operation === 'controls' && knownApp(args.app) === app;
            })) return toolRowText(section, t);
        }
        const lastRead = reads[reads.length - 1];
        if (lastRead?.windowRegion != null) {
            const app = knownApp(desktopArgs(lastRead.detail).app);
            const discovery = reads.slice(0, -1).every(row => {
                const args = desktopArgs(row.detail);
                return args.operation === 'find' && knownApp(args.query) === app;
            });
            const match = discovery && visualMatchLabel(lastRead, t);
            if (match) return match;
        }
        const settings = settingsOutcomes(reads);
        if (settings) rows = settings;
        else if ((reads.length > 1 || (reads[0]?.count ?? 0) > 1)
            && reads.every(r => desktopOperation(r.detail) === '_controls' && !flightSummary(r))) {
            const app = desktopAppName(reads[0].detail ?? '');
            if (app && reads.every(r => desktopAppName(r.detail ?? '') === app))
                return t('activity.desktopChecked', { app });
        }
    }
    const kinds: { label: MessageRef; failedLabel?: MessageRef; allFailed: boolean; failures: number; id: string; count: number; tool?: string }[] = [];
    // A refused save beside one that went through is counted on it: the two labels contradict.
    const saved = new Set(rows.filter((r) => r.type === 'tool' && !r.skipped && r.success !== false && r.tool).map((r) => r.tool));
    const notSaved = new Map<string, number>();
    for (const row of rows) {
        let label: MessageRef;
        let failedLabel: MessageRef | undefined;
        if (row.type === 'tool' && row.skipped && row.tool && saved.has(row.tool)) {
            notSaved.set(row.tool, (notSaved.get(row.tool) ?? 0) + (row.count ?? 1));
            continue;
        }
        if (desktopPaused(row)) label = ref('activity.desktopPaused');
        else if (row.type === 'tool' && row.timedOut) label = ref('activity.timedOut');
        else if (row.type === 'tool' && row.autoDeclined) label = ref('activity.autoDeclined');
        else if (row.type === 'tool' && row.skipped) label = ref('tool.notSaved');
        else if (row.type === 'tool' && row.declined) label = ref('activity.youDeclined');
        else if (row.type === 'tool' && row.refused) label = ref('activity.gaiaRefused');
        else if (row.type === 'tool' && row.tool === 'pc_app' && row.active)
            label = getToolLabels(row.tool, row).activeLabel;
        else if (row.type === 'tool' && row.tool === 'pc_app' && row.success == null && !row.result)
            label = ref('tool.unfinished', { label: getToolLabels(row.tool, row).activeLabel });
        else if (row.type === 'tool') {
            const meta = getToolLabels(row.tool, row);
            const skill = skillName(row);
            label = skill ? ref('activity.usedSkill', { name: skill }) : meta.label;
            failedLabel = skill ? ref('activity.skillFailed', { name: skill }) : ref('tool.failed', { label: meta.activeLabel });
        }
        else if (row.type === 'policy_alert') label = ref('activity.blocked');
        else if (row.type === 'error') label = ref('activity.hitError');
        else if (row.type === 'plan') label = ref('activity.madePlan');
        else continue;
        const id = `${label.ref}:${JSON.stringify(label.params ?? {})}`;
        const failed = row.type === 'tool' && row.success === false;
        const seen = kinds.find((k) => k.id === id);
        const n = row.count ?? 1;
        if (seen) {
            seen.count += n;
            seen.allFailed &&= failed;
            seen.failures += failed ? n : 0;
        }
        else kinds.push({ label, failedLabel, allFailed: failed, failures: failed ? n : 0, id, count: n, tool: failedLabel ? row.tool : undefined });
    }
    // A setup failure plus two reads used to push the actual click into
    // "and 2 more". Keep the click visible without hiding a failed step.
    const click = kinds.findIndex(k => k.label.ref === 'activity.desktop_click.done');
    if (click >= SUMMARY_KINDS) {
        for (let i = SUMMARY_KINDS - 1; i >= 0; --i) {
            const entry = kinds[i];
            if (entry.failures || !['activity.desktop_find.done', 'activity.desktopLookedFor', 'activity.desktop_controls.done',
                'activity.desktopChecked', 'activity.checkedPage', 'activity.checkedTable', 'activity.checkedTabs'].includes(entry.label.ref)) continue;
            const [read] = kinds.splice(i, 1);
            kinds.splice(click, 0, read);
            break;
        }
    }
    // Extra detail about a successful discovery must never push a later
    // failure or interruption into the unlabelled remainder.
    if (kinds.length > SUMMARY_KINDS && rows.some(row => row.tool === 'pc_app')) {
        const attention = (entry: typeof kinds[number]) => entry.failures > 0 ||
            ['tool.unfinished', 'tool.notSaved', 'activity.youDeclined', 'activity.gaiaRefused', 'activity.timedOut',
             'activity.autoDeclined', 'activity.blocked', 'activity.hitError', 'activity.desktopPaused'].includes(entry.label.ref);
        const visible = kinds.filter(attention).slice(-SUMMARY_KINDS);
        for (const entry of kinds) {
            if (visible.length === SUMMARY_KINDS) break;
            if (!attention(entry)) visible.push(entry);
        }
        // Keep the original order of the entries that fit.
        kinds.sort((a, b) => Number(visible.includes(b)) - Number(visible.includes(a)));
    }
    // Written once per language, so a bracketed locale brackets the whole line, not each piece.
    return t.compose((sayIn) => {
        if (kinds.length === 0) return sayIn('activity.thoughtThrough');
        const parts = kinds.slice(0, SUMMARY_KINDS).map((k, i) => {
            // "Saved to memory" over calls that all failed would claim they worked.
            const shown = k.allFailed && k.failedLabel ? k.failedLabel : k.label;
            const label = sayIn(shown.ref, shown.params);
            const text = i === 0 ? label : label.charAt(0).toLowerCase() + label.slice(1);
            // Rejected click requests never moved the pointer.
            const count = k.label.ref === 'activity.desktop_click.done' && !k.allFailed
                ? k.count - k.failures : k.count;
            const counted = count > 1 ? `${text} ×${count}` : text;
            // "Ran command ×3" over one that failed would hide the failure.
            const some = k.failedLabel && !k.allFailed && k.failures > 0;
            const withFailures = some ? sayIn('activity.someFailed', { text: counted, n: k.failures }) : counted;
            const refused = k.tool ? notSaved.get(k.tool) : undefined;
            return refused ? sayIn('activity.someNotSaved', { text: withFailures, n: refused }) : withFailures;
        });
        const list = parts.join(sayIn('activity.summarySep'));
        const rest = kinds.length - parts.length;
        return rest > 0 ? sayIn('activity.summaryMore', { list, n: rest }) : list;
    });
}

/** A failed call the agent recovered from stays folded; a turn-level error never hides behind a click. */
export function isTurnError(row: ActivityRow): boolean {
    return row.type === 'error' || row.type === 'policy_alert';
}

/** A warning the agent raised mid-turn ("Execution paused"); it carries no phase for the live line, and stays with the turn. */
export function isWarning(row: ActivityRow): boolean {
    return row.type === 'status' && row.success === false && !autoApprovalMode(row);
}

export const AUTO_APPROVAL = /^(Full access|Accept edits|Auto mode|Workspace access) is on, so GAIA didn't ask first\.\s*(.*)$/s;
const AUTO_APPROVAL_MODES = { 'Full access': 'full', 'Accept edits': 'edits', 'Auto mode': 'auto', 'Workspace access': 'workspace' } as const;

/** Which permission mode ran this call without asking, for the status the server sends before each one. */
export function autoApprovalMode(row: ActivityRow | AgentStep): 'full' | 'edits' | 'auto' | 'workspace' | null {
    if (row.type !== 'status') return null;
    const m = AUTO_APPROVAL.exec(row.label);
    if (!m) return null;
    return AUTO_APPROVAL_MODES[m[1] as keyof typeof AUTO_APPROVAL_MODES];
}

/** The rows a finished timeline group shows, as the component draws them. */
function doneRows(rows: ActivityRow[]): ActivityRow[] {
    return foldThoughts(rows.filter((r) => shownWhenDone(r) || isWarning(r) || isKept(r)));
}

/**
 * Where a turn's final icon shows: on the row of the thought that led to the
 * answer, or, once the turn is done and that thought is folded away, on its
 * group's summary line. Nowhere when the turn ended on something else.
 */
export function finalGlyphSpot(rows: ActivityRow[], timeline: TimelineItem[], running: boolean): { rowId?: number; summary?: boolean } {
    const last = [...rows].reverse().find((r) => r.type === 'thinking' || r.type === 'tool');
    if (!last || last.type !== 'thinking') return {};
    if (running) return { rowId: last.id };
    const item = timeline[timeline.length - 1];
    if (!item || item.kind !== 'steps') return {};
    const visible = doneRows(item.rows);
    const end = visible[visible.length - 1];
    if (!end || end.type !== 'thinking') return {};
    if (visible.length === 1) return { rowId: end.id };
    const quiet = !visible.some(isTurnError) && !visible.some((r) => r.type === 'tool' && (r.declined || r.refused || r.autoDeclined || r.skipped));
    return quiet ? { summary: true } : {};
}

/** Whether a finished turn's timeline shows its final icon, so no line of its own is needed. */
export function timelineShowsFinalGlyph(steps: AgentStep[], answer = ''): boolean {
    const rows = consolidateSteps(steps, false);
    const spot = finalGlyphSpot(rows, toTimeline(rows, answer), false);
    return spot.rowId !== undefined || !!spot.summary;
}

/** Every call in the group failed, so its summary must not wear a done check. */
export function allCallsFailed(rows: ActivityRow[]): boolean {
    const calls = rows.filter((r) => r.type === 'tool');
    return calls.length > 0 && calls.every((r) => r.type === 'tool' && r.success === false);
}

/** A finished step the user waited on (a download); it stays with the turn, unlike a passing status. */
export function isKept(row: ActivityRow): boolean {
    return row.type === 'status' && row.kept === true;
}

/** Whether a row draws anything; the live line, not a row, says what the model is doing. */
export function shownWhenDone(row: ActivityRow): boolean {
    return row.type !== 'status' && !(row.type === 'thinking' && !(row.detail || '').trim());
}

/**
 * How long each stretch of reasoning ran, keyed by every piece's id: from its first
 * piece until the next step began, or for the turn's last stretch, until the answer did.
 */
export function thoughtDurations(steps: AgentStep[]): Map<number, number> {
    const out = new Map<number, number>();
    let run: AgentStep[] = [];
    const close = (end?: number) => {
        const last = run[run.length - 1];
        // A saved step with no timestamp (0, from before stamps were kept)
        // has no known start: fall back to a saved latency, else no duration
        // at all rather than a span measured from zero.
        const start = run[0].timestamp;
        const span = end != null && start > 0 && end > 0 ? end - start : last?.latencyMs;
        if (span != null && span >= 0) for (const piece of run) out.set(piece.id, span);
        run = [];
    };
    for (const step of steps) {
        if (step.type === 'thinking' || (run.length > 0 && step.type === 'status')) {
            if (step.type === 'thinking') run.push(step);
            continue;
        }
        if (run.length > 0) close(step.timestamp);
    }
    if (run.length > 0) close();
    return out;
}

/** Live reasoning shorter than this needs no clock. */
const THINKING_ELAPSED_MIN_MS = 3000;

/** "Thinking · 4s" while it runs, "Thought for 8s" once it is over and its length is known. */
export function thoughtLabel(live: boolean, durationMs?: number, t: Translate = tEn): string {
    if (live) {
        return durationMs != null && durationMs >= THINKING_ELAPSED_MIN_MS
            ? t('activity.thinkingFor', { time: formatElapsed(durationMs / 1000) })
            : t('activity.thinking');
    }
    if (durationMs == null || durationMs < 1000) return t('activity.thought');
    return t('activity.thoughtFor', { time: formatElapsed(durationMs / 1000) });
}

export function formatToolLatency(ms: number): string {
    if (ms < 1) return '<1ms';
    if (ms < 1000) return `${Math.round(ms)}ms`;
    // A minute or more reads as the running timer did, so a finished step keeps its format.
    if (ms >= 60_000) return formatElapsed(ms / 1000);
    return `${(ms / 1000).toFixed(1)}s`;
}

/** `['owner', 'task']` -> "owner, task"; anything else is returned as is. */
export function readableListValue(value: string): string {
    const list = /^\[(.*)\]$/s.exec(value);
    if (!list) return value;
    const items = list[1].split(/,\s*/).map((v) => v.trim().replace(/^(['"])(.*)\1$/s, '$2'));
    return items.filter(Boolean).join(', ');
}

/** One line of a call's arguments: a `key: value` pair, or a bare value. */
export interface ArgRow {
    key?: string;
    value: string;
}

/** `key: value` where the colon is followed by a space, so `C:\x` is never read as key `C`. */
const ARG_ROW_RE = /^([A-Za-z_][\w.-]{0,29}):(?:\s+([\s\S]*))?$/;

/**
 * A call's arguments as rows. Newline-joined `key: value` lines: a line that starts no
 * new key continues the value above, indentation kept. One line: split on ", " only
 * where a new `key: ` starts, so a list value stays on one row.
 */
export function argRows(detail: string): ArgRow[] {
    if (detail.includes('\n')) {
        const rows: { key?: string; lines: string[] }[] = [];
        for (const line of detail.split('\n')) {
            const row = ARG_ROW_RE.exec(line);
            const last = rows[rows.length - 1];
            if (row) rows.push({ key: row[1], lines: [row[2] ?? ''] });
            else if (last?.key) last.lines.push(line.replace(/^ {2}/, '').trimEnd());
            else if (line.trim()) rows.push({ lines: [line.trim()] });
        }
        return rows.map((r) => {
            const value = r.lines.join('\n').trim();
            return r.key !== undefined ? { key: r.key, value: readableListValue(value) } : { value };
        });
    }
    return detail.split(/, (?=[A-Za-z_][\w.-]{0,29}:(?:\s|$))/).filter(Boolean).map((part) => {
        const row = ARG_ROW_RE.exec(part.trim());
        return row ? { key: row[1], value: readableListValue((row[2] ?? '').trim()) } : { value: part };
    });
}

/** A memory id, as _MEMORY_ID_RE in event_narration.py: the Python agent's UUID, or gaiacpp's "m" plus hex digits. */
const MEMORY_ID_RE = /^(?:[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|m[0-9a-f]{8,})$/i;

/** The arguments worth reading on an opened step: a memory's id says nothing to a person. */
export function readableArgRows(step: AgentStep): ArgRow[] {
    const rows = argRows(step.detail ?? '');
    return MEMORY_WRITE_ROWS.has(bareToolName(step.tool ?? '')) ? rows.filter((r) => !MEMORY_ID_RE.test(r.value)) : rows;
}

/** Whether `argRows` found a list of pairs worth a grid, rather than one plain value. */
export function argsAreRows(detail: string, rows: ArgRow[]): boolean {
    return rows.length > 1 || (detail.includes('\n') && rows[0]?.key !== undefined);
}
