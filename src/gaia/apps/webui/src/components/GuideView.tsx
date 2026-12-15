// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Fragment, useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { BookOpen, ChevronLeft, ChevronRight, ExternalLink, X } from 'lucide-react';
import { useChatStore } from '../stores/chatStore';
import { useT } from '../i18n/useT';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import { useFocusTrap } from '../hooks/useFocusTrap';
import { useDialogFocus } from '../hooks/useDialogFocus';
import { ErrorBoundary } from './ErrorBoundary';
import { GUIDE, guideHref, resolveGuideLink, type GuideBlock, type GuidePage } from '../guide/guide';
import './MessageBubble.css';
import './GuideView.css';

/** The guide's pictures and tour video, bundled from docs/images so the guide reads offline. */
const MEDIA = import.meta.glob('../../../../../../docs/images/agent-ui/*.{png,webm}', {
    eager: true,
    query: '?url',
    import: 'default',
}) as Record<string, string>;

function mediaUrl(src: string): string {
    const url = MEDIA[`../../../../../../docs${src}`];
    if (!url) throw new Error(`The user guide names ${src}, which is not bundled; run python util/build_app_guide.py`);
    return url;
}

/** The id a heading's anchor gets in the page, kept apart from the app's own ids. */
const anchorId = (id: string) => `guide-${id}`;

type Go = (page: string, anchor?: string) => void;

function markdown(go: Go, page: string): Components {
    return {
        a({ href, children }) {
            const link = resolveGuideLink(href ?? '', page);
            if (link.kind === 'page') {
                return (
                    <a
                        href={`#${anchorId(link.anchor ?? '')}`}
                        className="md-link"
                        onClick={(e) => { e.preventDefault(); go(link.page, link.anchor); }}
                    >
                        {children}
                    </a>
                );
            }
            return <a href={link.url} target="_blank" rel="noopener noreferrer" className="md-link">{children}</a>;
        },
        p: ({ children }) => <p className="md-p">{children}</p>,
        h2: ({ children }) => <h3 className="md-h3">{children}</h3>,
        h3: ({ children }) => <h4 className="md-h4">{children}</h4>,
        h4: ({ children }) => <h5 className="md-h4">{children}</h5>,
        ul: ({ children }) => <ul className="md-ul">{children}</ul>,
        ol: ({ children, start }) => <ol className="md-ol" start={start}>{children}</ol>,
        li: ({ children }) => <li className="md-li">{children}</li>,
        code: ({ children }) => <code className="inline-code">{children}</code>,
        pre: ({ children }) => <pre className="guide-pre" dir="ltr">{children}</pre>,
        table: ({ children }) => <div className="md-table-wrap"><table className="md-table">{children}</table></div>,
        blockquote: ({ children }) => <blockquote className="md-blockquote">{children}</blockquote>,
        hr: () => <hr className="md-hr" />,
    };
}

function Tabs({ tabs, render }: { tabs: GuideBlock[]; render: (blocks: GuideBlock[]) => ReactNode }) {
    const [shown, setShown] = useState(0);
    const base = useId();
    return (
        <div className="guide-tabs">
            <div role="tablist" className="guide-tablist">
                {tabs.map((tab, i) => (
                    <button
                        key={i}
                        type="button"
                        role="tab"
                        id={`${base}-tab-${i}`}
                        aria-selected={i === shown}
                        aria-controls={`${base}-panel-${i}`}
                        className={i === shown ? 'is-active' : undefined}
                        onClick={() => setShown(i)}
                    >
                        {tab.title}
                    </button>
                ))}
            </div>
            <div role="tabpanel" id={`${base}-panel-${shown}`} aria-labelledby={`${base}-tab-${shown}`}>
                {render(tabs[shown]?.children ?? [])}
            </div>
        </div>
    );
}

function Blocks({ blocks, go, page }: { blocks: GuideBlock[]; go: Go; page: string }) {
    const components = useMemo(() => markdown(go, page), [go, page]);
    const render = (list: GuideBlock[]): ReactNode => list.map((block, i) => <Fragment key={i}>{one(block)}</Fragment>);

    function one(block: GuideBlock): ReactNode {
        const inner = block.children && block.type !== 'tabs' ? render(block.children) : null;
        switch (block.type) {
            case 'md':
                return <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>{block.md ?? ''}</ReactMarkdown>;
            case 'heading': {
                const Tag = block.level === 2 ? 'h2' : 'h3';
                return <Tag id={anchorId(block.id ?? '')} className={`guide-h${block.level}`}>{block.text}</Tag>;
            }
            case 'group':
                return <div className="guide-group">{inner}</div>;
            case 'accordion':
                return (
                    <details className="guide-accordion">
                        <summary>{block.title}</summary>
                        <div className="guide-accordion-body">{inner}</div>
                    </details>
                );
            case 'cards':
                return <div className="guide-cards" data-cols={block.cols ?? 2}>{inner}</div>;
            case 'card': {
                const link = block.href ? resolveGuideLink(block.href, page) : null;
                const body = (
                    <>
                        <strong className="guide-card-title">{block.title}</strong>
                        {inner}
                    </>
                );
                if (!link) return <div className="guide-card">{body}</div>;
                if (link.kind === 'page') {
                    return (
                        <button type="button" className="guide-card is-link" onClick={() => go(link.page, link.anchor)}>
                            {body}
                        </button>
                    );
                }
                return <a className="guide-card is-link" href={link.url} target="_blank" rel="noopener noreferrer">{body}</a>;
            }
            case 'steps':
                return <ol className="guide-steps">{inner}</ol>;
            case 'step':
                return (
                    <li className="guide-step">
                        <strong className="guide-step-title">{block.title}</strong>
                        {inner}
                    </li>
                );
            case 'tabs':
                return <Tabs tabs={block.children ?? []} render={render} />;
            case 'tab':
                return inner;
            case 'note':
                return <aside className={`guide-note is-${block.kind ?? 'note'}`}>{inner}</aside>;
            case 'frame':
                return (
                    <figure className="guide-frame">
                        {inner}
                        {block.caption && <figcaption>{block.caption}</figcaption>}
                    </figure>
                );
            case 'image':
                return <img src={mediaUrl(block.src ?? '')} alt={block.alt ?? ''} width={block.width} loading="lazy" />;
            case 'video':
                return <video controls muted playsInline preload="metadata" poster={mediaUrl(block.poster ?? '')} src={mediaUrl(block.src ?? '')} />;
            case 'small':
                return <div className="guide-small">{inner}</div>;
            default:
                throw new Error(`The user guide has a block the app cannot show: ${block.type}`);
        }
    }

    return <>{render(blocks)}</>;
}

/** The user guide, bundled with the app so it reads offline. Opened from the sidebar, F1 or Settings › About. */
export function GuideView() {
    const t = useT();
    const guide = useChatStore((s) => s.guide);
    const openGuide = useChatStore((s) => s.openGuide);
    const closeGuide = useChatStore((s) => s.closeGuide);
    useEscapeToClose(true, closeGuide);
    const dialogRef = useRef<HTMLDivElement>(null);
    const articleRef = useRef<HTMLElement>(null);
    useFocusTrap(dialogRef, true);
    useDialogFocus(dialogRef, true);

    const pages = GUIDE.pages;
    const index = Math.max(0, pages.findIndex((p) => p.id === (guide?.page ?? '')));
    const page: GuidePage = pages[index];
    const anchor = guide?.anchor;

    const go = useCallback<Go>((next, at) => openGuide(next, at), [openGuide]);

    useEffect(() => {
        const article = articleRef.current;
        if (!article) return;
        const target = anchor ? article.querySelector<HTMLElement>(`#${CSS.escape(anchorId(anchor))}`) : null;
        if (target) target.scrollIntoView({ block: 'start' });
        else article.scrollTop = 0;
    }, [page.id, anchor, guide?.seq]);

    const previous = index > 0 ? pages[index - 1] : null;
    const next = index < pages.length - 1 ? pages[index + 1] : null;

    return (
        <div ref={dialogRef} className="modal-overlay" onClick={closeGuide} role="dialog" aria-modal="true" aria-label={t('guide.title')}>
            <div className="modal-panel guide-modal" onClick={(e) => e.stopPropagation()}>
                <div className="modal-header guide-header">
                    <h3><BookOpen size={18} aria-hidden="true" /> {t('guide.title')}</h3>
                    <div className="guide-header-actions">
                        <a className="btn-secondary" href={guideHref(page.id, anchor)} target="_blank" rel="noopener noreferrer">
                            <ExternalLink size={13} aria-hidden="true" />
                            {t('guide.online')}
                        </a>
                        <button type="button" className="btn-icon" onClick={closeGuide} aria-label={t('guide.close')}>
                            <X size={18} />
                        </button>
                    </div>
                </div>
                <div className="guide-layout">
                    <nav className="guide-nav" aria-label={t('guide.pages')}>
                        <ul lang="en">
                            {pages.map((p) => (
                                <li key={p.id}>
                                    <button
                                        type="button"
                                        className={p.id === page.id ? 'is-active' : undefined}
                                        aria-current={p.id === page.id ? 'page' : undefined}
                                        onClick={() => go(p.id)}
                                    >
                                        {p.title}
                                    </button>
                                </li>
                            ))}
                        </ul>
                    </nav>
                    <div className="guide-main">
                        {t.locale !== 'en' && <p className="guide-language">{t('guide.englishOnly')}</p>}
                        <article ref={articleRef} className="guide-article md-content" lang="en" dir="ltr">
                            <h1 className="guide-title">{page.heading}</h1>
                            {page.description && <p className="guide-description">{page.description}</p>}
                            <ErrorBoundary area="guide" variant="compact" resetKey={page.id}>
                                <Blocks key={page.id} blocks={page.blocks} go={go} page={page.id} />
                            </ErrorBoundary>
                            <div className="guide-pager">
                                {previous ? (
                                    <button type="button" className="btn-secondary" onClick={() => go(previous.id)}>
                                        <ChevronLeft size={14} aria-hidden="true" />
                                        {previous.title}
                                    </button>
                                ) : <span />}
                                {next && (
                                    <button type="button" className="btn-secondary" onClick={() => go(next.id)}>
                                        {next.title}
                                        <ChevronRight size={14} aria-hidden="true" />
                                    </button>
                                )}
                            </div>
                        </article>
                    </div>
                </div>
            </div>
        </div>
    );
}
