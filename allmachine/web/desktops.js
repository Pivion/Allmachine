"use strict";

function desktopStatus(value){
  return ({healthy:"Running",unhealthy:"Check desktop",running:"Running",starting:"Starting",created:"Created",restarting:"Restarting",updating:"Updating",missing:"Not started",exited:"Stopped",dead:"Stopped",unknown:"Status unavailable"})[value]||"Unavailable";
}
const desktopForm=$("#desktopForm"), desktopDialog=$("#desktopDialog");
let editingDesktop=null;
function desktopField(name){return desktopForm.elements.namedItem(name);}
function renderDesktops(model){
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
}
// Management for one desktop card on the home page. Admins only.
function desktopAdminControls(d){
  const model=adminData?.desktops;
  const item=model?.items.find(entry=>entry.id===d.id);
  if(!item)return null;
  const unavailable=!!model.progress || !model.online || (location.protocol!=="https:" && !["127.0.0.1","localhost"].includes(location.hostname));
  const info=[
    item.id==="main"?"Default":item.access==="admin"?"Admins only":"Shared",
    item.options.cores?item.options.cores+" CPU cores":"Automatic CPU",
    item.options.memory?item.options.memory+" GiB RAM":"Automatic RAM",
    item.options.node?item.options.node.split("/").pop():"Software graphics"
  ].join(" · ")+(item.apps_checked?" · Apps checked "+new Date(item.apps_checked*1000).toLocaleString():"");
  const buttons=[];
  const stopped=["missing","exited","dead","created"].includes(item.status);
  function command(label,op){
    const btn=actionButton(label,async()=>{
      if(op!=="start" && !await ask((op==="apply"?"Recreate "+item.name+" with the installed image":label+" "+item.name)+"? This closes its windows. Save your work first. Its home folder is kept."))return;
      await desktopOperation({op,id:item.id});
    });
    btn.disabled=unavailable||item.status==="updating";
    buttons.push(btn);
  }
  if(stopped)command("Start","start");
  else {command("Restart","restart");command("Stop","stop");}
  const edit=actionButton("Edit",()=>desktopEditor(item));
  edit.disabled=unavailable;
  buttons.push(edit);
  if(item.outdated)command("Apply image update","apply");
  const updateApps=actionButton("Update apps",async()=>{
    const hermes=item.options.apps.includes("hermes")?" Hermes will also update its installation in the home folder.":"";
    if(!await ask("Check for and install updates to the selected apps on "+item.name+"? This recreates the desktop using the installed image and starts it. Save your work first. Windows close and changes outside the home and shared folders are discarded."+hermes))return;
    await desktopOperation({op:"update-apps",id:item.id});
  });
  updateApps.disabled=unavailable||item.status==="updating"||!item.options.apps.length;
  const recreate=actionButton("Recreate",()=>chooseApps("recreate",item));
  const remove=actionButton("Delete",()=>deleteDialog(item),"remove");
  recreate.disabled=remove.disabled=unavailable;
  buttons.push(updateApps,recreate,remove);
  return {info,apps:appSummary([...item.options.apps,...item.options.packages])+(item.options.software?" · Software app on":"")+(item.options.control&&item.options.control!=="off"?" · Control: "+({read:"read only",desktops:"cloud desktops",machines:"desktops and machines",admin:"full",development:"development"})[item.options.control]:""),buttons};
}
function desktopEditor(item){
  editingDesktop=item;
  const model=adminData.desktops;
  desktopForm.reset();
  const main=item?.id==="main";
  $("#desktopTitle").textContent=item?"Edit cloud desktop":"New cloud desktop";
  $("#saveDesktop").textContent=item?"Save changes":"Create and start";
  $("#desktopFormError").hidden=true;
  const gpu=desktopField("node");
  gpu.replaceChildren(new Option("Software only",""),...model.nodes.map(x=>new Option(x,x)));
  loadValues("#desktopForm",item?{name:item.name,access:item.access,...item.options}:{name:"",access:"admin",cores:2,memory:4,node:"",render:false,encode:false,workspace:false,software:false,control:"off"});
  // What this desktop last changed through its control channel.
  const acts=(adminData.control_log||[]).filter(entry=>item&&entry.desktop===item.id).slice(0,5);
  $("#controlLog").hidden=!acts.length;
  $("#controlLog").textContent=acts.length?"Recent changes from this desktop: "+acts.map(entry=>new Date(entry.time*1000).toLocaleString()+" "+entry.action+(entry.status===200?"":" (refused "+entry.status+")")).join(" · "):"";
  desktopField("access").disabled=main;
  desktopField("workspace").disabled=main;
  // One list: catalog apps and packages added inside the desktop.
  addedPackages=[...(item?.options.packages||[])];
  selectedApps=[...(item?.options.apps||model.catalog.defaults),...addedPackages];
  $("#selectionSummary").textContent=appSummary(selectedApps);
  gpu.onchange=()=>{
    for(const k of ["render","encode"]){
      desktopField(k).disabled=!gpu.value;
      if(!gpu.value)desktopField(k).checked=false;
    }
  };
  gpu.onchange();
  responderFields=[];
  $("#responderRows").replaceChildren();
  for(const responder of item?.responders||[])addResponder(responder);
  // Hidden while the chat is off. What is set stays, and is saved as it was.
  const chat=!!adminData.configuration?.general.chat_enabled;
  const showResponders=()=>{$("#responderBox").hidden=!chat||!desktopField("workspace").checked;};
  showResponders();
  desktopField("workspace").onchange=showResponders;
  $("#desktopFormNote").textContent=item?"Name, access, the control level"+(chat?", chat responders":"")+" and "+(model.live_limits?"a CPU or memory limit that stays above 0":"nothing else")+" apply at once. Changing applications, the graphics device, workspace access"+(model.live_limits?" or removing a limit":" or resources")+" recreates this desktop. Files in its home are kept.":"Its home is persistent. A running desktop resumes after a host restart.";
  desktopDialog.showModal();
  desktopField("name").focus();
}
// Chat responders of the desktop being edited: the fields are kept here.
let responderFields=[];
const RESPONDER_COMMANDS=[["Claude Code","claude -p"],["Codex","codex exec --skip-git-repo-check"],["Hermes","hermes chat"]];
function addResponder(item){
  const field=(type,value,label,width)=>{
    const input=el("input");
    input.type=type;input.value=value;input.placeholder=label;input.setAttribute("aria-label",label);
    if(width)input.style.width=width;
    return input;
  };
  const enabled=el("input");enabled.type="checkbox";enabled.checked=item.enabled;enabled.setAttribute("aria-label","On");
  const preset=el("select");preset.setAttribute("aria-label","Command");
  for(const [label,run] of RESPONDER_COMMANDS){const option=el("option",label);option.value=run;preset.append(option);}
  const custom=el("option","Other command");custom.value="";preset.append(custom);
  const known=RESPONDER_COMMANDS.some(([,run])=>run===item.run);
  preset.value=known?item.run:"";
  const fields={enabled,name:field("text",item.name,"Name, as in @name","9em"),preset,run:field("text",item.run,"Command","16em"),
    groups:field("text",(item.groups||[]).join(", "),"Groups (all)","9em"),allow:field("text",(item.allow||[]).join(", "),"Also allow","10em"),
    limit:field("number",item.max_per_hour||20,"Runs an hour","5em")};
  fields.notes=el("input");fields.notes.type="checkbox";fields.notes.checked=item.notes!==false;
  const notes=el("label",undefined,"check");
  notes.title="Post a note to the group about work done in the app";
  notes.append(fields.notes,"Notes");
  fields.run.hidden=known;
  preset.onchange=()=>{
    fields.run.hidden=preset.value!=="";
    if(preset.value)fields.run.value=preset.value;
    notes.hidden=preset.value==="hermes chat";
  };
  preset.onchange();
  const remove=el("button","Remove");remove.type="button";
  const row=el("div",undefined,"row");
  remove.onclick=()=>{responderFields=responderFields.filter(x=>x!==fields);row.remove();};
  row.append(enabled,fields.name,preset,fields.run,fields.groups,fields.allow,fields.limit,notes,remove);
  responderFields.push(fields);
  $("#responderRows").append(row);
}
$("#addResponder").onclick=()=>addResponder({enabled:true,name:"",run:RESPONDER_COMMANDS[0][1],groups:[],allow:[],max_per_hour:20});
function readResponders(){
  const list=text=>String(text).split(",").map(x=>x.trim()).filter(Boolean);
  return responderFields.map(f=>({enabled:f.enabled.checked,name:String(f.name.value).trim(),run:String(f.preset.value||f.run.value).trim(),
    groups:list(f.groups.value),allow:list(f.allow.value),max_per_hour:Number(f.limit.value)||20,notes:f.notes.checked}));
}
// Whether a change of options needs the desktop recreated, as the server decides it.
function needsRecreate(before,after){
  const changed=Object.keys(after).filter(k=>JSON.stringify(before[k])!==JSON.stringify(after[k]));
  const limits=changed.filter(k=>k==="cores"||k==="memory");
  return changed.some(k=>!["control","cores","memory"].includes(k))||limits.some(k=>!after[k])||(limits.length>0&&!adminData.desktops.live_limits);
}
async function desktopOperation(body){
  busy=true;
  $("#desktops").inert=true;
  try{
    status("Updating cloud desktops…");
    const result=await request("desktops",body);
    if(desktopDialog.open)desktopDialog.close();
    previous=null;
    await refresh();
    await settings(result.pending?"":body.op==="delete"?(body.permanent?"Desktop and home deleted.":"Desktop deleted. Its home was saved.") : body.op==="purge"?"Home permanently deleted.":"Desktop updated.");
  }finally{
    busy=false;
    $("#desktops").inert=false;
  }
}
desktopForm.onsubmit=async e=>{
  e.preventDefault();
  const {name,access,...options}=formValues(desktopForm);
  Object.assign(options,splitApps(selectedApps));
  const responders=options.workspace?readResponders():[];
  if(editingDesktop && needsRecreate(editingDesktop.options,options) &&
    !await ask("Recreate "+editingDesktop.name+" now? Open programs will close. Files outside the persistent home and mounted folders will be lost.","Recreate"))return;
  $("#saveDesktop").disabled=true;
  $("#cancelDesktop").disabled=true;
  try{
    await desktopOperation({op:editingDesktop?"edit":"create",id:editingDesktop?.id,name,access,options,responders});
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
setInterval(async()=>{
  if(busy||document.hidden||desktopDialog.open||$("#appDialog").open||$("#deleteDialog").open||$(".shell").hidden||!adminData?.desktops)return;
  try{
    const next=await request("settings");
    if(next.desktops && !desktopDialog.open && !busy && JSON.stringify(next.desktops)!==JSON.stringify(adminData.desktops)){
      adminData.desktops=next.desktops;
      renderDesktops(next.desktops);
      if(current)draw();
    }
  }catch{}
},4500);

async function copyAgentPrompt(button){
  const text="Run /usr/local/bin/allmachine brief to understand this desktop, available storage, projects and workers. If developing Allmachine itself, read the checkout’s AGENTS.md or /opt/allmachine/AGENTS.md. Summarize where you are and wait for my task.";
  try{
    await navigator.clipboard.writeText(text);
    button.textContent="Prompt copied";
    setTimeout(()=>{button.textContent="Copy agent prompt";},2200);
  }catch{ask("Copy this prompt into your agent","Done",null,text);}
}

let selectedApps=[], addedPackages=[], draftApps, catalogMode, targetDesk, deleting, savedOnly;
const ADDED="Installed from the desktop";
// The catalog plus the Ubuntu packages someone installed inside this desktop.
function appEntries(packages){
  const {entries}=adminData.desktops.catalog;
  return [...entries,...packages.filter(id=>!entries.some(x=>x.id===id)).map(id=>({id,name:id,category:ADDED}))];
}
// The dashboard can keep or drop packages added inside a desktop, never add one.
function splitApps(ids){
  const packages=addedPackages.filter(id=>ids.includes(id));
  return {apps:ids.filter(id=>!packages.includes(id)).sort(),packages:packages.sort()};
}
function appSummary(ids){
  const names=appEntries(ids).filter(x=>ids.includes(x.id)).map(x=>x.name);
  return names.length?names.length+" selected · "+names.slice(0,3).join(", ")+(names.length>3?" +"+(names.length-3):""):"Base system only";
}
function chooseApps(mode,item){
  catalogMode=mode;
  targetDesk=item;
  const browse=mode==="browse";
  if(item)addedPackages=[...item.options.packages];
  if(browse)addedPackages=[];
  draftApps=new Set(item?[...item.options.apps,...addedPackages]:selectedApps);
  for(const entry of adminData.desktops.catalog.entries)if(entry.pinned)draftApps.add(entry.id);
  $("#catalogTitle").textContent=browse?"App catalog":item?"Recreate "+item.name:"Choose applications";
  $("#applyApps").textContent=browse?"Done":item?"Recreate desktop":"Use selection";
  for(const id of ["clearApps","cancelApps","defaultApps"])$("#"+id).hidden=browse;
  $("#catalogNote").textContent=browse?"Add Ubuntu packages here. Use New cloud desktop or Recreate to apply a selection.":"Changes apply on creation. Core services, dependencies and personal files stay in place. Hermes uses several GiB in the home folder.";
  $("#catalogAdd").hidden=true;
  $("#catalogError").hidden=true;
  $("#addApp").textContent="+ Add application";
  $("#findApp").value="";
  const groups=[...new Set(appEntries(addedPackages).map(x=>x.category))];
  $("#appGroup").replaceChildren(new Option("All categories",""),...(!browse?[new Option("Selected","selected")]:[]),...groups.map(g=>new Option(g,g)));
  drawApps();
  $("#appList").scrollTop=0;
  $("#appDialog").showModal();
  $("#findApp").focus();
}
function drawApps(){
  const entries=appEntries(addedPackages);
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
    try{await desktopOperation({op:"recreate",id,name,access,options:{...options,...splitApps([...draftApps])}});}catch(e){failure(e);}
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
  $("#deleteTitle").textContent=(purge?"Delete saved home for ":"Delete cloud desktop ")+item.name+"?";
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
