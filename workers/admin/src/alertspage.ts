// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The Alerts page: what needs attention across every page, its history, and the options for each rule. */

import { infoBtn, shell } from "./page";

const ALERTS_JS = String.raw`
var INFO={
'a-open':['Open alerts','Every condition the rules found at the last check and still find. Red needs action; amber is worth a look. An alert closes by itself at the first check that no longer finds it. Mute hides one alert from the count and from the webhook for 7 days without closing it.'],
'a-resolved':['Resolved','Alerts that closed in the last 30 days, with how long each was open. History is kept for 180 days.'],
'a-rules':['What is watched','Every rule, the page it belongs to and when it fires. Rules look at the last __WINDOW__ days unless they say otherwise, and use the same cut-offs as the cards on each page. Turn a rule off to stop it raising alerts; turn Send off to keep it on the dashboard but out of the webhook. Only red alerts are ever sent.'],
'a-sources':['Data sources','The last result of each nightly data source. A failing or stale source raises an alert, because every number that depends on it is out of date.'],
'a-check':['Alert check','The rules are checked at the end of every data collection (nightly at 03:17 UTC) and when you press Check now. A check that cannot read a page’s data leaves that page’s alerts as they were and reports the failure here.']};
var PAGES={data:['Data','/admin/alerts#sources'],users:['Users','/admin'],growth:['Growth','/admin/growth'],developers:['Developers','/admin/developers'],ci:['CI','/admin/ci'],evals:['Evals','/admin/evals']};
var SEV={bad:['Red','var(--bad)'],warn:['Amber','var(--warn)']};
function when(iso){return iso?esc(iso.slice(0,16).replace('T',' ')):'—';}
function age(a,b){var d=(Date.parse(b||new Date().toISOString())-Date.parse(a))/864e5;return ddur(Math.max(d,1/1440));}
function pageLink(p){var x=PAGES[p]||[p,'/admin'];return '<a href="'+x[1]+'">'+esc(x[0])+'</a>';}
function sev(s){var x=SEV[s]||[s,'var(--mute)'];return '<span class="st"><span class="dot" style="background:'+x[1]+'"></span>'+x[0]+'</span>';}
function say(msg,bad){el('errors').innerHTML=msg?'<div class="banner"'+(bad?'':' style="border-left-color:var(--good)"')+'>'+esc(msg)+'</div>':'';}
function post(path,body){return fetch('/admin'+path,{method:'POST',headers:{'content-type':'application/json','x-admin-action':'alerts'},body:JSON.stringify(body||{})}).then(function(r){return r.text().then(function(t){if(!r.ok)throw new Error(t||('HTTP '+r.status));return t;});});}
function act(path,body,done){say('');return post(path,body).then(function(t){return loadAlerts().then(function(){draw();if(done)say(done(t));});}).catch(function(e){say(e.message,true);});}

function drawSummary(){var a=D.alerts,bad=0,warn=0,muted=0;a.open.forEach(function(x){if(x.mutedUntil)muted++;else if(x.severity==='bad')bad++;else warn++;});
  var c=a.check,hook=a.webhook;
  var cell=function(label,value,sub,cls){return '<div class="card kpi'+(cls?' lv-'+cls:'')+'"><div class="kl">'+label+'</div><div class="kv num'+(cls==='bad'?' bad':cls==='warn'?' warnc':'')+'">'+value+'</div><div class="ks">'+facts(sub)+'</div></div>';};
  el('ov').innerHTML=strip(cell('Red',fmt(bad),'need action',bad?'bad':c?'good':'')
   +cell('Amber',fmt(warn),'worth a look',warn?'warn':c?'good':'')
   +cell('Muted',fmt(muted),'hidden from the count and the webhook','')
   +cell('Last check'+info('a-check'),c?esc(c.finished_at.slice(5,16).replace('T',' ')):'never',c?(c.ok?'UTC · every rule checked':'UTC · some rules could not be checked'):'runs with the next collection',!c||a.stale||!c.ok?'bad':'good')
   +cell('Webhook',hook.error?'misconfigured':hook.on?esc(hook.format):'off',hook.error?esc(hook.error):hook.on?'red alerts are sent when they open and when they resolve':'alerts show on the dashboard only; set ALERT_WEBHOOK_URL to send them (see README)',hook.error?'bad':''));
  var notes=[];
  if(!c)notes.push('Alerts have not been checked yet. They are checked at the end of each data collection; press Check now to run the rules on the data already collected.');
  else if(a.stale)notes.push('The last alert check was '+when(c.finished_at)+' UTC, more than '+a.staleHours+' hours ago, so this list is out of date. The nightly collection has probably stopped: check the Worker’s cron trigger.');
  if(c&&!c.ok)notes.push('The last check could not finish: '+c.detail);
  el('notes').innerHTML=notes.map(function(n){return '<div class="banner" style="border-left-color:var(--bad)">'+esc(n)+'</div>';}).join('');}

function drawOpen(){var a=D.alerts,box=el('open');
  if(!a.open.length){box.innerHTML='<div class="empty">'+(a.check?'Nothing needs attention.':'No check has run yet.')+'</div>';return;}
  box.innerHTML='<div class="scroll" style="max-height:none"><table><tr><th>Level</th><th>Page</th><th>Alert</th><th>Detail</th><th class="n">Open for</th><th>Since (UTC)</th><th>Sent</th><th></th></tr>'
   +a.open.map(function(x){var m=x.mutedUntil;return '<tr'+(m?' style="opacity:.55"':'')+'><td data-v="'+(x.severity==='bad'?0:1)+'">'+sev(x.severity)+'</td><td>'+pageLink(x.page)+'</td><td style="white-space:normal;min-width:220px"><a href="'+esc(x.href)+'"><b>'+esc(x.title)+'</b></a></td><td style="white-space:normal;min-width:260px;color:var(--ink2)">'+esc(x.detail)+'</td><td class="n" data-v="'+(Date.now()-Date.parse(x.first_seen))+'">'+age(x.first_seen)+'</td><td>'+when(x.first_seen)+'</td><td>'+(x.notified_at?'<span title="Sent to the webhook '+when(x.notified_at)+' UTC">✓</span>':'')+'</td>'
     +'<td><button type="button" class="chip" data-mute="'+esc(x.key)+'" data-days="'+(m?0:7)+'" title="'+(m?'Muted until '+when(m)+' UTC':'Hide from the count and the webhook for 7 days')+'">'+(m?'Unmute':'Mute 7 days')+'</button></td></tr>';}).join('')+'</table></div>';
  box.querySelectorAll('[data-mute]').forEach(function(b){b.addEventListener('click',function(){act('/api/alerts/mute',{key:b.getAttribute('data-mute'),days:Number(b.getAttribute('data-days'))});});});}

function drawResolved(){var a=D.alerts,box=el('resolved');
  box.innerHTML=a.resolved.length?'<div class="scroll"><table><tr><th>Level</th><th>Page</th><th>Alert</th><th>Opened (UTC)</th><th>Resolved (UTC)</th><th class="n">Was open</th></tr>'
   +a.resolved.map(function(x){return '<tr><td>'+sev(x.severity)+'</td><td>'+pageLink(x.page)+'</td><td class="trunc" style="max-width:520px" title="'+esc(x.detail)+'">'+esc(x.title)+'</td><td>'+when(x.first_seen)+'</td><td>'+when(x.resolved_at)+'</td><td class="n" data-v="'+(Date.parse(x.resolved_at)-Date.parse(x.first_seen))+'">'+age(x.first_seen,x.resolved_at)+'</td></tr>';}).join('')+'</table></div>'
   :'<div class="empty">Nothing was resolved in the last 30 days.</div>';}

/* One fold per page, so forty rules read as six lines; a fold you opened stays open after a change. */
var OPENG={};
function drawRules(){var a=D.alerts,box=el('rules'),openBy={},by={},order=[];a.open.forEach(function(x){openBy[x.rule]=(openBy[x.rule]||0)+1;});
  a.rules.forEach(function(r){if(!by[r.page]){by[r.page]=[];order.push(r.page);}by[r.page].push(r);});
  box.innerHTML=order.map(function(p){var rs=by[p],off=rs.filter(function(r){return !r.enabled;}).length,quiet=rs.filter(function(r){return r.enabled&&!r.notify;}).length,n=rs.reduce(function(t,r){return t+(openBy[r.id]||0);},0);
    return '<details class="grp" data-grp="'+esc(p)+'"'+(OPENG[p]?' open':'')+'><summary><b>'+esc((PAGES[p]||[p])[0])+'</b><span class="ks">'+plural(rs.length,'rule')+(off?', '+off+' off':', all on')+(quiet?', '+quiet+' not sent':'')+'</span>'+(n?'<span class="ks warnc">'+plural(n,'open alert')+'</span>':'')+'</summary>'
     +'<div class="scroll" style="max-height:none"><table><tr><th>Rule</th><th>Fires when</th><th class="n">Open</th><th>On</th><th>Send</th></tr>'
   +rs.map(function(r){return '<tr'+(r.enabled?'':' style="opacity:.55"')+'><td style="white-space:normal;min-width:150px"><b>'+esc(r.title)+'</b></td><td style="white-space:normal;min-width:260px;color:var(--ink2)">'+esc(r.what)+'</td><td class="n">'+(openBy[r.id]||'')+'</td>'
     +'<td data-v="'+(r.enabled?1:0)+'"><label class="chk"><input type="checkbox" data-rule="'+esc(r.id)+'" data-f="enabled"'+(r.enabled?' checked':'')+' aria-label="'+esc(r.title)+': on"></label></td>'
     +'<td data-v="'+(r.notify?1:0)+'"><label class="chk"><input type="checkbox" data-rule="'+esc(r.id)+'" data-f="notify"'+(r.notify?' checked':'')+(r.enabled?'':' disabled')+' aria-label="'+esc(r.title)+': send to the webhook"></label></td></tr>';}).join('')+'</table></div></details>';}).join('');
  box.querySelectorAll('[data-grp]').forEach(function(d){d.addEventListener('toggle',function(){OPENG[d.getAttribute('data-grp')]=d.open;});});
  box.querySelectorAll('[data-rule]').forEach(function(c){c.addEventListener('change',function(){var id=c.getAttribute('data-rule'),r=a.rules.filter(function(x){return x.id===id;})[0],b={rule:id,enabled:r.enabled,notify:r.notify};b[c.getAttribute('data-f')]=c.checked;
    act('/api/alerts/rule',b,function(){return b.enabled?'':'Rule turned off. Its open alerts close at the next check.';});});});}

function drawSources(){var a=D.alerts,box=el('sources-t');
  box.innerHTML=a.sources.length?'<div class="scroll" style="max-height:none"><table><tr><th>Source</th><th>Last run (UTC)</th><th>Result</th></tr>'+a.sources.map(function(l){return '<tr><td>'+esc(l.source)+'</td><td>'+when(l.finished_at)+'</td><td class="'+(l.ok?'':'bad')+'" style="white-space:normal">'+folded((l.ok?'':'Failed: ')+l.detail)+'</td></tr>';}).join('')+'</table></div>':'<div class="empty">No data collected yet.</div>';}

function draw(){var a=D.alerts;if(!a){el('ov').innerHTML='<div class="card empty">Could not load alerts.</div>';return;}
  drawSummary();drawOpen();drawResolved();drawRules();drawSources();
  if(location.hash&&!draw.h){draw.h=1;var t=el(location.hash.slice(1));if(t)t.scrollIntoView({behavior:'instant'});}}
el('theme').addEventListener('click',function(){var t=document.documentElement.dataset.theme==='dark'?'light':'dark';document.documentElement.dataset.theme=t;try{localStorage.setItem('gaia-admin-theme',t);}catch(e){}});
el('check').addEventListener('click',function(){var b=el('check');b.disabled=true;b.textContent='Checking…';act('/api/alerts/check',{},function(t){return 'Checked: '+t;}).then(function(){b.disabled=false;b.textContent='Check now';});});
ALERTS_READY.then(draw);
`;

export function renderAlertsPage(windowDays: number): string {
  const body = `
<div id="notes"></div>
<div id="ov"><div class="skel"></div></div>
<section class="stack">
<div class="card"><div class="ch"><span class="t">Open alerts${infoBtn("a-open", "Open alerts")}</span><span class="spacer"></span><button type="button" class="toggle" id="check" title="Run every rule now on the data already collected">Check now</button><span class="d">Red first, then newest. Each links to the number behind it.</span></div><div id="open"><div class="skel"></div></div></div>
<div class="card"><div class="ch"><span class="t">Resolved${infoBtn("a-resolved", "Resolved alerts")}</span><span class="d">Closed in the last 30 days.</span></div><div id="resolved"></div></div>
</section>
<section class="stack"><div class="head"><h2>Options</h2></div>
<div class="card"><div class="ch"><span class="t">What is watched${infoBtn("a-rules", "What is watched")}</span><span class="d">Turn a rule off, or keep it on the dashboard but out of the webhook.</span></div><div id="rules"></div></div>
<div class="card" id="sources"><div class="ch"><span class="t">Data sources${infoBtn("a-sources", "Data sources")}</span><span class="d">The last result of each nightly source.</span></div><div id="sources-t"></div></div>
</section>`;
  return shell(
    "alerts",
    "Alerts",
    "What needs attention across every page. Checked after every collection.",
    body,
    ALERTS_JS.replace("__WINDOW__", String(windowDays)),
  );
}
