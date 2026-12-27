// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useChatStore } from '../stores/chatStore';
import { pluralKey, translateBare, withHint, type MessageKey, type Params } from './registry';
import { translator, type Translate } from './translator';

export { dateLocale, tEn, translator, type Translate } from './translator';

const plainCache = new Map<string, Translate>();

/** One language only, never bracketed: for building each language's half of a `compose`d line. */
export function plainTranslator(code: string): Translate {
    let t = plainCache.get(code);
    if (!t) {
        const say = (key: MessageKey, params?: Params) => translateBare(code, key, params);
        const fn = say as Translate;
        fn.plural = (base, n, params) => say(pluralKey(base, n), { n, ...params });
        fn.hint = (label, hint) => withHint(code, label, hint);
        fn.compose = (build) => build(say, code);
        fn.bare = say;
        fn.locale = code;
        t = fn;
        plainCache.set(code, t);
    }
    return t;
}

/** The translator for the chosen interface language; re-renders when it changes. */
export function useT(): Translate {
    return translator(useChatStore((s) => s.locale));
}

/** Outside React (module helpers, event handlers): the language chosen right now. */
export function getT(): Translate {
    return translator(useChatStore.getState().locale);
}
