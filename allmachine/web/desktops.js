"use strict";

function desktopStatus(value){
  return ({healthy:"Running",unhealthy:"Check desktop",running:"Running",starting:"Starting",created:"Created",restarting:"Restarting",updating:"Updating",missing:"Not started",exited:"Stopped",dead:"Stopped",unknown:"Status unavailable"})[value]||"Unavailable";
}
const desktopForm=$("#desktopForm"), desktopDialog=$("#desktopDialog");
let editingDesktop=null;
function desktopField(name){return desktopForm.elements.namedItem(name);}
function renderDesktops(model){
  const list=$("#desktopList");
  const unavailable=!model.online || (location.protocol!=="https:" && !["127.0.0.1","localhost"].includes(location.hostname));
  const warning=$("#desktopWarning");
  warning.textContent=model.error || (!model.online?"Desktop manager unavailable.":unavailable?"Use HTTPS to manage desktops.":"");
  warning.hidden=!warning.textContent;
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
        if(op!=="start" && !confirm((op==="apply"?"Recreate "+item.name+" with the installed image":label+" "+item.name)+"? This closes its windows. Save your work first. Its home folder is kept."))return;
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
    if(item.outdated)command("Apply update","apply");
    row.append(header,info,actions);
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
  loadValues("#desktopForm",item?{name:item.name,access:item.access,...item.options}:{name:"",access:"admin",cores:2,memory:4,node:"",render:false,encode:false,workspace:false,hermes:false});
  desktopField("access").disabled=main;
  desktopField("workspace").disabled=main;
  $("#desktopHermes").hidden=adminData.container.desktop_profile!=="bundled";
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
    await request("desktops",body);
    if(desktopDialog.open)desktopDialog.close();
    previous=null;
    await refresh();
    await settings(body.op==="create"?"Desktop created. It may take a moment to start.":"Desktop updated.");
  }finally{
    busy=false;
    $("#desktopList").inert=false;
  }
}
desktopForm.onsubmit=async e=>{
  e.preventDefault();
  const {name,access,...options}=formValues(desktopForm);
  if(editingDesktop && Object.keys(options).some(k=>editingDesktop.options[k]!==options[k]) &&
    !confirm("Recreate "+editingDesktop.name+" now? Open programs will close. Files outside the persistent home and mounted folders will be lost."))return;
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
  if(busy||document.hidden||desktopDialog.open||$("#preferences").hidden||$("#desktopPane").hidden)return;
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
  }catch{window.prompt("Copy this prompt into your agent",text);}
};
