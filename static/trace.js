const $=s=>document.querySelector(s), feed=$('#feed');
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>`&#${c.charCodeAt(0)};`);
const ICON={ok:'\u2714',warn:'\u26A0',fail:'\u2716',info:'\u2022'}, LABEL={received:'Routing',authentication:'Authentication',authorization:'Authorization',validation:'Validation',category:'Category',database:'Database',route:'Route logic',response:'Response'};
const reqs=new Map(); let maxSeq=0, cleared=+sessionStorage.getItem('traceCleared')||0, boot=null, pollTimer=null, polling=false, wait=1, connected=false, denied=false;
const clock=t=>{const d=new Date(t);return d.toLocaleTimeString([],{hour12:false})+'.'+String(d.getMilliseconds()).padStart(3,'0')};

function setConn(kind,text){const c=$('#conn');c.className='pill '+kind;c.textContent=text;connected=kind=='ok';showEmpty()}
function showEmpty(){const e=$('#empty'),n=feed.children.length,shown=[...feed.children].some(x=>!x.hidden);
  e.hidden=shown;
  e.innerHTML=denied?`<h3>Access</h3><p>${esc(denied)}</p><p><a href="/">Open the Helpdesk</a></p>`
   :!connected?'<h3>Not connected</h3><p>Trying to reach the server. Events appear here as soon as the connection is back.</p>'
   :n?'<p>No requests match this filter.</p>':'<h3>Waiting for activity</h3><p>Open the <a href="/" target="_blank" rel="noopener">Helpdesk</a> in another tab and submit a ticket as a student. Every request shows up here with its full lifecycle.</p>';}
function stats(){let w=0,f=0;reqs.forEach(r=>{const s=state(r);if(s=='warn')w++;if(s=='fail')f++});$('#count').textContent=`${reqs.size} requests \u00B7 ${w} rejected \u00B7 ${f} failed`}
function state(r){const resp=r.ev.find(e=>e.stage=='response');if(r.ev.some(e=>e.status=='fail')||(resp&&resp.detail.http_status>=500))return'fail';
  if(r.ev.some(e=>e.status=='warn')||(resp&&resp.detail.http_status>=400))return'warn';return resp?'ok':'run'}
function visible(r){const f=$('#filter').value,s=state(r);return f=='all'||(f=='writes'&&r.method!='GET')||(f=='problems'&&(s=='warn'||s=='fail'))}

function analysis(r,a){if(!a||!a.fault)return'';const f=a.fault,k=state(r)=='fail'?'fail':'';
  const known=f.cause=='unknown'?'The root cause is unknown from what the application recorded.':'';
  return `<div class="an ${k}"><h4>${a.outcome=='failed'?'Failure analysis':'Why this request was rejected'}</h4><dl>
  <dt>A. Where</dt><dd>${esc(a.request)} \u2014 stage: <b>${esc(a.stage_label||a.stage)}</b>${a.user?' \u2014 user: '+esc(a.user):''}</dd>
  <dt>B. Attempting</dt><dd>${esc(a.operation)}</dd>
  <dt>C. Completed before</dt><dd>${a.completed.length?a.completed.map(c=>'\u2714 '+esc(c)).join('<br>'):'Nothing yet.'}</dd>
  <dt>D. Fault</dt><dd>${esc(f.explanation)} <span class="meta">(${esc(f.type||'')}${f.status?', HTTP '+f.status:''}${f.origin?', raised in '+esc(f.origin):''})</span> ${esc(known)}</dd>
  <dt>E. Outcome</dt><dd>${a.request_stopped?'The request stopped at this stage; later stages did not run. ':''}${esc(a.transaction.text)} Response: <b>HTTP ${a.http_status} ${esc(a.http_phrase)}</b>.</dd>
  <dt>F. Correlation</dt><dd><span class="rid">${esc(r.rid)}</span> \u2014 the ${r.ev.length} events listed here share this ID.</dd></dl></div>`}
function sequence(r){return `<div class="seq">${r.ev.map(e=>`<span class="${e.status=='fail'?'f':e.status=='warn'?'w':''}">${esc(e.title)}</span>`).join(' \u2192 ')}</div>`}

function render(r){let el=r.el;if(!el){el=r.el=document.createElement('details');el.className='req';
  el.ontoggle=()=>{r.open=el.open};feed.appendChild(el)}
  const s=state(r),resp=r.ev.find(e=>e.stage=='response'),first=r.ev[0],a=resp?.detail.analysis,prob=s=='warn'||s=='fail';
  if(r.open===undefined)r.open=r.method!='GET'||prob; if(prob&&!r.forced){r.open=true;r.forced=1}
  el.className='req '+s;el.hidden=!visible(r);el.open=r.open;
  el.innerHTML=`<summary><span class="pill ${s=='run'?'':s}">${resp?'HTTP '+resp.detail.http_status:'in progress...'}</span><span class="path">${esc(r.method)} ${esc(r.path)}</span>
   <span class="meta">${esc(a?.operation||'')} \u00B7 ${clock(first.t)}${resp?' \u00B7 '+resp.ms+' ms':''} \u00B7 ID <span class="rid">${esc(r.rid)}</span></span></summary>
   ${prob?sequence(r):''}${analysis(r,a)}
   <ol class="tl">${r.ev.map(e=>`<li class="${e.status}"><span class="ms">+${e.ms} ms</span><span class="ico">${ICON[e.status]||''}</span><div><b>${esc(e.title)}</b><span class="stg">${esc(LABEL[e.stage]||e.stage)}</span><div class="msg">${esc(e.message)}</div></div></li>`).join('')}</ol>`}

function add(ev){if(ev.seq<=cleared)return;maxSeq=Math.max(maxSeq,ev.seq);
  let r=reqs.get(ev.rid);if(!r){r={rid:ev.rid,method:ev.method,path:ev.path,ev:[]};reqs.set(ev.rid,r)}
  if(r.ev.some(e=>e.seq==ev.seq))return;r.ev.push(ev);r.ev.sort((a,b)=>a.seq-b.seq);render(r);
  while(reqs.size>300){const k=reqs.keys().next().value;reqs.get(k).el?.remove();reqs.delete(k)}
  stats();showEmpty();if($('#auto').checked)scrollTo({top:document.body.scrollHeight})}

function notice(t){const n=$('#notice');n.textContent=t;n.hidden=!t}
function schedulePoll(delay){clearTimeout(pollTimer);pollTimer=setTimeout(poll,delay)}
async function poll(){
  if(polling||denied)return;
  polling=true;
  let nextDelay=1500;
  try{
    const response=await fetch('/api/v1/trace/events?after='+Math.max(maxSeq,cleared)+'&limit=500',
      {method:'GET',credentials:'same-origin',cache:'no-store',headers:{'Accept':'application/json'}});
    if(response.status===401||response.status===403){
      denied=response.status===401?'Your session has expired. Sign in again in the Helpdesk, then reload this page.':'Only IT Support and Admin accounts can use this dashboard.';
      setConn('fail','Access denied');showEmpty();return;
    }
    if(response.status===503){denied='Tracing is disabled on the server.';setConn('fail','Disabled');showEmpty();return;}
    if(!response.ok)throw new Error('HTTP '+response.status);
    const data=await response.json();
    if(boot&&boot!==data.boot){
      notice('The application restarted. Events recorded before the restart were held in memory and are gone.');
      reqs.forEach(r=>r.el?.remove());reqs.clear();feed.innerHTML='';maxSeq=0;cleared=0;sessionStorage.removeItem('traceCleared');stats();
    }
    boot=data.boot;
    if(data.dropped>0)notice(data.dropped+' event(s) rolled out of the server buffer before this browser received them.');
    for(const event of data.events)add(event);
    wait=1;setConn('ok','Live · polling');
    nextDelay=data.has_more?100:1500;
  }catch(error){
    setConn('fail','Disconnected — retrying in '+wait+' s');
    nextDelay=wait*1000;wait=Math.min(wait*2,15);
  }finally{
    polling=false;
    if(!denied)schedulePoll(nextDelay);
  }
}
function connect(){clearTimeout(pollTimer);poll()}

$('#filter').onchange=()=>{reqs.forEach(render);showEmpty()};
$('#clear').onclick=()=>{cleared=Math.max(maxSeq,cleared);sessionStorage.setItem('traceCleared',cleared);reqs.clear();feed.innerHTML='';notice('');stats();showEmpty()};
stats();setConn('','Connecting...');connect();
