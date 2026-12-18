"use strict";
let panel="", adminData, editingLocation=null, workerKey=null;
const controls=(form,key)=>$(form).elements.namedItem(key);
function downloadFile(name,body,type="text/plain"){
  const link=el("a");
  link.download=name;
  link.href=URL.createObjectURL(new Blob([body],{type}));
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),1000);
}
function downloadMapping(data){
  downloadFile("compose.override.yaml",JSON.stringify(data,null,2),"application/yaml");
}
function actionButton(label,action,style){
  const button=el("button",label,style);
  button.type="button";
  button.onclick=async()=>{
    button.disabled=true;
    try{await action();}catch(e){failure(e);}finally{button.disabled=false;}
  };
  return button;
}
function showPanel(id){
  const links=[...document.querySelectorAll("#sections button")];
  const visible=links.filter(link=>!link.hidden);
  panel=visible.find(link=>link.dataset.panel===id)?.dataset.panel||visible[0].dataset.panel;
  for(const link of links){
    const active=panel===link.dataset.panel;
    link.setAttribute("aria-pressed",active);
    $("#"+link.dataset.panel).hidden=!active;
  }
}
for(const button of document.querySelectorAll("#sections button")){
  button.onclick=()=>{status("");showPanel(button.dataset.panel);};
}
function loadValues(selector,values){
  for(const input of $(selector).elements){
    if(!input.name || !Object.hasOwn(values,input.name))continue;
    if(input.type==="checkbox")input.checked=values[input.name];
    else input.value=values[input.name]??"";
  }
}
function formValues(form){
  const values={};
  for(const input of form.elements){
    if(!input.name)continue;
    values[input.name]=input.type==="checkbox"?input.checked:input.type==="number"?input.valueAsNumber:input.value.trim();
  }
  return values;
}
function handleForm(selector,action){
  $(selector).onsubmit=async e=>{
    e.preventDefault();
    const form=e.currentTarget,button=form.querySelector("button:not([type=button])");
    button.disabled=true;
    try{await action(formValues(form));}catch(e){failure(e);}finally{button.disabled=false;}
  };
}
for(const key of ["desktop_access","command_access","client_access","share_access","remote_access","terminal_access"]){
  const select=controls("#generalForm",key);
  for(const [value,name] of [["viewer","All signed-in users"],["operator","Operators and admins"],["admin","Admins only"],["off","Disabled"]]){
    if(value!=="viewer"||key==="client_access")select.add(new Option(name,value));
  }
}
function configureBrowser(data){
  const enabled=!!(current.lan_desktop && data.fingerprint);
  $("#route").disabled=!enabled;
  $("#route").value=enabled && localStorage.preferLAN==="true"?"direct":"site";
  $("#certInfo").hidden=!enabled;
  $("#routeHint").textContent=enabled?"Use the site route when away from the LAN.":"Direct LAN access is unavailable for this account or host.";
  $("#fingerprint").textContent=data.fingerprint||"";
  if(enabled)$("#openDirect").href=current.lan_desktop;
}
$("#route").onchange=()=>{
  localStorage.preferLAN=String($("#route").value==="direct");
  previous=null;
  status("Desktop route saved on this browser.");
  draw();
};
function renderAdmin(data){
  adminData=data;
  const config=data.configuration;
  for(const link of document.querySelectorAll("#sections button")){
    const id=link.dataset.panel;
    link.hidden=id==="desktopPane"?!data.desktops:id==="myAccount"?false:id==="devicePane"?!current.desktop:!config||(id==="storagePane"&&!data.roots.length)||(id==="graphicsPane"&&!data.graphics);
  }
  configureBrowser(data);
  showPanel(panel);
  if(!config)return;
  const network=config.network;
  loadValues("#networkForm",{...network,aliases:network.aliases.join("\n")});
  for(const key of ["lan_http","lan_enabled"])controls("#networkForm",key).disabled=!network.lan_url;
  $("#lanInfo").textContent=network.lan_url?"Local HTTPS · "+network.direct_url+"   /   HTTP · "+network.lan_url:"Choose the LAN address in Docker settings first.";
  $("#addressList").replaceChildren(...[network.primary,...network.aliases].map(addr=>{
    const link=el("a",addr+(addr===location.origin?" · Current":" ↗"));
    link.href=addr;
    link.target="_blank";
    link.rel="noopener noreferrer";
    return link;
  }));
  loadValues("#generalForm",config.general);
  loadValues("#hostForm",data.container);
  if(data.desktops)renderDesktops(data.desktops);
  if(data.graphics)renderGraphics(data.graphics);
  editLocation(null);
  $("#locationList").replaceChildren(...data.locations.map((loc,i)=>{
    const row=el("div",undefined,"member");
    const info=el("div",undefined,"entryInfo");
    info.append(el("strong",loc.name+(i===0?" · Default":"")),el("small",(loc.available?loc.count+(loc.count===1?" project":" projects"):"Unavailable")+" · "+(loc.source||loc.kind)+(loc.folder?"/"+loc.folder:"")));
    row.append(info);
    if(i>0)row.append(actionButton("Make default",()=>changeLocation("default",loc.name)));
    row.append(actionButton("Edit",()=>editLocation(loc)),actionButton("Remove",async()=>{
      if(await ask("Remove "+loc.name+" from the dashboard? Its files will stay in place.","Remove"))await changeLocation("remove",loc.name);
    },"remove"));
    return row;
  }));
  renderWorkers();
}
async function configure(section,values){
  await request("configure",{section,values});
  previous=null;
  await refresh();
  await settings("Saved. Changes are active.");
}
handleForm("#networkForm",values=>{
  values.aliases=values.aliases.split("\n").map(v=>v.trim()).filter(Boolean);
  return configure("network",values);
});
handleForm("#generalForm",values=>configure("general",values));
function editLocation(location){
  editingLocation=location?.name||null;
  $("#locationTitle").textContent=location?"Edit location":"Add location";
  $("#locationName").value=location?.name||"";
  $("#applyStorage").textContent=location?"Save location":"Add location";
  $("#cancelLocation").hidden=!location;
  renderStorage($("#changeStorage"),adminData.roots,location);
}
async function changeLocation(op,original,storage){
  await request("storage",{op,original,storage});
  previous=null;
  await refresh();
  await settings("Storage updated.");
}
$("#cancelLocation").onclick=()=>editLocation(null);
$("#applyStorage").onclick=async()=>{
  const button=$("#applyStorage");
  button.disabled=true;
  try{
    await changeLocation(editingLocation?"edit":"add",editingLocation,{...choice($("#changeStorage")),name:$("#locationName").value.trim()});
  }catch(e){failure(e);}finally{button.disabled=false;}
};
function editWorker(machine){
  $("#workerForm").reset();
  if(machine)loadValues("#workerForm",machine);
  controls("#workerForm","id").readOnly=!!machine;
  $("#workerTitle").textContent=machine?"Edit machine":"Add machine";
  $("#saveWorker").textContent=machine?"Save machine":"Add machine";
  $("#cancelWorker").hidden=!machine;
}
$("#cancelWorker").onclick=()=>editWorker(null);
async function workerAction(data){
  const result=await request("machine",data);
  await refresh();
  await settings("Machine settings updated.");
  if(result.key){
    workerKey=result;
    $("#workerConfig").reset();
    $("#workerDialog").showModal();
  }
}
function launcherSummary(device,machine){
  let summary=(device.kind==="cli"?"Headless":"Desktop")+" · "+(device.version||(device.grants.remote_config||device.grants.remote_updates?"Waiting for launcher":"Local settings"));
  if(device.revision>device.applied)summary+=" · Changes pending";
  if(device.update<=device.checked){
    if(device.checked && device.version===current.client_version)summary+=" · Up to date";
    return summary;
  }
  const waits={
    job:"Waiting for the running job to finish",
    terminal:"Waiting for the terminal to disconnect",
    viewer:"Waiting for the viewer to disconnect",
    folders:"Waiting for folders to disconnect",
    temporary:"Waiting for the temporary folder session to end",
    settings:"Applying settings first",
    failed:"Update failed. Retrying automatically. Check the launcher log",
    checking:"Checking for updates",
    installing:"Installing update"
  };
  let message=waits[device.update_status]||"Waiting for the next launcher check";
  if(!adminData.configuration.general.updates)message="Updates disabled on the server";
  else if(!device.seen || Date.now()/1000-device.seen>65)message="Waiting for launcher to reconnect";
  else if(machine.terminal==="busy")message=waits.terminal;
  else if(machine.remote==="busy")message=waits.viewer;
  else if(!device.update_status && device.kind==="client" && /^0\.6\.[34]$/.test(device.version))
    message="Older launcher · Disconnect folders and viewers, or update locally in Preferences";
  return summary+" · "+message;
}
let checkingDevices=false;
async function refreshDevices(){
  if(checkingDevices||busy||document.hidden||$("#preferences").hidden||$("#machinePane").hidden||!adminData?.configuration||location.protocol!=="https:")return;
  checkingDevices=true;
  const snapshot=adminData;
  try{
    const next=await request("device-status");
    if(snapshot!==adminData||$("#preferences").hidden||$("#machinePane").hidden)return;
    const before=adminData.installations;
    adminData.installations=next.installations;
    adminData.configuration.general.updates=next.updates;
    for(const row of $("#workerList").children){
      const id=row.dataset.id;
      const machine=current.machines.find(m=>m.id===id);
      if(!machine)continue;
      const device=Object.hasOwn(next.installations,id)?next.installations[id]:null;
      const old=Object.hasOwn(before,id)?before[id]:null;
      if(!!device!==!!old||device?.grants.remote_updates!==old?.grants.remote_updates||device?.grants.remote_config!==old?.grants.remote_config||!!row.querySelector(".requestUpdate")!==!!(device?.grants.remote_updates && next.updates)){
        renderWorkers(false);
        break;
      }
      if(!device)continue;
      const summary=launcherSummary(device,machine);
      const note=row.querySelector(".launcherStatus");
      if(note.textContent!==summary)note.textContent=summary;
      const update=row.querySelector(".requestUpdate");
      if(update)update.disabled=device.update>device.checked;
    }
  }catch{
    if(snapshot===adminData && !$("#preferences").hidden && !$("#machinePane").hidden)
      for(const row of $("#workerList .launcherStatus"))row.textContent="Launcher status unavailable. Retrying…";
  }finally{checkingDevices=false;}
}
setInterval(refreshDevices,4000);
document.addEventListener("visibilitychange",refreshDevices);
function renderWorkers(reset=true){
  if(reset)editWorker(null);
  const workers=current.machines.filter(m=>m.id!=="vm");
  $("#workerList").replaceChildren(...workers.map(m=>{
    const row=el("div",undefined,"member");
    row.dataset.id=m.id;
    row.append(el("strong",m.name+" · "+m.id),el("small",m.online?resourceSummary(m)||"Online":m.remote?"Remote desktop online":m.terminal?"Terminal online":"Worker offline"),
      actionButton("Edit",()=>editWorker(m)),
      actionButton("Rotate key",async()=>{
        if(await ask("Replace the worker key for "+m.name+"? Install the new file on this machine.","Replace key"))await workerAction({op:"rotate",id:m.id});
      }),actionButton("Remove",async()=>{
        if(await ask("Remove "+m.name+" and revoke its worker key?","Remove"))await workerAction({op:"delete",id:m.id});
      },"remove"));
    const device=adminData.installations && Object.hasOwn(adminData.installations,m.id)?adminData.installations[m.id]:null;
    if(device){
      const summary=el("small",launcherSummary(device,m),"launcherStatus");
      summary.setAttribute("role","status");
      row.append(summary);
      if(device.grants.remote_config){
        row.append(actionButton("Configure",()=>integrationEditor(m,adminData.installations[m.id])));
        row.append(actionButton("Folders",()=>machineFolders(m,adminData.installations[m.id].folders)));
      }
      if(device.grants.remote_updates && adminData.configuration.general.updates){
        const update=actionButton("Request update",async()=>{
          if(!await ask("Update the launcher on "+m.name+" when jobs, terminals and viewers are idle? Save open files first. A newer version restarts the launcher and briefly disconnects mounted and shared folders. Older launchers may need a local update.","Request update"))return;
          await request("device-config",{machine:m.id,op:"update",restart_folders:true});
          await settings();
        });
        update.classList.add("requestUpdate");
        update.disabled=device.update>device.checked;
        row.append(update);
      }
    }
    return row;
  }));
}
handleForm("#workerForm",values=>workerAction({...values,op:controls("#workerForm","id").readOnly?"update":"create"}));
$("#workerDialog").onclose=()=>{workerKey=null;};
$("#closeWorker").onclick=()=>$("#workerDialog").close();
handleForm("#workerConfig",values=>{
  const data={machine:workerKey.id,token:workerKey.key,url:workerKey.url,...values};
  const text=Object.entries(data).map(([k,v])=>k+" = "+JSON.stringify(v)).join("\n");
  downloadFile("worker-"+data.machine+".toml",text+"\n");
  $("#workerDialog").close();
});
function renderGraphics(data){
  const attached=data.nodes.length>0;
  $("#graphicsForm").hidden=!attached;
  $("#noGraphics").hidden=attached;
  $("#gpuMapping").open=!attached;
  if(!attached)return;
  const {active,probe}=data;
  controls("#graphicsForm","node").replaceChildren(...data.nodes.map(node=>new Option(node,node)));
  loadValues("#graphicsForm",active);
  const render=$("#rendererStatus"),encode=$("#encoderStatus");
  render.textContent=probe?(probe.accelerated?"GPU":"Software")+" · "+probe.renderer:"Checking OpenGL. Refresh after the desktop starts.";
  if(probe && !probe.renderer)render.textContent="The display did not respond. Try turning off desktop acceleration and applying the change.";
  encode.textContent=!active.encode?"Software encoding selected.":!probe?"Checking hardware support…":probe.vaapi?"VA-API H.264 available. Selkies uses software if the selected codec is unsupported.":"Hardware H.264 unavailable. Selkies can fall back to software.";
}
$("#refreshGraphics").onclick=()=>settings();
handleForm("#mapGraphics",v=>{
  if(!/^\/dev\/dri\/renderD[0-9]{3}$/.test(v.device))throw new Error("Choose a DRM render node.");
  downloadMapping({services:{allmachine:{devices:[v.device+":"+v.device+":rw"]}}});
});
handleForm("#graphicsForm",async values=>{
  const matches=data=>Object.entries(values).every(([key,value])=>data.active[key]===value);
  if(matches(adminData.graphics))return status("These graphics settings are already active.");
  if(!await ask("Recreate the default desktop? This closes open windows. Your home is kept. Save your work first.","Recreate"))return;
  busy=true;
  try{
    const reply=await request("graphics",{values,restart:true});
    if(!reply.restarting)return await settings("Graphics settings are already active.");
    status("Waiting for the default desktop…");
    for(let i=0;i<45;i++){
      await new Promise(resolve=>setTimeout(resolve,2000));
      let data;
      try{data=await request("settings");}catch{continue;}
      if(data.graphics && matches(data.graphics) && data.graphics.probe){
        await refresh();
        return await settings("Default desktop restarted. Graphics settings applied.");
      }
    }
    throw new Error("Settings saved. Check Docker status and refresh when the desktop is ready.");
  }finally{busy=false;}
});
function ipv4(value){
  const parts=value.split(".");
  return parts.length===4 && parts.every(n=>/^(0|[1-9]\d{0,2})$/.test(n)&&Number(n)<=255);
}
handleForm("#hostForm",v=>{
  if(!ipv4(v.bind_address)||v.lan_ip&&(!ipv4(v.lan_ip)||! /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(v.lan_ip))||v.lan_port===8790)throw new Error("Check the IPv4 addresses and use a separate HTTPS port.");
  if(v.apt_packages && v.apt_packages.split(/ +/).some(n=>!/^[a-z0-9][a-z0-9+.-]*$/.test(n)||n.endsWith("-")))throw new Error("Enter Ubuntu package names separated by spaces.");
  downloadFile("allmachine.env","PUBLIC_URL="+adminData.configuration.network.primary+"\nLAN_IP="+v.lan_ip+"\nLAN_HTTPS_PORT="+v.lan_port+"\nPROJECT_GID="+v.project_gid+"\nBIND_ADDRESS="+v.bind_address+"\nDESKTOP_PROFILE="+v.desktop_profile+"\nAPT_PACKAGES="+v.apt_packages+"\n");
});
handleForm("#bindForm",v=>{
  if(!/^\/[a-zA-Z0-9._ -]+(?:\/[a-zA-Z0-9._ -]+)*$/.test(v.path)||v.path.split("/").some(part=>part===".."||part==="."))throw new Error("Choose a specific absolute project directory.");
  downloadMapping({services:{allmachine:{volumes:[{type:"bind",source:v.path,target:"/storage/extra/"+v.kind+"/"+v.id,bind:{create_host_path:false}}]}}});
});

async function browseFolders(kind,input){
  const dialog=$("#folderBrowser");
  const list=$("#folderList");
  let currentFolder="";
  async function navigate(folder){
    list.replaceChildren();
    $("#folderStatus").textContent="Loading…";
    $("#folderSelect").disabled=$("#folderRoot").disabled=$("#folderUp").disabled=true;
    $("#folderPath").textContent=kind+" / "+folder;
    currentFolder=folder;
    try{
      const data=await request("browse",{storage:{kind,folder}});
      if(!dialog.open || currentFolder!==folder)return;
      list.replaceChildren(...data.folders.map(name=>{
        const item=actionButton(name,()=>navigate(folder?folder+"/"+name:name));
        item.setAttribute("aria-label",name);
        return item;
      }));
      list.scrollTop=0;
      $("#folderStatus").textContent=!data.writable?"Read-only folder. Choose a writable subfolder.":data.folders.length?data.folders.length+" subfolders":"No subfolders here.";
      $("#folderSelect").disabled=!data.writable;
    } catch(e){$("#folderStatus").textContent=e.message;}
    finally{$("#folderRoot").disabled=$("#folderUp").disabled=!folder;}
  }
  $("#folderRoot").onclick=()=>navigate("");
  $("#folderUp").onclick=()=>navigate(currentFolder.split("/").slice(0,-1).join("/"));
  $("#folderCancel").onclick=()=>dialog.close();
  $("#folderSelect").onclick=()=>{
    input.value=currentFolder;
    input.dispatchEvent(new Event("input"));
    if(!$("#locationName").value)$("#locationName").value=currentFolder.split("/").pop()||kind.split("/").pop();
    dialog.close();
  };
  dialog.showModal();
  await navigate(input.value.trim());
}
