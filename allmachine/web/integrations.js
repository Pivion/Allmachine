"use strict";
const integrationDialog=$("#integrationsDialog"), integrationForm=$("#integrationForm");
let installKind="client",editingDevice=null,installSerial=0;
function installField(key){return integrationForm.elements.namedItem(key);}
function clearInstaller(){
  installSerial++;
  $("#installCommand").textContent="";
  $("#installResult").hidden=true;
  $("#integrationNotice").hidden=true;
  $("#copyInstall").disabled=false;
}
function integrationControls(){
  clearInstaller();
  const cli=installKind==="cli", editing=!!editingDevice;
  const admin=current.me.role==="admin"&&!current.demo;
  const secure=location.protocol==="https:"&&!current.demo;
  const setup=admin&&secure&&$("#configureInstall").checked;
  $("#integrationsTitle").textContent=editing?"Configure "+editingDevice.name:"Integrations";
  for(const tab of integrationDialog.querySelectorAll("[data-kind]")){
    tab.setAttribute("aria-pressed",tab.dataset.kind===installKind);
    tab.disabled=editing;
  }
  $("#integrationDownload").hidden=editing||setup;
  $("#download").href=cli?"/api/cli":"/api/client";
  $("#download").textContent=cli?"Download CLI":"Download Linux client";
  $("#installSummary").textContent="Linux · Python 3.11+ · "+current.client_version;
  $("#personalize").hidden=!secure||!admin||editing;
  $("#deviceIdentity").hidden=editing;
  $("#permissionsInstall").hidden=editing;
  $("#installConsent").hidden=editing;
  $("#installSettings").hidden=!setup&&!editing;
  for(const key of ["id","name"]){
    installField(key).required=setup&&!editing;
    installField(key).disabled=!setup||editing;
  }
  if(cli)installField("desktop").checked=false;
  $("#guiOnly").hidden=cli;
  $("#startupLabel").textContent=cli?"Start with systemd user services":"Start at desktop login";
  $("#machineSettings").hidden=editing||!admin;
  $("#copyInstall").hidden=!secure;
  $("#copyInstall").textContent=editing?"Save configuration":"Copy install command";
  $("#installHelp").textContent=!secure?"Open the HTTPS dashboard to create a one-line installer.":editing?
    "The launcher applies changes on its next check. Disabling access can close an active session.":
    (cli?(setup?"Starts a systemd user service where available. ":"")+"Use allmachine config-menu over SSH to manage this server.":
    "Run the command in a terminal on the Linux desktop. Find Allmachine in the application menu.");
}
function integrationEditor(machine,device){
  editingDevice=machine||null;
  integrationForm.reset();
  installKind=device?.kind||"client";
  if(device)loadValues("#integrationForm",device.desired);
  integrationControls();
  integrationDialog.showModal();
}
$("#integrations").onclick=()=>integrationEditor();
$("#closeIntegration").onclick=()=>integrationDialog.close();
integrationDialog.onclose=clearInstaller;
$("#machineSettings").onclick=()=>{integrationDialog.close();if($(".shell").hidden)$("#back").click();$("#machines").scrollIntoView({block:"start"});};
for(const tab of integrationDialog.querySelectorAll("[data-kind]")){
  tab.onclick=()=>{installKind=tab.dataset.kind;integrationControls();};
}
$("#configureInstall").onchange=integrationControls;
integrationForm.oninput=clearInstaller;
installField("worker").onchange=()=>{if(!installField("worker").checked)installField("commands").checked=false;};
installField("commands").onchange=()=>{if(installField("commands").checked)installField("worker").checked=true;};
integrationForm.onsubmit=async event=>{
  event.preventDefault();
  const serial=++installSerial;
  const {id,name,remote_config,remote_updates,...services}=formValues(integrationForm);
  const note=$("#integrationNotice");
  note.hidden=true;
  $("#copyInstall").disabled=true;
  try{
    if(editingDevice){
      await request("device-config",{machine:editingDevice.id,op:"configure",settings:services});
      integrationDialog.close();
      await settings("Saved. Waiting for the launcher to apply changes.");
      return;
    }
    const setup=$("#configureInstall").checked?{id,name,settings:{...services,remote_config,remote_updates}}:undefined;
    const link=await request("install-link",{kind:installKind,setup});
    if(serial!==installSerial||!integrationDialog.open)return;
    const quote=s=>"'"+s.replaceAll("'","'\\''")+"'";
    const cmd="curl -fsS --proto '=https' -H "+quote("Authorization: Allmachine-Install "+link.token)+" "+quote(link.url)+" | sh";
    $("#installCommand").textContent=cmd;
    $("#installResult").hidden=false;
    try{await navigator.clipboard.writeText(cmd);note.textContent="Copied. Paste into the target machine’s terminal.";}
    catch{note.textContent="Select and copy the command below.";}
    if(serial===installSerial){note.hidden=false;$("#installCommand").scrollIntoView({block:"nearest"});}
  }catch(error){note.textContent=error.message;note.hidden=false;}
  finally{if(serial===installSerial)$("#copyInstall").disabled=false;}
};

function machineFolders(machine,data){
  const dialog=$("#machineFolders");
  dialog.dataset.machine=machine.id;
  const note=$("#folderNotice");
  const roots=data?.roots||{}, shares=data?.shares||{};
  const mount=$("#mountSource"), parent=$("#publishSource");
  const desktop=$("#allowDesktop");
  const recent=data && Date.now()/1000-data.seen<90;
  $("#folderMachine").textContent=machine.name+" · Folders";
  $("#folderUser").textContent=data?"Signed in as "+data.user+" · Last seen "+new Date(data.seen*1000).toLocaleTimeString():"Waiting for a connected launcher";
  note.textContent=!data?"Enable Remote configuration and sign in with folder access in the updated launcher. On a headless server, run allmachine login.":!recent?"Reconnect the launcher and refresh to add folders.": "Changes apply on the next launcher check. Refresh to see the latest status.";
  if(data?.requests.some(r=>r.status==="Install tools"))note.textContent="Install missing tools locally under Folders, or run allmachine tools --mount --publish on a headless client.";
  $("#closeFolders").onclick=()=>dialog.close();
  async function send(change){
    const machineId=machine.id;
    try{
      const changed=change?await request("device-folders",{machine:machineId,user:data.user,...change}):(await request("settings")).installations[machineId]?.folders;
      if(dialog.open && dialog.dataset.machine===machineId)machineFolders(machine,changed);
    }catch(error){note.textContent=error.message;}
  }
  $("#reloadFolders").onclick=()=>send();
  $("#folderRequests").replaceChildren(...(data?.requests||[]).map(r=>{
    const row=el("div",undefined,"member"), info=el("div",undefined,"entryInfo");
    const title=r.name+(r.path?"/"+r.path:"");
    const stop=r.op==="mount"?"Disconnect":"Stop sharing";
    info.append(el("strong",title),el("small",(r.op==="mount"?"Connection":r.desktop?"Share + desktop":"Share")+" · "+r.status));
    row.append(info,actionButton(stop,async()=>{
      if(await ask(stop+" "+title+"? Open files may disconnect. The files will stay in place.",stop))send({op:"remove",id:r.id});
    },"remove"));
    return row;
  }));
  function choices(select,items,form){
    select.replaceChildren(...Object.entries(items).map(([id,item])=>new Option(item.name,id)));
    $(form).hidden=!recent||!select.options.length;
  }
  choices(mount,shares,"#requestMount");
  choices(parent,roots,"#requestPublish");
  $("#publishPath").value="";
  parent.onchange=()=>{
    desktop.checked=false;
    desktop.disabled=!roots[parent.value]?.desktop;
    $("#allowDesktopRow").hidden=desktop.disabled;
  };
  parent.onchange();
  $("#requestMount").onsubmit=e=>{
    e.preventDefault();
    send({op:"mount",source:mount.value});
  };
  $("#requestPublish").onsubmit=async e=>{
    e.preventDefault();
    const path=$("#publishPath").value.trim();
    if(await ask("Share "+roots[parent.value].name+"/"+path+" from "+machine.name+"? Folder users can edit and delete files."+(desktop.checked?" Everyone on the shared desktop will also have edit access.":""),"Share folder"))
      send({op:"publish",source:parent.value,path,desktop:desktop.checked});
  };
  if(!dialog.open)dialog.showModal();
}
