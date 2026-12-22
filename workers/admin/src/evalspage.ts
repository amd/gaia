// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The Evals page: CI eval results per run, tied to the commit or release each one measured. */

import { INFO_COMMON, card, infoBtn, seg, shell } from "./page";

const EVALS_JS = String.raw`
var INFO={` + INFO_COMMON + String.raw`
'e-fresh':['Last result','How long ago this suite last produced a result from a nightly or release run, whatever the range. A suite that stops running looks exactly like one with nothing to report, so its age is scored. Scenarios and SWE-bench run on release candidates and weekly: green within 8 days, amber up to 15, red beyond. AI PC evals runs every night: green within 2 days, amber up to 4, red beyond.'],
'e-trust':['Results thrown out','Results in the newest run shown that cannot be trusted or were never judged. Contaminated: the agent could have seen an answer, so the result is discarded (red). Not graded: the task ran but nobody graded it, usually because the judge ran out of quota (amber). Both count as attempted but not passed.'],
'e-gate':['Release gate','The latest verdict the eval workflow computed for a release: pass, fail, or waived by a named person. The workflow owns the rule; this page only shows its answer. While the gate is reporting only, a fail blocks nothing and is shown amber.'],
'e-mins':['Machine time','Where the newest run’s time went. Queue is the wait for a machine, setup is preparing it, agent is the model working, grading is the judge. Machines run side by side, so queue and setup are the slowest machine’s and agent and grading are summed.'],
'health':['Did every run measure something?','One block per run of this suite and trigger in the range, oldest first, including the runs that produced no results. Green measured something. Red failed without a single result. Amber was skipped: by GitHub, by the workflow with the reason it gave, or because the run succeeded without being meant to measure (a final tag only verifies its release candidate’s sweep). Grey was cancelled. Click a green block to open the run; any other opens it on GitHub.'],
'hist':['History per task','One row per scenario or task, one block per run (oldest on the left, up to the last 30 shown). Green passed, red failed, pink timed out, yellow ended in an infrastructure error or was not graded, a red ring was contaminated, grey was skipped, a thin line ran as an older version of the task, and a gap was not in that run. Most failures first; when the list is long, tasks that passed every time are left out. Click a column heading to open that run.'],
'gate':['Release gate verdicts','Each verdict the workflow computed in the range, newest first, with its reasons as codes. Reporting only means the verdict was recorded but blocked nothing; the line above the table says how often it would have blocked.'],
'e-nightly':['Latest nightly','Pass rate of the most recent scheduled run in the current view, against the 80% target. Only a scheduled run from the last 7 days is scored. The weekly backlog run is never scored: it re-runs scenarios known to fail or flip, so it is meant to score low, and its result is shown for reference. Green: 80% or better. Amber: 60 to 80%. Red: below 60%.'],
'e-release':['Latest release eval','The most recent eval on a release or release-candidate tag in the current view. RC tags run a 30-scenario smoke tier; final tags and some RCs run the full sweep of about 360 scenarios, so check the scenario count before comparing. Green: 80% or better. Amber: 60 to 80%. Red: below 60%.'],
'e-score':['Judge score','Average score the judge model gave each scenario in the newest run shown, out of 10. It moves before the pass rate does, so it is an early warning. Green: 8 or more. Amber: 6.5 to 8. Red: below 6.5.'],
'e-cost':['Cost per scenario','Estimated cost of the judge and driver model calls divided by the scenarios they ran, over the runs shown, so runs of different sizes compare fairly. It does not include the GPU time of the self-hosted runners.'],
'e-time':['Time per scenario','Median wall-clock time of one scenario, across every scenario in the runs shown. Rising time with a flat pass rate usually means slower inference or longer agent loops.'],
'e-base':['Baseline','Whether the harness and model of the newest run shown has committed scorecards to be compared against (eval/ci_tiers.json, harness_baselines). With none, CI uploads the run’s scorecards but compares nothing and reports NOT CHECKED, and a dispatched run can end as failed without any scenario regressing: a missing baseline, not an agent failure. Amber: no baseline yet.'],
'e-issues':['Issues found by evals','GitHub issues whose description cites an eval run collected here, or that carry the eval-finding label, open against closed. A fix is a pull request GitHub links as closing the issue.'],
'e-infra':['Infrastructure errors','Runs shown where at least one scenario ended in an infrastructure, setup or harness error instead of an answer. These say nothing about the agent; fix the runner or the backend, then re-run. Green: none. Amber: up to 20% of runs. Red: more.'],
'trend':['Pass rate over time','One point per eval run, oldest to newest; cancelled runs are left out. Each line is one harness and agent model, and one tier: gaiacpp and gaiapy, or two models, are never drawn as one line. Pass rate is PASS out of every scenario attempted, the definition behind the committed baseline and the 80% target. Judged pass rate also leaves out timeouts and infrastructure errors, so it isolates the agent’s answers. Runs differ in size (a full sweep is about 360 scenarios, an RC smoke run 30), so filter by tier before comparing. Click a point to open that run.'],
'outcomes':['Outcomes per run','How every scenario in each run ended. A tall yellow block is the infrastructure, not the agent; pink is scenarios that ran out of time. Cancelled runs are left out, since they only measured the lanes that finished. Click a bar to open that run.'],
'perf':['Speed and cost per run','Average generation speed (tokens per second) and time to first token of the agent model, estimated cost per scenario, or median scenario time. Measured inside each scenario and averaged per run, one line per harness and model. Cost is what the Claude CLI billed for driving and judging each scenario.'],
'cats':['By category','Passed out of attempted per category in the selected run, with the change from the last earlier run of the same harness and model that measured the same category. Weakest first.'],
'runs':['Runs','Every eval run in the range that matches the filters, newest first, with its trigger, the tag or branch, and the commit it measured. Click a row to open it.'],
'scen':['Scenarios in this run','Each scenario’s result next to the last result it had in an earlier run of the same harness and model (skipped ones are passed over, and a task is only compared with the same version of itself). ▼ means it passed before and does not now, and links to the commits between the two runs; ▲ means it was fixed. Root cause is the judge’s explanation of a failure; AI PC evals reports none, because its answers are secret.'],
'rel':['Least reliable scenarios','Scenarios across the runs shown, ordered by how often they pass when judged. Only pass and fail count; infrastructure errors and skips are listed as No answer, since they say nothing about the agent. Flaky means the same scenario both passed and failed in the range. Each harness and model is counted apart.'],
'base':['Baselines','The committed scorecards each harness and model is compared against, as eval/ci_tiers.json on the default branch names them. A folder with no scorecards is no baseline yet: runs of that harness and model are not compared, and CI reports NOT CHECKED. That is a missing baseline, not an agent failure; it ends when scorecards from a real full sweep are copied into the folder. Captured is the run they were copied from.'],
'issues':['Issues found by evals','GitHub issues whose description cites an eval run collected here, by its run id, or that carry the eval-finding label (for runs not collected here, such as a local eval). Found in is the harness and model of the cited runs. Fix lists the pull requests GitHub links as closing the issue.']};
var P={tr:pick(qs.get('tr'),['pass','judged'],'pass'),trig:pick(qs.get('trig'),['main','nightly','release','pr','manual','all'],'main'),tier:qs.get('tier')||'',harness:qs.get('harness')||'',model:qs.get('model')||'',suite:pick(qs.get('suite'),['agent','swebench','pcevals'],'agent'),cat:qs.get('cat')||'',run:Number(qs.get('run'))||0,pm:pick(qs.get('pm'),['tps','ttft','cost','time'],'tps'),sf:pick(qs.get('sf'),['all','fail','changed'],'all')};
function fq(){return 'suite='+encodeURIComponent(P.suite)+'&trig='+encodeURIComponent(P.trig)+'&tier='+encodeURIComponent(P.tier)+'&harness='+encodeURIComponent(P.harness)+'&model='+encodeURIComponent(P.model)+'&cat='+encodeURIComponent(P.cat);}
var PASS=TH.evalPass,PC=function(){return P.suite==='pcevals';};
function unit(){return P.suite==='agent'?'scenarios':'tasks';}
var SUITE_NAME={agent:'Agent scenarios',swebench:'SWE-bench',pcevals:'AI PC evals'};
var SC={PASS:'var(--good)',FAIL:'var(--bad)',TIMEOUT:'var(--s5)',CONTAMINATED:'var(--bad)'};
function stColor(s){return SC[s]||(/^SKIPPED/.test(s)?'var(--mute)':'var(--s4)');}
function stBadge(s){return s?'<span class="st"><span class="dot" style="background:'+stColor(s)+'"></span>'+esc(s.replace(/_/g,' ').toLowerCase())+'</span>':'<span style="color:var(--mute)">—</span>';}
function cfgKey(r){return (r.harness||'')+'|'+(r.agent_model||'')+'|'+(r.hardware||'');}
function cfgName(r){return (r.harness?r.harness+' · ':'')+(r.agent_model||'model not recorded').replace(/-GGUF$/i,'')+(r.hardware==='Strix Point'?' · Strix Point':'');}
function configs(runs){var o={},out=[];runs.forEach(function(r){var k=cfgKey(r);if(!o[k]){o[k]=1;out.push(r);}});return out;}
var PAL=['var(--s1)','var(--s2)','var(--s3)','var(--s4)','var(--s5)','var(--neutral)','var(--accent)'];
function baseCell(n){return n==null?'<span style="color:var(--mute)">—</span>':n===0?'<span class="warnc">none yet</span>':fmt(n)+' categories';}
function ago(iso){var d=Math.round((Date.now()-Date.parse(iso))/864e5);return d<=0?'today':d===1?'yesterday':d+' days ago';}
function filtered(){return D.evals?D.evals.runs:[];}
function short(r){return r.is_tag?r.ref:r.kind==='Nightly'?'nightly '+shortLab(r.created_at.slice(0,10),'day'):r.sha.slice(0,7);}
function longName(r){return r.kind+' · '+(r.is_tag?r.ref:(r.ref||'')+' @ '+r.sha.slice(0,7))+' · '+longLab(r.created_at.slice(0,10),'day')+' · '+cfgName(r)+' · '+r.tierLabel+' · '+fmt(r.scenarios)+' scenarios';}
var GH='https://github.com/'+__REPO__;
function refLink(r){var u=r.is_tag?GH+'/releases/tag/'+encodeURIComponent(r.ref):GH+'/tree/'+encodeURIComponent(r.ref||'');return '<a href="'+u+'" target="_blank" rel="noopener">'+esc(r.ref||'—')+'</a>';}
function shaLink(sha){return '<a class="mono" href="'+GH+'/commit/'+encodeURIComponent(sha)+'" target="_blank" rel="noopener">'+esc(sha.slice(0,7))+'</a>';}
function prc(p){return p==null?'':p>=.8?'good':p>=.6?'warnc':'bad';}
function refetch(){P.run=0;load(jobs(),render);}
function selectRun(id){P.run=id;var g=++GEN;api('/api/evals?'+fq()+'&run='+id).then(function(r){if(g!==GEN)return;D.evals=r;Z={};render();}).catch(function(e){if(g!==GEN)return;el('errors').innerHTML='<div class="banner">Could not load run '+id+': '+esc(e.message)+'</div>';});}

function drawFilters(){var e=D.evals;if(!e)return;
  document.querySelectorAll('[data-trig]').forEach(function(b){b.setAttribute('aria-pressed',String(b.dataset.trig===P.trig));});
  document.querySelectorAll('[data-suite]').forEach(function(b){b.setAttribute('aria-pressed',String(b.dataset.suite===P.suite));});
  var tiers={},models={},harnesses={};e.allRuns.forEach(function(r){tiers[r.tierLabel]=1;if(r.agent_model)models[r.agent_model]=1;if(r.harness)harnesses[r.harness]=1;});
  function fill(id,vals,cur,allLabel){var s=el(id),opts='<option value="">'+allLabel+'</option>'+Object.keys(vals).sort().map(function(v){return '<option value="'+esc(v)+'">'+esc(v)+'</option>';}).join('');if(s.getAttribute('data-opts')!==opts){s.innerHTML=opts;s.setAttribute('data-opts',opts);}s.value=cur;}
  fill('f-tier',tiers,P.tier,'All tiers');fill('f-harness',harnesses,P.harness,'All harnesses');fill('f-model',models,P.model,'All models');
  var cats=e.categoriesAvailable||[];
  el('cat-bar').hidden=P.suite==='swebench'||!cats.length;
  el('cat-bar').innerHTML=P.suite==='swebench'||!cats.length?'':'<span class="kl" style="margin-right:4px">Category</span><button type="button" class="chip" data-cat="" aria-pressed="'+(!P.cat)+'">All</button>'+cats.map(function(c){return '<button type="button" class="chip mono" style="font-size:13px" data-cat="'+esc(c)+'" aria-pressed="'+(P.cat===c)+'">'+esc(c)+'</button>';}).join('');
  el('cat-bar').querySelectorAll('[data-cat]').forEach(function(b){b.onclick=function(){P.cat=b.getAttribute('data-cat');Z={};refetch();};});}

/* An empty page says whether nothing ran or the results could not be read. */
function whyEmpty(quiet){var l=((D.status||{}).log||[]).filter(function(x){return x.source==='evals';})[0];
  return l&&!l.ok?'<b class="bad">Eval results could not be collected.</b> '+(/HTTP 403/.test(l.detail)?'GitHub refused access: the dashboard’s token needs read access to Actions.':'')+'<div class="ks" style="margin-top:10px">'+folded(l.detail)+'</div>':quiet;}
function drawKpis(all){var e=D.evals,h='';
  if(!e||!e.allRuns.length){el('ov').innerHTML='<div class="card empty">'+(PC()?whyEmpty('No AI PC evals results in this range. They come from the weekly AI PC evals workflow.'):whyEmpty('No eval runs in this range. GitHub keeps eval results for 14 days, so what was not collected in time is gone.'))+'</div>';return;}
  // Headline numbers cover one harness and model: the newest shown run's.
  var F=e.focus,runs=F?all.filter(function(r){return cfgKey(r)===cfgKey(F);}):all;
  var scope=P.cat?' · '+esc(P.cat):'';
  var lm=e.lastMeasuredAt,lage=lm?(Date.now()-Date.parse(lm))/864e5:null;
  h+=kpi('e-fresh','Last result',lm?ago(lm):'never',lm?longLab(lm.slice(0,10),'day')+' · nightly and release runs':'no nightly or release run has measured anything',level(lage,TH.evalAgeDays[P.suite]),lage==null?'':SUITE_NAME[P.suite]+' last produced a result '+ago(lm));
  var week=Date.now()-7*864e5,sched=runs.filter(function(r){return r.kind==='Nightly';}),night=sched.filter(function(r){return r.tierLabel!=='backlog'&&Date.parse(r.created_at)>=week;}).pop(),backlog=sched.filter(function(r){return r.tierLabel==='backlog';}).pop(),rel=runs.filter(function(r){return r.kind==='Release'||r.kind==='Release candidate';}).pop(),last=runs[runs.length-1];
  h+=kpi('e-nightly','Latest nightly',night?pct(night.passRate):'—',night?fmt(night.passed)+' of '+fmt(night.scenarios-night.skipped)+' '+unit()+' · '+esc(night.tierLabel)+' tier · '+ago(night.created_at)+scope:'none in the last 7 days'+(backlog?' · weekly backlog run '+pct(backlog.passRate)+', expected low':''),night?level(night.passRate,PASS):'',night?'nightly pass rate '+pct(night.passRate)+' (target 80%)':'');
  h+=kpi('e-release','Latest release eval',rel?pct(rel.passRate):'—',rel?esc(rel.ref)+' · '+esc(rel.tierLabel)+' · '+fmt(rel.scenarios)+' '+unit()+scope:'none in this view',rel?level(rel.passRate,PASS):'',rel?esc(rel.ref)+' passed '+pct(rel.passRate)+' (target 80%)':'');
  var noBl=!(e.baselines||[]).length,bl=F&&F.hardware==='Strix Halo'&&(e.baselines||[]).filter(function(b){return b.harness===F.harness&&b.model===F.agent_model;})[0];
  if(F&&P.suite==='agent')h+=kpi('e-base','Baseline',bl?(bl.scorecards?fmt(bl.scorecards):'None yet'):'—',bl?(bl.scorecards?'categories'+(bl.captured_on?' · captured '+esc(bl.captured_on):''):'runs not compared'):noBl?'baselines not read yet':'no baseline mapped',bl&&!bl.scorecards?'warn':'',bl&&!bl.scorecards?'no committed baseline for '+esc(cfgName(F))+', so its runs are not compared (NOT CHECKED)':'');
  if(PC()){var bad=last?last.contaminated:0,ng=last?last.notGraded:0;
    h+=kpi('e-trust','Results thrown out',last?fmt(bad+ng):'—',last?fmt(bad)+' contaminated · '+fmt(ng)+' not graded · '+esc(short(last)):'no runs shown',!last?'':bad?'bad':ng?'warn':'good',bad?fmt(bad)+' results contaminated':ng?fmt(ng)+' results not graded':'');
    var gv=(e.gate||[])[0];
    h+=kpi('e-gate','Release gate',gv?esc(gv.verdict.toLowerCase()):'—',gv?esc(gv.ref||gv.sha.slice(0,7))+' · '+(gv.enforced?'enforced':'reporting only')+(gv.waiverBy?' · waived by '+esc(gv.waiverBy):''):'no verdict in this range',!gv?'':gv.verdict==='PASS'?'good':gv.verdict==='FAIL'&&gv.enforced?'bad':'warn',gv?'the release gate says '+gv.verdict.toLowerCase()+(gv.enforced?'':' (reporting only)'):'');
    var mm=last&&(last.agent_min!=null||last.grading_min!=null)?(last.setup_min||0)+(last.agent_min||0)+(last.grading_min||0):null,mf=function(v){return v==null?'—':Math.round(v);};
    h+=kpi('e-mins','Machine time',mm==null?'—':dur(Math.round(mm*60)),last?'queue '+mf(last.queue_min)+' · setup '+mf(last.setup_min)+' · agent '+mf(last.agent_min)+' · grading '+mf(last.grading_min)+' min · '+plural(last.legs||0,'machine'):'no runs shown','');}
  else{
  h+=kpi('e-score','Judge score',last&&last.avgScore!=null?last.avgScore.toFixed(2):'—',last?'out of 10 · '+esc(short(last)):'no runs shown',last&&last.avgScore!=null?level(last.avgScore,TH.judgeScore):'',last&&last.avgScore!=null?'average judge score '+last.avgScore.toFixed(2)+' of 10':'');
  var cs=0,cn=0,cr=0;runs.forEach(function(r){if(r.costUsd!=null&&r.costPerAttempted){cs+=r.costUsd;cn+=r.costUsd/r.costPerAttempted;cr++;}});
  h+=kpi('e-cost','Cost per scenario',cn?'$'+(cs/cn).toFixed(3):'—','$'+cs.toFixed(2)+' across '+plural(cr,'run')+' with costs','');}
  h+=kpi('e-time','Time per '+unit().slice(0,-1),e.medianScenarioSeconds!=null?dur(Math.round(e.medianScenarioSeconds)):'—','median of every one shown','');
  var inf=runs.filter(function(r){return r.infra>0;}).length,ir=runs.length?inf/runs.length:null;
  h+=kpi('e-infra','Infrastructure errors',fmt(inf),'of '+plural(runs.length,'run')+' had scenarios with no answer',level(ir,TH.evalInfraShare),inf+' of '+runs.length+' runs lost scenarios to infrastructure errors');
  var iss=e.issues||[],io=iss.filter(function(i){return i.state==='OPEN';}),fixing=io.filter(function(i){return i.prs.some(function(p){return p.state==='OPEN';});}).length;
  if(!PC())h+=kpi('e-issues','Eval issues open',fmt(io.length),fmt(iss.length-io.length)+' closed'+(fixing?' · '+fmt(fixing)+' with a fix in review':''),'');
  el('ov').innerHTML=(F?'<div class="cover" style="padding:0 2px 8px">Headline numbers: <b>'+esc(cfgName(F))+'</b>, the harness and model of the newest run shown</div>':'')+strip(h);}

function drawCharts(runs){
  if(!runs.length){['trend','outcomes','perf'].forEach(function(i){delete SPECS[i];el(i).innerHTML='<div class="empty">No runs match these filters in this range.</div>';});return;}
  var keys=runs.map(function(r){return String(r.run_id);}),cats=runs.map(short),cl=runs.map(longName),sel=runs.findIndex(function(r){return r.run_id===P.run;});
  var pick=function(i){selectRun(runs[i].run_id);},pc=function(v){return Math.round(v*100)+'%';},sl=sel<0?null:sel;
  document.querySelectorAll('[data-tr]').forEach(function(b){b.setAttribute('aria-pressed',String(b.dataset.tr===P.tr));});
  // One line per harness and model (and tier): two agents are never joined into one line.
  var TC={full:'var(--s1)',smoke:'var(--s2)',backlog:'var(--s3)',partial:'var(--s4)',pr:'var(--s5)',targeted:'var(--neutral)'},multi=configs(runs).length>1,lines=[];
  runs.forEach(function(r){var k=cfgKey(r)+'|'+r.tierLabel;if(!lines.some(function(l){return l.k===k;}))lines.push({k:k,cfg:cfgKey(r),tier:r.tierLabel,name:(multi?cfgName(r)+' · ':'')+r.tierLabel+' tier'});});
  var metric=P.tr==='judged'?'judgedPassRate':'passRate',moved=[];
  runs.forEach(function(r,i){var q=runs[i-1];if(q&&q.tasks_fingerprint&&r.tasks_fingerprint&&q.tasks_fingerprint!==r.tasks_fingerprint)moved.push(esc(short(r))+' ('+esc(q.bench_version||'?')+' → '+esc(r.bench_version||'?')+')');});
  chart('trend',{keys:keys,cats:cats,catsLong:cl,catName:'Run',type:'line',connect:true,ymin:0,ymax:1,yfmt:pc,target:P.tr==='judged'?null:.8,targetLabel:'80% target',selected:sl,onClick:pick,h:260,title:'Pass rate per run',note:moved.length?'The benchmark’s tasks changed at '+moved.join(', ')+'. Pass rates on either side are not comparable.':'',
    series:lines.map(function(l,i){return {name:l.name,color:multi?PAL[i%PAL.length]:(TC[l.tier]||PAL[i%PAL.length]),vals:runs.map(function(r){return cfgKey(r)+'|'+r.tierLabel===l.k?r[metric]:null;}),fmt:function(v){return pct(v);}};})});
  chart('outcomes',{keys:keys,cats:cats,catsLong:cl,catName:'Run',type:'bar',stacked:true,selected:sl,onClick:pick,h:220,title:'Outcomes per run',
    series:[{name:'Passed',color:'var(--good)',vals:runs.map(function(r){return r.passed;})},{name:'Failed',color:'var(--bad)',vals:runs.map(function(r){return r.failed;})},
      {name:'Timeout',color:'var(--s5)',vals:runs.map(function(r){return r.timeout;})},{name:'Infra or harness error',color:'var(--s4)',vals:runs.map(function(r){return r.infra;})},
      {name:'Skipped or other',color:'var(--neutral)',vals:runs.map(function(r){return r.skipped+r.other;})}]});
  document.querySelectorAll('[data-pm]').forEach(function(b){b.setAttribute('aria-pressed',String(b.dataset.pm===P.pm));});
  var PM={tps:['Tokens per second',function(r){return r.avgTps;},function(v){return v.toFixed(1);}],ttft:['Time to first token',function(r){return r.avgTtft;},function(v){return v.toFixed(2)+'s';}],
    cost:['Cost per scenario',function(r){return r.costPerAttempted;},function(v){return '$'+v.toFixed(3);}],time:['Median scenario time',function(r){return r.medianSeconds;},function(v){return dur(Math.round(v));}]}[P.pm];
  var cfgs=configs(runs);
  chart('perf',{keys:keys,cats:cats,catsLong:cl,catName:'Run',type:'line',connect:true,ymin:0,selected:sl,onClick:pick,h:220,title:PM[0],yfmt:PM[2],
    series:cfgs.map(function(c,i){return {name:multi?cfgName(c):PM[0],color:multi?PAL[i%PAL.length]:'var(--s5)',vals:runs.map(function(r){return cfgKey(r)===cfgKey(c)?PM[1](r):null;}),fmt:PM[2]};}),empty:'No measurements for these runs.'});}

function drawRun(runs){var e=D.evals,r=runs.find(function(x){return x.run_id===P.run;});
  if(!r){el('run-head').innerHTML='<div class="empty">Pick a run in the charts or the runs table.</div>';el('cats').innerHTML='';el('scen').innerHTML='';el('scen-sum').innerHTML='';return;}
  el('run-head').innerHTML='<div class="strip" style="grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:14px">'
   +[['Run','<a href="'+esc(r.html_url)+'" target="_blank" rel="noopener">'+esc(r.kind)+' ↗</a>'],['Ref',refLink(r)],['Commit',shaLink(r.sha)],['When',longLab(r.created_at.slice(0,10),'day')+', '+esc(r.created_at.slice(11,16))+' UTC'],
     ['Tier',esc(r.tierLabel)],['Harness',esc(r.harness||'—')],['Agent model',esc(r.agent_model||'—')],['Baseline',baseCell(r.baselineScorecards)],
     ['GitHub result',esc(r.conclusion||'—')+(r.conclusion==='failure'&&r.baselineScorecards===0?' <span style="color:var(--mute)">· nothing to compare against</span>':'')],['Pass rate','<b class="'+prc(r.passRate)+'">'+pct(r.passRate)+'</b> ('+fmt(r.passed)+'/'+fmt(r.scenarios-r.skipped)+')'],['Judge',esc(r.judge_model||'—')],['Wall time',r.minutes?Math.round(r.minutes)+' min':'—'],['Cost',r.costUsd!=null?'$'+r.costUsd.toFixed(2):'—']].concat(PC()?[['Benchmark',esc(r.bench_version||'—')+' <span class="mono" style="color:var(--mute)" title="Fingerprint of the tasks: '+esc(r.tasks_fingerprint||'')+'">'+esc((r.tasks_fingerprint||'').replace(/^sha256:/,'').slice(0,8))+'</span>'],['Isolation',esc(r.isolation||'—')],['Audit','<span class="'+(r.audit&&r.audit!=='clean'?'bad':'')+'">'+esc(r.audit||'—')+'</span>'],['Machines',fmt(r.legs||0)],['Gate',r.verdict?'<b class="'+(r.verdict==='PASS'?'good':r.verdict==='FAIL'&&r.enforced?'bad':'warnc')+'">'+esc(r.verdict.toLowerCase())+'</b>'+(r.enforced?'':' (reporting only)'):'—']]:[]).concat(r.tasks?[['Outcome tasks',fmt(r.tasksPassed)+' of '+fmt(r.tasks)+' passed']]:[]).concat(r.measures==='tasks'?[['Measures','tasks (no judged scenarios)']]:[])
     .map(function(x){return '<div style="min-width:0"><div class="kl">'+x[0]+'</div><div class="ks trunc" style="margin-top:3px;color:var(--ink);max-width:none">'+x[1]+'</div></div>';}).join('')+'</div>';
  var c=e.categories||[];
  el('cats').innerHTML=c.length?c.map(function(x){var d=x.prevPassRate==null?null:x.passRate-x.prevPassRate;
    return '<div class="srow" style="grid-template-columns:minmax(120px,1fr) 90px 48px 64px;margin:4px 0"><span class="mono trunc" style="font-size:13px" title="'+esc(x.category)+'">'+esc(x.category)+'</span><span class="b"><i style="width:'+(x.passRate*100)+'%;background:'+(x.passRate>=.8?'var(--good)':x.passRate>=.6?'var(--warn)':'var(--bad)')+'"></i></span><span class="p num" title="'+x.passed+' of '+x.scenarios+' passed">'+x.passed+'/'+x.scenarios+'</span><span class="p num '+(d==null?'':d>0?'good':d<0?'bad':'')+'" title="Change from the previous run that measured this category">'+(d==null?'new':d===0?'±0':(d>0?'+':'')+Math.round(d*100)+' pts')+'</span></div>';}).join(''):'<div class="empty">No categories.</div>';
  document.querySelectorAll('[data-sf]').forEach(function(b){b.setAttribute('aria-pressed',String(b.dataset.sf===P.sf));});
  var skip=function(st){return /^SKIPPED/.test(st||'');},all=e.scenarios||[],rows=all.filter(function(s){if(P.sf==='fail')return s.status!=='PASS';if(P.sf==='changed')return s.previous!=null&&!skip(s.status)&&(s.previous==='PASS')!==(s.status==='PASS');return true;});
   // Regressions first, then other failures, newly fixed, passing, skipped; by category within each.
   var rank=function(s){return skip(s.status)?4:s.status==='PASS'?(s.previous&&s.previous!=='PASS'?2:3):s.previous==='PASS'?0:1;};
   rows=rows.slice().sort(function(a,b){return rank(a)-rank(b);});
  var reg=all.filter(function(s){return s.previous==='PASS'&&s.status!=='PASS'&&!skip(s.status);}).length,fix=all.filter(function(s){return s.previous&&s.previous!=='PASS'&&s.status==='PASS';}).length;
  var stab={};(e.stability||[]).forEach(function(t){stab[t.suite+'/'+t.id]=t;});
  var tag=function(s){var t=stab[s.category+'/'+s.scenario_id];if(!t)return '';return (t.protected?' <span class="badge" title="A protected task: failing twice blocks a release whatever its history">protected</span>':'')+(t.stable?'':' <span class="badge" style="color:var(--mute);border-color:var(--line)" title="'+t.graded_runs+' graded runs so far; a task counts toward the gate once it is stable">settling</span>');};
  el('scen-sum').innerHTML='<span class="bad">'+fmt(reg)+' regressed</span> · <span class="good">'+fmt(fix)+' fixed</span> against each scenario’s previous run';
  el('scen').innerHTML=rows.length?'<div class="scroll" style="max-height:520px"><table><tr><th>Scenario</th><th>Category</th><th>Result</th><th>Before</th><th class="n">Score</th><th class="n">Time</th><th class="n">Tokens in / out</th><th class="n">Tools</th><th class="n">Tok/s</th><th class="n">Cost</th><th>Root cause</th></tr>'
   +rows.map(function(s){var chg=s.previous==null||skip(s.status)?'':s.previous==='PASS'&&s.status!=='PASS'?(s.previousSha&&s.previousSha!==r.sha?' <a class="bad" style="text-decoration:none" target="_blank" rel="noopener" href="'+GH+'/compare/'+encodeURIComponent(s.previousSha)+'...'+encodeURIComponent(r.sha)+'" title="Passed in the previous run. Open the commits between the two runs.">▼</a>':' <span class="bad" title="Passed in the previous run, on the same commit">▼</span>'):s.previous!=='PASS'&&s.status==='PASS'?' <span class="good" title="Did not pass in the previous run">▲</span>':'';
     return '<tr><td class="trunc mono" style="max-width:250px;font-size:13px" title="'+esc(s.scenario_id)+'">'+esc(s.scenario_id)+tag(s)+'</td><td class="trunc mono" style="max-width:150px;font-size:13px" title="'+esc(s.category)+'">'+esc(s.category)+(s.kind==='task'?' <span class="badge" title="Task-suite result, not counted in the scenario pass rate">task</span>':'')+'</td><td>'+stBadge(s.status)+chg+'</td><td>'+stBadge(s.previous)+'</td>'
      +'<td class="n">'+(s.score==null?'—':s.score.toFixed(1))+'</td><td class="n"'+(s.cap_s?' title="Time cap '+dur(Math.round(s.cap_s))+'"':'')+'>'+(s.elapsed_s==null?'—':dur(Math.round(s.elapsed_s)))+'</td><td class="n">'+(s.input_tokens==null?'—':cmp(s.input_tokens)+' / '+cmp(s.output_tokens))+'</td><td class="n">'+(s.tool_calls==null?'—':s.tool_calls)+'</td><td class="n">'+(s.tps==null?'—':s.tps.toFixed(1))+'</td><td class="n">'+(s.cost_usd==null?'—':'$'+s.cost_usd.toFixed(2))+'</td>'
      +'<td class="trunc" style="max-width:220px" title="'+esc(s.root_cause||'')+'">'+esc(s.root_cause||'')+'</td></tr>';}).join('')+'</table></div>':'<div class="empty">No scenarios match this filter.</div>';}

function drawRunsTable(runs){var box=el('runs');if(!runs.length){box.innerHTML='<div class="empty">No runs match these filters.</div>';return;}
  box.innerHTML='<div class="scroll" style="max-height:420px"><table><tr><th>When (UTC)</th><th>Trigger</th><th>Ref</th><th>Commit</th><th>Tier</th><th>Harness</th><th>Agent model</th><th>Baseline</th><th class="n">Scenarios</th><th class="n">Pass rate</th><th class="n">Judged</th><th class="n">Score</th><th class="n">Infra</th><th class="n">Cost</th><th class="n">Minutes</th><th></th></tr>'
   +runs.slice().reverse().map(function(r){var on=r.run_id===P.run;return '<tr data-run="'+Number(r.run_id)+'" tabindex="0" aria-label="Open run '+esc(short(r))+'" style="cursor:pointer'+(on?';background:var(--surface2)':'')+'"><td>'+esc(r.created_at.slice(0,16).replace('T',' '))+'</td><td>'+esc(r.kind)+'</td><td class="trunc" style="max-width:190px">'+refLink(r)+'</td><td>'+shaLink(r.sha)+'</td><td>'+esc(r.tierLabel)+'</td><td>'+esc(r.harness||'—')+'</td><td class="trunc" style="max-width:170px" title="'+esc(r.agent_model||'')+'">'+esc(r.agent_model||'—')+'</td><td>'+(r.baselineScorecards===0?'<span class="warnc">none</span>':r.baselineScorecards==null?'—':'yes')+'</td>'
     +'<td class="n">'+fmt(r.scenarios)+'</td><td class="n"><b class="'+prc(r.passRate)+'">'+pct(r.passRate)+'</b></td><td class="n">'+pct(r.judgedPassRate)+'</td><td class="n">'+(r.avgScore==null?'—':r.avgScore.toFixed(2))+'</td><td class="n">'+(r.infra||'')+'</td><td class="n">'+(r.costUsd==null?'—':'$'+r.costUsd.toFixed(2))+'</td><td class="n">'+(r.minutes?Math.round(r.minutes):'—')+'</td><td><a href="'+esc(r.html_url)+'" target="_blank" rel="noopener" title="Open the run on GitHub">↗</a></td></tr>';}).join('')+'</table></div>';
  box.querySelectorAll('tr[data-run]').forEach(function(tr){var go=function(){selectRun(Number(tr.getAttribute('data-run')));};
    tr.addEventListener('click',function(ev){if(ev.target.closest('a')||ev.target.closest('td.trunc.clipped,td.trunc.wide'))return;go();});
    tr.addEventListener('keydown',function(ev){if(ev.target!==tr)return;if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();go();}});});}

function drawReliability(){var e=D.evals,box=el('rel');
  var rows=(e&&e.reliability||[]).filter(function(x){return x.runs>=2&&(x.passed+x.failed)>0;}).slice(0,25),multi=configs(rows).length>1;
  box.innerHTML=rows.length?'<div class="scroll" style="max-height:420px"><table><tr><th>Scenario</th><th>Category</th>'+(multi?'<th>Harness · model</th>':'')+'<th class="n">Runs</th><th class="n">Pass rate</th><th class="n">No answer</th><th>Flaky</th><th>Last result</th><th class="n">Avg score</th><th class="n">Avg time</th></tr>'
   +rows.map(function(x){return '<tr><td class="trunc mono" style="max-width:300px;font-size:13px" title="'+esc(x.scenario_id)+'">'+esc(x.scenario_id)+'</td><td class="mono" style="font-size:13px">'+esc(x.category)+'</td>'+(multi?'<td>'+esc(cfgName(x))+'</td>':'')+'<td class="n">'+x.runs+'</td><td class="n"><span class="pb"><i style="width:'+((x.passRate||0)*100)+'%;background:'+(x.passRate>=.8?'var(--good)':x.passRate>=.5?'var(--warn)':'var(--bad)')+'"></i></span>'+pct(x.passRate,0)+' <span style="color:var(--mute)">('+x.passed+'/'+(x.passed+x.failed)+')</span></td><td class="n">'+(x.notJudged||'')+'</td><td>'+(x.flaky?'<span class="badge" style="color:var(--warn);border-color:var(--warn)">flaky</span>':'')+'</td><td>'+stBadge(x.lastStatus)+'</td><td class="n">'+(x.avgScore==null?'—':x.avgScore.toFixed(1))+'</td><td class="n">'+(x.avgSeconds==null?'—':dur(Math.round(x.avgSeconds)))+'</td></tr>';}).join('')+'</table></div>'
   :'<div class="empty">Needs at least two judged runs of the same scenario in this view.</div>';}

function drawBaselines(runs){var e=D.evals,box=el('base'),b=(e&&e.baselines)||[];
  if(!b.length){box.innerHTML='<div class="empty">Not read yet: the eval baselines source has not run (see the data-collection log below).</div>';return;}
  var n={};runs.forEach(function(r){var k=cfgKey(r);n[k]=(n[k]||0)+1;});
  var at=b.map(function(x){return x.checked_at;}).sort()[0];
  box.innerHTML='<div class="scroll"><table><tr><th>Harness</th><th>Agent model</th><th>Baseline</th><th>Captured</th><th>From run</th><th>Judge</th><th class="n">Runs shown</th></tr>'
   +b.map(function(x){var k=x.harness+'|'+x.model+'|Strix Halo',src=x.source_run&&/^https:\/\/github\.com\//.test(x.source_run)?'<a href="'+esc(x.source_run)+'" target="_blank" rel="noopener">'+esc(x.source_run.replace(/^.*\/runs\//,''))+' ↗</a>':'—';
     return '<tr><td>'+esc(x.harness)+'</td><td class="trunc" style="max-width:220px" title="'+esc(x.model)+'">'+esc(x.model)+'</td><td><a href="'+GH+'/tree/main/'+esc(x.dir)+'" target="_blank" rel="noopener" title="'+esc(x.dir)+'" style="text-decoration:none">'+baseCell(x.scorecards)+'</a></td>'
      +'<td>'+(x.captured_on?esc(x.captured_on)+(x.commit_sha?' · '+shaLink(x.commit_sha):''):'—')+'</td><td>'+src+'</td><td>'+esc(x.eval_model||'—')+'</td><td class="n">'+(n[k]?fmt(n[k]):'')+'</td></tr>';}).join('')+'</table></div>'
   +'<div class="cover" style="padding:6px 2px 0">Read from the default branch '+esc(String(at).slice(0,16).replace('T',' '))+' UTC. These baselines measure the Strix Halo pool; Strix Point runs are not compared against them.</div>';}

function drawIssues(){var e=D.evals,box=el('issues'),all=(e&&e.issues)||[];
  var open=all.filter(function(i){return i.state==='OPEN';}).length;
  el('issues-sum').textContent=all.length?fmt(open)+' open · '+fmt(all.length-open)+' closed':'';
  if(!all.length){box.innerHTML='<div class="empty">No issue cites a collected eval run or carries the eval-finding label yet.</div>';return;}
  var PS={MERGED:'var(--good)',OPEN:'var(--accent)',CLOSED:'var(--mute)'};
  var cfgOf=function(k){var p=k.split('|');return cfgName({harness:p[0]||null,agent_model:p[1]||null,hardware:p[2]||null});};
  box.innerHTML='<div class="scroll" style="max-height:420px"><table><tr><th class="n">Issue</th><th>Title</th><th>State</th><th>Found in</th><th class="n">Runs</th><th>Fix</th><th>Opened</th></tr>'
   +all.map(function(i){var closed=i.state!=='OPEN',st=closed?(i.state_reason==='NOT_PLANNED'||i.state_reason==='DUPLICATE'?['var(--mute)',i.state_reason==='DUPLICATE'?'duplicate':'not planned']:['var(--good)','closed']):['var(--warn)','open'];
     return '<tr><td class="n"><a href="'+esc(i.html_url)+'" target="_blank" rel="noopener">#'+Number(i.number)+'</a></td><td class="trunc" style="max-width:360px" title="'+esc(i.title)+'">'+esc(i.title)+'</td>'
      +'<td><span class="st"><span class="dot" style="background:'+st[0]+'"></span>'+st[1]+'</span></td><td class="trunc" style="max-width:220px">'+(i.configs.length?i.configs.map(function(k){return esc(cfgOf(k));}).join(', '):'—')+'</td>'
      +'<td class="n">'+(i.runs.length?'':'<span style="color:var(--mute)">—</span>')+i.runs.map(function(id){return '<a class="mono" href="'+GH+'/actions/runs/'+Number(id)+'" target="_blank" rel="noopener" title="Eval run '+Number(id)+'">'+String(id).slice(-4)+'</a>';}).join(' ')+'</td>'
      +'<td>'+(i.prs.length?i.prs.map(function(p){return '<a href="'+esc(p.url)+'" target="_blank" rel="noopener" title="'+esc(p.title)+'"><span class="st"><span class="dot" style="background:'+(PS[p.state]||'var(--mute)')+'"></span>#'+Number(p.number)+' '+esc(p.state.toLowerCase())+'</span></a>';}).join(' '):'<span style="color:var(--mute)">—</span>')+'</td>'
      +'<td>'+esc(i.created_at.slice(0,10))+'</td></tr>';}).join('')+'</table></div>';}
var HC={measured:'var(--good)','no-results':'var(--bad)',skipped:'var(--s4)',cancelled:'var(--neutral)'},HN={measured:'measured','no-results':'measured nothing',skipped:'skipped',cancelled:'cancelled'};
function drawHealth(){var e=D.evals,box=el('health'),h=(e&&e.health)||[];
  if(!h.length){box.innerHTML='<div class="empty">No '+esc(SUITE_NAME[P.suite])+' runs with this trigger in the range.</div>';return;}
  var n={measured:0,'no-results':0,skipped:0,cancelled:0},why={};h.forEach(function(x){n[x.state]++;if(x.state==='skipped'&&x.reason)why[x.reason]=(why[x.reason]||0)+1;});
  var name=function(x){return x.kind+' '+(x.ref&&x.kind!=='Nightly'?x.ref:x.sha.slice(0,7))+' · '+longLab(x.created_at.slice(0,10),'day');};
  var tip=function(x){return name(x)+' · '+HN[x.state]+(x.state==='measured'?' ('+fmt(x.results)+' results, '+pct(x.passRate,0)+' passed)':x.reason?' ('+x.reason+')':x.state==='no-results'?' (the run ended '+(x.conclusion||'without a conclusion')+')':'');};
  var odd=h.filter(function(x){return x.state!=='measured';}).reverse();
  box.innerHTML='<div class="hstrip" role="list">'+h.map(function(x){return '<a role="listitem" href="'+(x.state==='measured'?'#run-head':esc(x.html_url))+'"'+(x.state==='measured'?' data-hrun="'+Number(x.run_id)+'"':' target="_blank" rel="noopener"')+' style="background:'+HC[x.state]+'" title="'+esc(tip(x))+'" aria-label="'+esc(tip(x))+'"></a>';}).join('')+'</div>'
   +'<div class="ks" style="padding:2px 10px 8px"><span class="good">'+fmt(n.measured)+' measured</span> · <span class="'+(n['no-results']?'bad':'')+'">'+fmt(n['no-results'])+' measured nothing</span> · <span class="'+(n.skipped?'warnc':'')+'">'+fmt(n.skipped)+' skipped</span>'+(Object.keys(why).length?' ('+Object.keys(why).sort().map(function(k){return esc(k)+' '+why[k];}).join(', ')+')':'')+' · '+fmt(n.cancelled)+' cancelled</div>'
   +(odd.length?tableView(['Run','When (UTC)','What happened','Reason',''],odd.map(function(x){return [esc(x.kind)+' '+esc(x.ref||x.sha.slice(0,7)),{h:esc(x.created_at.slice(0,16).replace('T',' ')),v:x.created_at},esc(HN[x.state]),esc(x.reason||(x.state==='no-results'?'run ended '+(x.conclusion||'without a conclusion'):'—')),'<a href="'+esc(x.html_url)+'" target="_blank" rel="noopener">open ↗</a>'];})):'');
  box.querySelectorAll('[data-hrun]').forEach(function(a){a.addEventListener('click',function(ev){ev.preventDefault();selectRun(Number(a.getAttribute('data-hrun')));});});}

var CC={P:'var(--good)',F:'var(--bad)',T:'var(--s5)',I:'var(--s4)',N:'var(--s4)',O:'var(--s4)',S:'var(--neutral)'},CN={P:'passed',F:'failed',T:'timed out',I:'infrastructure error',N:'not graded',O:'other',S:'skipped',C:'contaminated','-':'not in this run','|':'ran as an older version of the task'};
function drawHistory(){var e=D.evals,box=el('hist'),g=e&&e.history;
  if(!g||!g.rows.length||g.runs.length<2){box.innerHTML='<div class="empty">Needs at least two runs in this view.</div>';return;}
  var cell=function(c,lab){var t=esc(lab+': '+CN[c]);if(c==='-')return '<td class="hc" title="'+t+'"></td>';
    if(c==='|')return '<td class="hc" title="'+t+'"><i style="width:2px;background:var(--line)"></i></td>';
    if(c==='C')return '<td class="hc" title="'+t+'"><i style="box-shadow:inset 0 0 0 2px var(--bad)"></i></td>';
    return '<td class="hc" title="'+t+'"><i style="background:'+CC[c]+'"></i></td>';};
  box.innerHTML='<div class="scroll" style="max-height:520px"><table class="hgrid"><tr><th>'+(P.suite==='agent'?'Scenario':'Task')+'</th><th>Category</th><th class="n">Failed</th>'+g.runs.map(function(r){return '<th class="hc mono" data-grun="'+Number(r.run_id)+'" title="Open the run of '+esc(r.created_at.slice(0,16).replace('T',' '))+' UTC'+(r.bench?' · benchmark '+esc(r.bench):'')+'">'+esc(r.label)+'</th>';}).join('')+'</tr>'
   +g.rows.map(function(x){return '<tr><td class="trunc mono" style="max-width:260px;font-size:13px" title="'+esc(x.scenario_id)+'">'+esc(x.scenario_id)+'</td><td class="mono" style="font-size:13px">'+esc(x.category)+'</td><td class="n">'+(x.fails||'')+'</td>'+x.cells.split('').map(function(c,i){return cell(c,g.runs[i].label);}).join('')+'</tr>';}).join('')+'</table></div>'
   +(g.hidden?'<div class="ks" style="padding:6px 18px 10px">'+fmt(g.hidden)+' more that passed every time are not listed.</div>':'');
  box.querySelectorAll('[data-grun]').forEach(function(th){th.addEventListener('click',function(ev){ev.stopPropagation();selectRun(Number(th.getAttribute('data-grun')));},true);});}

function drawGate(){var e=D.evals,card=el('gate-card'),box=el('gate');card.hidden=!PC();if(!PC())return;var g=(e&&e.gate)||[];
  if(!g.length){box.innerHTML='<div class="empty">No release-gate verdict in this range. The workflow writes one for release candidates and releases.</div>';return;}
  var shadow=g.filter(function(x){return !x.enforced;}),blocked=shadow.filter(function(x){return x.verdict==='FAIL';}).length;
  var vb=function(x){var c=x.verdict==='PASS'?'var(--good)':x.verdict==='FAIL'&&x.enforced?'var(--bad)':'var(--warn)';return '<span class="st"><span class="dot" style="background:'+c+'"></span>'+esc(x.verdict.toLowerCase())+'</span>';};
  box.innerHTML=(shadow.length?'<div class="ks" style="padding:8px 18px 2px">Reporting only: it would have blocked <b>'+fmt(blocked)+' of '+plural(shadow.length,'run')+'</b> in this range.</div>':'')
   +'<div class="scroll"><table><tr><th>When (UTC)</th><th>Ref</th><th>Commit</th><th>Verdict</th><th>Mode</th><th>Reasons</th><th>Waived by</th><th>Benchmark</th><th></th></tr>'
   +g.map(function(x){return '<tr><td>'+esc(x.created_at.slice(0,16).replace('T',' '))+'</td><td>'+esc(x.ref||'—')+'</td><td>'+shaLink(x.sha)+'</td><td>'+vb(x)+'</td><td>'+(x.enforced?'enforced':'reporting only')+'</td><td class="trunc mono" style="max-width:420px;font-size:13px">'+esc(x.reasons.map(function(q){return q.code+(q.task?' '+q.task:'');}).join(', '))+'</td><td>'+esc(x.waiverBy||'')+'</td><td>'+esc(x.bench||'—')+'</td><td><a href="'+esc(x.html_url)+'" target="_blank" rel="noopener" title="Open the run on GitHub">↗</a></td></tr>';}).join('')+'</table></div>';}

function render(){var runs=filtered();
  // The server already resolved the selected run (the one asked for, or the newest shown) and sent its scenarios.
  if(D.evals&&!runs.some(function(r){return r.run_id===P.run;}))P.run=D.evals.selected;
  ATTN=[];document.body.classList.toggle('nodata',!D.evals||!D.evals.allRuns.length);
  setUrl({trig:P.trig!=='main'?P.trig:'',tier:P.tier,harness:P.harness,model:P.model,suite:P.suite!=='agent'?P.suite:'',run:P.run?String(P.run):'',pm:P.pm!=='tps'?P.pm:'',sf:P.sf!=='all'?P.sf:'',tr:P.tr!=='pass'?P.tr:'',cat:P.cat});
  syncShell();drawFilters();drawKpis(runs);drawCharts(runs);drawRun(runs);drawRunsTable(runs);drawReliability();drawHealth();drawHistory();drawGate();drawBaselines(runs);drawIssues();drawAttention();drawPageAlerts();drawStatus();}
document.querySelectorAll('[data-trig]').forEach(function(b){b.addEventListener('click',function(){P.trig=b.dataset.trig;Z={};refetch();});});
document.querySelectorAll('[data-suite]').forEach(function(b){b.addEventListener('click',function(){P.suite=b.dataset.suite;P.tier='';P.harness='';P.model='';P.cat='';Z={};refetch();});});
document.querySelectorAll('[data-pm]').forEach(function(b){b.addEventListener('click',function(){P.pm=b.dataset.pm;delete Z.perf;render();});});
document.querySelectorAll('[data-tr]').forEach(function(b){b.addEventListener('click',function(){P.tr=b.dataset.tr;render();});});
document.querySelectorAll('[data-sf]').forEach(function(b){b.addEventListener('click',function(){P.sf=b.dataset.sf;render();});});
el('f-tier').addEventListener('change',function(e){P.tier=e.target.value;Z={};refetch();});
el('f-harness').addEventListener('change',function(e){P.harness=e.target.value;Z={};refetch();});
el('f-model').addEventListener('change',function(e){P.model=e.target.value;Z={};refetch();});
function jobs(){return [['evals','/api/evals?'+fq()+(P.run?'&run='+P.run:'')],['status','/api/status']];}
boot(jobs,render);
`;

export function renderEvalsPage(repo: string): string {
  // The page links runs to their commits; a repo that is not owner/name would make every link wrong.
  if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo)) throw new Error(`GITHUB_REPO must be "owner/name"; got "${repo}". Set it in wrangler.toml.`);
  const body = `
<div class="card flt" style="padding:12px 18px;display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:14px">
${seg("suite", [["agent", "Agent scenarios"], ["swebench", "SWE-bench"], ["pcevals", "AI PC evals"]], "Suite")}
${seg("trig", [["main", "Nightly + releases"], ["nightly", "Nightly"], ["release", "Releases"], ["pr", "PRs"], ["manual", "Manual"], ["all", "All"]], "Trigger")}
<select id="f-tier" aria-label="Tier"></select><select id="f-harness" aria-label="Harness"></select><select id="f-model" aria-label="Agent model"></select></div>
<div class="card chips" id="cat-bar" style="padding:10px 16px;margin-bottom:14px"></div>
<div id="ov"><div class="skel"></div></div>
<section class="stack needs">
${card("health", "Did every run measure something?", "One block per run, oldest first, including runs that produced no results.")}
<div class="card" id="gate-card" hidden><div class="ch"><span class="t">Release gate${infoBtn("gate", "Release gate verdicts")}</span><span class="d">The workflow's verdict for each release, newest first.</span></div><div id="gate"></div></div>
${card("trend", "Pass rate over time", "One point per run, one line per harness, model and tier: compare runs of the same agent and size. Click a point to open that run.", seg("tr", [["pass", "Pass rate"], ["judged", "Judged"]], "Metric"))}
<div class="grid2">${card("outcomes", "Outcomes per run", "How every scenario ended.")}${card("perf", "Speed and cost", "Per run.", seg("pm", [["tps", "Tok/s"], ["ttft", "First token"], ["cost", "Cost"], ["time", "Time"]], "Metric"))}</div>
</section>
<section class="stack needs"><div class="head"><h2>Selected run</h2></div>
<div class="card" style="padding:16px 18px" id="run-head"></div>
<div class="card"><div class="ch"><span class="t">By category${infoBtn("cats", "By category")}</span><span class="d">Passed out of attempted, weakest first, with the change since the previous run.</span></div><div id="cats" style="padding:6px 18px 14px;columns:3 300px;column-gap:28px"></div></div>
<div class="card"><div class="ch"><span class="t">Scenarios${infoBtn("scen", "Scenarios")}</span><span class="spacer"></span>${seg("sf", [["all", "All"], ["fail", "Not passing"], ["changed", "Changed"]], "Show")}<span class="d" id="scen-sum"></span></div><div id="scen"></div></div>
</section>
<section class="stack needs"><div class="head"><h2>History</h2></div>
<div class="card"><div class="ch"><span class="t">Runs${infoBtn("runs", "Runs")}</span><span class="d">Newest first. Click a row to open it; click a column title to sort.</span></div><div id="runs"></div></div>
${card("hist", "History per task", "One row per scenario or task, one block per run. Most failures first.")}
<div class="card"><div class="ch"><span class="t">Least reliable scenarios${infoBtn("rel", "Least reliable scenarios")}</span><span class="d">Across the runs shown, lowest pass rate first.</span></div><div id="rel"></div></div>
</section>
<section class="stack"><div class="head"><h2>Baselines and findings</h2></div>
<div class="card"><div class="ch"><span class="t">Baselines${infoBtn("base", "Baselines")}</span><span class="d">What each harness and model is compared against. None yet means its runs are not compared.</span></div><div id="base"></div></div>
<div class="card"><div class="ch"><span class="t">Issues found by evals${infoBtn("issues", "Issues found by evals")}</span><span class="d" id="issues-sum"></span></div><div id="issues"></div></div>
</section>`;
  return shell(
    "evals",
    "Evals",
    "How the GAIA agent scores in CI, run by run.",
    body,
    EVALS_JS.replace("__REPO__", JSON.stringify(repo)),
  );
}
