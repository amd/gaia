// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

"use strict";

const MULTI_LABEL_TLDS = new Set([
  "co.uk", "org.uk", "gov.uk", "ac.uk", "me.uk",
  "com.au", "net.au", "org.au", "edu.au",
  "co.jp", "ne.jp", "or.jp", "ac.jp",
  "co.nz", "co.kr", "co.in", "com.br", "com.cn", "com.mx", "com.sg", "com.tw", "com.hk",
  "github.io", "vercel.app", "netlify.app", "pages.dev", "appspot.com",
]);

const NON_AUTH_COOKIE_NAMES = new Set([
  "nid", "aec", "socs", "enid", "__secure-enid", "1p_jar", "consent", "otz", "dv",
  "__host-gaps", "gaps", "lsolh", "search_samesite", "uule", "cgic", "smsv",
  "_ga", "_gid", "_gat", "_gcl_au", "_fbp", "_fbc", "_uetsid", "_uetvid", "_clck", "_clsk",
  "hubspotutk", "__hstc", "__hssc", "__hssrc",
  "__cf_bm", "cf_clearance", "_cfuvid", "__cflb", "aws-waf-token", "ak_bmsc", "bm_sz",
  "_abck", "datadome", "reese84", "__ddg1_", "__ddg2_",
  "csrftoken", "csrf_token", "_csrf", "xsrf-token",
  "cookie_consent", "cookieconsent_status", "optanonconsent", "optanonalertboxclosed", "euconsent-v2",
  "_octo", "_device_id", "color_mode", "preferred_color_mode", "tz",
]);

const NON_AUTH_COOKIE_PREFIXES = [
  /^_ga_/,
  /^_gat_/,
  /^_gcl_/,
  /^_hj/,
  /^_pk_/,
  /^__utm/,
  /^ajs_/,
  /^__hs/,
  /^_px\d*(?:$|_)/,
  /^_pxde$/,
  /^_pxvid$/,
  /^incap_ses_/,
  /^visid_incap_/,
  /^ph_/i,
];

const AUTH_SESSION_COOKIE_NAMES = new Set([
  "user_session",
  "__host-user_session_same_site",
  "dotcom_user",
]);

const GOOGLE_AUTH_COOKIE_NAMES = new Set([
  "sid", "hsid", "ssid", "apisid", "sapisid",
  "__secure-1psid", "__secure-3psid", "__secure-1papisid", "__secure-3papisid",
]);

function isLoggedOutCookie(cookie) {
  if (!cookie) return false;
  const name = String(cookie.name || "").trim().toLowerCase();
  if (name !== "logged_in" || typeof cookie.value !== "string") return false;
  const val = cookie.value.trim().toLowerCase();
  return val === "no" || val === "false" || val === "0";
}

function isNonAuthCookie(cookie) {
  const name = String(cookie.name || "").trim().toLowerCase();
  if (!name) return false;
  if (NON_AUTH_COOKIE_NAMES.has(name)) return true;
  if (NON_AUTH_COOKIE_PREFIXES.some((re) => re.test(name))) return true;
  if (
    /(^|[-_.])(csrf|xsrf)[-_]?token$/i.test(name) ||
    /(?:csrf|xsrf)token/i.test(name) ||
    /^__(?:host|secure)-(?:next-auth|authjs)\.(?:csrf-token|callback-url)$/i.test(name)
  ) {
    return true;
  }
  return isLoggedOutCookie(cookie);
}

function normalizeCookieDomain(raw) {
  return String(raw || "").trim().toLowerCase().replace(/^\.+/, "").replace(/\.+$/, "");
}

function isLoopbackCookieDomain(domain) {
  return domain === "localhost" || domain.endsWith(".localhost") || domain === "127.0.0.1" || domain === "::1" || domain === "[::1]";
}

function baseDomainOf(host) {
  if (!host || /^\d+\.\d+\.\d+\.\d+$/.test(host) || host.includes(":")) return host;
  const labels = host.split(".").filter(Boolean);
  if (labels.length <= 2) return labels.join(".");
  const lastTwo = `${labels[labels.length - 2]}.${labels[labels.length - 1]}`;
  if (MULTI_LABEL_TLDS.has(lastTwo) && labels.length >= 3) {
    return labels.slice(-3).join(".");
  }
  return labels.slice(-2).join(".");
}

module.exports = {
  AUTH_SESSION_COOKIE_NAMES,
  GOOGLE_AUTH_COOKIE_NAMES,
  MULTI_LABEL_TLDS,
  NON_AUTH_COOKIE_NAMES,
  NON_AUTH_COOKIE_PREFIXES,
  baseDomainOf,
  isLoggedOutCookie,
  isLoopbackCookieDomain,
  isNonAuthCookie,
  normalizeCookieDomain,
};
