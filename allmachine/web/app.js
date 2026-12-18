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
    if(typeof adminData!=="undefined")adminData=undefined;
    for(const dialog of document.querySelectorAll("dialog[open]"))dialog.close();
    $("#history").replaceChildren();
    $("#activeJobs").replaceChildren();
    $("#activeSection").hidden=true;
    for(const id of ["#list","#machines","#desktops"])$(id).replaceChildren();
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
// Keep a card's element while its data is unchanged. Rebuilding every card on
// each refresh closed open dropdowns and could swallow a click in progress.
function sync(container,items,key,signature,build,empty){
  if(!items.length&&empty){
    if(container.firstElementChild?.dataset.empty!==empty){
      const note=el("div",empty,"empty");
      note.dataset.empty=empty;
      container.replaceChildren(note);
    }
    return;
  }
  const old=new Map([...container.children].map(node=>[node.dataset.id,node]));
  const next=items.map(item=>{
    const id=String(key(item)),mark=signature(item),kept=old.get(id);
    if(kept&&kept.dataset.sig===mark)return kept;
    const node=build(item);
    node.dataset.id=id;
    node.dataset.sig=mark;
    return node;
  });
  if(next.length!==container.children.length||next.some((node,i)=>node!==container.children[i]))container.replaceChildren(...next);
}
function link(text,href,cls){
  const node=el("a",text,cls);
  node.target="_blank";
  node.rel="noopener noreferrer";
  node.href=href;
  return node;
}
function draw() {
  const focused=focusKey(document.activeElement);
  const {machines,jobs,demo}=current;
  const admin=current.me.role==="admin";
  const sources=current.project_sources||{};
  const sharing=m=>(current.machine_folders||[]).filter(f=>f.machine===m.id);
  const stoppedDesktop=d=>["missing","exited","dead","created"].includes(d.status);
  // A server without the manager still has its single linked desktop.
  const desktops=current.desktops?.length?current.desktops:current.desktop?[{id:"main",name:"Agent desktop",url:current.desktop,status:"",workspace:true,single:true}]:[];
  const workers=machines.filter(m=>m.online&&m.work);

  $("#mode").textContent=demo?"Local demo":"";
  const online=machines.filter(m=>m.online||m.remote||m.terminal).length;
  const running=desktops.filter(d=>!stoppedDesktop(d)).length;
  const names=[...new Set(machines.flatMap(m=>Object.keys(m.projects)).concat(Object.keys(sources)))].sort();
  $("#count").textContent=[
    online+" of "+machines.length+(machines.length===1?" machine":" machines")+" online",
    desktops.length?running+" of "+desktops.length+(desktops.length===1?" desktop":" desktops")+" running":"",
    names.length+(names.length===1?" project":" projects"),
  ].filter(Boolean).join(" · ");

  // Desktops
  const managing=typeof adminData!=="undefined"&&adminData?.configuration?adminData:null;
  $("#desktopAdmin").hidden=$("#desktopHelp").hidden=!managing?.desktops;
  $("#machineHint").hidden=!managing;
  if(!managing)$("#machineEditor").hidden=true;
  $("#nodesk").hidden=!!desktops.length;
  $("#nodesk").textContent=current.me.role==="viewer"?"Opening a desktop needs operator access.":current.has_manager?"No desktop yet. Create one with New desktop or restore a saved home.":demo?"The demo has no desktop. A full installation opens one here.":"No desktop is linked to this server.";
  const desktopModel=managing?.desktops;
  sync($("#desktops"),desktops,d=>d.id,d=>JSON.stringify([d,workers.map(m=>[m.id,m.name]),current.preferred_machine,current.desktop_targets?.[d.id],current.can_choose_worker,current.lan_desktop,localStorage.preferLAN,admin,
    desktopModel&&[desktopModel.items.find(item=>item.id===d.id),desktopModel.progress,desktopModel.online,desktopModel.limit,desktopModel.items.length]]),d=>{
    const card=el("div",undefined,"card");
    const head=el("div",undefined,"card-head");
    head.append(el("span",undefined,"monitor"),el("strong",d.name));
    if(d.status)head.append(el("span",desktopStatus(d.status),"status "+(d.status==="healthy"||d.status==="running"?"success":d.status==="unhealthy"?"failed":"")));
    card.append(head,el("small",d.workspace?"Shared workspace · projects, storage and work machines":"Separate home · no project folders"));
    const stopped=stoppedDesktop(d);
    if(d.workspace&&!stopped&&current.can_choose_worker&&location.protocol==="https:"){
      const chosen=d.single?current.preferred_machine:current.desktop_targets?.[d.id];
      const label=el("label","Test machine for agents");
      const pick=el("select");
      pick.dataset.key="target:"+d.id;
      if(!workers.some(m=>m.id===chosen))pick.append(new Option(workers.length?"Choose a machine":"No work-enabled machine online",""));
      for(const m of workers)pick.append(new Option(m.name,m.id));
      pick.value=workers.some(m=>m.id===chosen)?chosen:"";
      pick.disabled=!workers.length;
      pick.onchange=async()=>{
        if(!pick.value)return;
        try{await request("work-target",{machine:pick.value,desktop_id:d.id});previous=null;await refresh();}
        catch(error){showError(error.message);}
      };
      label.append(pick);
      card.append(label);
    }
    const actions=el("div",undefined,"controls");
    if(stopped)actions.append(el("small",admin?"Stopped. Use Start below.":"Stopped. Ask an administrator to start it."));
    else{
      const local=current.lan_desktop?new URL(d.url,current.lan_desktop).href:null;
      const here=local&&location.hostname===new URL(local).hostname;
      const direct=local&&(localStorage.preferLAN==="true"||here);
      actions.append(link(direct?"Open over LAN ↗":"Open desktop ↗",direct?local:d.url,"primary"));
      if(local&&!here)actions.append(link(direct?"Use current site ↗":"Open over LAN ↗",direct?d.url:local));
      if(d.workspace){
        const copy=el("button","Copy agent prompt");
        copy.type="button";
        copy.onclick=()=>copyAgentPrompt(copy);
        actions.append(copy);
      }
    }
    card.append(actions);
    const manage=managing?desktopAdminControls(d):null;
    if(manage){
      card.append(el("small",manage.info),el("small",manage.apps,"card-apps"));
      const row=el("div",undefined,"controls manage");
      row.append(...manage.buttons);
      card.append(row);
    }
    for(const node of card.querySelectorAll("a,button"))node.dataset.key="desktop:"+d.id+":"+node.textContent;
    return card;
  });

  // Machines
  function machineStatus(m){
    const shared=sharing(m).length;
    if(!m.online){
      if(shared)return m.remote?"Files and desktop online · Worker off":"Sharing folders · Worker off";
      if(m.remote)return "Desktop online · Worker stopped";
      if(m.terminal)return m.terminal==="busy"?"Terminal in use · Worker off":"Terminal ready · Worker off";
      return "Offline";
    }
    if(demo)return "Ready · Local process";
    if(m.id==="vm")return current.storage?"Online · Storage connected":"Online · Choose project storage";
    return m.work?"Online · Agents can run commands":"Online · Monitoring only";
  }
  // Usage figures change constantly, so they are updated in place below.
  sync($("#machines"),machines,m=>m.id,m=>JSON.stringify([{...m,metrics:null},sharing(m),current.storage,admin,demo,
    managing&&[managing.installations?.[m.id],managing.configuration.general.updates,current.client_version]]),m=>{
    const card=el("div",undefined,"card machine"+(m.online||m.remote||m.terminal?"":" offline"));
    const head=el("div",undefined,"card-head");
    head.append(el("span",undefined,m.id==="vm"?"server":"monitor"),el("strong",m.name));
    card.append(head,el("small",machineStatus(m)));
    const connected=Object.keys(m.projects).length;
    const later=(m.on_demand||[]).length;
    if(m.online&&(connected||later))card.append(el("small",connected?connected+(connected===1?" project connected":" projects connected"):later+(later===1?" project mounts on demand":" projects mount on demand")));
    for(const folder of sharing(m))card.append(el("small","Sharing · "+folder.name));
    card.append(el("small",undefined,"usage"));
    if(m.system?.version)card.append(el("small","Launcher "+m.system.version+(m.system.os?" · "+m.system.os:"")));
    const actions=el("div",undefined,"controls");
    if(m.id==="vm"&&!current.storage&&!demo&&admin)actions.append(actionButton("Add project storage",()=>openSettings("storagePane"),"primary"));
    if(m.terminal==="ready")actions.append(link("Open terminal ↗","/terminal.html?machine="+encodeURIComponent(m.id)));
    else if(m.terminal==="busy")actions.append(el("small","Terminal in use"));
    if(m.remote==="ready")actions.append(link("Open remote desktop ↗","/remote.html?machine="+encodeURIComponent(m.id),"primary"));
    else if(m.remote==="busy")actions.append(el("small","Remote desktop in use"));
    else if(m.screen)actions.append(link("Open remote screen ↗",m.screen));
    if(actions.children.length)card.append(actions);
    const manage=managing?machineAdminControls(m):null;
    if(manage){
      card.append(...manage.notes);
      const row=el("div",undefined,"controls manage");
      row.append(...manage.buttons);
      card.append(row);
    }
    for(const node of card.querySelectorAll("a,button"))node.dataset.key="machine:"+m.id+":"+node.textContent;
    return card;
  });
  for(const m of machines){
    const note=[...$("#machines").children].find(node=>node.dataset.id===m.id)?.querySelector(".usage");
    const usage=resourceSummary(m);
    if(note&&note.textContent!==usage)note.textContent=usage;
    if(note)note.hidden=!usage;
  }

  // Projects
  const projectMark=name=>JSON.stringify([name,sources[name],machines.map(m=>[m.name,m.online,m.mounted,m.work,Object.hasOwn(m.projects,name),m.on_demand?.includes(name)])]);
  sync($("#list"),names,name=>name,projectMark,name=>{
    const location=Object.hasOwn(sources,name)?sources[name]:null;
    const card=el("div",undefined,"card project");
    const head=el("div",undefined,"card-head");
    head.append(el("span",undefined,"folder"),el("strong",location?.project||name));
    card.append(head);
    const hosts=machines.filter(m=>Object.hasOwn(m.projects,name));
    card.append(el("small",location?(location.kind==="nas"?"NAS":location.kind==="machine"?location.machine:"Server")+" · "+location.folder:hosts.length?"On "+hosts.map(m=>m.name).join(", "):"Storage offline"));
    if(location?.kind==="machine")card.append(el("small",location.mounted?"Agent desktop · ~/Machine folders/"+location.folder+" · "+location.machine:location.desktop?"Waiting for desktop mount":"Shared with Linux clients only"));
    const ready=hosts.filter(m=>m.online&&m.mounted).map(m=>m.name);
    const later=machines.filter(m=>m.online&&m.work&&m.on_demand?.includes(name)&&!ready.includes(m.name)).map(m=>m.name);
    if(ready.length&&location)card.append(el("small","Connected on "+ready.join(", ")));
    if(later.length)card.append(el("small","Mounts on demand on "+later.join(", ")));
    return card;
  },demo?"Waiting for a worker.":!current.storage?"Connect a project location in Settings → Storage.":"Create a folder in your project location to get started.");

  // Jobs from every machine and project, newest first, with no filter.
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
    const today=date.toDateString()===new Date().toDateString();
    const when=el("time",(today?"":date.toLocaleDateString([],{month:"short",day:"numeric"})+" ")+date.toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"}));
    when.dateTime=date.toISOString();
    const machine=host?.name||j.machine;
    const info=el("span",j.title+(Number.isInteger(j.exit_code)?" · Exit "+j.exit_code:""));
    info.append(el("small","#"+j.id+" · "+machine+" · "+(j.project||"Home folder"),"job-place"));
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
  const activeJobs=jobs.filter(activeJob);
  const finished=jobs.filter(j=>!activeJob(j));
  $("#activeSection").hidden=!activeJobs.length;
  const jobMark=j=>JSON.stringify([j,machines.find(m=>m.id===j.machine)?.online,machines.find(m=>m.id===j.machine)?.name,current.can_cancel_jobs,cancelingJobs.has(j.id)]);
  sync($("#activeJobs"),activeJobs,j=>j.id,jobMark,jobRow);
  $("#jobNote").textContent=finished.length?"Latest "+finished.length+" from all machines and projects":"";
  sync($("#history"),finished,j=>j.id,jobMark,jobRow,"No jobs have run yet.");
  restoreFocus(focused);
}
let loading=false, loadingAdmin=false;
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
    // Admins manage machines and desktops from the home cards, so load that data once.
    if(data.me.role==="admin"&&!data.demo&&typeof adminData!=="undefined"&&!adminData&&!loadingAdmin){
      loadingAdmin=true;
      settings().finally(()=>{loadingAdmin=false;});
    }
  } catch(error) {
    showError("Dashboard disconnected. Retrying…");
    previous=null;
  } finally { loading=false; }
}
$("#logout").onclick=async()=>{
  try { await request("logout",{}); location.reload(); }
  catch(error) { showError(error.message); }
};
const poll=()=>{if(!$("#login").hidden || busy || document.hidden) return; refresh();};
setInterval(poll,1500);
document.addEventListener("visibilitychange",poll);
