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
// adminLoaded says the management data in adminData (admin.js) has arrived.
let current, previous, busy=false, adminLoaded=false;
// A banner shows one message with a close button and hides itself after a while.
// seconds 0 keeps it until it is closed or replaced.
const banners={}, RETRYING="Dashboard disconnected. Retrying…";
function banner(id, message, seconds) {
  const box=$(id), state=banners[id]||(banners[id]={});
  clearTimeout(state.timer);
  // A lasting message that was closed stays closed until it changes.
  if(state.text===message && message && !seconds) return;
  state.text=message||"";
  box.hidden=!message;
  box.replaceChildren();
  if(!message) return;
  const text=document.createElement("span"), close=document.createElement("button");
  text.textContent=message;
  close.type="button";
  close.className="dismiss";
  close.textContent="×";
  close.title="Dismiss";
  close.setAttribute("aria-label","Dismiss");
  close.onclick=()=>seconds?banner(id,""):(box.hidden=true);
  box.append(text,close);
  if(seconds) state.timer=setTimeout(()=>banner(id,""),seconds*1000);
}
const showError = message => banner("#error",message,message===RETRYING?0:20);
const showNotice = message => banner("#notice",message,8);
function authView(locked) {
  $("#login").hidden=!locked;
  if(locked) $("#preferences").hidden=true;
  $(".shell").hidden=locked || !$("#preferences").hidden;
  $("#integrations").hidden=locked||!current?.can_download;
  $("#notesLink").hidden=locked||!current?.can_notes;
  if((locked||!current?.can_download) && $("#integrationsDialog").open)$("#integrationsDialog").close();
  $("#settings").hidden=locked || current?.demo;
  $("#logout").hidden=locked || current?.demo;
  $("#news").hidden=locked || !current?.server_version;
  $("#news").classList.toggle("fresh",!!current?.server_version && newsSeen()!==current.server_version);
  if (locked) {
    previous=null;
    current=null;
    if(adminLoaded)adminData=undefined;
    adminLoaded=false;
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
  if (response.status===428 && body && !("authorize" in body)) {
    // A step that raises privileges: ask for the password and send it again.
    const password=await askPassword();
    if(password===null) throw new Error("Not changed: the password was not given.");
    return request(action,{...body,authorize:password});
  }
  if (!response.ok) throw new Error((await response.text()).slice(0,200));
  return response.json();
}
function askPassword(){
  const dialog=$("#confirmDialog"), field=$("#confirmPassword");
  if(dialog.open)return Promise.resolve(null);
  return new Promise(resolve=>{
    field.value="";
    dialog.returnValue="";
    dialog.onclose=()=>{
      const value=dialog.returnValue==="yes"&&field.value?field.value:null;
      field.value="";
      resolve(value);
    };
    $("#confirmNo").onclick=()=>dialog.close();
    $("#confirmForm").onsubmit=event=>{event.preventDefault();dialog.close("yes");};
    dialog.showModal();
    field.focus();
  });
}
// How long a temporary machine has, in the largest unit that says something.
function timeLeft(expires,now=Date.now()/1000){
  const seconds=Math.max(0,Math.round(expires-now)),hours=Math.floor(seconds/3600),minutes=Math.floor(seconds%3600/60);
  if(seconds<60)return "ends in under a minute";
  if(hours>=48)return "ends in "+Math.floor(hours/24)+" days";
  if(hours)return "ends in "+hours+" h"+(minutes?" "+minutes+" min":"");
  return "ends in "+minutes+" min";
}
function bytes(number){
  const units=["B","KB","MB","GB","TB","PB"];
  let step=0;
  while(number>=1024&&step<units.length-1){number/=1024;step++;}
  return number.toFixed(step>2&&number<100?1:0)+" "+units[step];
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
  if(!await ask("Cancel job #"+job.id+"?\n"+name+"\n\nThe machine will stop the command when it receives the request. This can leave unfinished files and will not undo changes.","Cancel job","Keep running"))return;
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
// One line of card text. It stays on a single line so every card has the
// same height; the full text is in the tooltip.
function line(text,cls){
  const node=el("small",text,cls?"line "+cls:"line");
  node.title=text;
  return node;
}
// A control that is shown but not available, so cards keep the same layout.
function unavailable(text,why){
  const node=el("button",text);
  node.type="button";
  node.disabled=true;
  node.title=why;
  return node;
}
let openMenu=null;
function closeMenus(){
  openMenu=null;
  for(const menu of document.querySelectorAll(".menu"))menu.hidden=true;
  for(const toggle of document.querySelectorAll(".menu-toggle"))toggle.setAttribute("aria-expanded","false");
}
document.addEventListener("click",event=>{if(!event.target.closest(".menu-wrap"))closeMenus();});
document.addEventListener("keydown",event=>{if(event.key==="Escape"&&openMenu)closeMenus();});
// Card header: icon, name, optional status badge and a menu behind an icon
// that holds the settings and management controls.
function cardShell(icon,name,status,id,menuItems){
  const card=el("div",undefined,"card");
  const head=el("div",undefined,"card-head");
  const title=el("strong",name);
  title.title=name;
  head.append(el("span",undefined,icon),title);
  if(status)head.append(el("span",status[0],"status "+status[1]));
  if(menuItems.length){
    const wrap=el("div",undefined,"menu-wrap");
    const toggle=el("button","⋯","menu-toggle");
    toggle.type="button";
    toggle.setAttribute("aria-label","Manage "+name);
    toggle.title="Manage "+name;
    toggle.setAttribute("aria-haspopup","true");
    const menu=el("div",undefined,"menu");
    menu.append(...menuItems);
    menu.hidden=openMenu!==id;
    toggle.setAttribute("aria-expanded",String(openMenu===id));
    toggle.onclick=()=>{
      const show=menu.hidden;
      closeMenus();
      if(show){openMenu=id;menu.hidden=false;toggle.setAttribute("aria-expanded","true");}
    };
    // Choosing an action closes the menu; using the picker does not.
    menu.addEventListener("click",event=>{if(event.target.closest("button,a"))closeMenus();});
    wrap.append(toggle,menu);
    head.append(wrap);
  }
  card.append(head);
  return card;
}
function link(text,href,cls){
  const node=el("a",text,cls);
  node.target="_blank";
  node.rel="noopener noreferrer";
  node.href=href;
  return node;
}
// The order of the home page's sections. Each account has its own.
const HOME=["desktops","apps","machines","storage","projects","agents","active","jobs"];
// The chosen order with every section in it: one that it does not name, such as
// a section that is new or hidden just now, follows the one it follows in usual.
function fullOrder(chosen,usual=HOME){
  const order=chosen.filter((name,index)=>usual.includes(name)&&chosen.indexOf(name)===index);
  usual.forEach((name,index)=>{
    if(!order.includes(name))order.splice(index?order.indexOf(usual[index-1])+1:0,0,name);
  });
  return order;
}
function placeSections(chosen){
  const sections=[...document.querySelectorAll("[data-home]")];
  const order=fullOrder(chosen||[]);
  // Moving a section scrolls and closes what is open in it, so only when needed.
  if(!sections.some((node,index)=>node.dataset.home!==order[index]))return;
  const parent=sections[0].parentNode;
  for(const name of order)parent.append(sections.find(node=>node.dataset.home===name));
}
function arrangeRow(name,title,note){
  const row=el("li");
  row.dataset.name=name;
  const label=el("span",title);
  if(note)label.append(el("small",note));
  const grip=el("span","⠿","grip");
  grip.setAttribute("aria-hidden","true");
  const arrow=(text,step,where)=>{
    const button=el("button",text);
    button.type="button";
    button.title="Move "+where;
    button.setAttribute("aria-label","Move "+title+" "+where);
    button.onclick=()=>{moveRow(row,step);button.focus();};
    return button;
  };
  row.append(grip,label,arrow("↑",-1,"up"),arrow("↓",1,"down"));
  row.onpointerdown=event=>{
    // A finger drags by the dots only: anywhere else it scrolls the list.
    if(event.button===0&&event.target.closest(event.pointerType==="touch"?".grip":"li")&&!event.target.closest("button"))dragRow(row,event);
  };
  return row;
}
function moveRow(row,step){
  const rows=[...$("#arrangeList").children],to=rows.indexOf(row)+step;
  if(!rows[to])return;
  rows[to][step<0?"before":"after"](row);
  rowsMoved(row);
}
function rowsMoved(row){
  const rows=[...$("#arrangeList").children];
  rows.forEach((node,index)=>{
    const [up,down]=node.querySelectorAll("button");
    // Not disabled: that would drop the focus of someone who holds the key.
    up.setAttribute("aria-disabled",String(!index));
    down.setAttribute("aria-disabled",String(index===rows.length-1));
  });
  if(row)$("#arrangeSaid").textContent=row.children[1].firstChild.textContent+" is now "+(rows.indexOf(row)+1)+" of "+rows.length;
}
function dragRow(row,event){
  event.preventDefault();
  const pointer=event.pointerId,list=$("#arrangeList"),before=[...list.children];
  row.setPointerCapture(pointer);
  row.classList.add("dragged");
  const middle=node=>{const box=node.getBoundingClientRect();return box.top+box.height/2;};
  row.onpointermove=move=>{
    // The others step aside. Moved itself, the row would lose the pointer.
    for(let other;(other=row.previousElementSibling)&&move.clientY<middle(other);)row.after(other);
    for(let other;(other=row.nextElementSibling)&&move.clientY>middle(other);)row.before(other);
  };
  const end=done=>{
    row.onpointermove=row.onpointerup=row.onpointercancel=null;
    row.classList.remove("dragged");
    if(!done)list.replaceChildren(...before);
    rowsMoved(before.indexOf(row)!==[...list.children].indexOf(row)?row:null);
  };
  row.onpointerup=()=>end(true);
  row.onpointercancel=()=>end(false);
}
function openArrange(chosen){
  const sections=new Map([...document.querySelectorAll("[data-home]")].map(node=>[node.dataset.home,node]));
  // Active jobs come and go, so they are always listed. Others that are hidden are switched off.
  const order=fullOrder(chosen),shown=order.filter(name=>name==="active"||!sections.get(name).hidden);
  $("#arrangeList").replaceChildren(...shown.map(name=>arrangeRow(name,sections.get(name).querySelector("h2").textContent,name==="active"?"Only while something runs":"")));
  $("#arrangeSaid").textContent="";
  rowsMoved();
  $("#arrangeYes").onclick=async()=>{
    const rows=[...$("#arrangeList").children].map(node=>node.dataset.name);
    // Sections that are off keep their place after the one they followed.
    const next=fullOrder(rows,order);
    $("#arrangeYes").disabled=true;
    try{
      const {home}=await request("home-order",{order:next.join()===HOME.join()?[]:next});
      if(current)current.home=home;
      previous=null;
      placeSections(home);
      $("#arrangeDialog").close();
    }catch(error){$("#arrangeDialog").close();showError(error.message);}
    finally{$("#arrangeYes").disabled=false;}
  };
  if(!$("#arrangeDialog").open)$("#arrangeDialog").showModal();
}
$("#arrange").onclick=()=>openArrange(current?.home||[]);
$("#arrangeReset").onclick=()=>openArrange([]);
$("#arrangeNo").onclick=()=>$("#arrangeDialog").close();
// What agents do, told from the commands they run, and the message for all of them.
function since(now,then){
  const minutes=Math.floor(Math.max(0,now-then)/60);
  return minutes<1?"just now":minutes<60?minutes+" min":minutes<1440?Math.floor(minutes/60)+" h":Math.floor(minutes/1440)+" days";
}
function past(now,then){const time=since(now,then);return time==="just now"?time:time+" ago";}
function agentRow(agent,all,message,now){
  const row=el("article",undefined,"agent"),head=el("div",undefined,"agentHead");
  // Two sessions of one program in one place are told apart by a mark.
  const twin=all.some(other=>other!==agent&&other.name===agent.name&&other.kind===agent.kind&&other.origin===agent.origin);
  head.append(el("strong",agent.name+(twin&&agent.session?" #"+agent.session.slice(0,4):"")),el("span",[agent.origin_name,agent.project].filter(Boolean).join(" · ")));
  if(message)head.append(el("span",agent.told?"Has seen the message":"Has not seen it yet","status "+(agent.told?"success":"waiting")));
  row.append(head);
  const quote=text=>text?" · “"+text+"”":"";
  if(agent.doing)row.append(el("p","“"+agent.doing+"”"));
  for(const job of agent.running)row.append(el("p",job.program+" on "+job.machine_name+(job.project&&job.project!==agent.project?" in "+job.project:"")+", "+since(now,job.since)+quote(job.why)));
  const last=agent.last;
  if(last)row.append(el("p","Last: "+last.program+(last.machine_name?" on "+last.machine_name:"")+", "+past(now,last.until)+(last.status?", "+last.status:"")+quote(last.why),"quiet"));
  else if(!agent.running.length&&!agent.doing)row.append(el("p","Looked around, "+past(now,agent.seen),"quiet"));
  return row;
}
let agentsDrawn="";
function drawAgents(state,admin){
  const agents=state?.agents||[],message=state?.message;
  $("#agentsSection").hidden=!state||!admin&&!agents.length&&!message;
  if(!state)return;
  $("#agentsWrite").hidden=!admin;
  $("#agentsWrite").textContent=message?"Change the message":"Message to all agents";
  $("#agentsMessage").hidden=!message;
  $("#agentsClear").hidden=!admin;
  if(message){
    const told=agents.filter(agent=>agent.told).length;
    $("#agentsSaid").textContent=message.text;
    $("#agentsAbout").textContent=[
      "From "+message.author+", "+past(state.now,message.time),
      message.until?"until "+new Date(message.until*1000).toLocaleString([],{dateStyle:"medium",timeStyle:"short"}):"",
      agents.length?"seen by "+told+" of "+agents.length+(agents.length===1?" agent":" agents"):"no agent is active",
    ].filter(Boolean).join(" · ");
  }
  // Drawn anew only when something is different, times included.
  const mark=JSON.stringify([agents,message?.id,Math.floor(state.now/60)]);
  if(mark===agentsDrawn)return;
  agentsDrawn=mark;
  $("#agentsList").replaceChildren(...agents.map(agent=>agentRow(agent,agents,message,state.now)));
  if(!agents.length)$("#agentsList").append(el("p","No agent has run a command in the last hour.","quiet"));
}
async function sayToAgents(body){
  await request("agents",body);
  await refresh();
}
$("#agentsWrite").onclick=()=>{
  const form=$("#agentsForm"),message=current?.agents?.message;
  form.elements.text.value=message?.text||"";
  form.elements.minutes.value="";
  $("#agentsError").hidden=true;
  $("#agentsDialog").showModal();
};
$("#agentsCancel").onclick=()=>$("#agentsDialog").close();
$("#agentsClear").onclick=()=>sayToAgents({op:"clear"}).catch(error=>showError(error.message));
$("#agentsForm").onsubmit=async event=>{
  event.preventDefault();
  const {text,minutes}=event.target.elements;
  try{
    // A line of its own would not be shown as part of the message.
    await sayToAgents({op:"message",text:text.value.replace(/\s+/g," ").trim(),...(minutes.value?{minutes:Number(minutes.value)}:{})});
    $("#agentsDialog").close();
  }catch(error){
    $("#agentsError").textContent=error.message;
    $("#agentsError").hidden=false;
  }
};
function draw() {
  $("#arrange").hidden=!!current.demo;
  placeSections(current.home);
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
  // The server is not one of the registered machines: it has the header panel.
  const server=machines.find(m=>m.id==="vm");
  const clients=machines.filter(m=>m.id!=="vm");
  const online=clients.filter(m=>m.online||m.remote||m.terminal).length;
  const running=desktops.filter(d=>!stoppedDesktop(d)).length;
  const names=[...new Set(machines.flatMap(m=>Object.keys(m.projects)).concat(Object.keys(sources)))].sort();
  $("#count").textContent=[
    clients.length?online+" of "+clients.length+(clients.length===1?" machine":" machines")+" online":"No machines registered",
    desktops.length?running+" of "+desktops.length+(desktops.length===1?" cloud desktop":" cloud desktops")+" running":"",
    names.length+(names.length===1?" project":" projects"),
  ].filter(Boolean).join(" · ");

  $("#project").textContent=server?.name||"Allmachine server";
  const version=current.server_version||server?.system?.version;
  $("#serverState").textContent=[
    demo?"Local demo":current.storage?"Online · Storage connected":"Online · Choose project storage",
    version?"Version "+version:"",
    server?.system?.os||"",
  ].filter(Boolean).join(" · ");
  $("#serverUsage").textContent=server?resourceSummary(server):"";
  // The container holding the Docker socket should be locked down.
  const loose=(adminLoaded&&adminData?.host?.warnings)||[];
  $("#serverWarnings").textContent=loose.length?"Security: "+loose.join(" · "):"";
  const needStorage=!!server&&!current.storage&&!demo&&admin;
  const update=adminLoaded?adminData?.server_update:null;
  const fresh=update?.available?.version||"";
  const actionMark=JSON.stringify([needStorage,!!update,fresh]);
  if($("#serverActions").dataset.mark!==actionMark){
    $("#serverActions").dataset.mark=actionMark;
    const buttons=[];
    if(needStorage)buttons.push(actionButton("Add project storage",()=>openSettings("storagePane"),"primary"));
    if(update)buttons.push(actionButton(fresh?"Update to "+fresh:"Server updates",showUpdates,fresh?"primary":""));
    $("#serverActions").hidden=!buttons.length;
    $("#serverActions").replaceChildren(...buttons);
  }

  // Desktops
  const managing=adminLoaded&&adminData?.configuration?adminData:null;
  $("#desktopAdmin").hidden=$("#desktopHelp").hidden=!managing?.desktops;
  $("#machineHint").hidden=!managing;
  if(!managing)$("#machineEditor").hidden=true;
  $("#nodesk").hidden=!!desktops.length;
  $("#nodesk").textContent=current.me.role==="viewer"?"Opening a cloud desktop needs operator access.":current.has_manager?"No cloud desktop yet. Create one with New cloud desktop or restore a saved home.":demo?"The demo has no cloud desktop. A full installation opens one here.":"No cloud desktop is linked to this server.";
  const desktopModel=managing?.desktops;
  sync($("#desktops"),desktops,d=>d.id,d=>JSON.stringify([d,workers.map(m=>[m.id,m.name]),current.preferred_machine,current.desktop_targets?.[d.id],current.can_choose_worker,current.lan_desktop,localStorage.preferLAN,admin,
    desktopModel&&[desktopModel.items.find(item=>item.id===d.id),desktopModel.progress,desktopModel.online,desktopModel.limit,desktopModel.items.length]]),d=>{
    const stopped=stoppedDesktop(d);
    const menu=[];
    const manage=managing?desktopAdminControls(d):null;
    if(manage)menu.push(el("small",manage.info),el("small",manage.apps));
    if(d.workspace&&!stopped&&current.can_choose_worker&&location.protocol==="https:"){
      const chosen=d.single?current.preferred_machine:current.desktop_targets?.[d.id];
      const label=el("label","Default machine for agent commands");
      const pick=el("select");
      if(!workers.some(m=>m.id===chosen))pick.append(new Option(workers.length?"Choose a machine":"No work-enabled machine online",""));
      for(const m of workers)pick.append(new Option(m.name,m.id));
      pick.value=workers.some(m=>m.id===chosen)?chosen:"";
      pick.disabled=!workers.length;
      pick.onchange=async()=>{
        if(!pick.value)return;
        try{await request("work-target",{machine:pick.value,desktop_id:d.id});previous=null;await refresh();}
        catch(error){showError(error.message);}
      };
      label.append(pick,el("small","Agents in this desktop use it when you do not name a machine."));
      menu.push(label);
    }
    if(d.workspace&&!stopped){
      const copy=el("button","Copy agent prompt");
      copy.type="button";
      copy.onclick=()=>copyAgentPrompt(copy);
      menu.push(copy);
    }
    if(manage)menu.push(...manage.buttons);
    const card=cardShell("monitor",d.name,d.status?[desktopStatus(d.status),d.status==="healthy"||d.status==="running"?"success":d.status==="unhealthy"?"failed":""]:null,"desktop:"+d.id,menu);
    card.append(line(d.workspace?"Shared workspace · projects and work machines":"Separate home · no project folders"));
    const actions=el("div",undefined,"controls");
    if(demo)actions.append(unavailable("Open desktop","The demo shows sample cloud desktops. A full installation opens them here."));
    else if(stopped)actions.append(unavailable("Open desktop",admin?"Stopped. Start it from the menu.":"Stopped. Ask an administrator to start it."));
    else{
      const local=current.lan_desktop?new URL(d.url,current.lan_desktop).href:null;
      const here=local&&location.hostname===new URL(local).hostname;
      const direct=local&&(localStorage.preferLAN==="true"||here);
      actions.append(link(direct?"Open over LAN ↗":"Open desktop ↗",direct?local:d.url,"primary"));
      if(local&&!here)actions.append(link(direct?"Use current site ↗":"Open over LAN ↗",direct?d.url:local));
    }
    card.append(actions);
    for(const node of card.querySelectorAll("a,button,select"))node.dataset.key="desktop:"+d.id+":"+(node.getAttribute("aria-label")||node.textContent||"pick");
    return card;
  });

  $("#cloudAppsSection").hidden=!managing?.apps?.enabled;
  if(managing?.apps?.enabled)drawCloudApps(current.apps||[],managing.apps,managing.desktops?.items||[]);

  // Machines
  function machineStatus(m){
    const shared=sharing(m).length;
    if(!m.online){
      if(shared)return m.remote?"Files and desktop online · Agent commands unavailable":"Sharing folders · Agent commands unavailable";
      if(m.remote)return "Desktop online · Agent commands unavailable";
      if(m.terminal)return m.terminal==="busy"?"Terminal in use · Agent commands unavailable":"Terminal ready · Agent commands unavailable";
      return "Offline";
    }
    if(demo)return "Ready · Local process";
    return m.work?"Online · Agents can run commands":"Online · Agent commands off";
  }
  // Usage figures change constantly, so they are updated in place below.
  sync($("#machines"),clients,m=>m.id,m=>JSON.stringify([{...m,metrics:null},sharing(m),current.storage,admin,demo,
    managing&&[managing.installations?.[m.id],managing.configuration.general.updates,current.client_version]]),m=>{
    const menu=[];
    const manage=managing?machineAdminControls(m):null;
    if(manage)menu.push(...manage.notes,...manage.buttons);
    const reachable=m.online||m.remote||m.terminal;
    const card=cardShell("monitor",m.name,[reachable?"Online":"Offline",reachable?"success":""],"machine:"+m.id,menu);
    if(!reachable)card.classList.add("offline");
    card.classList.add("machine");
    if(m.description)card.append(line(m.description.replace(/\n/g," "),"about"));
    card.append(line(machineStatus(m)));
    if(m.expires)card.append(line("","ends"));
    const connected=Object.keys(m.projects).length,later=(m.on_demand||[]).length,shared=sharing(m).length;
    card.append(line([
      connected?connected+(connected===1?" project connected":" projects connected"):later?later+(later===1?" project on demand":" projects on demand"):"No projects connected",
      shared?"sharing "+shared+(shared===1?" folder":" folders"):"",
    ].filter(Boolean).join(" · ")));
    card.append(line("","usage"));
    card.append(line(m.system?.version?"Client "+clientLabel(m.system.version)+(m.system.session?" · "+({wayland:"Wayland",x11:"Xorg",headless:"Headless",windows:"Windows"})[m.system.session]:"")+(m.system.os?" · "+m.system.os:""):"Client not reporting"));
    if(m.tunnel_ports!==undefined)card.append(line("Port tunnels · publishes "+m.tunnel_ports));
    const actions=el("div",undefined,"controls");
    {
      actions.append(m.terminal==="ready"?link("Terminal","/terminal.html?machine="+encodeURIComponent(m.id)):unavailable("Terminal",m.terminal==="busy"?"The terminal is in use.":"Remote terminal is not enabled on this machine."));
      actions.append(m.remote==="ready"?link("Remote desktop","/remote.html?machine="+encodeURIComponent(m.id),"primary"):m.screen?link("Remote screen",m.screen):unavailable("Remote desktop",m.remote==="busy"?"Remote desktop is in use.":"Remote desktop is not enabled on this machine."));
    }
    card.append(actions);
    for(const node of card.querySelectorAll("a,button"))node.dataset.key="machine:"+m.id+":"+(node.getAttribute("aria-label")||node.textContent);
    return card;
  });
  for(const m of clients){
    const note=[...$("#machines").children].find(node=>node.dataset.id===m.id)?.querySelector(".usage");
    const usage=resourceSummary(m)||"No usage data";
    if(note&&note.textContent!==usage)note.textContent=note.title=usage;
    if(m.expires){
      const ends=[...$("#machines").children].find(node=>node.dataset.id===m.id)?.querySelector(".ends");
      const left="Temporary · "+timeLeft(m.expires);
      if(ends&&ends.textContent!==left)ends.textContent=left;
    }
  }

  // Storage: the pools of a connected TrueNAS
  const nas=current.nas;
  $("#nasSection").hidden=!nas;
  if(nas)sync($("#nasCards"),nas.pools,p=>p.name,p=>JSON.stringify([p,nas.name,nas.alerts,nas.error]),p=>{
    const card=cardShell("folder",p.name,[p.healthy?"Healthy":p.status[0]+p.status.slice(1).toLowerCase(),p.healthy?"success":"failed"],"pool:"+p.name,[]);
    const total=(p.used||0)+(p.free||0);
    if(total){
      const bar=el("progress");
      bar.max=100;
      bar.value=Math.round(p.used/total*100);
      bar.setAttribute("aria-label","Space used");
      card.append(line(bytes(p.free)+" free of "+bytes(total)),bar);
    }
    card.append(line(nas.name));
    if(p.name===nas.pools[0].name)for(const text of nas.alerts)card.append(el("small",text,"nasAlert"));
    if(nas.error)card.append(el("small","Not up to date: "+nas.error,"nasAlert"));
    return card;
  });

  // Projects
  const projectMark=name=>JSON.stringify([name,sources[name],machines.map(m=>[m.name,m.online,m.mounted,m.work,Object.hasOwn(m.projects,name),m.on_demand?.includes(name)])]);
  sync($("#list"),names,name=>name,projectMark,name=>{
    const location=Object.hasOwn(sources,name)?sources[name]:null;
    const card=cardShell("folder",location?.project||name,null,"project:"+name,[]);
    const hosts=machines.filter(m=>Object.hasOwn(m.projects,name));
    card.append(line(location?(location.kind==="nas"?"NAS":location.kind==="machine"?location.machine:"Server")+" · "+location.folder+(location.kind==="machine"?location.mounted?" · on the cloud desktop":location.desktop?" · waiting for desktop mount":" · Linux clients only":""):hosts.length?"On "+hosts.map(m=>m.name).join(", "):"Storage offline"));
    const ready=hosts.filter(m=>m.online&&m.mounted).map(m=>m.name);
    const later=machines.filter(m=>m.online&&m.work&&m.on_demand?.includes(name)&&!ready.includes(m.name)).map(m=>m.name);
    card.append(line(ready.length?"Connected on "+ready.join(", "):"Not connected on any machine"));
    card.append(line(later.length?"On demand on "+later.join(", "):"No on-demand machines"));
    return card;
  },demo?"Waiting for a machine.":!current.storage?"Connect a project location in Settings → Storage.":"Create a folder in your project location to get started.");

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
    if(stopping)status.title="Waiting for the machine to stop this command.";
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
  drawAgents(current.agents,admin);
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
    if(banners["#error"]?.text===RETRYING) showError("");
    // theme.js looks after the other files of the page, and here it is missing itself.
    if(!window.loadAgain&&!sessionStorage.getItem("allmachine-no-theme")&&(await fetch("/theme.js",{cache:"no-store"})).ok){
      sessionStorage.setItem("allmachine-no-theme","1");
      location.reload();
      return;
    }
    current=data;
    const desired=new URLSearchParams(location.search).get("desktop");
    if(desired){
      history.replaceState(null,"","/");
      const open=desired==="1"?data.desktop:data.desktops?.find(d=>d.id===desired)?.url;
      if(open){location.replace(open);return;}
      showError("Your account does not have cloud desktop access.");
    }
    authView(false);
    const now=JSON.stringify(data);
    if(now!==previous) {draw(); previous=now;}
    // Admins manage machines and desktops from the home cards, so load that data once.
    if(data.me.role==="admin"&&!data.demo&&!adminLoaded&&!loadingAdmin){
      loadingAdmin=true;
      settings().finally(()=>{loadingAdmin=false;});
    }
  } catch(error) {
    showError(RETRYING);
    previous=null;
  } finally { loading=false; }
}
// The server version whose notes this browser has already opened.
function newsSeen(){
  try{return localStorage.getItem("allmachine.news");}catch{return null;}
}
// "0.31.0.1255" is the client's build 1255 after 0.31.0.
function clientLabel(version){
  return String(version||"").replace(/^(\d+\.\d+\.\d+)\.(\d+)$/,"$1 build $2");
}
function newsList(entries,mark){
  const parts=[];
  for(const entry of entries){
    const title=el("h4","Version "+clientLabel(entry.version));
    const note=mark?.(entry.version);
    if(note)title.append(el("small"," · "+note));
    const list=el("ul");
    list.append(...entry.notes.map(text=>el("li",text)));
    parts.push(title,list);
  }
  return parts;
}
$("#news").onclick=async()=>{
  try{
    const news=await request("changes");
    const show=client=>{
      $("#newsServerTab").setAttribute("aria-selected",String(!client));
      $("#newsClientTab").setAttribute("aria-selected",String(client));
      $("#newsBody").setAttribute("aria-labelledby",client?"newsClientTab":"newsServerTab");
      $("#newsBody").replaceChildren(...(client
        ?[el("p","Each registered PC shows its own client version on its card. Clients older than "+clientLabel(news.client_version)+" can update to get these."),
          ...newsList(news.client,v=>v===news.client_version?"latest":"")]
        :newsList(news.server,v=>v===news.running?"running now":"")));
      $("#newsBody").scrollTop=0;
    };
    $("#newsServerTab").textContent="Server · "+news.server_version;
    $("#newsClientTab").textContent="Client · "+clientLabel(news.client_version);
    $("#newsServerTab").onclick=()=>show(false);
    $("#newsClientTab").onclick=()=>show(true);
    $("#newsSource").href=news.source;
    $("#newsDialog").showModal();
    show(false);
    try{localStorage.setItem("allmachine.news",news.server_version);}catch{}
    $("#news").classList.remove("fresh");
  }catch(error){showError(error.message);}
};
$("#newsClose").onclick=()=>$("#newsDialog").close();
// Server updates: published, signed releases installed by the manager.
function drawUpdates(){
  const update=adminData?.server_update;
  if(!update)return;
  const run=adminData.deployment;
  const working=run?.state==="running";
  $("#updateCurrent").textContent="This server runs version "+update.current+".";
  $("#updateChannel").value=update.channel;
  $("#updateChannel").disabled=working;
  const found=update.available;
  $("#updateState").textContent=working?"Installing: "+run.step
    :run?.state==="rolled back"?"The last update failed and the previous version was put back."
    :update.error?update.error
    :found?"Version "+found.version+" is available."
    :update.checked?"Up to date. Last checked "+new Date(update.checked*1000).toLocaleString()+".":"Not checked yet.";
  $("#updateNotes").replaceChildren(...(found&&!working?found.notes.map(text=>el("li",text)):[]));
  const why=!update.configured?"This build has no release signing key, so it cannot install published releases. Update it from source."
    :update.customized?"This installation builds its own image (a non-default profile or extra packages), so published images do not match it. Update it from source."
    :!update.enabled?(adminData?.host?.single
      ?"Installing from the dashboard is off on this host. To allow it, add SELF_UPDATE=1 to the container’s environment in compose.yaml and run docker compose up -d. Without it, update on the host: docker compose pull, then docker compose up -d."
      :"Installing from the dashboard is off on this host. To allow it, add SELF_UPDATE=1 to .env beside compose.yaml and run docker compose up -d.")
    :"";
  $("#updateWhy").textContent=why;
  $("#updateWhy").hidden=!why;
  // A Development desktop can publish the command alone. It outlasts that level.
  const command=update.command;
  $("#updateCommand").hidden=!command;
  if(command)$("#updateCommandSaid").textContent="Cloud desktops run the allmachine command of commit "+String(command.commit||"").slice(0,7)+(command.by?", published by "+command.by:"")+", not the one of this server version.";
  $("#updateInstall").hidden=!found||working;
  $("#updateInstall").disabled=!!why;
  $("#updateInstall").textContent=found?"Install "+found.version:"Install";
  $("#updateCheck").disabled=working;
}
async function updateAction(body){
  try{
    adminData.server_update=await request("server-update",body);
    if(body.op==="install")adminData.deployment={state:"running",step:"Starting"};
  }catch(error){
    adminData.server_update={...adminData.server_update,error:error.message.replace(/^\{"detail":"|"\}$/g,"")};
  }
  drawUpdates();
  if(current)draw();
}
function showUpdates(){
  drawUpdates();
  $("#updateDialog").showModal();
  if($("#deployHistory").open)loadDeployments();
  if(!adminData.server_update.checked)updateAction({op:"check"});
}
$("#updateClose").onclick=()=>$("#updateDialog").close();
$("#updateCommandBack").onclick=()=>updateAction({op:"command"});
$("#updateCheck").onclick=()=>updateAction({op:"check"});
$("#updateChannel").onchange=()=>updateAction({op:"channel",channel:$("#updateChannel").value});
$("#updateInstall").onclick=async()=>{
  const found=adminData.server_update.available;
  if(!found)return;
  $("#updateDialog").close();
  const sure=await ask("Install version "+found.version+" now? The dashboard restarts and is unreachable for about a minute. Running cloud desktops keep working. The current version is backed up and put back if the new one does not start.","Install");
  $("#updateDialog").showModal();
  if(sure)await updateAction({op:"install",version:found.version});
};
// Every deployment and update of this server, newest first. The words are
// those of allmachine admin deploy --history.
const OUTCOMES={running:"Running",succeeded:"Deployed",failed:"Failed","rolled back":"Rolled back",interrupted:"Interrupted",unknown:"Not recorded"};
function deployRow(entry){
  const row=el("li"),head=el("div",undefined,"deployHead"),bad=["failed","rolled back","interrupted"].includes(entry.state);
  const commit=(entry.commit||"").slice(0,7);
  head.append(
    el("strong",[entry.version||"Commit "+commit,entry.change].filter(Boolean).join(" · ")),
    el("span",OUTCOMES[entry.state]||OUTCOMES.unknown,"status "+(bad?"failed":entry.state==="succeeded"?"success":entry.state==="running"?"running":"unknown")));
  const took=entry.finished?Math.max(0,Math.round(entry.finished-entry.started)):null;
  row.append(head,el("small",[
    new Date(entry.started*1000).toLocaleString([],{dateStyle:"medium",timeStyle:"short"}),
    entry.version&&commit,entry.by,
    took!==null&&"took "+(took>=60?Math.floor(took/60)+" min ":"")+took%60+" s",
  ].filter(Boolean).join(" · ")));
  if(bad&&entry.at)row.append(el("small","Stopped at: "+entry.at));
  if(entry.backup)row.append(el("small","Backup: "+entry.backup));
  return row;
}
async function loadDeployments(){
  let past=[],problem="";
  try{past=await request("deployments");}
  catch{problem="The history could not be loaded.";}
  $("#deployList").replaceChildren(...past.map(deployRow));
  $("#deployEmpty").textContent=problem||"No deployment has been recorded yet.";
  $("#deployEmpty").hidden=!!past.length;
}
$("#deployHistory").ontoggle=()=>{if($("#deployHistory").open)loadDeployments();};
// Follow an installation, which outlives the dashboard that started it.
setInterval(async()=>{
  if(!$("#updateDialog").open||document.hidden)return;
  try{
    const next=await request("settings");
    adminData.server_update=next.server_update;
    const before=adminData.deployment;
    adminData.deployment=next.deployment;
    drawUpdates();
    if($("#deployHistory").open&&(before?.state!==next.deployment?.state||before?.started!==next.deployment?.started))loadDeployments();
  }catch{}
},4000);
$("#logout").onclick=async()=>{
  try { await request("logout",{}); location.reload(); }
  catch(error) { showError(error.message); }
};
const poll=()=>{if(!$("#login").hidden || busy || document.hidden) return; refresh();};
setInterval(poll,1500);
document.addEventListener("visibilitychange",poll);
