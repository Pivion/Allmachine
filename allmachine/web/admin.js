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
    // The button can stand outside its form, below what else belongs to the page.
    const form=e.currentTarget,button=e.submitter||form.querySelector("button:not([type=button])");
    button.disabled=true;
    try{await action(formValues(form));}catch(e){failure(e);}finally{button.disabled=false;}
  };
}
for(const key of ["desktop_access","command_access","client_access","share_access","remote_access","terminal_access","tunnel_access"]){
  const select=controls("#generalForm",key);
  for(const [value,name] of [["viewer","All signed-in users"],["operator","Operators and admins"],["admin","Admins only"],["off","Disabled"]]){
    if(key==="tunnel_access")continue;
    if(value!=="viewer"||key==="client_access")select.add(new Option(name,value));
  }
}
// Tunnels belong to a desktop, not to a person: everyone who can open one that
// is attached to the shared workspace has them. So there is on and off.
for(const [value,name] of [["admin","Cloud desktops with the shared workspace"],["off","Disabled"]])controls("#generalForm","tunnel_access").add(new Option(name,value));
function tunnelChoice(general){
  return {...general,tunnel_access:general.tunnel_access==="off"?"off":"admin"};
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
    link.hidden=id==="desktopPane"?!data.desktops:id==="integrationsPane"?!(data.proxmox||data.gotify||data.homeassistant||data.truenas)||!config:id==="experimentalPane"?!config:id==="myAccount"?false:id==="devicePane"?!current.desktop:!config||(id==="storagePane"&&!data.roots.length)||(id==="graphicsPane"&&!data.graphics);
  }
  configureBrowser(data);
  showPanel(panel);
  if(!config)return;
  if(data.proxmox)renderProxmox(data.proxmox,data.desktops?.items||[]);
  if(data.gotify)renderGotify(data.gotify,data.desktops?.items||[]);
  if(data.homeassistant)renderHome(data.homeassistant,data.desktops?.items||[]);
  if(data.truenas)renderNas(data.truenas,data.desktops?.items||[]);
  $("#cloudAppsForm").hidden=!data.apps||!data.desktops;
  if(data.apps&&data.desktops)renderCloudAppsSettings(data.apps,data.desktops.items);
  renderTunnels(data.tunnels);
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
  loadValues("#generalForm",tunnelChoice(config.general));
  loadValues("#notesForm",config.general);
  loadValues("#hostForm",data.container);
  if(data.desktops)renderDesktops(data.desktops);
  if(data.graphics)renderGraphics(data.graphics);
  editLocation(null);
  renderNfs();
  $("#locationsNone").hidden=data.locations.length>0;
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
// The server takes these settings as a whole; the pages show parts of them.
for(const form of ["#generalForm","#notesForm"])handleForm(form,values=>configure("general",{...adminData?.configuration.general,...values}));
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
// Machines are added from Clients or their client. The dashboard only
// edits the name, description and screen link of one that is already registered.
function editWorker(machine){
  $("#workerForm").reset();
  $("#machineEditor").hidden=!machine;
  if(!machine)return;
  loadValues("#workerForm",machine);
  $("#workerTitle").textContent="Edit "+machine.name;
  $("#adminInputKey").hidden=!adminData?.admin_input || machine.system?.session!=="windows";
  $("#adminInputKey").textContent="Key for windows with administrator rights: "+(adminData?.admin_input||"")+". The setup on that computer shows it too. They have to be the same.";
  $("#machineEditor").scrollIntoView({block:"nearest"});
  controls("#workerForm","name").focus();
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
// Clients are told apart by how they run, not by package: Wayland, Xorg or headless.
function clientType(kind,machine){
  if(kind==="cli")return "Headless";
  return ({wayland:"Wayland",x11:"Xorg"})[machine?.system?.session]||"Wayland/Xorg";
}
function launcherSummary(device,machine){
  let summary=clientType(device.kind,machine)+" · "+(clientLabel(device.version)||(device.grants.remote_config||device.grants.remote_updates?"Waiting for client":"Local settings"));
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
    failed:"Update failed. Retrying automatically. Check the client log",
    checking:"Checking for updates",
    installing:"Installing update"
  };
  let message=waits[device.update_status]||"Waiting for the next client check";
  if(!adminData.configuration.general.updates)message="Updates disabled on the server";
  else if(!device.seen || Date.now()/1000-device.seen>65)message="Waiting for client to reconnect";
  else if(machine.terminal==="busy")message=waits.terminal;
  else if(machine.remote==="busy")message=waits.viewer;
  else if(!device.update_status && device.kind==="client" && /^0\.6\.[34]$/.test(device.version))
    message="Older client · Disconnect folders and viewers, or update locally in Preferences";
  return summary+" · "+message;
}
let checkingDevices=false;
async function refreshDevices(){
  if(checkingDevices||busy||document.hidden||$(".shell").hidden||!adminData?.configuration||location.protocol!=="https:")return;
  checkingDevices=true;
  const snapshot=adminData;
  try{
    const next=await request("device-status");
    if(snapshot!==adminData||$(".shell").hidden)return;
    const changed=JSON.stringify(next.installations)!==JSON.stringify(adminData.installations)||adminData.configuration.general.updates!==next.updates;
    adminData.installations=next.installations;
    adminData.configuration.general.updates=next.updates;
    if(changed&&current)draw();
  }catch{}finally{checkingDevices=false;}
}
setInterval(refreshDevices,4000);
document.addEventListener("visibilitychange",refreshDevices);
function renderWorkers(reset=true){
  if(reset)editWorker(null);
}
// Management for one machine card on the home page. Admins only.
function machineAdminControls(m){
  if(!adminData?.configuration||m.id==="vm")return null;
  if(m.expires){
    // A temporary machine has nothing to edit or rotate: it can only be ended.
    return {notes:[],buttons:[actionButton("End now",async()=>{
      if(await ask("End "+m.name+" now? Its terminal and remote desktop close and running commands are marked interrupted. To use that computer again, send a new command.","End now"))await workerAction({op:"end",id:m.id});
    },"remove")]};
  }
  const notes=[],buttons=[
    actionButton("Edit",()=>editWorker(m)),
    actionButton("Rotate key",async()=>{
      if(await ask("Replace the registration key for "+m.name+"? Install the new file on this machine.","Replace key"))await workerAction({op:"rotate",id:m.id});
    })];
  const device=adminData.installations && Object.hasOwn(adminData.installations,m.id)?adminData.installations[m.id]:null;
  if(device){
    const summary=el("small",launcherSummary(device,m),"launcherStatus");
    notes.push(summary);
    if(device.grants.remote_config){
      buttons.push(actionButton("Configure",()=>integrationEditor(m,adminData.installations[m.id])));
      buttons.push(actionButton("Folders",()=>machineFolders(m,adminData.installations[m.id].folders)));
    }
    if(device.grants.remote_updates && adminData.configuration.general.updates){
      const update=actionButton("Request update",async()=>{
        // Say what the update brings: notes for versions newer than this client.
        let brings="";
        try{
          const news=await request("changes");
          const rank=v=>String(v||"0").split(".").map(Number);
          const newer=(a,b)=>{const x=rank(a),y=rank(b);for(let i=0;i<4;i++)if((x[i]||0)!==(y[i]||0))return (x[i]||0)>(y[i]||0);return false;};
          const fresh=news.client.filter(entry=>!device.version||newer(entry.version,device.version));
          if(fresh.length)brings=" New in "+clientLabel(fresh[0].version)+(fresh.length>1?" and "+(fresh.length-1)+" earlier version"+(fresh.length>2?"s":""):"")+": "+fresh.flatMap(entry=>entry.notes).slice(0,4).join(" ");
        }catch{}
        if(!await ask("Update the client on "+m.name+" when jobs, terminals and viewers are idle? Save open files first. A newer version restarts the client and briefly disconnects mounted and shared folders. Older clients may need a local update."+brings,"Request update"))return;
        await request("device-config",{machine:m.id,op:"update",restart_folders:true});
        await settings("Update requested for "+m.name+".");
      });
      update.disabled=device.update>device.checked;
      buttons.push(update);
    }
  }
  buttons.push(actionButton("Remove",async()=>{
    if(await ask("Remove "+m.name+" and revoke its registration key?","Remove"))await workerAction({op:"delete",id:m.id});
  },"remove"));
  return {notes,buttons};
}
handleForm("#workerForm",values=>workerAction({...values,op:"update"}));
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
// NFS shares: only where the host set ALLOW_NFS_MOUNTS=1. The manager mounts them.
function renderNfs(){
  const host=adminData?.host||{};
  $("#nfsPane").hidden=!host.single;
  if(!host.single)return;
  $("#nfsForm").hidden=!host.nfs;
  $("#nfsNote").textContent=host.nfs?"Attach a share from a NAS so its folders can be chosen as project locations."
    :"Attaching NFS shares from here is off. Whoever runs the host can allow it by adding ALLOW_NFS_MOUNTS=1 to the allmachine container. Folders the host maps in under /storage are always available above.";
  $("#nfsList").replaceChildren(...(host.shares||[]).map(share=>{
    const row=el("div",undefined,"member");
    const state=({attached:"Attached",unreachable:"Could not be mounted · the server starts without it",detaching:"Detaching · still used by a cloud desktop"})[share.state]||share.state;
    row.append(el("strong",share.id),el("small",share.server+":"+share.export+" · "+state));
    if(host.nfs&&share.state!=="detaching")row.append(actionButton(share.state==="unreachable"?"Try again or detach":"Detach",async()=>{
      if(!await ask("Detach the NFS share "+share.id+"? The files on the NAS are not touched. The dashboard restarts for a few seconds.","Detach"))return;
      adminData.host=await request("nfs",{op:"detach",id:share.id});
      renderNfs();
    },"remove"));
    return row;
  }));
}
handleForm("#nfsForm",async v=>{
  adminData.host=await request("nfs",{op:"attach",...v});
  $("#nfsForm").reset();
  renderNfs();
  status("Attaching the share. The dashboard restarts in a few seconds.");
});
function hostSettings(v){
  if(!ipv4(v.bind_address)||v.lan_ip&&(!ipv4(v.lan_ip)||! /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(v.lan_ip))||v.lan_port===8790)throw new Error("Check the IPv4 addresses and use a separate HTTPS port.");
  // The single-container layout has shorter names for the same settings.
  const single=adminData.host?.single;
  downloadFile("allmachine.env","PUBLIC_URL="+adminData.configuration.network.primary+"\nLAN_IP="+v.lan_ip+"\n"+(single?"HTTPS_PORT=":"LAN_HTTPS_PORT=")+v.lan_port+"\n"+(single?"PGID=":"PROJECT_GID=")+v.project_gid+"\nBIND_ADDRESS="+v.bind_address+"\n");
}
handleForm("#hostForm",hostSettings);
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

// Settings → Integrations: a tab for each kind, whose panel its aria-controls names.
for(const tab of document.querySelectorAll("#integrationTabs button")){
  tab.onclick=()=>{
    for(const other of document.querySelectorAll("#integrationTabs button")){
      other.setAttribute("aria-selected",String(other===tab));
      $("#"+other.getAttribute("aria-controls")).hidden=other!==tab;
    }
  };
}
// The TrueNAS tab: one connection, and what each cloud desktop may do with it.
let nasDirty=false;
function renderNas(nas,desktops,again=false){
  const form=$("#nasForm");
  if(!again&&(nasDirty||form.dataset.loaded&&form.contains(document.activeElement)))return;
  loadValues("#nasForm",{url:nas.url,user:nas.user,key:""});
  form.dataset.loaded="yes";
  nasDirty=false;
  controls("#nasForm","key").placeholder=nas.connected?"Leave empty to keep the stored one":"";
  controls("#nasForm","key").required=!nas.connected;
  $("#nasState").textContent=!nas.connected?"Not connected.":nas.error?"Connected before, but: "+nas.error:
    "Connected"+(nas.name?" to "+nas.name+", "+nas.version:"")+"."+(nas.missing.length?" This user may not see: "+nas.missing.join(", ")+".":"");
  $("#nasDisconnect").hidden=!nas.connected;
  const active=desktops.filter(d=>!d.deleted);
  $("#nasDesktops").replaceChildren(...(active.length?active.map(d=>{
    const select=homeSelect(nas.desktops[d.id]||"",[["","Nothing"],["read","See"],["snapshot","Take snapshots"],["manage","Change anything"]],()=>{nasDirty=true;},d.name,false);
    select.dataset.desktop=d.id;
    return homeRow(d.name,"",select);
  }):[el("small","There are no cloud desktops yet.")]));
}
$("#nasForm").onsubmit=async event=>{
  event.preventDefault();
  const known=adminData.truenas||{},body={op:"configure",fingerprint:"",desktops:{}};
  for(const name of ["url","user","key"])body[name]=controls("#nasForm",name).value.trim();
  for(const select of $("#nasDesktops").querySelectorAll("select"))if(select.value)body.desktops[select.dataset.desktop]=select.value;
  try{
    const seen=await request("truenas",{op:"probe",url:body.url});
    if(!seen.trusted){
      // TrueNAS starts with a certificate of its own making: the person compares
      // it, unless it is the one already confirmed.
      if(seen.fingerprint!==known.fingerprint&&!await ask("Trust this TrueNAS certificate? SHA-256 fingerprint: "+seen.fingerprint+"\n\nCompare it with the one your browser shows for the TrueNAS page. Only this certificate will be accepted afterwards.","Trust certificate"))return;
      body.fingerprint=seen.fingerprint;
    }
    adminData.truenas=await request("truenas",body);
    renderNas(adminData.truenas,adminData.desktops?.items||[],true);
    status("TrueNAS saved.");
  }catch(error){failure(error);$("#nasState").textContent=error.message;}
};
$("#nasDisconnect").onclick=async()=>{
  if(!await ask("Disconnect TrueNAS? The stored key is deleted. Snapshots that were taken stay on the TrueNAS.","Disconnect"))return;
  try{adminData.truenas=await request("truenas",{op:"disconnect"});renderNas(adminData.truenas,adminData.desktops?.items||[],true);status("TrueNAS disconnected.");}
  catch(error){failure(error);}
};
// The Home Assistant tab. homeList is what Home Assistant has, null until it was
// asked. homeLevels is what is chosen on the page, saved or not yet.
let homeList=null,homeLevels={},homeDirty=false;
const HOME_ROWS=100;
function homeSelect(value,choices,change,label,mine=true){
  const select=el("select");
  select.setAttribute("aria-label",label);
  for(const [id,text] of choices)select.append(new Option(text,id));
  select.value=value;
  select.onchange=()=>{if(mine)homeDirty=true;change(select.value);};
  return select;
}
function homeRow(title,detail,select){
  const row=el("div",undefined,"homeRow"),text=el("div");
  text.append(el("span",title),el("small",detail));
  row.append(text,select);
  return row;
}
function renderHomeDevices(){
  const words=$("#homeSearch").value.toLowerCase().split(/\s+/).filter(Boolean),only=$("#homeChosen").checked;
  // A chosen device that Home Assistant no longer has stays visible, so it can be taken off.
  const known=new Set((homeList||[]).map(d=>d.device));
  const all=[...(homeList||[]),...Object.keys(homeLevels).filter(id=>!known.has(id)).map(id=>({device:id,name:id,state:homeList?"not there any more":"",switch:homeLevels[id]==="switch",risk:""}))];
  const found=all.filter(d=>(!only||homeLevels[d.device])&&words.every(w=>(d.name+" "+d.device).toLowerCase().includes(w)));
  $("#homeDevices").replaceChildren(...found.slice(0,HOME_ROWS).map(d=>{
    const row=homeRow(d.name,d.device+(d.state?" · "+d.state:""),homeSelect(homeLevels[d.device]||"",[["","Not used"],["read","May read"],...(d.switch?[["switch","May switch"]]:[])],value=>{
      if(value)homeLevels[d.device]=value;else delete homeLevels[d.device];
      warn.hidden=!d.risk||value!=="switch";
      homeCount(found.length);
    },d.name));
    const warn=el("small",d.risk,"homeRisk");
    warn.hidden=!d.risk||homeLevels[d.device]!=="switch";
    row.children[0].append(warn);
    return row;
  }));
  homeCount(found.length);
}
function homeCount(found){
  const chosen=Object.keys(homeLevels).length;
  $("#homeCount").textContent=(homeList?found>HOME_ROWS?"Showing "+HOME_ROWS+" of "+found+". Search to find others. ":found?"":"Nothing found. ":"")+(chosen?chosen+" chosen.":"No device is chosen yet.")+(homeDirty?" Not saved yet.":"");
  // Both are needed, and choosing the devices feels like all there is to do.
  $("#homeMissing").hidden=!chosen||[...$("#homeDesktops").querySelectorAll("select")].some(select=>select.value);
}
function renderHome(home,desktops,again=false){
  const form=$("#homeForm"),choice=$("#homeChoice");
  // The page is drawn again while somebody works on it: keep what they did.
  if(!again&&(homeDirty||form.dataset.loaded&&form.contains(document.activeElement)))return;
  loadValues("#homeForm",{url:home.url,token:""});
  form.dataset.loaded="yes";
  controls("#homeForm","token").placeholder=home.connected?"Leave empty to keep the stored one":"";
  controls("#homeForm","token").required=!home.connected;
  $("#homeState").textContent=!home.connected?"Not connected.":home.error?"Connected before, but: "+home.error:"Connected to "+home.name+".";
  $("#homeDisconnect").hidden=choice.hidden=!home.connected;
  homeLevels={...home.devices};
  homeDirty=false;
  const active=desktops.filter(d=>!d.deleted);
  $("#homeDesktops").replaceChildren(...(active.length?active.map(d=>{
    const select=homeSelect(home.desktops[d.id]||"",[["","Nothing"],["read","Read"],["switch","Read and switch"],["setup","Change the setup"]],()=>homeCount(0),d.name);
    select.dataset.desktop=d.id;
    return homeRow(d.name,"",select);
  }):[el("small","There are no cloud desktops yet.")]));
  if(!home.connected)homeList=null;
  renderHomeDevices();
}
async function loadHomeDevices(){
  if(!adminData?.homeassistant?.connected||homeList)return;
  $("#homeCount").textContent="Asking Home Assistant…";
  try{homeList=(await request("homeassistant",{op:"devices"})).devices;renderHomeDevices();}
  catch(error){$("#homeCount").textContent=error.message;}
}
async function saveHome(body,said){
  adminData.homeassistant=await request("homeassistant",body);
  renderHome(adminData.homeassistant,adminData.desktops?.items||[],true);
  status(said);
  await loadHomeDevices();
}
$("#homeTab").addEventListener("click",loadHomeDevices);
$("#homeSearch").oninput=$("#homeChosen").onchange=renderHomeDevices;
$("#homeForm").onsubmit=async event=>{
  event.preventDefault();
  const url=controls("#homeForm","url").value.trim(),token=controls("#homeForm","token").value.trim();
  try{homeList=null;await saveHome({op:"configure",url,token},"Home Assistant connected. Choose what may be used.");}
  catch(error){failure(error);$("#homeState").textContent=error.message;}
};
$("#homeChoice").onsubmit=async event=>{
  event.preventDefault();
  const desktops={};
  for(const select of $("#homeDesktops").querySelectorAll("select"))if(select.value)desktops[select.dataset.desktop]=select.value;
  try{await saveHome({op:"configure",url:adminData.homeassistant.url,devices:homeLevels,desktops},"Choices saved.");}
  catch(error){failure(error);}
};
$("#homeDisconnect").onclick=async()=>{
  if(!await ask("Disconnect Home Assistant? The stored token, your choices and the earlier versions of changed automations are deleted here.","Disconnect"))return;
  try{await saveHome({op:"disconnect"},"Home Assistant disconnected.");}catch(error){failure(error);}
};
// The Gotify tab: where messages go, and what is worth one.
function gotifyTicks(box,name,items,chosen,none){
  box.replaceChildren(...(items.length?items.map(([value,text])=>{
    const label=el("label",undefined,"check"),input=el("input");
    input.type="checkbox";
    input.value=value;
    input.dataset.list=name;
    input.checked=chosen.includes(value);
    label.append(input,document.createTextNode(text));
    return label;
  }):[el("small",none)]));
}
function renderGotify(gotify,desktops,again=false){
  const form=$("#gotifyForm");
  // The page is drawn again while somebody fills it in: keep what they typed.
  if(!again&&form.dataset.loaded&&form.contains(document.activeElement))return;
  loadValues("#gotifyForm",{url:gotify.url,token:"",minutes:gotify.minutes,long:gotify.long});
  form.dataset.loaded="yes";
  controls("#gotifyForm","token").placeholder=gotify.connected?"Leave empty to keep the stored one":"";
  controls("#gotifyForm","token").required=!gotify.connected;
  gotifyTicks($("#gotifyEvents"),"events",Object.entries(gotify.kinds),gotify.events);
  gotifyTicks($("#gotifyMachines"),"machines",(current?.machines||[]).filter(m=>m.id!=="vm"&&!m.expires).map(m=>[m.id,m.name]),gotify.machines,"No computer is registered yet.");
  gotifyTicks($("#gotifyDesktops"),"desktops",desktops.map(d=>[d.id,d.name]),gotify.desktops,"There are no cloud desktops yet.");
  $("#gotifyState").textContent=!gotify.connected?"Not connected.":gotify.error?"Connected, but the last message did not arrive: "+gotify.error:gotify.sent?"Connected. Last message sent "+new Date(gotify.sent*1000).toLocaleString()+".":"Connected. No message was sent yet.";
  $("#gotifyTest").hidden=$("#gotifyDisconnect").hidden=!gotify.connected;
}
async function gotifyAction(body,said){
  try{
    adminData.gotify=await request("gotify",body);
    renderGotify(adminData.gotify,adminData.desktops?.items||[],true);
    status(said);
  }catch(error){
    failure(error);
    $("#gotifyState").textContent=error.message.replace(/^\{"detail":"|"\}$/g,"");
  }
}
$("#gotifyForm").onsubmit=async event=>{
  event.preventDefault();
  const form=$("#gotifyForm"),values={op:"configure"},lists={events:[],machines:[],desktops:[]};
  for(const name of ["url","token"])values[name]=controls("#gotifyForm",name).value.trim();
  for(const name of ["minutes","long"])values[name]=controls("#gotifyForm",name).valueAsNumber;
  for(const input of form.querySelectorAll("input[data-list]"))if(input.checked)lists[input.dataset.list].push(input.value);
  await gotifyAction({...values,...lists},"Gotify saved. Send a test message to see that it arrives.");
};
$("#gotifyTest").onclick=()=>gotifyAction({op:"test"},"Test message sent. It should be on your phone now.");
$("#gotifyDisconnect").onclick=async()=>{
  if(await ask("Disconnect Gotify? No more messages are sent, and the stored token is deleted.","Disconnect"))await gotifyAction({op:"disconnect"},"Gotify disconnected.");
};
// The Proxmox tab: the Proxmox hosts, and what each cloud desktop may do on each.
// proxmoxChosen is the host being edited: its name, "" for a new one, null for none.
let proxmoxChosen=null;
function portLabel(item){return item.public+(item.proto==="udp"?"/udp":"")+(item.name?" · "+item.name:"");}
function tunnelInput(type,value,label,width){
  const input=el("input");
  input.type=type;input.value=value;input.setAttribute("aria-label",label);input.placeholder=label;
  if(type==="number"){input.min=1;input.max=65535;}
  if(width)input.style.width=width;
  return input;
}
// A computer's port tunnel settings. embedded: inside that machine's own
// settings dialog, which has the heading and the Save button.
function tunnelMachine(machine,catalog,embedded){
  const box=el("div",undefined,embedded?"tunnel-rows":"tunnel-machine");
  box.dataset.machine=machine.name;
  if(!embedded)box.append(el("h4",machine.name));
  if(!machine.known){
    box.append(el("p","Publishes "+machine.offered+". Its client is older: update it to see and change more."));
    return box;
  }
  const uses=machine.use.map(u=>u.machine+":"+portLabel(u)+" on 127.0.0.1:"+u.local+(u.state==="open"?"":" ("+(u.error||"waiting")+")"));
  if(!machine.remote){
    box.append(el("p",(machine.enabled?"On":"Off")+" · publishes "+(machine.publish.map(p=>p.port+" as "+portLabel(p)).join(", ")||"nothing")+" · uses "+(uses.join(", ")||"nothing")+"."));
    box.append(el("small","Changed on the computer itself. To change it here, allow remote configuration on that computer."));
    return box;
  }
  const dirty=()=>{box.dataset.dirty="1";};
  const enabled=el("input");enabled.type="checkbox";enabled.checked=machine.enabled;enabled.onchange=dirty;
  const toggle=el("label",undefined,"check");toggle.append(enabled,"Allow port tunnels on this computer");
  // In a client's configuration the switch stands with its other services.
  box.enabled=enabled;
  if(!embedded)box.append(toggle);
  box.append(el("small","Published ports: a port of this computer, and the public port others see it under."));
  const rows=el("div",undefined,"tunnel-rows");
  // The fields are kept here, so saving reads them without searching the page.
  let published=[];
  const addRow=item=>{
    const row=el("div",undefined,"row");
    const proto=el("select");
    for(const name of ["tcp","udp"]){const option=el("option",name.toUpperCase());option.value=name;proto.append(option);}
    proto.value=item.proto;proto.setAttribute("aria-label","Protocol");
    const fields={port:tunnelInput("number",item.port,"Port there","7em"),public:tunnelInput("number",item.public,"Public port","7em"),proto,name:tunnelInput("text",item.name,"Name","10em")};
    const remove=el("button","Remove");remove.type="button";
    remove.onclick=()=>{published=published.filter(x=>x!==fields);rows.replaceChildren(...published.map(x=>x.row));dirty();};
    fields.row=row;
    row.append(fields.port,fields.public,proto,fields.name,remove);
    row.oninput=dirty;
    published.push(fields);
    rows.append(row);
  };
  machine.publish.forEach(addRow);
  const add=el("button","Add a port");add.type="button";add.onclick=()=>{addRow({port:"",public:"",proto:"tcp",name:""});dirty();};
  box.append(rows,add,el("small","Ports of other computers that answer on this one:"));
  const takes=el("div",undefined,"tunnel-rows");
  const offers=[];
  const taken=new Map(machine.use.map(u=>[u.machine+"|"+u.public+"|"+u.proto,u]));
  const offered=catalog.filter(c=>c.machine!==machine.name);
  const keys=new Set(offered.map(c=>c.machine+"|"+c.public+"|"+c.proto));
  for(const item of [...offered,...machine.use.filter(u=>!keys.has(u.machine+"|"+u.public+"|"+u.proto))]){
    const used=taken.get(item.machine+"|"+item.public+"|"+item.proto);
    const row=el("div",undefined,"row");
    const tick=el("input");tick.type="checkbox";tick.checked=Boolean(used);
    const label=el("label",undefined,"check");label.append(tick,item.machine+":"+portLabel(item));
    const local=tunnelInput("number",used?used.local:item.public,"Local port","7em");
    offers.push({item,tick,local});
    row.append(label,el("span","on 127.0.0.1:"),local,el("span",used?(used.state==="open"?"Open":used.error||"Waiting"):""));
    row.oninput=dirty;
    takes.append(row);
  }
  if(!offers.length)takes.append(el("small","No other computer publishes a port."));
  box.append(takes);
  box.collect=()=>({
    enabled:enabled.checked,
    publish:published.map(f=>({port:Number(f.port.value),public:Number(f.public.value||f.port.value),proto:f.proto.value,name:String(f.name.value).trim()})),
    use:offers.filter(o=>o.tick.checked).map(o=>({machine:o.item.machine,public:o.item.public,proto:o.item.proto,local:Number(o.local.value)})),
  });
  if(embedded)return box;
  box.append(actionButton("Save "+machine.name,async()=>{
    adminData.tunnels=await request("tunnel-config",{machine:machine.name,settings:box.collect()});
    delete box.dataset.dirty;
    renderTunnels(adminData.tunnels,true);
    status("Port tunnels of "+machine.name+" saved.");
  },"primary"));
  return box;
}
function renderTunnels(data,force){
  const open=data?.tunnels||[];
  $("#tunnelNone").hidden=open.length>0;
  $("#tunnelList").replaceChildren(...open.map(t=>{
    const row=el("div",undefined,"row");
    const used=t.connections?" · "+t.connections+" in use":"";
    row.append(el("span",t.source+":"+t.port+" → "+t.target+":"+t.local+" · "+t.proto.toUpperCase()+used+" · "+(t.lasting?"kept by "+t.by+"'s settings":"opened from "+t.by)));
    if(!t.lasting)row.append(actionButton("Close",async()=>{await request("tunnel-close",{id:t.id});adminData.tunnels.tunnels=adminData.tunnels.tunnels.filter(x=>x.id!==t.id);renderTunnels(adminData.tunnels);status("Tunnel closed.");}));
    return row;
  }));
  const host=$("#tunnelMachines");
  const machines=data?.machines||[];
  $("#tunnelMachinesNone").hidden=machines.length>0;
  // Keep a block someone is editing as it is; refresh the others.
  const kept=new Map([...host.children].filter(box=>box.dataset.dirty&&!force).map(box=>[box.dataset.machine,box]));
  host.replaceChildren(...machines.map(m=>kept.get(m.name)||tunnelMachine(m,data.catalog||[])));
}
function renderProxmox(pve,desktops){
  const form=$("#proxmoxForm");
  if(proxmoxChosen&&!pve.hosts.some(h=>h.name===proxmoxChosen))proxmoxChosen=null;
  if(proxmoxChosen===null&&pve.hosts.length===1)proxmoxChosen=pve.hosts[0].name;
  const host=pve.hosts.find(h=>h.name===proxmoxChosen);
  const pick=name=>{proxmoxChosen=name;form.dataset.loaded="";renderProxmox(adminData.proxmox,desktops);};
  $("#proxmoxHosts").replaceChildren(...pve.hosts.map(h=>{
    const button=actionButton(h.name+" · "+h.url.replace("https://",""),()=>pick(h.name));
    button.setAttribute("aria-pressed",h.name===proxmoxChosen);
    return button;
  }),actionButton(pve.hosts.length?"Add another host":"Add a Proxmox host",()=>pick("")));
  form.hidden=proxmoxChosen===null;
  $("#proxmoxAccess").hidden=!host;
  if(proxmoxChosen===null)return;
  // Load the form when another host is chosen, not on every refresh while typing.
  if(form.dataset.loaded!==String(proxmoxChosen)){
    form.reset();
    loadValues("#proxmoxForm",host?{...host,...host.limits,secret:""}:{guests:16,cores:8,memory:16384,disk:200,bridge:"vmbr0"});
    form.dataset.loaded=String(proxmoxChosen);
  }
  $("#proxmoxTitle").textContent=host?"Host "+host.name:"New Proxmox host";
  controls("#proxmoxForm","name").readOnly=!!host;
  controls("#proxmoxForm","secret").required=!host;
  $("#proxmoxDisconnect").hidden=!host;
  $("#proxmoxState").textContent=host?
    "Connected to "+host.url+(host.fingerprint?" · Certificate "+host.fingerprint.slice(0,23)+"…":" · Certificate trusted by this system"):
    "Not connected yet.";
  if(!host)return;
  $("#proxmoxAccessTitle").textContent="What each cloud desktop may do on "+host.name;
  const active=desktops.filter(d=>!d.deleted);
  $("#proxmoxGrants").replaceChildren(...(!active.length?[el("small","There are no cloud desktops yet.")]:active.map(d=>{
    const row=el("form",undefined,"grantRow"),held=host.grants[d.id]||[];
    row.append(el("strong",d.name));
    const boxes=el("div",undefined,"install-grid");
    for(const [key,text] of Object.entries(pve.permissions)){
      const box=el("label",undefined,"check"),input=el("input");
      input.type="checkbox";input.name=key;input.checked=held.includes(key);
      box.append(input,text);
      boxes.append(box);
    }
    const save=el("button","Save for "+d.name);
    row.append(boxes,save);
    row.onsubmit=async event=>{
      event.preventDefault();
      save.disabled=true;
      try{
        const permissions=Object.keys(pve.permissions).filter(key=>row.elements.namedItem(key).checked);
        adminData.proxmox=await request("proxmox",{op:"grant",host:host.name,desktop:d.id,permissions});
        renderProxmox(adminData.proxmox,desktops);
        status(permissions.length?d.name+" can now use "+host.name+" with "+permissions.length+(permissions.length===1?" permission.":" permissions."):d.name+" can no longer use "+host.name+".");
      }catch(error){failure(error);}finally{save.disabled=false;}
    };
    return row;
  })));
}
$("#proxmoxForm").onsubmit=async event=>{
  event.preventDefault();
  const {guests,cores,memory,disk,...values}=formValues($("#proxmoxForm"));
  const body={op:"configure",...values,limits:{guests,cores,memory,disk},fingerprint:""};
  const known=adminData.proxmox?.hosts.find(h=>h.name===values.name);
  try{
    const seen=await request("proxmox",{op:"probe",url:values.url});
    if(!seen.trusted){
      // A host with a certificate of its own making: the person compares it,
      // unless it is the one already confirmed for this host.
      if(seen.fingerprint!==known?.fingerprint&&!await ask("Trust this Proxmox certificate? SHA-256 fingerprint: "+seen.fingerprint+"\n\nCompare it with the one the Proxmox host shows under System → Certificates. Only this certificate will be accepted afterwards.","Trust certificate"))return;
      body.fingerprint=seen.fingerprint;
    }
    const reply=await request("proxmox",body);
    adminData.proxmox=reply;
    proxmoxChosen=values.name;
    $("#proxmoxForm").dataset.loaded="";
    renderProxmox(reply,adminData.desktops?.items||[]);
    status("Connected to Proxmox host "+values.name+(reply.version?" (version "+reply.version+")":"")+".");
  }catch(error){failure(error);}
};
$("#proxmoxDisconnect").onclick=async()=>{
  const name=proxmoxChosen;
  if(!name||!await ask("Disconnect "+name+"? Its stored API token and every desktop's permissions on it are removed. Virtual machines and containers stay as they are.","Disconnect"))return;
  try{
    adminData.proxmox=await request("proxmox",{op:"disconnect",name});
    proxmoxChosen=null;
    renderProxmox(adminData.proxmox,adminData.desktops?.items||[]);
    status("Proxmox host "+name+" disconnected.");
  }catch(error){failure(error);}
};
