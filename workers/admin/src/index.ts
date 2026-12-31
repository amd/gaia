// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { handleApi } from "./api";
import { authenticate, AuthError, type AuthEnv } from "./auth";
import { collectAll, SOURCES, unknownSources, type CollectEnv } from "./collector";
import { renderEvalsPage } from "./evalspage";
import { getFile, serveFile } from "./feedbackfiles";
import { deleteFeedback, getFeedback, handleIntake, listFeedback, parseEdit, pruneSenders, removeOldTranscripts, updateFeedback, type IntakeEnv } from "./feedback";
import { renderFeedbackPage } from "./feedbackpage";
import { renderGrowthPage } from "./growthpage";
import { renderCiPage, renderDevelopersPage, renderUsersPage } from "./page";
import { coreTeam, formatPeople, parseCoreTeam, saveCoreTeam } from "./settings";

type Env = CollectEnv & AuthEnv & IntakeEnv & { MAINTAINER_LOGINS?: string };

const PAGES: Record<string, (env: Env) => string | Promise<string>> = {
  "/": renderUsersPage,
  "/growth": async (env) => renderGrowthPage((await coreTeam(env.DB, env.MAINTAINER_LOGINS)).people),
  "/developers": async (env) => renderDevelopersPage(await coreTeam(env.DB, env.MAINTAINER_LOGINS), env.GITHUB_REPO),
  "/ci": renderCiPage,
  "/evals": renderEvalsPage,
  "/feedback": (env) => renderFeedbackPage(env.GITHUB_REPO),
};

/** A deliberate call from this site (a script, or the page's own fetch), never a cross-site form riding a signed-in browser. */
function deliberate(req: Request, url: URL, action: string): boolean {
  const origin = req.headers.get("origin");
  const sameSite = (() => {
    if (!origin) return true;
    try {
      const o = new URL(origin);
      if (o.protocol !== url.protocol || o.hostname !== url.hostname) return false;
      return o.port === url.port || url.hostname === "localhost"; // wrangler dev rewrites Origin without the port
    } catch {
      return false; // "null" (sandboxed frames, file:) or anything unparseable is not this site
    }
  })();
  return req.headers.get("x-admin-action") === action && sameSite;
}

/** Largest core-team save accepted; a real team is a few hundred bytes. */
const MAX_TEAM_BYTES = 8192;
/** Largest triage edit accepted; a note is at most 4000 characters. */
const MAX_EDIT_BYTES = 32768;

const text = (body: string, status: number, type = "text/plain"): Response =>
  new Response(body, {
    status,
    headers: { "content-type": `${type}; charset=utf-8`, "cache-control": "no-store", "x-content-type-options": "nosniff" },
  });

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const url = new URL(req.url);
    // The one public route: feedback from the GAIA apps. Everything else needs Access.
    if (url.pathname === "/api/feedback") return handleIntake(req, env);
    if (url.pathname !== "/admin" && !url.pathname.startsWith("/admin/")) return text("Not found", 404);
    let who: string;
    try {
      who = await authenticate(req, env);
    } catch (e) {
      if (e instanceof AuthError) return text(e.message, e.status);
      throw e;
    }

    const path = url.pathname.slice("/admin".length) || "/";
    if (req.method === "GET") {
      const page = PAGES[path];
      if (page) return text(await page(env), 200, "text/html");
    }

    if (path === "/api/core-team" && req.method === "POST") {
      if (!deliberate(req, url, "core-team")) {
        return text("Refused: send the header 'x-admin-action: core-team' from the same site.", 403);
      }
      if (!who.includes("@")) return text("Refused: sign in as a person to change the core team; a service token cannot.", 403);
      if (Number(req.headers.get("content-length") ?? 0) > MAX_TEAM_BYTES) return text(`Refused: a core-team save is at most ${MAX_TEAM_BYTES} bytes.`, 413);
      const body = await req.text();
      if (new TextEncoder().encode(body).length > MAX_TEAM_BYTES) return text(`Refused: a core-team save is at most ${MAX_TEAM_BYTES} bytes.`, 413);
      let raw: unknown;
      try {
        raw = (JSON.parse(body) as { maintainers?: unknown } | null)?.maintainers;
      } catch {
        return text('Send JSON: {"maintainers": "alice+alice-work,bob"}.', 400);
      }
      if (typeof raw !== "string") return text('Send JSON: {"maintainers": "alice+alice-work,bob"}.', 400);
      let people: string[][];
      try {
        people = parseCoreTeam(raw);
      } catch (e) {
        return text((e as Error).message, 400);
      }
      await saveCoreTeam(env.DB, people, who);
      console.log(JSON.stringify({ event: "core-team-saved", by: who, maintainers: formatPeople(people) }));
      return text(JSON.stringify({ maintainers: formatPeople(people) }), 200, "application/json");
    }

    if (path === "/api/collect" && req.method === "POST") {
      if (!deliberate(req, url, "collect")) {
        return text("Refused: send the header 'x-admin-action: collect' from the same site (see README).", 403);
      }
      const days = Number(url.searchParams.get("days") ?? "3");
      const skip = Number(url.searchParams.get("skip") ?? "0");
      if (!Number.isInteger(days) || days < 1 || days > 95 || !Number.isInteger(skip) || skip < 0 || skip > 95) {
        return text("days must be 1-95 and skip 0-95 (whole numbers).", 400);
      }
      const only = url.searchParams.get("only")?.split(",").map((x) => x.trim()).filter(Boolean);
      if (only && only.length === 0) return text(`only= names no source. Known: ${SOURCES.join(", ")}.`, 400);
      const unknown = unknownSources(only);
      if (unknown.length) return text(`Unknown source(s): ${unknown.join(", ")}. Known: ${SOURCES.join(", ")}.`, 400);
      try {
        await collectAll(env, { runDays: days, skipDays: skip, fullHistory: url.searchParams.get("full") === "1", only });
      } catch (e) {
        return text(`Collection finished with errors:\n${(e as Error).message}`, 502);
      }
      return text("ok", 200);
    }

    if (path === "/api/feedback" && req.method === "GET") {
      try {
        return text(JSON.stringify(await listFeedback(env.DB, url)), 200, "application/json");
      } catch (e) {
        if (e instanceof RangeError) return text(JSON.stringify({ error: e.message }), 400, "application/json");
        throw e;
      }
    }
    const file = /^\/api\/feedback\/(\d{1,12})\/files\/(\d{1,12})$/.exec(path);
    if (file && req.method === "GET") {
      const found = await getFile(env.DB, Number(file[1]), Number(file[2]));
      return found ? serveFile(found) : text("No such file. It may have been deleted.", 404);
    }
    const item = /^\/api\/feedback\/(\d{1,12})(\/delete)?$/.exec(path);
    if (item) {
      const id = Number(item[1]);
      if (req.method === "GET" && !item[2]) {
        const row = await getFeedback(env.DB, id);
        return row ? text(JSON.stringify(row), 200, "application/json") : text(JSON.stringify({ error: `No feedback #${id}.` }), 404, "application/json");
      }
      if (req.method === "POST" && item[2]) {
        if (!deliberate(req, url, "feedback-delete")) return text("Refused: send the header 'x-admin-action: feedback-delete' from the same site.", 403);
        if (!who.includes("@")) return text("Refused: sign in as a person to delete feedback; a service token cannot.", 403);
        if (!(await deleteFeedback(env.DB, id))) return text(`No feedback #${id}.`, 404);
        console.log(JSON.stringify({ event: "feedback-deleted", id, by: who }));
        return text(JSON.stringify({ deleted: id }), 200, "application/json");
      }
      if (req.method === "POST") {
        if (!deliberate(req, url, "feedback")) return text("Refused: send the header 'x-admin-action: feedback' from the same site.", 403);
        if (Number(req.headers.get("content-length") ?? 0) > MAX_EDIT_BYTES) return text(`Refused: an edit is at most ${MAX_EDIT_BYTES} bytes.`, 413);
        const body = await req.text();
        if (new TextEncoder().encode(body).length > MAX_EDIT_BYTES) return text(`Refused: an edit is at most ${MAX_EDIT_BYTES} bytes.`, 413);
        let edit;
        try {
          edit = parseEdit(JSON.parse(body), env.GITHUB_REPO);
        } catch (e) {
          return text(e instanceof SyntaxError ? 'Send JSON, e.g. {"status": "triaged"}.' : (e as Error).message, 400);
        }
        if (!(await updateFeedback(env.DB, id, edit, who))) return text(`No feedback #${id}.`, 404);
        return text(JSON.stringify(await getFeedback(env.DB, id)), 200, "application/json");
      }
    }

    if (req.method === "GET" && path.startsWith("/api/")) return handleApi(env.DB, path, url);
    return text("Not found", 404);
  },

  async scheduled(_event: ScheduledEvent, env: Env): Promise<void> {
    let cleanup: unknown;
    try {
      const removed = await removeOldTranscripts(env.DB);
      if (removed) console.log(JSON.stringify({ event: "feedback-transcripts-removed", count: removed }));
      await pruneSenders(env.DB);
    } catch (e) {
      cleanup = e;
      console.error(JSON.stringify({ event: "feedback-cleanup-failed", error: String(e) }));
    }
    // The dashboard's nightly numbers don't depend on feedback, so its failure is raised only after them.
    await collectAll(env, { runDays: 3 });
    if (cleanup) throw cleanup;
  },
};
