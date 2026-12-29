// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The Feedback page: what people sent from the GAIA apps, and the controls to triage it.
 * Every value a sender wrote reaches the page as JSON and goes through esc() before it
 * touches the DOM; nothing they sent is ever put into a script or an attribute unescaped.
 * Attached images are shown as images from their own route; documents are only links to save.
 */

import { INFO_COMMON, infoBtn, seg, shell } from "./page";
import { TRANSCRIPT_DAYS } from "./feedback";

const FEEDBACK_CSS = String.raw`
.fb-bar{padding:10px 16px;margin-bottom:14px;display:flex;gap:10px 16px;flex-wrap:wrap;align-items:center}
.fb-bar input[type=search]{flex:1 1 220px;min-width:0;font:inherit;font-size:13px;padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink)}
.fb-split{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(320px,1fr);gap:14px;align-items:start}
.fb-list{max-height:640px;overflow:auto;scrollbar-width:thin}
.fb-list tr[data-id]{cursor:pointer}.fb-list tr[data-id]:hover td{background:var(--surface2)}
.fb-list tr[aria-selected=true] td{background:var(--accent-soft)}
.fb-prev{max-width:180px;overflow:hidden;text-overflow:ellipsis;text-align:start}.fb-list td,.fb-list th{padding:6px 8px}
.fb-detail{padding:16px 18px;position:sticky;top:130px}
.fb-msg{white-space:pre-wrap;word-break:break-word;font-size:14px;line-height:1.55;margin:10px 0 14px;padding:12px 14px;border-radius:10px;background:var(--surface2)}
.fb-meta td{white-space:normal;word-break:break-word}.fb-meta td:first-child{color:var(--mute);width:130px}
.fb-tr{unicode-bidi:plaintext;white-space:pre-wrap;word-break:break-word;font:12px/1.5 "JetBrains Mono",Consolas,monospace;max-height:420px;overflow:auto;margin:8px 0 0;padding:10px 12px;border-radius:8px;background:var(--surface2)}
.fb-files{display:flex;flex-wrap:wrap;gap:10px;margin:10px 0;padding:0;list-style:none}
.fb-files li{max-width:180px;font-size:12px;word-break:break-word;color:var(--ink2)}
.fb-files img{display:block;max-width:180px;max-height:140px;border:1px solid var(--line);border-radius:8px;margin-bottom:4px}
.fb-form{display:grid;grid-template-columns:110px minmax(0,1fr);gap:8px 12px;align-items:center;margin-top:16px}
.fb-form textarea,.fb-form input{font:inherit;font-size:13px;padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);width:100%}
.fb-form textarea{min-height:70px;resize:vertical}
.fb-form label{color:var(--ink2);font-size:12.5px}
.fb-actions{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-top:14px}
.fb-btn{border:1px solid var(--accent-dim);background:var(--accent-soft);color:var(--accent);border-radius:9px;padding:6px 14px;font:inherit;font-size:13px;font-weight:600;cursor:pointer}
.fb-btn[disabled]{opacity:.5;cursor:default}
.fb-btn.danger{border-color:var(--line);background:none;color:var(--bad);font-weight:500}
.fb-link{color:var(--accent);font-size:13px}
.fb-pill{display:inline-block;border-radius:999px;padding:1px 8px;font-size:11.5px;border:1px solid var(--line);color:var(--ink2)}
.fb-pill.bug{color:var(--bad);border-color:currentColor}.fb-pill.idea{color:var(--s1);border-color:currentColor}.fb-pill.comment{color:var(--s5);border-color:currentColor}
.fb-pill.new{color:var(--warn);border-color:currentColor;font-weight:600}
@media(max-width:960px){.fb-split{grid-template-columns:1fr}.fb-detail{position:static}}
`;

const FEEDBACK_JS = String.raw`
var INFO={` + INFO_COMMON + String.raw`
'fb-new':['Waiting for triage','Feedback still marked New, across all time whatever the range, and how long the oldest has waited. Triage means reading it and setting a status. Green: the oldest is under 2 days old. Amber: 2 to 7 days. Red: older.'],
'fb-recv':['Received','Feedback received in the selected range, spam left out.'],
'fb-bug':['Bugs','Feedback the sender or a maintainer marked as a bug, in the selected range, spam left out.'],
'fb-idea':['Ideas','Feedback marked as an idea or request, in the selected range, spam left out.'],
'fb-comment':['Comments','Feedback marked as a general comment, neither a bug nor an idea, in the selected range, spam left out.'],
'fb-tr':['With a chat or logs','Feedback where the sender chose to include the chat, GAIA’s recent logs, or both (reports sent from an error offer the logs). Both, and the reply address, are deleted __DAYS__ days after they arrive; the message stays.'],
'fb-trend':['Feedback over time','Feedback received per period, by kind, spam left out.'],
'fb-list':['Feedback','Newest first, filtered by the status, kind and search above. Click a row to read and triage it.']};
var REPO=__REPO__;
var P={status:pick(qs.get('status'),['open','new','triaged','resolved','wontfix','spam','all'],'open'),kind:pick(qs.get('kind'),['','bug','idea','comment','none'],''),q:qs.get('q')||'',id:Number(qs.get('id'))||0};
var KLAB={bug:'Bug',idea:'Idea',comment:'Comment',none:'Unlabeled'},SLAB={'new':'New',triaged:'Triaged',resolved:'Resolved',wontfix:'Won’t fix',spam:'Spam'};
var KCOL={bug:'var(--bad)',idea:'var(--s1)',comment:'var(--s5)',none:'var(--neutral)'};
var CUR=null,BUSY=false;
function fq(){return 'status='+encodeURIComponent(P.status)+'&kind='+encodeURIComponent(P.kind)+'&q='+encodeURIComponent(P.q);}
function jobs(){return [['feedback','/api/feedback?'+fq()]];}
function sync(){setUrl({status:P.status!=='open'?P.status:'',kind:P.kind,q:P.q,id:P.id?String(P.id):''});}
function when(iso){return iso?esc(iso.replace('T',' ').slice(0,16))+' UTC':'—';}
function ago(iso){var h=(Date.now()-Date.parse(iso))/36e5;return h<1?'under an hour':h<48?Math.round(h)+' hours':Math.round(h/24)+' days';}
function kindPill(k){return k?'<span class="fb-pill '+esc(k)+'">'+esc(KLAB[k]||k)+'</span>':'<span class="fb-pill">'+KLAB.none+'</span>';}
function statusPill(s){return '<span class="fb-pill '+esc(s)+'">'+esc(SLAB[s]||s)+'</span>';}
function post(path,action,body){return fetch('/admin'+path,{method:'POST',headers:{'content-type':'application/json','x-admin-action':action},body:JSON.stringify(body||{})})
  .then(function(r){return r.text().then(function(t){if(!r.ok)throw new Error(t||('HTTP '+r.status));return t?JSON.parse(t):{};});});}

function drawFilters(){document.querySelectorAll('[data-fs]').forEach(function(b){b.setAttribute('aria-pressed',String(b.dataset.fs===P.status));});
  document.querySelectorAll('[data-fk]').forEach(function(b){b.setAttribute('aria-pressed',String(b.dataset.fk===P.kind));});
  var q=el('fb-q');if(document.activeElement!==q)q.value=P.q;}

function drawKpis(){var f=D.feedback;if(!f){el('ov').innerHTML='';return;}
  var by={},st={},tot=0;f.counts.forEach(function(c){st[c.status]=(st[c.status]||0)+c.n;if(c.status==='spam')return;by[c.kind]=(by[c.kind]||0)+c.n;tot+=c.n;});
  var age=f.oldestNewAt?(Date.now()-Date.parse(f.oldestNewAt))/864e5:null,h='';
  h+=kpi('fb-new','Waiting for triage',fmt(f.newCount),f.oldestNewAt?'the oldest has waited '+ago(f.oldestNewAt):'nothing marked New',age==null?'good':level(age,{good:2,warn:7,higher:false}),age==null?'nothing waiting for triage':plural(f.newCount,'item')+' New; the oldest has waited '+ago(f.oldestNewAt));
  h+=kpi('fb-recv','Received',fmt(tot),rangeText()+(st.spam?' · '+plural(st.spam,'spam item')+' left out':''),'');
  h+=kpi('fb-bug','Bugs',fmt(by.bug||0),'','');
  h+=kpi('fb-idea','Ideas',fmt(by.idea||0),'','');
  h+=kpi('fb-comment','Comments',fmt(by.comment||0),by.none?plural(by.none,'unlabeled item')+' besides':'','');
  var withTr=f.items.filter(function(r){return r.has_transcript;}).length,withLogs=f.items.filter(function(r){return r.has_logs;}).length;
  h+=kpi('fb-tr','With a chat or logs',fmt(f.items.filter(function(r){return r.has_transcript||r.has_logs;}).length),fmt(withTr)+' with the chat, '+fmt(withLogs)+' with logs, of the '+plural(f.items.length,'item')+' listed','');
  el('ov').innerHTML='<div class="strip">'+h+'</div>';}

function drawTrend(){var f=D.feedback;if(!f){emptyBox('fb-trend','Could not load feedback.');return;}
  var days={};f.daily.forEach(function(r){var d=days[r.day]||(days[r.day]={day:r.day,bug:0,idea:0,comment:0,none:0});d[r.kind]=(d[r.kind]||0)+r.n;});
  var rows=Object.keys(days).sort().map(function(k){return days[k];});
  if(!rows.length){emptyBox('fb-trend','No feedback received in this range.');return;}
  var x=series(rows,{bug:'sum',idea:'sum',comment:'sum',none:'sum'});
  chart('fb-trend',{keys:x.b.map(function(r){return r.key;}),gran:x.g,type:'bar',stacked:true,title:'Feedback received',h:200,
    series:['bug','idea','comment','none'].map(function(k){return {name:KLAB[k],color:KCOL[k],vals:x.b.map(function(r){return r[k];})};})});}

function drawList(){var f=D.feedback,box=el('fb-list');if(!f){box.innerHTML='<div class="empty">Could not load feedback.</div>';return;}
  el('fb-count').textContent=f.items.length?plural(f.items.length,'item')+(f.truncated?' shown; narrow the filters to see the rest':''):'';
  if(!f.items.length){box.innerHTML='<div class="empty">No feedback matches these filters in this range.</div>';return;}
  box.innerHTML='<table><tr><th>Received</th><th>Kind</th><th>Status</th><th>Message</th><th>Version</th><th>OS</th><th title="The chat, GAIA’s logs or the PC’s specs and settings, or files">Attached</th></tr>'+f.items.map(function(r){
    return '<tr data-id="'+r.id+'" tabindex="0" aria-selected="'+(r.id===P.id)+'"><td data-v="'+esc(r.created_at)+'" title="'+esc(r.created_at.replace('T',' ').slice(0,16))+' UTC">'+shortLab(r.created_at.slice(0,10),'day')+' '+esc(r.created_at.slice(11,16))+'</td><td>'+kindPill(r.kind)+'</td><td>'+statusPill(r.status)+'</td>'
      +'<td class="fb-prev" dir="auto" title="'+esc(r.message)+'">'+esc(r.message.replace(/\s+/g,' '))+'</td><td class="mono">'+esc(r.app_version||'—')+'</td><td title="'+esc(r.os||'')+'">'+esc(r.os?r.os.split(' ')[0]:'—')+'</td><td>'+[r.has_transcript?'Chat':'',r.has_logs?'Logs':'',r.has_system?'PC':'',r.file_count?plural(r.file_count,'file'):''].filter(Boolean).join(', ')+'</td></tr>';}).join('')+'</table>';
  box.querySelectorAll('tr[data-id]').forEach(function(tr){var open=function(){select(Number(tr.getAttribute('data-id')));};tr.addEventListener('click',open);
    tr.addEventListener('keydown',function(e){if(e.key==='Enter'||e.key===' '){e.preventDefault();open();}});});}

function select(id){P.id=id;sync();document.querySelectorAll('#fb-list tr[data-id]').forEach(function(tr){tr.setAttribute('aria-selected',String(Number(tr.getAttribute('data-id'))===id));});
  if(!id){CUR=null;drawDetail();return;}
  el('fb-detail').innerHTML='<div class="skel" style="height:240px"></div>';
  api('/api/feedback/'+id).then(function(r){if(P.id!==id)return;CUR=r;drawDetail();}).catch(function(e){if(P.id!==id)return;CUR=null;el('fb-detail').innerHTML='<div class="empty">Could not load feedback #'+id+': '+esc(e.message)+'</div>';});}

// By code point: half an emoji makes encodeURIComponent throw.
function clip(s,n){return Array.from(s).slice(0,n).join('');}
function sizeText(n){return n<1000?n+' B':n<1e6?Math.round(n/1000)+' KB':(n/1e6).toFixed(1)+' MB';}
function fileList(r){if(!r.files||!r.files.length)return '';
  return '<p class="ks">Files, as sent · deleted '+__DAYS__+' days after they arrived. Open documents with care: anyone can send one.</p><ul class="fb-files">'+r.files.map(function(f){
    var href='/admin/api/feedback/'+Number(r.id)+'/files/'+Number(f.id),name='<bdi>'+esc(f.name)+'</bdi> ('+sizeText(Number(f.size))+')';
    return '<li>'+(['png','jpeg','webp'].indexOf(f.kind)>=0?'<a class="fb-link" href="'+href+'" target="_blank" rel="noopener"><img src="'+href+'" loading="lazy" alt="'+esc(f.name)+'">'+name+'</a>':'<a class="fb-link" href="'+href+'" download>'+name+'</a>')+'</li>';}).join('')+'</ul>';}
function issueLink(r){var lines=[r.message,'','---','Reported from the app as feedback #'+r.id+' ('+(KLAB[r.kind||'none'])+').'];
  [['GAIA',r.app_version],['System',r.os],['Model',r.model],['Harness',r.harness],['Sent from',r.surface]].forEach(function(m){if(m[1])lines.push('- '+m[0]+': '+m[1]);});
  if(r.files&&r.files.length)lines.push('- Attached: '+plural(r.files.length,'file')+', on the admin dashboard only');
  var title=clip(r.message.replace(/\s+/g,' '),80),body=clip(lines.join('\n'),6000);
  return 'https://github.com/'+REPO+'/issues/new?title='+encodeURIComponent(title)+'&body='+encodeURIComponent(body);}

function drawDetail(){var box=el('fb-detail'),r=CUR;
  if(!r){box.innerHTML='<div class="empty">Select feedback on the left to read and triage it.</div>';return;}
  var meta=[['Received',when(r.created_at)],['App version',esc(r.app_version||'—')],['System',esc(r.os||'—')],['Model',esc(r.model||'—')],['Harness',esc(r.harness||'—')],
    ['Sent from',esc(r.surface||'—')],['Reply to',r.email?'<a href="mailto:'+encodeURIComponent(r.email)+'">'+esc(r.email)+'</a>':'Not given']];
  if(r.updated_at)meta.push(['Last triaged',when(r.updated_at)+' by '+esc(r.updated_by||'?')]);
  var tr=r.transcript!=null?'<details><summary>Chat ('+fmt(r.transcript.length)+' characters) · deleted '+__DAYS__+' days after it arrived</summary><pre class="fb-tr">'+esc(r.transcript)+'</pre></details>'
    :r.transcript_removed_at?'<p class="ks">The reply address and anything attached were deleted on '+when(r.transcript_removed_at)+', '+__DAYS__+' days after they arrived.</p>':'<p class="ks">The sender did not include the chat.</p>';
  if(r.logs!=null)tr+='<details><summary>GAIA’s logs ('+fmt(r.logs.length)+' characters) · deleted '+__DAYS__+' days after they arrived</summary><pre class="fb-tr">'+esc(r.logs)+'</pre></details>';
  else if(!r.transcript_removed_at)tr+='<p class="ks">No logs were included.</p>';
  if(r.system!=null)tr+='<details><summary>PC specs and GAIA settings ('+fmt(r.system.length)+' characters) · deleted '+__DAYS__+' days after they arrived</summary><pre class="fb-tr">'+esc(r.system)+'</pre></details>';
  tr+=fileList(r);
  var opt=function(list,labels,cur,blank){return (blank?'<option value=""'+(cur?'':' selected')+'>'+blank+'</option>':'')+list.map(function(v){return '<option value="'+v+'"'+(v===cur?' selected':'')+'>'+esc(labels[v])+'</option>';}).join('');};
  box.innerHTML='<div class="kl">Feedback #'+r.id+'</div><div style="margin-top:6px">'+kindPill(r.kind)+' '+statusPill(r.status)+'</div>'
    +'<div class="fb-msg" dir="auto">'+esc(r.message)+'</div>'+tr
    +'<table class="fb-meta" style="margin-top:12px">'+meta.map(function(m){return '<tr><td>'+m[0]+'</td><td>'+m[1]+'</td></tr>';}).join('')+'</table>'
    +'<form class="fb-form" id="fb-form"><label for="fb-status">Status</label><select id="fb-status">'+opt(D.feedback.statuses,SLAB,r.status)+'</select>'
    +'<label for="fb-kind">Kind</label><select id="fb-kind">'+opt(D.feedback.kinds,KLAB,r.kind,'Unlabeled')+'</select>'
    +'<label for="fb-note">Note</label><textarea id="fb-note" maxlength="4000" placeholder="For the team: what you found, who is on it">'+esc(r.note||'')+'</textarea>'
    +'<label for="fb-issue">Linked issue</label><input id="fb-issue" type="url" placeholder="https://github.com/'+esc(REPO)+'/issues/123" value="'+esc(r.issue_url||'')+'"></form>'
    +'<div class="fb-actions"><button type="button" class="fb-btn" id="fb-save">Save</button>'
    +(r.issue_url?'<a class="fb-link" href="'+esc(r.issue_url)+'" target="_blank" rel="noopener">Open linked issue</a>':'<a class="fb-link" href="'+esc(issueLink(r))+'" target="_blank" rel="noopener" title="Opens a pre-filled issue with the message and system details; the chat, logs, files and email are left out. Check it for anything private first">Draft a GitHub issue</a>')
    +'<span class="spacer"></span><button type="button" class="fb-btn danger" id="fb-del">Delete permanently</button></div><div id="fb-msg" role="status" class="ks" style="margin-top:8px"></div>';
  el('fb-save').addEventListener('click',save);el('fb-form').addEventListener('submit',function(e){e.preventDefault();save();});
  el('fb-del').addEventListener('click',remove);}

function say(msg,cls){var m=el('fb-msg');if(m){m.className='ks'+(cls?' '+cls:'');m.textContent=msg;}}
function save(){if(BUSY||!CUR)return;var id=CUR.id;BUSY=true;el('fb-save').disabled=true;say('Saving…');
  post('/api/feedback/'+id,'feedback',{status:el('fb-status').value,kind:el('fb-kind').value||null,note:el('fb-note').value,issue_url:el('fb-issue').value})
    .then(function(r){BUSY=false;if(P.id!==id)return;CUR=r;drawDetail();say('Saved.','good');load(jobs(),render);})
    .catch(function(e){BUSY=false;var b=el('fb-save');if(b)b.disabled=false;say('Not saved: '+e.message,'bad');});}
function remove(){if(BUSY||!CUR)return;var id=CUR.id;
  if(!confirm('Delete feedback #'+id+' and everything attached to it permanently? This cannot be undone.'))return;
  BUSY=true;say('Deleting…');post('/api/feedback/'+id+'/delete','feedback-delete')
    .then(function(){BUSY=false;P.id=0;CUR=null;sync();drawDetail();load(jobs(),render);})
    .catch(function(e){BUSY=false;say('Not deleted: '+e.message,'bad');});}

function render(){ATTN=[];syncShell();drawFilters();drawKpis();drawTrend();drawList();drawAttention();
  el('status').textContent='Feedback is stored as it arrives from the GAIA apps; anything attached and the reply address are deleted '+__DAYS__+' days after they arrive.';el('fresh').textContent='';}

document.querySelectorAll('[data-fs]').forEach(function(b){b.addEventListener('click',function(){P.status=b.dataset.fs;sync();load(jobs(),render);});});
document.querySelectorAll('[data-fk]').forEach(function(b){b.addEventListener('click',function(){P.kind=b.dataset.fk;sync();load(jobs(),render);});});
var qt;el('fb-q').addEventListener('input',function(e){clearTimeout(qt);qt=setTimeout(function(){P.q=e.target.value.trim();sync();load(jobs(),render);},300);});
boot(jobs,render);
if(P.id)select(P.id);else drawDetail();
`;

/** The page; `repo` is owner/name, only ever a validated deploy var, and is JSON-encoded into the script. */
export function renderFeedbackPage(repo: string): string {
  const body = `<style>${FEEDBACK_CSS}</style>
<div class="card fb-bar"><div class="ctl"><span>Status</span>${seg("fs", [["open", "Open"], ["new", "New"], ["triaged", "Triaged"], ["resolved", "Resolved"], ["wontfix", "Won’t fix"], ["spam", "Spam"], ["all", "All"]], "Status")}</div>
<div class="ctl"><span>Kind</span>${seg("fk", [["", "All"], ["bug", "Bugs"], ["idea", "Ideas"], ["comment", "Comments"], ["none", "Unlabeled"]], "Kind")}</div>
<input type="search" id="fb-q" placeholder="Search message, email, note, version, model" aria-label="Search feedback" maxlength="200"></div>
<div id="ov"><div class="skel"></div></div>
<section class="stack">
<div class="card"><div class="ch"><span class="t">Feedback over time${infoBtn("fb-trend", "Feedback over time")}</span><span class="d">Per period, by kind, spam left out.</span></div><div class="cb" id="fb-trend"><div class="skel"></div></div></div>
<div class="fb-split">
<div class="card"><div class="ch"><span class="t">Feedback${infoBtn("fb-list", "Feedback")}</span><span class="spacer"></span><span class="ks" id="fb-count"></span><span class="d">Newest first. Click one to read and triage it.</span></div><div class="fb-list" id="fb-list"><div class="skel"></div></div></div>
<div class="card fb-detail" id="fb-detail" aria-live="polite"></div>
</div></section>`;
  const js = FEEDBACK_JS.replace("__REPO__", JSON.stringify(repo).replace(/</g, "\\u003c")).replaceAll("__DAYS__", String(TRANSCRIPT_DAYS));
  return shell(
    "feedback",
    "Feedback",
    "What people send with Send feedback in the GAIA apps: bugs, ideas and comments, with the app version and system they were on. Read each, set a status, and link the GitHub issue it became.",
    body,
    js,
  );
}
