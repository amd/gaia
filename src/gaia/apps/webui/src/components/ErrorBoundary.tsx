// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Component } from 'react';
import type { ErrorInfo, ReactNode } from 'react';
import { useT } from '../i18n/useT';
import { crashText, reportUnexpected } from '../utils/unexpectedErrors';

interface ErrorBoundaryProps {
    /** Names the screen in the console log, e.g. "sidebar" or "settings.connectors". */
    area: string;
    /** A change clears a shown error without remounting healthy children. */
    resetKey?: string;
    /** `compact` keeps a sidebar's width; `window` replaces the whole app; `hidden` shows nothing. */
    variant?: 'fill' | 'compact' | 'window' | 'hidden';
    /** Shown with the fallback, for what the replaced screen would have held. */
    beside?: ReactNode;
    children: ReactNode;
}

interface ErrorBoundaryState {
    hasError: boolean;
}

/** Keeps a render error to the screen it happened in instead of blanking the window. */
export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
    constructor(props: ErrorBoundaryProps) {
        super(props);
        this.state = { hasError: false };
    }

    static getDerivedStateFromError(): ErrorBoundaryState {
        return { hasError: true };
    }

    componentDidUpdate(prevProps: ErrorBoundaryProps): void {
        if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
            this.setState({ hasError: false });
        }
    }

    componentDidCatch(error: unknown, info: ErrorInfo): void {
        console.error(`[ErrorBoundary] ${this.props.area} failed to render:`, error, info.componentStack);
        reportUnexpected(crashText(error, this.props.area));
    }

    render(): ReactNode {
        if (this.state.hasError) {
            if (this.props.variant === 'hidden') return null;
            return (
                <>
                    <ErrorFallback variant={this.props.variant ?? 'fill'} onRetry={() => this.setState({ hasError: false })} />
                    {this.props.beside}
                </>
            );
        }
        return this.props.children;
    }
}

function ErrorFallback({ onRetry, variant }: { onRetry: () => void; variant: 'fill' | 'compact' | 'window' }) {
    const t = useT();
    return (
        <div role="alert" className={`error-boundary error-boundary-${variant}`}>
            <p className="error-boundary-title">{t('errorBoundary.title')}</p>
            <p className="error-boundary-body">{t(variant === 'window' ? 'errorBoundary.bodyWindow' : 'errorBoundary.body')}</p>
            <div className="error-boundary-actions">
                <button type="button" className="btn-primary" onClick={onRetry}>{t('errorBoundary.retry')}</button>
                <button type="button" className="btn-secondary" onClick={() => window.location.reload()}>{t('errorBoundary.reload')}</button>
            </div>
        </div>
    );
}
