// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A web page from disk, made safe to look at. The frame it goes in is what
 * holds it: `sandbox=""` runs no script and gives it no origin, and the policy
 * written here lets it load nothing. Removing what could navigate or load is a
 * second lock on the same door.
 */

const POLICY = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; form-action 'none'; base-uri 'none'";

const REMOVED = 'script, iframe, frame, frameset, object, embed, portal, base, link, meta[http-equiv], template';
const LINKS = ['href', 'xlink:href', 'ping', 'action', 'formaction', 'target'];

/** The page as the `srcdoc` of a frame with `sandbox=""`. */
export function inertHtml(html: string): string {
    const page = new DOMParser().parseFromString(html, 'text/html');
    page.querySelectorAll(REMOVED).forEach((el) => el.remove());
    for (const el of Array.from(page.querySelectorAll('*'))) {
        // An animation can write a link's address after this pass.
        if (/^(animate|set)$/i.test(el.localName) && /href$/i.test(el.getAttribute('attributeName') ?? '')) {
            el.remove();
            continue;
        }
        for (const { name } of Array.from(el.attributes)) {
            if (/^on/i.test(name)) el.removeAttribute(name);
            else if (LINKS.includes(name.toLowerCase()) && !el.getAttribute(name)!.trim().startsWith('#')) el.removeAttribute(name);
        }
    }
    const policy = page.createElement('meta');
    policy.setAttribute('http-equiv', 'Content-Security-Policy');
    policy.setAttribute('content', POLICY);
    page.head.prepend(policy);
    return `${page.doctype ? '<!DOCTYPE html>' : ''}${page.documentElement.outerHTML}`;
}
