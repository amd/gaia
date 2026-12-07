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

const AD_TRACKER_DOMAINS = new Set([
  "0cf.io",
  "1rx.io",
  "33across.com",
  "360yield.com",
  "3lift.com",
  "nextmillmedia.com",
  "doubleclick.net",
  "googlesyndication.com",
  "googleadservices.com",
  "adnxs.com",
  "rubiconproject.com",
  "pubmatic.com",
  "openx.net",
  "casalemedia.com",
  "criteo.com",
  "criteo.net",
  "taboola.com",
  "outbrain.com",
  "sharethrough.com",
  "bidswitch.net",
  "rlcdn.com",
  "demdex.net",
  "krxd.net",
  "tapad.com",
  "bluekai.com",
  "scorecardresearch.com",
  "quantserve.com",
  "adsrvr.org",
  "crwdcntrl.net",
  "mathtag.com",
  "liadm.com",
  "id5-sync.com",
  "lijit.com",
  "contextweb.com",
  "gumgum.com",
  "indexww.com",
  "media.net",
  "smartadserver.com",
  "teads.tv",
  "triplelift.com",
  "yieldmo.com",
  "zeotap.com",
  "amazon-adsystem.com",
  "clarity.ms",
  "hotjar.com",
  "dotomi.com",
  "everesttech.net",
  "exelator.com",
  "eyeota.net",
  "ipredictive.com",
  "mookie1.com",
  "narrative.io",
  "nexac.com",
  "omnitagjs.com",
  "pippio.com",
  "pub.network",
  "rfihub.com",
  "richaudience.com",
  "rtbhouse.com",
  "samba.tv",
  "semasio.net",
  "simpli.fi",
  "sitescout.com",
  "spotxchange.com",
  "stickyadstv.com",
  "tappx.com",
  "tremorhub.com",
  "turn.com",
  "unrulymedia.com",
  "w55c.net",
  "onelink.me",
  "onetag-sys.com",
  "ortb.net",
  "otm-r.com",
  "adform.net",
  "adroll.com",
  "adsymptotic.com",
  "agkn.com",
  "alcmpn.com",
  "amgdgt.com",
  "btloader.com",
  "chango.com",
  "clean.gg",
  "company-target.com",
  "connatix.com",
  "dmxleo.com",
  "emxdgt.com",
  "fwmrm.net",
  "intentiq.com",
  "kargo.com",
  "liveintent.com",
  "mgid.com",
  "ml314.com",
  "outbrainimg.com",
  "owneriq.net",
  "presage.io",
  "pubmine.com",
  "quantcount.com",
  "revcontent.com",
  "rhythmone.com",
  "sonobi.com",
  "spot.im",
  "theadex.com",
  "tidaltv.com",
  "undertone.com",
  "zemanta.com",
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

function isIpAddressHost(host) {
  return /^\d+\.\d+\.\d+\.\d+$/.test(host) || host.includes(":");
}

function baseDomainOf(host) {
  if (!host || isIpAddressHost(host)) return host;
  const labels = host.split(".").filter(Boolean);
  if (labels.length <= 2) return labels.join(".");
  const lastTwo = `${labels[labels.length - 2]}.${labels[labels.length - 1]}`;
  if (MULTI_LABEL_TLDS.has(lastTwo) && labels.length >= 3) {
    return labels.slice(-3).join(".");
  }
  return labels.slice(-2).join(".");
}

function isNoiseCookieDomain(domain) {
  const normalized = normalizeCookieDomain(domain);
  if (!normalized) return false;
  if (isIpAddressHost(normalized)) return true;
  return AD_TRACKER_DOMAINS.has(baseDomainOf(normalized));
}

function compareGoogleFirst(a, b) {
  if (a === b) return 0;
  if (a === "google.com") return -1;
  if (b === "google.com") return 1;
  return 0;
}

module.exports = {
  AD_TRACKER_DOMAINS,
  AUTH_SESSION_COOKIE_NAMES,
  GOOGLE_AUTH_COOKIE_NAMES,
  MULTI_LABEL_TLDS,
  NON_AUTH_COOKIE_NAMES,
  NON_AUTH_COOKIE_PREFIXES,
  baseDomainOf,
  compareGoogleFirst,
  isLoggedOutCookie,
  isLoopbackCookieDomain,
  isNoiseCookieDomain,
  isNonAuthCookie,
  normalizeCookieDomain,
};
