// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Check, Copy } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { useT } from '../../i18n/useT';

/** A small icon button that copies *text*, then says Copied or Couldn't copy for 2 s. */
export function CopyButton({ text, label }: { text: () => string; label: string }) {
    const t = useT();
    const [copied, setCopied] = useState<'done' | 'failed' | null>(null);
    // The note shows for 2 s from when the copy finished; a new click starts it again.
    const fade = useRef<ReturnType<typeof setTimeout> | null>(null);
    useEffect(() => () => { if (fade.current) clearTimeout(fade.current); }, []);
    const settle = (outcome: 'done' | 'failed') => {
        setCopied(outcome);
        if (fade.current) clearTimeout(fade.current);
        fade.current = setTimeout(() => setCopied(null), 2000);
    };
    const copy = () => {
        navigator.clipboard.writeText(text()).then(
            () => settle('done'),
            (err) => {
                console.warn('[CopyButton] could not copy', err);
                settle('failed');
            },
        );
    };
    return (
        <>
            <button type="button" className="found-copy" onClick={copy} aria-label={label} title={label}>
                {copied === 'done' ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
            </button>
            {copied && <span className="found-copied" role="status">{t(copied === 'done' ? 'setup.found.copied' : 'setup.found.copyFailed')}</span>}
        </>
    );
}
