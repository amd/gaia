// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import ts from 'typescript';

export interface TapFinding {
    file: string;
    line: number;
    rule: 'silent-catch' | 'early-return';
}

const HANDLERS = new Set(['onPress', 'onLongPress']);
const ESCAPE = /\/\/\s*tap-feedback:\s*\S/;

type Fn = ts.ArrowFunction | ts.FunctionExpression | ts.FunctionDeclaration;

const isFn = (node: ts.Node): node is Fn => ts.isArrowFunction(node) || ts.isFunctionExpression(node) || ts.isFunctionDeclaration(node);

function isConsoleCall(node: ts.Node): boolean {
    if (!ts.isExpressionStatement(node) || !ts.isCallExpression(node.expression)) return false;
    const callee = node.expression.expression;
    return ts.isPropertyAccessExpression(callee) && ts.isIdentifier(callee.expression) && callee.expression.text === 'console';
}

/** A block that does nothing the person can see: empty, or only console calls. */
function silentBlock(block: ts.Block): boolean {
    return block.statements.every(isConsoleCall);
}

/** A `.catch` callback that discards the error: an empty or console-only body, or a bare undefined/null/void result. */
function silentCallback(fn: ts.Node): boolean {
    if (!ts.isArrowFunction(fn) && !ts.isFunctionExpression(fn)) return false;
    if (ts.isBlock(fn.body)) return silentBlock(fn.body);
    const body = fn.body;
    if (ts.isVoidExpression(body) || body.kind === ts.SyntaxKind.NullKeyword) return true;
    if (ts.isIdentifier(body) && body.text === 'undefined') return true;
    if (ts.isCallExpression(body) && ts.isPropertyAccessExpression(body.expression) && ts.isIdentifier(body.expression.expression)) return body.expression.expression.text === 'console';
    return false;
}

function bareReturn(statement: ts.Statement): boolean {
    if (ts.isReturnStatement(statement)) return statement.expression === undefined;
    return ts.isBlock(statement) && statement.statements.length === 1 && bareReturn(statement.statements[0]!);
}

/**
 * Press handlers that can end with nothing on screen: (i) a catch, or a promise `.catch`, that is empty or only logs,
 * anywhere in a function passed to onPress or onLongPress (a function in the same file, or one an inline handler
 * calls by name); (ii) a bare `return;` straight after an `if` at the top of an inline handler. A
 * `// tap-feedback: <where the person sees it>` comment on the line or the line above accepts one.
 */
export function scanTapFeedback(code: string, file: string): TapFinding[] {
    const source = ts.createSourceFile(file, code, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
    const lines = code.split('\n');
    const declared = new Map<string, Fn>();
    const collect = (node: ts.Node) => {
        if (ts.isFunctionDeclaration(node) && node.name) declared.set(node.name.text, node);
        if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer && isFn(node.initializer)) declared.set(node.name.text, node.initializer);
        ts.forEachChild(node, collect);
    };
    collect(source);

    const found = new Map<string, TapFinding>();
    const lineOf = (node: ts.Node) => source.getLineAndCharacterOfPosition(node.getStart(source)).line;
    const excused = (node: ts.Node) => {
        const at = lineOf(node);
        return ESCAPE.test(lines[at] ?? '') || ESCAPE.test(lines[at - 1] ?? '');
    };
    const report = (node: ts.Node, rule: TapFinding['rule']) => {
        if (excused(node)) return;
        const line = lineOf(node) + 1;
        found.set(`${rule}:${line}`, { file, line, rule });
    };

    const scanBody = (fn: Fn, inline: boolean, seen: Set<Fn>) => {
        if (seen.has(fn)) return;
        seen.add(fn);
        if (inline && fn.body && ts.isBlock(fn.body)) {
            for (const statement of fn.body.statements) {
                if (ts.isIfStatement(statement) && !statement.elseStatement && bareReturn(statement.thenStatement)) report(statement, 'early-return');
            }
        }
        const walk = (node: ts.Node) => {
            if (ts.isCatchClause(node) && silentBlock(node.block)) report(node, 'silent-catch');
            if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression) && node.expression.name.text === 'catch' && node.arguments[0] && silentCallback(node.arguments[0])) {
                report(node.arguments[0], 'silent-catch');
            }
            // An inline handler that calls a function of this file by name is checked through that function too.
            if (inline && ts.isCallExpression(node) && ts.isIdentifier(node.expression)) {
                const target = declared.get(node.expression.text);
                if (target) scanBody(target, false, seen);
            }
            ts.forEachChild(node, walk);
        };
        if (fn.body) walk(fn.body);
    };

    const handlersIn = (expression: ts.Expression, out: { fn: Fn; inline: boolean }[]) => {
        if (isFn(expression)) out.push({ fn: expression, inline: true });
        else if (ts.isIdentifier(expression)) {
            const target = declared.get(expression.text);
            if (target) out.push({ fn: target, inline: false });
        } else if (ts.isParenthesizedExpression(expression)) handlersIn(expression.expression, out);
        else if (ts.isConditionalExpression(expression)) {
            handlersIn(expression.whenTrue, out);
            handlersIn(expression.whenFalse, out);
        } else if (ts.isBinaryExpression(expression)) handlersIn(expression.right, out);
    };

    const visit = (node: ts.Node) => {
        if (ts.isJsxAttribute(node) && ts.isIdentifier(node.name) && HANDLERS.has(node.name.text) && node.initializer && ts.isJsxExpression(node.initializer) && node.initializer.expression) {
            const handlers: { fn: Fn; inline: boolean }[] = [];
            handlersIn(node.initializer.expression, handlers);
            for (const { fn, inline } of handlers) scanBody(fn, inline, new Set());
        }
        ts.forEachChild(node, visit);
    };
    visit(source);
    return [...found.values()].sort((a, b) => a.line - b.line);
}
