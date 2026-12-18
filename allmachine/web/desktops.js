"use strict";

function desktopStatus(value){
  return ({healthy:"Running",unhealthy:"Check desktop",running:"Running",starting:"Starting",created:"Created",restarting:"Restarting",updating:"Updating",missing:"Not started",exited:"Stopped",dead:"Stopped",unknown:"Status unavailable"})[value]||"Unavailable";
}
const desktopForm=$("#desktopForm"), desktopDialog=$("#desktopDialog");
let editingDesktop=null;
function desktopField(name){return desktopForm.elements.namedItem(name);}
function renderDesktops(model){
  const list=$("#desktopList");
  const unavailable=!!model.progress || !model.online || (location.protocol!=="https:" && !["127.0.0.1","localhost"].includes(location.hostname));
  const warning=$("#desktopWarning");
  warning.textContent=model.error || (!model.online?"Desktop manager unavailable.":unavailable&&!model.progress?"Use HTTPS to manage desktops.":"");
  warning.hidden=!warning.textContent;
  $("#desktopProgress").hidden=!model.progress;
  $("#desktopProgress").textContent=model.progress?model.progress.name+" · "+model.progress.step:"";
  $("#addApp").disabled=unavailable;
  $("#savedHomes").hidden=!model.homes.length;
  $("#savedHomeList").replaceChildren(...model.homes.map(home=>{
    const row=el("div",undefined,"member");
    const restore=actionButton("Restore",()=>desktopOperation({op:"restore",id:home.id}));
    restore.disabled=unavailable||model.items.length>=model.limit;
    const purge=actionButton("Delete home",()=>deleteDialog(home,true),"remove");
    purge.disabled=unavailable;
    row.append(el("strong",home.name),restore,purge);
    return row;
  }));
  $("#newDesktop").disabled=unavailable||model.items.length>=model.limit;
  list.replaceChildren(...model.items.map(item=>{
    const row=el("article",undefined,"desk-card");
    const header=el("div",undefined,"settingHead");
    const title=el("strong",item.name);
    const state=el("span",desktopStatus(item.status),"status "+(item.status==="healthy"?"success":item.status==="unhealthy"?"failed":""));
    header.append(title,state);
    const info=el("small",[
      item.id==="main"?"Default":item.access==="admin"?"Admins only":"Shared",
      item.workspace?"Workspace connected":"Separate home",
      item.options.cores?item.options.cores+" CPU cores":"Automatic CPU",
      item.options.memory?item.options.memory+" GiB RAM":"Automatic RAM",
      item.options.node?item.options.node.split("/").pop():"Software graphics"
    ].join(" · "));
    const actions=el("div",undefined,"controls");
    const stopped=["missing","exited","dead","created"].includes(item.status);
    if(!stopped && current.desktop){
      const open=el("a","Open ↗","primary");
      open.href=current.lan_desktop && localStorage.preferLAN==="true"?new URL(item.url,current.lan_desktop).href:item.url;
      open.target="_blank";
      open.rel="noopener noreferrer";
      actions.append(open);
    }
    function command(label,op){
      const btn=actionButton(label,async()=>{
        if(op!=="start" && !await ask((op==="apply"?"Recreate "+item.name+" with the installed image":label+" "+item.name)+"? This closes its windows. Save your work first. Its home folder is kept."))return;
        await desktopOperation({op,id:item.id});
      });
      btn.disabled=unavailable||item.status==="updating";
      actions.append(btn);
    }
    if(stopped)command("Start","start");
    else {command("Restart","restart");command("Stop","stop");}
    const edit=actionButton("Edit",()=>desktopEditor(item));
    edit.disabled=unavailable;
    actions.append(edit);
    if(item.outdated)command("Apply image update","apply");
    if(item.apps_checked)info.textContent+=" · Apps checked "+new Date(item.apps_checked*1000).toLocaleString();
    const updateApps=actionButton("Update apps",async()=>{
      const hermes=item.options.apps.includes("hermes")?" Hermes will also update its installation in the home folder.":"";
      if(!await ask("Check for and install updates to the selected apps on "+item.name+"? This recreates the desktop using the installed image and starts it. Save your work first. Windows close and changes outside the home and shared folders are discarded."+hermes))return;
      await desktopOperation({op:"update-apps",id:item.id});
    });
    updateApps.disabled=unavailable||item.status==="updating"||!item.options.apps.length;
    actions.append(updateApps);
    const recreate=actionButton("Recreate",()=>chooseApps("recreate",item));
    const remove=actionButton("Delete",()=>deleteDialog(item),"remove");
    recreate.disabled=remove.disabled=unavailable;
    actions.append(recreate,remove);
    const apps=el("small",appSummary(item.options.apps),"card-apps");
    row.append(header,info,apps,actions);
    return row;
  }));
}
function desktopEditor(item){
  editingDesktop=item;
  const model=adminData.desktops;
  desktopForm.reset();
  const main=item?.id==="main";
  $("#desktopTitle").textContent=item?"Edit desktop":"New desktop";
  $("#saveDesktop").textContent=item?"Save changes":"Create and start";
  $("#desktopFormError").hidden=true;
  const gpu=desktopField("node");
  gpu.replaceChildren(new Option("Software only",""),...model.nodes.map(x=>new Option(x,x)));
  loadValues("#desktopForm",item?{name:item.name,access:item.access,...item.options}:{name:"",access:"admin",cores:2,memory:4,node:"",render:false,encode:false,workspace:false});
  desktopField("access").disabled=main;
  desktopField("workspace").disabled=main;
  selectedApps=[...(item?.options.apps||model.catalog.defaults)];
  $("#selectionSummary").textContent=appSummary(selectedApps);
  gpu.onchange=()=>{
    for(const k of ["render","encode"]){
      desktopField(k).disabled=!gpu.value;
      if(!gpu.value)desktopField(k).checked=false;
    }
  };
  gpu.onchange();
  $("#desktopFormNote").textContent=item?"Changing resources, applications or workspace access recreates this desktop. Files in its home are kept.":"Uses the installed "+adminData.container.desktop_profile+" image. Its home is persistent. A running desktop resumes after a host restart.";
  desktopDialog.showModal();
  desktopField("name").focus();
}
async function desktopOperation(body){
  busy=true;
  $("#desktopList").inert=true;
  try{
    status("Updating desktops…");
    const result=await request("desktops",body);
    if(desktopDialog.open)desktopDialog.close();
    previous=null;
    await refresh();
    await settings(result.pending?"":body.op==="delete"?(body.permanent?"Desktop and home deleted.":"Desktop deleted. Its home was saved.") : body.op==="purge"?"Home permanently deleted.":"Desktop updated.");
  }finally{
    busy=false;
    $("#desktopList").inert=false;
  }
}
desktopForm.onsubmit=async e=>{
  e.preventDefault();
  const {name,access,...options}=formValues(desktopForm);
  options.apps=[...selectedApps].sort();
  if(editingDesktop && Object.keys(options).some(k=>JSON.stringify(editingDesktop.options[k])!==JSON.stringify(options[k])) &&
    !await ask("Recreate "+editingDesktop.name+" now? Open programs will close. Files outside the persistent home and mounted folders will be lost.","Recreate"))return;
  $("#saveDesktop").disabled=true;
  $("#cancelDesktop").disabled=true;
  try{
    await desktopOperation({op:editingDesktop?"edit":"create",id:editingDesktop?.id,name,access,options});
  }catch(error){
    status("");
    $("#desktopFormError").textContent=error.message;
    $("#desktopFormError").hidden=false;
  }finally{
    $("#saveDesktop").disabled=false;
    $("#cancelDesktop").disabled=false;
  }
};
$("#newDesktop").onclick=()=>desktopEditor(null);
$("#cancelDesktop").onclick=()=>desktopDialog.close();
$("#manageDesktops").onclick=()=>{panel="desktopPane";settings();};
$("#refreshDesktops").onclick=()=>settings();
setInterval(async()=>{
  if(busy||document.hidden||desktopDialog.open||$("#appDialog").open||$("#deleteDialog").open||$("#preferences").hidden||$("#desktopPane").hidden)return;
  try{
    const next=await request("settings");
    if(next.desktops && !desktopDialog.open && !busy && JSON.stringify(next.desktops)!==JSON.stringify(adminData.desktops)){
      adminData.desktops=next.desktops;
      renderDesktops(next.desktops);
    }
  }catch{}
},4500);

$("#copyAgent").onclick=async()=>{
  const text="Run /usr/local/bin/allmachine brief to understand this desktop, available storage, projects and workers. If developing Allmachine itself, read the checkout’s AGENTS.md or /opt/allmachine/AGENTS.md. Summarize where you are and wait for my task.";
  try{
    await navigator.clipboard.writeText(text);
    $("#copyAgent").textContent="Prompt copied";
    setTimeout(()=>$("#copyAgent").textContent="Copy agent prompt",2200);
  }catch{ask("Copy this prompt into your agent","Done",null,text);}
};

let selectedApps=[], draftApps, catalogMode, targetDesk, deleting, savedOnly;
function appSummary(ids){
  const names=adminData.desktops.catalog.entries.filter(x=>ids.includes(x.id)).map(x=>x.name);
  return names.length?names.length+" selected · "+names.slice(0,3).join(", ")+(names.length>3?" +"+(names.length-3):""):"Base system only";
}
function chooseApps(mode,item){
  catalogMode=mode;
  targetDesk=item;
  const browse=mode==="browse";
  draftApps=new Set(item?.options.apps||selectedApps);
  for(const entry of adminData.desktops.catalog.entries)if(entry.pinned)draftApps.add(entry.id);
  $("#catalogTitle").textContent=browse?"App catalog":item?"Recreate "+item.name:"Choose applications";
  $("#applyApps").textContent=browse?"Done":item?"Recreate desktop":"Use selection";
  for(const id of ["clearApps","cancelApps","defaultApps"])$("#"+id).hidden=browse;
  $("#catalogNote").textContent=browse?"Add Ubuntu packages here. Use New desktop or Recreate to apply a selection.":"Changes apply on creation. Core services, dependencies and personal files stay in place. Hermes uses several GiB in the home folder.";
  $("#catalogAdd").hidden=true;
  $("#catalogError").hidden=true;
  $("#addApp").textContent="+ Add application";
  $("#findApp").value="";
  const groups=[...new Set(adminData.desktops.catalog.entries.map(x=>x.category))];
  $("#appGroup").replaceChildren(new Option("All categories",""),...(!browse?[new Option("Selected","selected")]:[]),...groups.map(g=>new Option(g,g)));
  drawApps();
  $("#appList").scrollTop=0;
  $("#appDialog").showModal();
  $("#findApp").focus();
}
function drawApps(){
  const {entries}=adminData.desktops.catalog;
  const category=$("#appGroup").value,search=$("#findApp").value.toLowerCase().trim();
  const browse=catalogMode==="browse";
  const list=$("#appList");
  list.replaceChildren();
  const count=()=>{$("#appCount").textContent=browse?entries.length+" applications":draftApps.size+" selected";};
  count();
  let group;
  for(const app of entries){
    if(category==="selected"?!draftApps.has(app.id):category&&app.category!==category)continue;
    if(!(app.name+" "+app.id+" "+app.category).toLowerCase().includes(search))continue;
    if(group!==app.category){list.append(el("h3",app.category,"wide"));group=app.category;}
    const name=el("span");
    name.append(el("strong",app.name),el("small",app.pinned?"Included in base · "+app.id:app.id==="hermes"?"User installation":app.id));
    const tile=el(browse?"div":"label",undefined,"app-tile");
    if(!browse){
      const input=el("input");
      input.type="checkbox";
      input.value=app.id;
      input.checked=draftApps.has(app.id);
      input.disabled=app.pinned;
      input.onchange=()=>{
        if(input.checked)draftApps.add(app.id);else draftApps.delete(app.id);
        count();
        if(category==="selected")drawApps();
      };
      tile.append(input);
    }
    tile.append(name);
    list.append(tile);
  }
  if(!list.children.length)list.append(el("p","No matching applications.","wide"));
}
$("#findApp").oninput=drawApps;
$("#appGroup").onchange=drawApps;
$("#chooseApps").onclick=()=>chooseApps("select");
$("#showCatalog").onclick=()=>chooseApps("browse");
$("#cancelApps").onclick=()=>$("#appDialog").close();
$("#clearApps").onclick=()=>{draftApps=new Set(adminData.desktops.catalog.entries.filter(a=>a.pinned).map(a=>a.id));drawApps();};
$("#defaultApps").onclick=()=>{draftApps=new Set(adminData.desktops.catalog.defaults);drawApps();};
$("#applyApps").onclick=async()=>{
  if(catalogMode==="select"){
    selectedApps=[...draftApps].sort();
    $("#selectionSummary").textContent=appSummary(selectedApps);
  }else if(catalogMode==="recreate"){
    if(!await ask("Recreate "+targetDesk.name+" and start it now? This closes its windows and replaces the system layer. Its home and shared folders are kept.","Recreate"))return;
    const {id,name,access,options}=targetDesk;
    $("#appDialog").close();
    try{await desktopOperation({op:"recreate",id,name,access,options:{...options,apps:[...draftApps].sort()}});}catch(e){failure(e);}
    return;
  }
  $("#appDialog").close();
};
$("#addApp").onclick=()=>{
  const form=$("#catalogAdd");
  form.hidden=!form.hidden;
  $("#addApp").textContent=form.hidden?"+ Add application":"Close form";
  if(!form.hidden){form.reset();$("#catalogError").hidden=true;form.elements.namedItem("name").focus();}
};
$("#catalogAdd").onsubmit=async e=>{
  e.preventDefault();
  const form=e.target, values=formValues(form);
  const submit=form.querySelector("button");
  submit.disabled=true;
  try{
    await request("desktops",{op:"add-app",...values});
    const data=await request("settings");
    adminData.desktops=data.desktops;
    if(catalogMode!=="browse")draftApps.add(values.package);
    if(![...$("#appGroup").options].some(o=>o.value==="Added"))$("#appGroup").add(new Option("Added","Added"));
    $("#appGroup").value="Added";
    $("#findApp").value="";
    form.hidden=true;
    $("#addApp").textContent="+ Add application";
    drawApps();
    $("#appList").scrollTop=0;
  }catch(e){$("#catalogError").hidden=false;$("#catalogError").textContent=e.message;}
  finally{submit.disabled=false;}
};
function deleteDialog(item,purge){
  deleting=item;
  savedOnly=!!purge;
  $("#deleteTitle").textContent=(purge?"Delete saved home for ":"Delete desktop ")+item.name+"?";
  $("#deleteNote").textContent=purge?"This desktop has already been removed.":"This will close open windows and remove the desktop container. Its home is kept for restoration unless you choose permanent deletion.";
  $("#deleteError").hidden=true;
  $("#purgeChoice").hidden=savedOnly;
  $("#purgeHome").checked=savedOnly;
  $("#confirmLabel").textContent="Type "+item.name+" to confirm";
  $("#confirmName").value="";
  updateDelete();
  $("#deleteDialog").showModal();
  $("#cancelDelete").focus();
}
function updateDelete(){
  const permanent=$("#purgeHome").checked;
  $("#confirmPurge").hidden=!permanent;
  $("#confirmDelete").textContent=permanent?"Delete permanently":"Delete desktop";
  $("#confirmDelete").disabled=permanent && $("#confirmName").value!==deleting.name;
}
$("#purgeHome").onchange=updateDelete;
$("#confirmName").oninput=updateDelete;
$("#cancelDelete").onclick=()=>$("#deleteDialog").close();
$("#deleteForm").onsubmit=async e=>{
  e.preventDefault();
  const permanent=$("#purgeHome").checked;
  if(permanent && $("#confirmName").value!==deleting.name)return;
  $("#confirmDelete").disabled=true;
  try{
    await desktopOperation({op:savedOnly?"purge":"delete",id:deleting.id,confirm:permanent?$("#confirmName").value:deleting.name,permanent});
    $("#deleteDialog").close();
  }catch(e){$("#deleteError").textContent=e.message;$("#deleteError").hidden=false;updateDelete();}
};
