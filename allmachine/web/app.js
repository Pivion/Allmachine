"use strict";
const $ = selector => document.querySelector(selector);
$("#lanNotice").hidden=location.protocol!=="http:" || location.hostname==="127.0.0.1";
const el = (tag,text,cls) => {
  const node=document.createElement(tag);
  if(text!==undefined) node.textContent=text;
  if(cls) node.className=cls;
  return node;
};
// Styled replacement for window.confirm. Resolves true only on the confirm button.
// With copyText it shows a read-only box instead, for when the clipboard is unavailable.
function ask(message,confirmLabel,cancelLabel,copyText){
  const dialog=$("#askDialog");
  if(dialog.open)return Promise.resolve(false);
  const split=message.indexOf("?")+1||message.length;
  $("#askTitle").textContent=message.slice(0,split).trim();
  const rest=message.slice(split).trim();
  $("#askText").textContent=rest;
  $("#askText").hidden=!rest;
  const copy=$("#askCopy");
  copy.hidden=copyText===undefined;
  copy.value=copyText||"";
  $("#askYes").textContent=confirmLabel||"Continue";
  $("#askNo").textContent=cancelLabel||"Cancel";
  $("#askNo").hidden=copyText!==undefined;
  return new Promise(resolve=>{
    dialog.returnValue="";
    dialog.onclose=()=>resolve(dialog.returnValue==="yes");
    $("#askYes").onclick=()=>dialog.close("yes");
    $("#askNo").onclick=()=>dialog.close();
    dialog.showModal();
    if(copyText===undefined)$("#askNo").focus();
    else{copy.focus();copy.select();}
  });
}
let current, previous, busy=false;
let project=sessionStorage.project, target=sessionStorage.machine;
const showError = message => {
  $("#error").hidden=!message;
  $("#error").textContent=message;
};
function authView(locked) {
  $("#login").hidden=!locked;
  if(locked) $("#preferences").hidden=true;
  $(".shell").hidden=locked || !$("#preferences").hidden;
  $("#integrations").hidden=locked||!current?.can_download;
  if((locked||!current?.can_download) && $("#integrationsDialog").open)$("#integrationsDialog").close();
  $("#settings").hidden=locked || current?.demo;
  $("#logout").hidden=locked || current?.demo;
  if (locked) {
    previous=null;
    current=null;
    for(const dialog of document.querySelectorAll("dialog[open]"))dialog.close();
    $("#history").replaceChildren();
    $("#activeJobs").replaceChildren();
    $("#activeSection").hidden=true;
    $("#list").replaceChildren();
  }
}
async function request(action,body) {
  const response=await fetch("/api/"+action,body ? {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)
  }:{});
  if (response.status===401) {
    authView(true);
    if (action==="state") return null;
  }
  if (!response.ok) throw new Error((await response.text()).slice(0,200));
  return response.json();
}
function choose(next,host) {
  project=next;
  target=host;
  showError("");
  draw();
}
function resourceSummary(machine){
  if(!machine.online||!machine.metrics)return "";
  return [["cpu","CPU"],["memory","RAM"],["disk","Disk"]].filter(([key])=>Number.isInteger(machine.metrics[key])).map(([key,title])=>title+" "+machine.metrics[key]+"%").join(" · ");
}
const cancelingJobs=new Set();
function activeJob(job){return job.status==="queued"||job.status==="running";}
async function cancelJob(job,host,button){
  if(cancelingJobs.has(job.id))return;
  const name=job.title+" · "+host+" · "+(job.project||"Home");
  if(!await ask("Cancel job #"+job.id+"?\n"+name+"\n\nThe worker will stop the command when it receives the request. This can leave unfinished files and will not undo changes.","Cancel job","Keep running"))return;
  cancelingJobs.add(job.id);
  button.disabled=true;
  showError("");
  try{
    await request("cancel-job",{id:job.id});
    previous=null;
    await refresh();
  }catch(error){
    showError(error.message);
    button.disabled=false;
  }finally{cancelingJobs.delete(job.id);}
}
// draw() rebuilds the lists, so remember which control had focus and give it back.
function focusKey(node){
  if(!node||!$(".shell").contains(node))return null;
  if(node.dataset.key)return node.dataset.key;
  if(node.tagName==="SUMMARY"&&node.parentNode.id)return "summary:"+node.parentNode.id;
  return null;
}
function restoreFocus(key){
  if(!key||(document.activeElement&&document.activeElement!==document.body))return;
  const node=key.startsWith("summary:")?document.getElementById(key.slice(8))?.querySelector("summary")
    :[...document.querySelectorAll(".shell [data-key]")].find(item=>item.dataset.key===key);
  node?.focus({preventScroll:true});
}
function draw() {
  const focused=focusKey(document.activeElement);
  const {machines,jobs,demo}=current;
  const desktops=current.desktops||[];
  const active=desktops.find(item=>item.id===sessionStorage.desktopId)||desktops[0];
  const desktop=active?.url||current.desktop;
  const picker=$("#desktopChoice");
  if(JSON.stringify(desktops)!==picker.dataset.signature){
    picker.dataset.signature=JSON.stringify(desktops);
    picker.replaceChildren(...desktops.map(d=>new Option(d.name,d.id)));
  }
  picker.hidden=desktops.length<2;
  if(active)picker.value=active.id;
  picker.onchange=()=>{sessionStorage.desktopId=picker.value;draw();};
  $("#copyAgent").hidden=!desktop || (active && !active.workspace);
  $("#manageDesktops").hidden=!(current.has_manager || (current.me?.role==="admin" && desktops.length));
  $("#desktopHeading").textContent=desktops.length>1?"Desktops":active?.name||"Agent desktop";
  $("#desktopState").textContent=active?desktopStatus(active.status)+" · "+(active.workspace?"Shared workspace":"Separate home"):"Shared Ubuntu workspace";
  const stopped=active && ["missing","exited","dead","created"].includes(active.status);
  const sources=current.project_sources||{};
  const sourceFor=name=>Object.hasOwn(sources,name)?sources[name]:null;
  const sourceLabel=name=>{
    const location=sourceFor(name);
    if(location){
      const on=location.kind==="nas"?"NAS":location.kind==="machine"?location.machine:"Server";
      return on+" · "+location.folder;
    }
    const hosts=machines.filter(m=>Object.hasOwn(m.projects,name)).map(m=>m.name);
    return hosts.length?hosts.join(", "):"Storage offline";
  };
  const names=[...new Set(machines.flatMap(m=>Object.keys(m.projects)).concat(Object.keys(sources),jobs.filter(j=>j.project && activeJob(j)).map(j=>j.project)))].sort();
  if (!names.includes(project)) project=names.includes("Ridgeline")?"Ridgeline":names[0];
  const storage=sourceFor(project);
  const ready=m=>m.online && ((m.id==="vm" && storage?.kind==="machine" && storage.mounted) || (m.mounted && Object.hasOwn(m.projects,project)));
  const usable=m=>ready(m)||!!(m.online&&m.work&&m.on_demand?.includes(project));
  function machineStatus(m){
    const sharing=current.machine_folders?.some(f=>f.machine===m.id);
    if(m.terminal && !m.online && !sharing && !m.remote)return m.terminal==="busy"?"Terminal in use · Worker off":"Terminal ready · Worker off";
    if(sharing && !m.online) return m.remote?"Files and desktop online · Worker off":"Sharing folders · Worker off";
    if(!m.online) return m.remote?"Desktop online · Worker stopped":"Offline";
    if(m.id==="vm" && storage?.kind==="machine")return storage.mounted?"Mounted on agent desktop":storage.desktop?"Connecting to source PC":"Linux clients only";
    if(!ready(m)&&usable(m)) return "Work enabled · Mounts on demand";
    if(m.monitoring) return m.work?"Work enabled · Home directory":"Online · Monitoring only";
    if(!m.mounted) return m.id==="vm"&&!current.storage?"Choose project storage":"Storage unavailable";
    if(!project) return "Storage connected · No projects";
    if(!ready(m)) return "Project not in this folder";
    if(demo)return "Ready · Local process";
    if(m.id==="vm")return "Ready · Storage connected";
    if(m.work)return "Work enabled · Project connected";
    return "Project connected";
  }
  const selected=machines.find(m=>m.id===target) || machines.find(ready) || machines[0];
  target=selected.id;
  if (project) sessionStorage.project=project;
  sessionStorage.machine=target;
  $("#mode").textContent=demo?"Local demo":"";
  $("#selkies").hidden=!desktop||!!stopped;
  $("#nodesk").hidden=!!desktop;
  $("#nodesk").textContent=current.me.role==="viewer"?"Operator access required":current.has_manager?"Create or restore a desktop":"No desktop linked";
  const local=current.lan_desktop && active?new URL(active.url,current.lan_desktop).href:current.lan_desktop;
  const direct=local && (localStorage.preferLAN==="true" || location.hostname===new URL(local).hostname);
  $("#selkies").textContent=direct?"Open over LAN":"Open desktop";
  $("#directDesktop").hidden=!!stopped || !local || location.hostname===new URL(local).hostname;
  if(desktop){
    $("#selkies").href=direct?local:desktop;
    $("#directDesktop").textContent=direct?"Use current site":"Open over LAN";
    $("#directDesktop").href=direct?desktop:local||desktop;
  }
  $("#list").replaceChildren(...names.map(name=>{
    const button=el("button");
    const content=el("span",sourceFor(name)?.project||name);
    content.append(el("small",sourceLabel(name)));
    button.append(content);
    button.title=name+" · "+sourceLabel(name);
    button.dataset.key="project:"+name;
    button.setAttribute("aria-pressed",name===project);
    button.onclick=()=>choose(name,target);
    return button;
  }));
  $("#kicker").textContent=demo?"Sample project":project?sourceLabel(project):"Projects";
  $("#project").textContent=storage?.project||project||"Waiting for projects";
  const detail=$("#sourceDetail");
  detail.hidden=storage?.kind!=="machine";
  detail.textContent=detail.hidden?"":storage.mounted?"Agent desktop · ~/Machine folders/"+storage.folder+" · "+storage.machine:storage.desktop?"Waiting for desktop mount":"Shared with Linux clients only";
  $("#count").textContent=project?machines.filter(usable).length+" of "+machines.length+" machines ready":demo?"Waiting for a worker":!current.storage?"Connect a project location in Settings → Storage.":"Create a folder in your project location to get started.";
  $("#machines").replaceChildren(...machines.map(m=>{
    const button=el("button",undefined,"machine");
    const text=el("span",m.name);
    text.append(el("small",machineStatus(m)));
    for(const folder of current.machine_folders||[]){
      if(folder.machine===m.id)text.append(el("small","Sharing · "+folder.name));
    }
    const usage=resourceSummary(m);
    if(usage)text.append(el("small",usage,"usage"));
    button.append(el("span",undefined,m.id==="vm"?"server":"monitor"),text);
    button.setAttribute("aria-pressed",m.id===target);
    button.dataset.key="machine:"+m.id;
    button.onclick=()=>choose(project,m.id);
    return button;
  }));
  const activeJobs=jobs.filter(activeJob);
  const history=jobs.filter(j=>!activeJob(j) && (j.project===project || (!j.project && j.machine===target)));
  const actions=$("#actions");
  actions.replaceChildren();
  if(!current.storage && !demo && current.me.role==="admin" && selected.id==="vm"){
    actions.append(actionButton("Add project storage",()=>{panel="storagePane";return settings();},"primary"));
  }
  if(selected.online && selected.work)actions.append(el("small","Server agents can run commands here · "+selected.id));
  if(selected.online && selected.work && current.can_choose_worker && desktop && !stopped && (!active||active.workspace) && location.protocol==="https:"){
    const use=el("button",(active?current.desktop_targets?.[active.id]:current.preferred_machine)===selected.id?"Open agent desktop ↗":"Use with agent desktop ↗","primary");
    use.title="Set this computer as the test machine for the shared agent desktop";
    use.onclick=async()=>{
      try{
        await request("work-target",{machine:selected.id,desktop_id:active?.id||"main"});
        location.assign($("#selkies").href);
      }catch(error){showError(error.message);}
    };
    actions.append(use);
  }
  if(selected.terminal==="ready"){
    const link=el("a","Open terminal ↗");
    link.target="_blank";
    link.rel="noopener noreferrer";
    link.href="/terminal.html?machine="+encodeURIComponent(selected.id);
    actions.append(link);
  }else if(selected.terminal==="busy")actions.append(el("small","Terminal in use"));
  if(selected.remote==="ready"){
    const link=el("a","Open remote desktop ↗","primary");
    link.target="_blank";
    link.rel="noopener noreferrer";
    link.href="/remote.html?machine="+encodeURIComponent(selected.id);
    actions.append(link);
  }else if(selected.remote==="busy"){
    actions.append(el("small","Remote desktop in use"));
  }else if(selected.screen) {
    const link=el("a","Open remote screen ↗");
    link.target="_blank";
    link.rel="noopener noreferrer";
    link.href=selected.screen;
    actions.append(link);
  }
  const open=new Set([...document.querySelectorAll("details[open]")].map(node=>node.id));
  function jobRow(j){
    const row=el("details",undefined,"job");
    row.id="job"+j.id;
    row.open=open.has(row.id);
    const summary=el("summary");
    const host=machines.find(m=>m.id===j.machine);
    const unknown=!host?.online && activeJob(j);
    const stopping=activeJob(j) && (j.cancellation==="requested"||j.cancellation==="sent");
    const date=new Date(j.created*1000);
    const when=el("time",date.toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"}));
    when.dateTime=date.toISOString();
    const machine=host?.name||j.machine;
    const info=el("span",j.title+" · "+machine+(Number.isInteger(j.exit_code)?" · Exit "+j.exit_code:""));
    if(activeJob(j)||!j.project)info.append(el("small","#"+j.id+" · "+(j.project||"Home"),"job-place"));
    const label=stopping?(unknown?"Cancel pending":"Canceling…"):unknown?"Connection lost":j.cancellation==="canceled"?"Canceled":j.status;
    const status=el("span",label,"status "+(stopping?"stopping":j.status));
    if(stopping)status.title="Waiting for the worker to stop this command.";
    summary.append(info,el("small",undefined),status);
    summary.children[1].append(when);
    row.append(summary,el("pre",j.log || "No output yet."));
    if(!activeJob(j)||!j.agent||!current.can_cancel_jobs||stopping)return row;
    const wrap=el("div",undefined,"active-job");
    const cancel=el("button","Cancel job","remove cancel-job");
    cancel.disabled=cancelingJobs.has(j.id);
    cancel.setAttribute("aria-label","Cancel job #"+j.id+" on "+machine);
    cancel.dataset.key="cancel:"+j.id;
    cancel.onclick=()=>cancelJob(j,machine,cancel);
    wrap.append(row,cancel);
    return wrap;
  }
  $("#activeSection").hidden=!activeJobs.length;
  $("#activeJobs").replaceChildren(...activeJobs.map(jobRow));
  const results=history.map(jobRow);
  $("#history").replaceChildren(...(results.length?results:[el("div","No finished jobs for this selection yet.","empty")]));
  for(const node of actions.querySelectorAll("button,a"))node.dataset.key="action:"+node.textContent;
  restoreFocus(focused);
}
let loading=false;
async function refresh(){
  if(loading) return;
  loading=true;
  try {
    const data=await request("state");
    if(!data) return;
    if($("#error").textContent==="Dashboard disconnected. Retrying…") showError("");
    current=data;
    const desired=new URLSearchParams(location.search).get("desktop");
    if(desired){
      history.replaceState(null,"","/");
      const open=desired==="1"?data.desktop:data.desktops?.find(d=>d.id===desired)?.url;
      if(open){location.replace(open);return;}
      showError("Your account does not have desktop access.");
    }
    authView(false);
    const now=JSON.stringify(data);
    if(now!==previous) {draw(); previous=now;}
  } catch(error) {
    showError("Dashboard disconnected. Retrying…");
    previous=null;
    $("#actions").replaceChildren();
  } finally { loading=false; }
}
$("#logout").onclick=async()=>{
  try { await request("logout",{}); location.reload(); }
  catch(error) { showError(error.message); }
};
const poll=()=>{if(!$("#login").hidden || busy || document.hidden) return; refresh();};
setInterval(poll,1500);
document.addEventListener("visibilitychange",poll);
