const $=s=>document.querySelector(s), main=$('main');
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>`&#${c.charCodeAt(0)};`);
const when=d=>new Date(d).toLocaleString();
let me=null, cats=[];
const roleName=u=>u.role=='requester'?({student:'Student',faculty:'Faculty',staff:'Staff'})[u.user_type]:ROLES[u.role];
const ROLES={requester:'Student / Faculty / Staff',agent:'IT Support',admin:'Admin'};
async function api(path,method='GET',body){
  const csrf=document.cookie.match(/csrf=([^;]+)/)?.[1]||'';
  const r=await fetch('/api/v1'+path,{method,headers:{'content-type':'application/json','x-csrf-token':csrf},body:body&&JSON.stringify(body)}).catch(()=>{throw Error('Server unreachable')});
  const d=r.status==204?null:await r.json().catch(()=>null);
  if(r.status==401&&me){me=null;location.hash='';route()}
  if(!r.ok) throw Error(Array.isArray(d?.detail)?d.detail.map(e=>e.loc.at(-1)+': '+e.msg).join('; '):d?.detail||'Request failed');
  return d;
}
const fail=e=>{let p=$('.err');if(!p){main.insertAdjacentHTML('afterbegin','<p class="err" role="alert"></p>');p=$('.err')}p.textContent=e.message;scrollTo(0,0)};
function form(sel,fn){$(sel).onsubmit=e=>{e.preventDefault();fn(Object.fromEntries(new FormData(e.target))).catch(fail)}}
const input=(n,label,type='text')=>`<label>${label}<input name="${n}" type="${type}" required></label>`;
const options=(list,sel)=>list.map(v=>`<option ${v==sel?'selected':''}>${v}</option>`).join('');
const catOptions=()=>cats.filter(c=>c.is_active).map(c=>`<option value="${c.id}">${esc(c.name)}</option>`).join('');
const account=n=>input('full_name','Full name')+input('email','Email','email')+input('password','Password (10+ characters)','password')+`<select name="user_type" aria-label="User type">${options(n)}</select>`;

const views={
 auth(){main.innerHTML=`<div class="card"><h2>Sign in</h2><form id="l">${input('email','Email','email')}${input('password','Password','password')}<button>Sign in</button></form></div>
  <div class="card"><h2>Register</h2><form id="r">${account(['student','faculty','staff'])}<button>Create account</button></form></div>`;
  const login=async d=>{await api('/auth/login','POST',{email:d.email,password:d.password});me=await api('/auth/me');location.hash='home';route()};
  form('#l',login);form('#r',async d=>{await api('/auth/register','POST',d);await login(d)})},
 async home(){const q={page:1,search:'',status:'',category_id:''};
  const s=await api('/stats'),total=Object.values(s).reduce((a,b)=>a+b,0);
  main.innerHTML=`<div class="stats">${[['Total',total],...['New','In Progress','Resolved','Closed'].map(k=>[k,s[k]||0])].map(([k,v])=>`<div class="card">${k}<h2>${v}</h2></div>`).join('')}</div>
  <div class="card"><input id="search" placeholder="Search subject" aria-label="Search"> <select id="status"><option value="">All statuses</option>${options(['New','In Progress','Resolved','Closed'])}</select> <select id="category_id"><option value="">All categories</option>${catOptions()}</select>
  <div id="list"></div><button id="prev">Previous</button> <button id="next">Next</button></div>`;
  const load=async()=>{const p=new URLSearchParams(Object.entries(q).filter(e=>e[1]));const t=await api('/tickets?'+p);
   $('#list').innerHTML=t.length?`<table><tr><th>ID<th>Subject<th>Owner<th>Category<th>Priority<th>Status<th>Created</tr>${t.map(x=>`<tr><td>${x.id}<td><a href="#t/${x.id}">${esc(x.subject)}</a><td>${esc(x.requester_name)}<td>${esc(cats.find(c=>c.id==x.category_id)?.name)}<td>${x.priority}<td>${x.status}<td>${when(x.created_at)}`).join('')}</table>`:'<p>No tickets found.</p>';
   $('#prev').disabled=q.page==1;$('#next').disabled=t.length<20};
  for(const k of ['search','status','category_id'])$('#'+k).onchange=e=>{q[k]=e.target.value;q.page=1;load().catch(fail)};
  $('#prev').onclick=()=>{q.page--;load().catch(fail)};$('#next').onclick=()=>{q.page++;load().catch(fail)};await load()},
 new(){main.innerHTML=`<div class="card"><h2>New ticket</h2><form id="f">${input('subject','Subject')}<textarea name="description" rows="6" placeholder="Describe the problem" required></textarea><select name="category_id">${catOptions()}</select><select name="priority">${options(['Low','Normal','High'],'Normal')}</select><button>Submit</button></form></div>`;
  form('#f',async d=>{const t=await api('/tickets','POST',{...d,category_id:+d.category_id});location.hash='t/'+t.id})},
 async t(id){const t=await api('/tickets/'+id),staff=me.role!='requester';
  main.innerHTML=`<div class="card"><h2>#${t.id} ${esc(t.subject)}</h2><p>${t.status} · ${t.priority} · ${esc(cats.find(c=>c.id==t.category_id)?.name)} · opened ${when(t.created_at)}</p><p>Owner: ${esc(t.requester_name)} (${esc(t.requester_email)})</p><pre>${esc(t.description)}</pre>
  ${staff?`<form id="e">Status<select name="status">${options(['New','In Progress','Resolved','Closed'],t.status)}</select>Priority<select name="priority">${options(['Low','Normal','High'],t.priority)}</select><label><input type="checkbox" name="mine" style="width:auto"> Assign to me</label> (assignee: ${t.assigned_agent_id?esc(t.assignee_name):'none'})<br><button>Update</button></form>`:''}</div>
  <div class="card"><h3>Conversation</h3>${t.comments.map(c=>`<p><b>${esc(c.author_name)+(c.author_id==t.requester_id?' (owner)':' (IT Support)')}</b> · ${when(c.created_at)}</p><pre>${esc(c.message)}</pre>`).join('')||'<p>No replies yet.</p>'}
  ${t.status=='Closed'?'':'<form id="c"><textarea name="message" required aria-label="Reply"></textarea><button>Reply</button></form>'}</div>
  <div class="card"><h3>History</h3>${t.history.map(h=>`<p>${when(h.created_at)}: ${h.new_status}</p>`).join('')}</div>`;
  if(staff)form('#e',async d=>{await api('/tickets/'+id,'PATCH',{status:d.status,priority:d.priority,...(d.mine&&{assigned_agent_id:me.id})});route()});
  if($('#c'))form('#c',async d=>{await api(`/tickets/${id}/comments`,'POST',d);route()})},
 profile(){main.innerHTML=`<div class="card"><h2>${esc(me.full_name)}</h2><p>${esc(me.email)} · ${roleName(me)}</p><form id="f">${input('current_password','Current password','password')}${input('password','New password','password')}<button>Change password</button></form></div>`;
  form('#f',async d=>{await api('/auth/password','POST',d);main.innerHTML='<p>Password changed.</p>'})},
 async admin(page=1){page=+page;const users=await api('/admin/users?page='+page);
  main.innerHTML=`<div class="card"><h2>Users</h2><table>${users.map(u=>`<tr><td>${u.id}<td>${esc(u.full_name)}<br>${esc(u.email)}<br>${roleName(u)}<td><select data-role="${u.id}">${Object.entries(ROLES).map(([k,v])=>`<option value="${k}" ${k==u.role?'selected':''}>${v}</option>`).join('')}</select><td><button data-on="${u.id}" data-v="${!u.is_active}">${u.is_active?'Deactivate':'Activate'}</button>`).join('')}</table>${page>1?`<a href="#admin/${page-1}">Previous</a> `:''}${users.length==20?`<a href="#admin/${page+1}">Next</a>`:''}</div>
  <div class="card"><h2>New IT Support account</h2><form id="a">${account(['staff'])}<button>Create account</button></form></div>
  <div class="card"><h2>Categories</h2>${cats.map(c=>`<p>${esc(c.name)} <button data-cat="${c.id}">${c.is_active?'Disable':'Enable'}</button> <button data-name="${c.id}">Rename</button></p>`).join('')}<form id="k">${input('name','New category')}<button>Add</button></form></div>`;
  const save=(p,m,b)=>api(p,m,b).then(route).catch(fail);
  main.querySelectorAll('[data-role]').forEach(x=>x.onchange=()=>save('/admin/users/'+x.dataset.role,'PATCH',{role:x.value}));
  main.querySelectorAll('[data-on]').forEach(x=>x.onclick=()=>save('/admin/users/'+x.dataset.on,'PATCH',{is_active:x.dataset.v=='true'}));
  main.querySelectorAll('[data-cat]').forEach(x=>x.onclick=()=>{const c=cats.find(c=>c.id==x.dataset.cat);save('/admin/categories/'+c.id,'PUT',{name:c.name,description:c.description,is_active:!c.is_active})});
  main.querySelectorAll('[data-name]').forEach(x=>x.onclick=()=>{const c=cats.find(c=>c.id==x.dataset.name),name=prompt('New name',c.name);if(name)save('/admin/categories/'+c.id,'PUT',{name,description:c.description,is_active:c.is_active})});
  form('#a',async d=>{await api('/admin/agents','POST',d);route()});form('#k',async d=>{await api('/admin/categories','POST',d);route()})}
};
async function route(){
  try{
    let [v,arg]=location.hash.slice(1).split('/');
    if(me){cats=await api('/categories');if(!views[v]||v=='auth'||(v=='admin'&&me.role!='admin'))v='home'}else v='auth';
    $('nav').innerHTML=me?`<a href="#home">Dashboard</a>${me.role=='requester'?'<a href="#new">New ticket</a>':''}${me.role=='admin'?'<a href="#admin">Admin</a>':''}${me.role!='requester'?'<a href="/trace.html" target="_blank" rel="noopener">Live trace</a>':''}<a href="#profile">Profile</a><a href="#" id="out">Sign out</a>`:'';
    if(me)$('#out').onclick=e=>{e.preventDefault();api('/auth/logout','POST').then(()=>{me=null;location.hash='';route()}).catch(fail)};
    await views[v](arg);
  }catch(e){fail(e)}
}
onhashchange=route;
api('/auth/me').then(u=>me=u).catch(()=>{}).finally(route);
