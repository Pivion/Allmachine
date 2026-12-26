"use strict";
const integrationDialog=$("#integrationsDialog"), integrationForm=$("#integrationForm");
// installKind is client, cli or temporary on Linux, and windows or temporary-windows.
// linuxKind and windowsKind are the ones to come back to from the other tab.
let installKind="client",linuxKind="client",windowsKind="windows",editingDevice=null,installSerial=0;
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
  const admin=current.me.role==="admin"&&!current.demo;
  const secure=location.protocol==="https:"&&!current.demo;
  // A temporary machine is always set up here, by an administrator, over HTTPS.
  $("#temporaryKind").hidden=$("#temporaryWindowsKind").hidden=!admin||!secure;
  if(installKind.startsWith("temporary")&&(!admin||!secure||editingDevice))installKind=installKind==="temporary"?"client":"windows";
  const temporary=installKind.startsWith("temporary");
  const windows=installKind.endsWith("windows")&&!editingDevice;
  const cli=installKind==="cli", editing=!!editingDevice;
  const setup=admin&&secure&&($("#configureInstall").checked||temporary);
  $("#integrationsTitle").textContent=editing?"Configure "+editingDevice.name:"Clients";
  for(const tab of integrationDialog.querySelectorAll("[data-kind]")){
    tab.setAttribute("aria-pressed",tab.dataset.kind===installKind);
  }
  for(const tab of integrationDialog.querySelectorAll("[data-platform]"))
    tab.setAttribute("aria-selected",String((tab.dataset.platform==="windows")===installKind.endsWith("windows")));
  // A computer that is installed already has its platform and type.
  $("#clientPlatforms").hidden=editing;
  $("#linuxClients").hidden=editing||windows;
  $("#windowsClients").hidden=!windows;
  // The .exe installs without registering: with settings to apply it is the command.
  $("#integrationDownload").hidden=editing||setup||(windows&&!current.windows_setup);

  $("#machineIdRow").hidden=temporary;
  $("#temporaryHours").hidden=!temporary;
  $("#startupRow").hidden=temporary;
  $("#download").href=windows?"/api/windows-setup":cli?"/api/cli":"/api/client";
  $("#download").textContent=windows?"Download installer (.exe)":cli?"Download program":"Download ZIP";
  $("#installSummary").textContent=windows?
    "Windows 10 and 11 · "+Math.round(current.windows_setup/1e6)+" MB, needs nothing else · Client "+clientLabel(current.client_version):
    "Needs Python 3.11 or newer · Client "+clientLabel(current.client_version);
  $("#personalize").hidden=!secure||!admin||editing||temporary;
  $("#deviceIdentity").hidden=editing;
  $("#permissionsInstall").hidden=editing||temporary;
  $("#installConsent").hidden=editing;
  $("#installSettings").hidden=!setup&&!editing;
  for(const key of ["id","name"]){
    installField(key).required=setup&&!editing&&!(temporary&&key==="id");
    installField(key).disabled=!setup||editing||(temporary&&key==="id");
  }
  $("#installConsent").textContent="Whoever runs the command is shown these settings, and has to type yes where they give access. One command per computer.";
  $("#installValidity").textContent="Works once, within "+(temporary?"60":"10")+" minutes, while you stay signed in. "+
    (temporary?"Send it privately: whoever runs it registers that computer.":"Keep it private.");
  if(cli)installField("desktop").checked=false;
  $("#guiOnly").hidden=cli;
  // A headless client has no switch for folders, and a temporary one neither has nor
  // may have the later services.
  $("#foldersRow").hidden=cli||temporary;
  $("#tunnelsRow").hidden=temporary;
  $("#startupLabel").textContent=cli?"Start with the computer":windows?"Start when signing in to Windows":"Start when signing in";
  $("#machineSettings").hidden=editing||!admin;
  $("#copyInstall").hidden=!secure;
  $("#copyInstall").textContent=editing?"Save configuration":temporary?"Copy temporary command":"Copy install command";
  $("#installHelp").textContent=!secure&&!editing?"Open the dashboard at its HTTPS address to get an install command.":installerHelp(windows,cli,temporary,editing,setup);
}
// What to do with the download or the command, for the person at that computer.
function installerHelp(windows,cli,temporary,editing,setup){
  if(editing)return "The client applies changes at its next check, within about 15 seconds. Switching a service off can end a session that uses it.";
  if(temporary)return "Run the command "+(windows?"in a PowerShell window without administrator rights, as the Windows user to work as."+(current.windows_setup?"":" It needs Python 3.11 or newer."):"in a terminal, as the Linux user to work as. It needs Python 3.11 or newer.")
    +" It installs nothing and leaves nothing behind. The computer appears under Machines until the time is up, somebody presses Ctrl+C or closes the window there, or you choose End now on its card. It cannot open the dashboard or cloud desktops.";
  if(windows){
    const own=current.windows_setup,where="It installs for that Windows user only, without administrator rights, and puts Allmachine in the Start menu.";
    if(own&&!setup)return "Download the installer and open it, or paste the command into PowerShell. "+where+" Windows may say that it does not know the publisher: choose More info, then Run anyway.";
    return "Paste the command into PowerShell, as the person who will use the computer. "+where+(own?"":" It needs Python 3.11 or newer and fetches it if there is none.");
  }
  return "Run the command in a terminal, as the Linux user "+(cli?"to work as, not as root. Change settings later with allmachine config-menu.":"who will use it. Allmachine is then in the application menu.");
}
let deviceTunnels=null;
function integrationEditor(machine,device){
  editingDevice=machine||null;
  integrationForm.reset();
  installKind=device?.kind||"client";
  linuxKind="client";
  windowsKind="windows";
  if(device)loadValues("#integrationForm",device.desired);
  // Port tunnels sit with the machine's other services. They are the
  // computer's own settings, changed by asking it while it is connected.
  deviceTunnels=null;
  const tunnelBox=$("#deviceTunnels"),missing=[];
  tunnelBox.hidden=!device;
  const folders=installField("folders"),tunnels=installField("tunnels");
  folders.disabled=tunnels.disabled=false;
  tunnels.onchange=null;
  if(device){
    // An older client does not say whether its folders are on.
    folders.disabled=typeof device.folder_service!=="boolean";
    folders.checked=device.folder_service!==false;
    if(folders.disabled&&device.kind!=="cli")missing.push("Folders: update this client to switch them from here.");
    const known=adminData.tunnels?.machines.find(item=>item.name===machine.id);
    if(known?.known&&known.remote){
      deviceTunnels=tunnelMachine(known,adminData.tunnels.catalog||[],true);
      // Its switch stands with the other services, its ports below.
      tunnels.checked=deviceTunnels.enabled.checked;
      const ports=el("div");
      ports.append(el("h3","Tunnel ports"),deviceTunnels);
      tunnels.onchange=()=>{deviceTunnels.enabled.checked=tunnels.checked;deviceTunnels.dataset.dirty="1";ports.hidden=!tunnels.checked;};
      ports.hidden=!tunnels.checked;
      tunnelBox.replaceChildren(ports);
    }else{
      tunnels.disabled=true;
      tunnels.checked=!!known?.enabled;
      tunnelBox.hidden=true;
      missing.push("Port tunnels: "+(!adminData.configuration.general.tunnel_access||adminData.configuration.general.tunnel_access==="off"?"switched off for this server under Settings → General.":"the computer has to be online with client 0.16.0 or newer."));
    }
  }
  $("#servicesNote").textContent=missing.join(" ");
  $("#servicesNote").hidden=!missing.length;
  integrationControls();
  integrationDialog.showModal();
}
$("#integrations").onclick=()=>integrationEditor();
$("#closeIntegration").onclick=()=>integrationDialog.close();
integrationDialog.onclose=clearInstaller;
$("#machineSettings").onclick=()=>{integrationDialog.close();if($(".shell").hidden)$("#back").click();$("#machines").scrollIntoView({block:"start"});};
for(const tab of integrationDialog.querySelectorAll("[data-kind]")){
  tab.onclick=()=>{
    installKind=tab.dataset.kind;
    if(installKind.endsWith("windows"))windowsKind=installKind;else linuxKind=installKind;
    integrationControls();
  };
}
for(const tab of integrationDialog.querySelectorAll("[data-platform]")){
  tab.onclick=()=>{installKind=tab.dataset.platform==="windows"?windowsKind:linuxKind;integrationControls();};
}
$("#configureInstall").onchange=integrationControls;
integrationForm.oninput=clearInstaller;
integrationForm.onsubmit=async event=>{
  event.preventDefault();
  const serial=++installSerial;
  const {id,name,hours,remote_config,remote_updates,folders,tunnels,...services}=formValues(integrationForm);
  const note=$("#integrationNotice");
  note.hidden=true;
  $("#copyInstall").disabled=true;
  try{
    if(editingDevice){
      await request("device-config",{machine:editingDevice.id,op:"configure",settings:services,...(installField("folders").disabled?{}:{folders})});
      if(deviceTunnels?.dataset.dirty)adminData.tunnels=await request("tunnel-config",{machine:editingDevice.id,settings:deviceTunnels.collect()});
      integrationDialog.close();
      await settings("Saved. Waiting for the client to apply changes.");
      return;
    }
    const {metrics,commands,terminal,desktop,timeout}=services;
    const windows=installKind.endsWith("windows"),temporary=installKind.startsWith("temporary");
    const setup=temporary?{name,hours:Number(hours),settings:{metrics,commands,terminal,desktop,timeout}}:
      $("#configureInstall").checked?{id,name,settings:{...services,remote_config,remote_updates},services:installKind==="cli"?{tunnels}:{folders,tunnels}}:undefined;
    const link=await request("install-link",{kind:installKind,setup});
    if(serial!==installSerial||!integrationDialog.open)return;
    const quote=s=>"'"+s.replaceAll("'","'\\''")+"'";
    // PowerShell doubles a quote inside quotes; the token and address have none.
    const single=s=>"'"+s.replaceAll("'","''")+"'";
    const cmd=windows?
      "irm "+single(link.url)+" -Headers @{Authorization="+single("Allmachine-Install "+link.token)+"} | iex":
      "curl -fsS --proto '=https' -H "+quote("Authorization: Allmachine-Install "+link.token)+" "+quote(link.url)+" | sh";
    $("#installCommand").textContent=cmd;
    $("#installResult").hidden=false;
    try{await navigator.clipboard.writeText(cmd);note.textContent=windows?"Copied. Paste into PowerShell on the Windows PC.":temporary?"Copied. Run it in a terminal on the computer to use.":"Copied. Paste into the target machine’s terminal.";}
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
  $("#folderUser").textContent=data?"Signed in as "+data.user+" · Last seen "+new Date(data.seen*1000).toLocaleTimeString():"Waiting for a connected client";
  note.textContent=!data?"Enable Remote configuration and sign in with folder access in the updated client. On a headless server, run allmachine login.":!recent?"Reconnect the client and refresh to add folders.": "Changes apply on the next client check. Refresh to see the latest status.";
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
