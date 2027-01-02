// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useLayoutEffect, useRef, useState, type KeyboardEvent, type MouseEvent } from 'react';
import { ChevronDown, LayoutGrid } from 'lucide-react';
import { dateLocale } from '../i18n/translator';
import { useT } from '../i18n/useT';
import type { WorkCreation } from '../types/api.gen';
import { visibleName } from '../utils/calendarApproval.core';
import { filePrint } from './workModel';
import { WorkPrint } from './WorkPrint';

interface Part { key: string; name: string; digits: string; row: number }
interface Run { title: string; files: Part[] }
interface Line { start: number; series?: Run }

function numbered(rows: WorkCreation[][], row: number) {
    const entries = rows[row];
    if (entries?.length !== 1) return;
    const [item] = entries;
    const name = item.path.split(/[\\/]/).pop()!;
    const match = /[ ._-]([0-9]{1,5})(\.[a-zA-Z0-9]{1,12})$/.exec(name);
    if (!match || !match.index) return;
    const [, digits, suffix] = match;
    const stem = item.path.slice(0, -digits.length - suffix.length);
    const value = Number(digits);
    return { suffix, stem, value, item, part: { name, digits, key: item.key, row } };
}

/** Fold only adjacent, consecutive sibling files from a single answer. Keep
 * separate histories, missing numbers, and individual search hits visible. */
export function creationLines(rows: WorkCreation[][], fold: boolean): Line[] {
    const lines: Line[] = [];
    for (let start = 0; start < rows.length;) {
        const line: Line = { start };
        lines.push(line);
        const first = fold && numbered(rows, start);
        if (first) {
            const files = [first.part];
            let step = 0;
            while (start + files.length < rows.length) {
                const next = numbered(rows, start + files.length);
                if (!next || next.stem !== first.stem || next.suffix !== first.suffix ||
                    next.item.session_id !== first.item.session_id || next.item.message_id !== first.item.message_id) break;
                if (!step) step = next.value - first.value;
                if (Math.abs(step) !== 1 || next.value !== first.value + step * files.length) break;
                files.push(next.part);
            }
            if (files.length >= 4) {
                if (step < 0) files.reverse();
                const title = visibleName(files[0].name) + ' … ' + visibleName(files[files.length - 1].name);
                line.series = { title, files };
            }
        }
        start += line.series?.files.length ?? 1;
    }
    return lines;
}

// One Tab stop for the whole sheet. Moving through numbers never requests a preview.
function move(event: KeyboardEvent<HTMLButtonElement>, current: number) {
    const button = event.currentTarget;
    const buttons = Array.from(button.parentElement!.querySelectorAll('button'));
    const sign = button.matches(':dir(rtl)') ? -1 : 1;
    let next = current;
    switch (event.key) {
        case 'Home': next = 0; break;
        case 'End': next = buttons.length - 1; break;
        case 'ArrowLeft': next -= sign; break;
        case 'ArrowRight': next += sign; break;
        case 'ArrowUp':
        case 'ArrowDown': {
            const columns = buttons.findIndex(b => b.offsetTop !== buttons[0].offsetTop);
            if (columns > 0) next += event.key === 'ArrowUp' ? -columns : columns;
            break;
        }
        default: return;
    }
    event.preventDefault();
    buttons[next]?.focus();
}

export function CreationSeries({ series, path, folder, date, expanded, selected, toggle, pick }: {
    series: Run; path: string; folder: string; date: string | false;
    expanded: boolean; selected?: string;
    toggle: (event: MouseEvent<HTMLButtonElement>) => void;
    pick: (key: string, button: HTMLButtonElement) => void;
}) {
    const t = useT();
    const { files, title } = series;
    const [focus, setFocus] = useState(selected);
    const chosen = useRef<HTMLButtonElement>(null);
    // Back restores focus inside file history. Keep the chosen number in the
    // horizontal strip too, without changing that vertical scroll position.
    useLayoutEffect(() => {
        const button = chosen.current;
        const strip = button?.parentElement;
        if (!button || !strip) return;
        const center = () => {
            if (strip.scrollWidth <= strip.clientWidth) return;
            const target = strip.contains(document.activeElement) ? document.activeElement! : button;
            const tile = target.getBoundingClientRect();
            const view = strip.getBoundingClientRect();
            strip.scrollLeft += (tile.left + tile.right - view.left - view.right) / 2;
        };
        center();
        const resize = new ResizeObserver(center);
        resize.observe(strip);
        return () => resize.disconnect();
    }, [selected]);
    const current = Math.max(0, files.findIndex(f => f.key === focus));
    const print = /\.svg$/i.test(path) ? 'vector' : filePrint({ filename: files[0].name, filepath: path });
    const count = t.plural('work.fileCount', files.length, { n: files.length.toLocaleString(dateLocale(t)) });
    return <>
        <button type="button" className="work-main work-series" aria-expanded={expanded} onClick={toggle}>
            <span className="work-papers" aria-hidden="true">
                <span className="work-mini-print"><WorkPrint name={print} title={files[0].name} /></span>
            </span>
            <span className="work-row-text"><bdi>{title}</bdi>
                <small>{count} · <bdi>{folder}</bdi>{date && <> · {date}</>}</small>
            </span>
            <ChevronDown size={16} />
        </button>
        {expanded && <div className="work-picker">
            {selected && <button type="button" className="work-grid-return" aria-label={count} title={count}
                onClick={() => {
                    const button = chosen.current;
                    if (!button) return;
                    button.focus({ preventScroll: true });
                    pick(selected, button);
                }}><LayoutGrid size={17} /></button>}
            <div role="toolbar" aria-label={title} className="work-numbers">
                {files.map(({ key, name, digits }, i) =>
                    <button key={key} ref={key === selected ? chosen : undefined}
                        type="button" tabIndex={i === current ? 0 : -1}
                        aria-label={visibleName(name)} title={visibleName(name)} aria-expanded={key === selected}
                        onFocus={() => setFocus(key)} onKeyDown={event => move(event, i)}
                        onClick={event => pick(key, event.currentTarget)}>{digits}</button>)}
            </div>
        </div>}
    </>;
}
