// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** "This answer" in the session panel: sources and where the turn's data went (#5222). */

import { render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ThisAnswer, liveDataFailed } from '../SideRail';
import type { Message, TurnSummary } from '../../types';

vi.mock('../../services/api');

const LOCAL_MODEL = { remote: false, provider: 'lemonade', provider_name: 'Lemonade on this machine', name: 'Gemma-4-E4B-it-GGUF' };
const CLOUD_MODEL = { remote: true, provider: 'fireworks', provider_name: 'Fireworks AI', name: 'glm-5p3-flash' };

function summary(over: Partial<TurnSummary> = {}): TurnSummary {
    return {
        pages: [],
        documents: [],
        files: [],
        sites: [],
        live_data: { attempted: 0, failed: 0 },
        cost: { kind: 'local' },
        model: LOCAL_MODEL,
        ...over,
    };
}

function turn(s: TurnSummary | undefined, id = 2): Message[] {
    return [
        { id: 1, session_id: 's', role: 'user', content: 'q', created_at: '', rag_sources: null },
        { id, session_id: 's', role: 'assistant', content: 'a', created_at: '', rag_sources: null, turnSummary: s },
    ];
}

/** Rendered inside a stand-in panel, as SessionPanel hosts it. */
function rail() {
    return screen.getByTestId('host');
}

function Host(props: Parameters<typeof ThisAnswer>[0]) {
    return <div data-testid="host"><ThisAnswer {...props} /></div>;
}

beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
});

const USER_FOLLOW_UP: Message = { id: 9, session_id: 's', role: 'user', content: 'next', created_at: '', rag_sources: null };

describe('ThisAnswer', () => {
    it('stays hidden until a turn has something to show', () => {
        const { rerender } = render(<Host messages={[]} />);
        expect(rail()).toBeEmptyDOMElement();
        rerender(<Host messages={turn(undefined)} />);
        expect(rail()).toBeEmptyDOMElement();
        rerender(<Host messages={[USER_FOLLOW_UP]} busy />);
        expect(rail()).toBeEmptyDOMElement();
    });

    it("tracks the latest turn, not an older one's summary", () => {
        const messages = [...turn(summary()), ...turn(undefined, 4)];
        render(<Host messages={messages} />);
        expect(rail()).toBeEmptyDOMElement();
    });

    it("never shows the previous answer's data while a new turn runs", () => {
        const before = summary({ model: CLOUD_MODEL, sites: ['amd.com'] });
        const { rerender } = render(<Host messages={turn(before)} />);
        expect(rail()).toHaveTextContent('Fireworks AI (cloud)');

        rerender(<Host messages={[...turn(before), USER_FOLLOW_UP]} busy />);
        expect(rail()).toBeEmptyDOMElement();
        expect(rail()).not.toHaveTextContent('Fireworks AI');
        expect(rail()).not.toHaveTextContent('amd.com');
    });

    it("hides a previous answer's data when the latest message has no answer yet", () => {
        render(<Host messages={[...turn(summary()), USER_FOLLOW_UP]} />);
        expect(rail()).toBeEmptyDOMElement();
    });

    it('lists the pages a web-research answer used, as links', () => {
        render(<Host messages={turn(summary({
            pages: [
                { url: 'https://en.wikipedia.org/wiki/Kestrel', title: 'Kestrel - Wikipedia', kind: 'page' },
                { url: 'https://www.audubon.org/kestrel', title: null, kind: 'search_result' },
            ],
            sites: ['duckduckgo.com', 'en.wikipedia.org'],
        }))} />);
        const link = screen.getByRole('link', { name: /Kestrel - Wikipedia/ });
        expect(link).toHaveAttribute('href', 'https://en.wikipedia.org/wiki/Kestrel');
        expect(link).toHaveAttribute('target', '_blank');
        expect(screen.getByRole('link', { name: /audubon\.org/ })).toBeInTheDocument();
        expect(screen.getByText(/search result/)).toBeInTheDocument();
        expect(screen.getByText('duckduckgo.com, en.wikipedia.org')).toBeInTheDocument();
    });

    it.each([
        'javascript://example.com/%0aalert(1)',
        'JavaScript:alert(1)',
        'data:text/html,<script>alert(1)</script>',
        'file:///C:/Windows/System32/calc.exe',
        'vbscript:msgbox(1)',
    ])('never makes a page with an unsafe address %s clickable', (url) => {
        render(<Host messages={turn(summary({
            pages: [{ url, title: 'Looks harmless', kind: 'page' }],
        }))} />);
        expect(screen.getByText('Looks harmless')).toBeInTheDocument();
        expect(screen.queryByRole('link', { name: /Looks harmless/ })).not.toBeInTheDocument();
        expect(rail().querySelector(`a[href="${url}"]`)).toBeNull();
    });

    it('names document passages by file, with pages and counts', () => {
        render(<Host messages={turn(summary({
            documents: [{ name: 'kestrel-plan.pdf', path: 'C:/u/uploads/f27f.pdf', pages: [1, 2], passages: 3 }],
        }))} />);
        expect(screen.getByText('kestrel-plan.pdf')).toBeInTheDocument();
        expect(screen.getByText('pp. 1, 2 · 3 passages')).toBeInTheDocument();
        expect(screen.queryByText(/f27f/)).not.toBeInTheDocument();
        expect(screen.getByText('Read on this PC and stayed here.')).toBeInTheDocument();
    });

    it('gives a local turn that used nothing no rows: no cost, no sites, no model', () => {
        render(<Host messages={turn(summary())} />);
        const facts = within(rail());
        expect(facts.queryByText('This turn')).not.toBeInTheDocument();
        expect(facts.queryByText('No cloud charges')).not.toBeInTheDocument();
        expect(facts.queryByText('Websites')).not.toBeInTheDocument();
    });

    it('keeps gateway namespaces visible when two models share their last name', () => {
        const answer = (name: string) => turn(summary({
            model: { remote: true, provider: 'amd', provider_name: 'AMD', name },
        }));
        const { rerender } = render(<Host messages={answer('alpha/Maverick')} />);
        expect(within(rail()).getByText('alpha/Maverick')).toBeVisible();

        rerender(<Host messages={answer('beta/Maverick')} />);
        expect(within(rail()).getByText('beta/Maverick')).toBeVisible();
        expect(rail()).not.toHaveTextContent('alpha/Maverick');
    });

    it('names the cloud provider, says passages were sent there, and shows the estimate', () => {
        render(<Host messages={turn(summary({
            model: CLOUD_MODEL,
            cost: { kind: 'estimate', usd: 0.0123 },
            documents: [{ name: 'plan.docx', path: '/d/plan.docx', pages: [], passages: 1 }],
        }))} />);
        expect(screen.getByText('Fireworks AI (cloud)')).toBeInTheDocument();
        expect(screen.queryByText('This PC')).not.toBeInTheDocument();
        expect(screen.getByText('Searched on this PC. The passages used were sent to Fireworks AI.')).toBeInTheDocument();
        expect(screen.getByText('About $0.01 at list price')).toBeInTheDocument();
    });

    it('shows the measured cost as a minimum after a missing call', () => {
        render(<Host messages={turn(summary({ cost: { kind: 'partial', usd: 0.0036 } }))} />);
        expect(screen.getByText('≥ $0.0036')).toBeInTheDocument();
    });

    it('reports an unknown location instead of assuming this PC', () => {
        render(<Host messages={turn(summary({ model: null, cost: { kind: 'unknown' } }))} />);
        expect(screen.getByText('Not reported')).toBeInTheDocument();
        expect(screen.queryByText('This PC')).not.toBeInTheDocument();
        // A cost GAIA doesn't know gets no row, not a "Not known".
        expect(screen.queryByText('Cost')).not.toBeInTheDocument();
        expect(screen.queryByText(/Not known/)).not.toBeInTheDocument();
    });

    it("says a stopped answer's cost wasn't reported, without blaming the model (#6541)", () => {
        const messages = turn(summary({ model: CLOUD_MODEL, cost: { kind: 'unreported' } }));
        messages[1] = { ...messages[1], stopState: 'stopped' };
        render(<Host messages={messages} />);
        expect(screen.getByText('Not reported, as the answer was stopped')).toBeInTheDocument();
        expect(screen.queryByText('Not known for this model')).not.toBeInTheDocument();
    });

    it('says a turn no reply came from is left out of spending, not that it was stopped', () => {
        render(<Host messages={turn(summary({ model: CLOUD_MODEL, cost: { kind: 'no_reply', usd: null } }))} />);
        expect(screen.getByText('Not counted: no reply came')).toBeInTheDocument();
        expect(screen.queryByText(/Not reported/)).not.toBeInTheDocument();
    });

    it("says a priced turn's cost wasn't reported when no usage came back", () => {
        render(<Host messages={turn(summary({ model: CLOUD_MODEL, cost: { kind: 'unreported' } }))} />);
        expect(screen.getByText('Not reported for this answer')).toBeInTheDocument();
    });

    it("labels the answer \"couldn't get live data\" only when every live-data tool failed", () => {
        const failed = summary({ live_data: { attempted: 2, failed: 2 } });
        expect(liveDataFailed(failed)).toBe(true);
        expect(liveDataFailed(summary({ live_data: { attempted: 2, failed: 1 } }))).toBe(false);
        expect(liveDataFailed(summary())).toBe(false);
        render(<Host messages={turn(failed)} />);
        expect(screen.getByRole('status')).toHaveTextContent("Couldn't get live data");
    });

    it('says when the summary could not be built instead of claiming no sites', () => {
        render(<Host messages={turn({ cost: { kind: 'unknown' }, error: 'KeyError: model' })} />);
        expect(screen.getByRole('alert')).toHaveTextContent('KeyError: model');
        expect(screen.queryByText('Websites')).not.toBeInTheDocument();
    });
});

describe('ThisAnswer marks hidden characters in names', () => {
    it('shows a right-to-left override in a source name as a code', () => {
        render(<Host messages={turn(summary({
            documents: [{ name: 'plan\u202Efdp.md', path: 'C:/u/plan\u202Efdp.md', pages: [], passages: 1 }],
        }))} />);
        const name = screen.getByText('plan[U+202E]fdp.md');
        expect(name).toHaveAttribute('title', 'plan[U+202E]fdp.md');
        expect(rail().textContent).not.toContain('\u202E');
    });
});
