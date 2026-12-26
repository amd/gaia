// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Any file the document pane doesn't edit, shown as what it is: a picture, a
 * PDF's pages, a table, code, a web page with nothing running in it, sound,
 * video, or the text of an Office file. It follows the file on disk.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, Check, Copy, ExternalLink, FolderOpen, Maximize2 } from 'lucide-react';
import * as documents from '../../services/artifactApi';
import * as api from '../../services/api';
import { documentName, useArtifactStore } from '../../stores/artifactStore';
import { useCopyFeedback } from '../../hooks/useCopyFeedback';
import { fileKind } from '../../utils/fileKind';
import { formatSize } from '../../utils/format';
import { highlight, layOutJson } from '../../utils/highlight';
import { inertHtml } from '../../utils/inertHtml';
import { requestErrorParam } from '../../utils/requestErrors';
import { log } from '../../utils/logger';
import { RenderedContent } from '../MessageBubble';
import { visibleName } from '../CalendarApproval';
import { useT } from '../../i18n/useT';
import type { FilePreview, PreviewContent, PreviewTable } from '../../types/artifact';
import { FileSteps } from './FileSteps';
import { refusalText } from './refusals';
import './FileView.css';

/** Types whose preview is more than the bytes a tag loads by itself. */
const READ: ReadonlySet<FilePreview['viewer']> = new Set(['pdf', 'markdown', 'text', 'json', 'table', 'html', 'document']);

interface Shown {
    info: FilePreview;
    content: PreviewContent | null;
}

/** The file as it is on disk, read again whenever it changes. */
function useFile(chat: string, path: string) {
    const [shown, setShown] = useState<Shown | null>(null);
    const [error, setError] = useState<unknown>(null);
    const [gone, setGone] = useState(false);
    const reading = useRef(0);
    const version = useRef<string | null>(null);

    const load = useCallback(() => {
        const turn = ++reading.current;
        const read = async () => {
            const info = await documents.previewFile(chat, path);
            const content = READ.has(info.viewer) ? await documents.previewContent(chat, path) : null;
            if (turn !== reading.current) return;
            version.current = info.version;
            setShown({ info, content });
            setError(null);
            setGone(false);
        };
        read().catch((err) => {
            if (turn !== reading.current) return;
            log.ui.warn(`Could not preview ${path}`, err);
            setError(err);
        });
    }, [chat, path]);

    useEffect(() => {
        load();
        return () => { reading.current += 1; };
    }, [load]);

    // A file opened before it was written, or one that could not be read: a finished write is worth another try.
    const refresh = useArtifactStore((s) => s.refresh);
    const failed = error !== null;
    const tried = useRef(refresh);
    useEffect(() => {
        if (tried.current === refresh) return;
        tried.current = refresh;
        if (failed) load();
    }, [refresh, failed, load]);

    const watched = shown !== null;
    useEffect(() => {
        if (!watched) return;
        return documents.watchPreview(chat, path, (event) => {
            if (event.type === 'deleted') setGone(true);
            else if (event.type === 'error' || event.version !== version.current) load();
            else setGone(false);
        });
    }, [chat, path, watched, load]);

    return { shown, error, gone, retry: load };
}

function Code({ text, path }: { text: string; path: string }) {
    const tokens = useMemo(() => highlight(text, path), [text, path]);
    const numbers = useMemo(() => Array.from({ length: text.replace(/\n$/, '').split('\n').length }, (_, i) => i + 1).join('\n'), [text]);
    return (
        <div className="fv-code" dir="ltr">
            <pre className="fv-lines" aria-hidden="true">{numbers}</pre>
            <pre className="fv-source" tabIndex={0}>
                <code>{tokens.map(({ text: part, kind }, i) => (kind ? <span key={i} className={`tok-${kind}`}>{part}</span> : part))}</code>
            </pre>
        </div>
    );
}

function Tables({ tables }: { tables: readonly PreviewTable[] }) {
    const t = useT();
    const [at, setAt] = useState(0);
    const table = tables[Math.min(at, tables.length - 1)];
    if (!table) return null;
    const [head, ...rows] = table.rows;
    const width = Math.max(0, ...table.rows.map((r) => r.length));
    const cells = Array.from({ length: width }, (_, i) => i);
    return (
        <>
            {tables.length > 1 && (
                <div className="fv-sheets" role="group" aria-label={t('filePreview.sheets')}>
                    {tables.map((sheet, i) => (
                        <button key={i} type="button" className={`dp-view${i === at ? ' active' : ''}`} aria-pressed={i === at} onClick={() => setAt(i)}>
                            <bdi>{sheet.name}</bdi>
                        </button>
                    ))}
                </div>
            )}
            {(table.more_rows || table.more_columns) && (
                <p className="dp-notice" role="status">
                    {t(table.more_columns ? 'filePreview.partTable' : 'filePreview.partRows', { rows: table.rows.length, columns: width })}
                </p>
            )}
            {!head ? <p className="dp-empty">{t('filePreview.emptySheet')}</p> : (
                <div className="fv-table-wrap" tabIndex={0} role="region" aria-label={table.name || t('fileKind.sheet')}>
                    <table className="fv-table" dir="auto">
                        <thead><tr>{cells.map((i) => <th key={i}>{head[i]}</th>)}</tr></thead>
                        <tbody>{rows.map((row, n) => <tr key={n}>{cells.map((i) => <td key={i}>{row[i]}</td>)}</tr>)}</tbody>
                    </table>
                </div>
            )}
        </>
    );
}

/** Page widths are asked for in steps, so dragging the pane doesn't redraw every page at every pixel. */
const WIDTH_STEP = 400;

function PdfPages({ chat, path, info, content, page }: { chat: string; path: string; info: FilePreview; content: PreviewContent; page?: number }) {
    const t = useT();
    const root = useRef<HTMLDivElement>(null);
    const [width, setWidth] = useState(0);
    useEffect(() => {
        const el = root.current;
        if (!el) return;
        const measure = () => setWidth(Math.max(1, Math.ceil((el.clientWidth * (window.devicePixelRatio || 1)) / WIDTH_STEP)) * WIDTH_STEP);
        measure();
        if (typeof ResizeObserver === 'undefined') return;
        const observer = new ResizeObserver(measure);
        observer.observe(el);
        return () => observer.disconnect();
    }, []);
    useEffect(() => {
        if (page && page > 1) root.current?.children[page - 1]?.scrollIntoView?.({ block: 'start' });
    }, [page]);
    return (
        <div ref={root} className="fv-pdf">
            {content.pages.map(([w, h], i) => (
                <img
                    key={i}
                    className="fv-pdf-page"
                    // Before src, or the browser fetches every page at once.
                    loading="lazy"
                    decoding="async"
                    style={{ aspectRatio: `${w} / ${h}` }}
                    src={width > 0 ? documents.pdfPageUrl(chat, path, i + 1, width, info.version) : undefined}
                    alt={t('filePreview.page', { n: i + 1, total: content.page_count })}
                />
            ))}
        </div>
    );
}

function Slides({ text }: { text: string }) {
    const t = useT();
    return (
        <div className="dp-page">
            {text.split('\f').map((slide, i) => (
                <section key={i} className="fv-slide">
                    <h3 className="fv-slide-number">{t('filePreview.slide', { n: i + 1 })}</h3>
                    <p className="fv-text" dir="auto">{slide}</p>
                </section>
            ))}
        </div>
    );
}

interface FileViewProps {
    chat: string;
    path: string;
    /** The files of the same answer, for previous and next. */
    files: readonly string[];
    /** The PDF page a citation named. */
    page?: number;
    onFullSize: () => void;
}

export default function FileView({ chat, path, files, page, onFullSize }: FileViewProps) {
    const t = useT();
    const { shown, error, gone, retry } = useFile(chat, path);
    const [copyState, copy] = useCopyFeedback();
    const [actionError, setActionError] = useState<string | null>(null);
    const [source, setSource] = useState(false);
    /** The version a picture, sound or video of which could not be shown. */
    const [broken, setBroken] = useState<string | null>(null);

    const name = visibleName(documentName(path));
    const info = shown?.info ?? null;
    const content = shown?.content ?? null;
    const viewer = info?.viewer;
    const isBroken = info !== null && broken === info.version;
    const frame = useMemo(() => (viewer === 'html' && content?.format === 'text' ? inertHtml(content.text) : null), [viewer, content]);
    const text = useMemo(() => (viewer === 'json' && content ? layOutJson(content.text) : content?.text ?? ''), [viewer, content]);

    const act = (action: Promise<unknown>) => {
        setActionError(null);
        action.catch((err) => setActionError(t('sp.couldntOpen', { name, error: requestErrorParam(err) })));
    };
    const reveal = () => act(api.openFileOrFolder(path, true, chat));
    const open = () => act(api.openFileInApp(path, chat));
    const elsewhere = (
        <span className="dp-notice-actions">
            {info?.openable && <button type="button" className="btn-secondary dp-notice-btn" onClick={open}>{t('sp.open')}</button>}
            <button type="button" className="btn-secondary dp-notice-btn" onClick={reveal}>{t('sp.showInFolder')}</button>
        </span>
    );

    const body = () => {
        if (!info) return null;
        if (isBroken) return <div className="dp-empty" role="alert"><p>{t(viewer === 'image' ? 'filePreview.brokenPicture' : 'filePreview.brokenMedia')}</p>{elsewhere}</div>;
        const onError = () => setBroken(info.version);
        switch (viewer) {
            case 'image':
                return (
                    <div className="fv-stage">
                        {/* Only ever an <img>: an SVG drawn this way runs no script and loads nothing. */}
                        <img key={`${path}:${info.version}`} className={`fv-picture${/\.svg$/i.test(path) ? ' is-drawing' : ''}`} src={documents.documentImageUrl(chat, path, info.version)} alt={name} onError={onError} />
                    </div>
                );
            case 'audio':
                return <div className="fv-stage"><audio key={info.version} className="fv-audio" controls preload="metadata" src={documents.mediaPreviewUrl(chat, path, info.version)} aria-label={name} onError={onError} /></div>;
            case 'video':
                return <div className="fv-stage"><video key={info.version} className="fv-video" controls preload="metadata" src={documents.mediaPreviewUrl(chat, path, info.version)} aria-label={name} onError={onError} /></div>;
            case 'empty':
                return <p className="dp-empty">{t('filePreview.empty')}</p>;
            case 'none':
                return <div className="dp-empty"><p>{t('filePreview.none')}</p>{elsewhere}</div>;
            default:
        }
        if (!content) return null;
        if (content.format === 'pages') return <PdfPages chat={chat} path={path} info={info} content={content} page={page} />;
        if (content.format === 'tables') return <Tables tables={content.tables} />;
        if (content.format === 'slides') return <Slides text={content.text} />;
        if (frame !== null && !source) return <iframe className="fv-frame" sandbox="" srcDoc={frame} title={name} referrerPolicy="no-referrer" />;
        if (viewer === 'markdown' && !source) return <div className="dp-page" dir="auto"><RenderedContent content={text} sessionId={chat} file={{ chat, path, version: info.version }} /></div>;
        if (viewer === 'document') return text.trim() ? <div className="dp-page"><p className="fv-text" dir="auto">{text}</p></div> : <p className="dp-empty">{t('filePreview.noText')}</p>;
        if (['code', 'data'].includes(fileKind(path)) && !/\.log$/i.test(path)) return <Code text={text} path={path} />;
        return <div className="dp-page"><pre className="dp-plain" dir="auto">{text}</pre></div>;
    };

    const part = content?.truncated && !isBroken && content.format !== 'tables';
    const officeText = viewer === 'document' && content !== null;
    return (
        <>
            <div className="dp-bar fv-bar">
                <FileSteps chat={chat} path={path} files={files} />
                <span className="fv-meta">
                    {t(`fileKind.${fileKind(path)}`)}
                    {info && <> · <bdi dir="ltr">{formatSize(info.size)}</bdi></>}
                </span>
                {gone && <span className="dp-status is-warn"><AlertTriangle size={12} aria-hidden="true" />{t('docPane.status.deleted')}</span>}
                <span className="dp-bar-space" />
                {(frame !== null || (viewer === 'markdown' && content !== null)) && (
                    <div className="dp-views" role="group" aria-label={t('docPane.view.label')}>
                        <button type="button" className={`dp-view${source ? '' : ' active'}`} aria-pressed={!source} onClick={() => setSource(false)}>{t('docPane.view.preview')}</button>
                        <button type="button" className={`dp-view${source ? ' active' : ''}`} aria-pressed={source} onClick={() => setSource(true)}>{t('filePreview.source')}</button>
                    </div>
                )}
                {viewer === 'image' && !isBroken && (
                    <button type="button" className="btn-icon-sm" onClick={onFullSize} aria-label={t('filePreview.fullSize')} title={t('filePreview.fullSize')}>
                        <Maximize2 size={14} />
                    </button>
                )}
                <button type="button" className="btn-icon-sm" onClick={() => copy(path)} aria-label={t(copyState === 'copied' ? 'docPane.copied' : copyState === 'failed' ? 'docPane.copyFailed' : 'filePreview.copyPath')} title={t(copyState === 'copied' ? 'docPane.copied' : copyState === 'failed' ? 'docPane.copyFailed' : 'filePreview.copyPath')}>
                    {copyState === 'copied' ? <Check size={15} /> : <Copy size={15} />}
                </button>
                {info?.openable && (
                    <button type="button" className="btn-icon-sm" onClick={open} disabled={gone} aria-label={t('filePreview.openInApp')} title={t('filePreview.openInApp')}>
                        <ExternalLink size={15} />
                    </button>
                )}
                <button type="button" className="btn-icon-sm" onClick={reveal} disabled={gone} aria-label={t('sp.showInFolder')} title={t('sp.showInFolder')}>
                    <FolderOpen size={15} />
                </button>
            </div>
            {gone && <p className="dp-notice is-warn" role="status">{t('filePreview.goneNote')}</p>}
            {actionError && <p className="dp-notice is-warn" role="alert">{actionError}</p>}
            {part && (
                <p className="dp-notice" role="status">
                    {content.format === 'pages' ? t('filePreview.partPages', { n: content.pages.length, total: content.page_count })
                        : content.format === 'text' && viewer !== 'document' ? t('filePreview.partText', { size: formatSize(viewer === 'html' ? 2_000_000 : 512 * 1024), total: formatSize(info!.size) })
                            : t('filePreview.part')}
                </p>
            )}
            {officeText && <p className="dp-notice" role="status">{t('filePreview.textOnly')}</p>}
            {frame !== null && !source && <p className="dp-notice" role="status">{t('filePreview.htmlNote')}</p>}
            <div className="dp-scroll">
                {error !== null && !gone ? (
                    <div className="dp-empty" role="alert">
                        <p>{refusalText(t, error)}</p>
                        <span className="dp-notice-actions">
                            <button type="button" className="btn-secondary dp-notice-btn" onClick={retry}>{t('docPane.retry')}</button>
                            {info?.openable && <button type="button" className="btn-secondary dp-notice-btn" onClick={open}>{t('sp.open')}</button>}
                            <button type="button" className="btn-secondary dp-notice-btn" onClick={reveal}>{t('sp.showInFolder')}</button>
                        </span>
                    </div>
                ) : body() ?? <p className="dp-empty fv-wait" role="status">{t('docPane.loading')}</p>}
            </div>
        </>
    );
}
