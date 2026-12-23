// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { expect, it } from 'vitest';
import { inertHtml } from '../inertHtml';

const HOSTILE = `<!doctype html><html><head><title>T</title><base href="https://evil.example/">
<meta http-equiv="refresh" content="0;url=https://evil.example"><link rel="stylesheet" href="https://evil.example/a.css"><script>alert(1)</script></head>
<body onload="alert(1)"><h1 style="color:red">Hello</h1><a href="https://evil.example" ping="https://evil.example/p" target="_top">out</a><a href="#part">in</a>
<a href="javascript:alert(1)">js</a><iframe src="https://evil.example"></iframe><object data="x"></object><embed src="x">
<form action="https://evil.example"><button formaction="https://evil.example">go</button></form>
<svg><a xlink:href="https://evil.example"><animate attributeName="href" values="https://evil.example"/></a><script>alert(1)</script></svg>
<template shadowrootmode="open"><a href="https://evil.example">hidden</a></template></body></html>`;

it('keeps what the page says and drops what could run, load or navigate', () => {
    const out = inertHtml(HOSTILE);
    expect(out).toContain('<h1 style="color:red">Hello</h1>');
    expect(out).toContain('href="#part"');
    expect(out).not.toMatch(/evil\.example|<script|onload|javascript:|<iframe|<object|<embed|<base|<link|<template|refresh/i);
});

it('puts a policy that loads nothing before anything else in the page', () => {
    const page = new DOMParser().parseFromString(inertHtml(HOSTILE), 'text/html');
    const first = page.head.firstElementChild!;
    expect(first.getAttribute('http-equiv')).toBe('Content-Security-Policy');
    expect(first.getAttribute('content')).toMatch(/^default-src 'none'; style-src 'unsafe-inline'; img-src data:;/);
});

it('shows a fragment with no page around it', () => {
    expect(inertHtml('<p>Just this')).toContain('<body><p>Just this</p></body>');
});
