"use strict";
let setup=false;
function status(text){
  $("#notice").hidden=!text;
  $("#notice").textContent=text;
  showError("");
}
function failure(e){
  $("#notice").hidden=true;
  showError(e.message);
}
function choice(container) {
  return {kind:container.querySelector("select").value,folder:container.querySelector("input").value.trim()};
}
function renderStorage(container,roots,selected) {
  container.replaceChildren();
  if(!roots.length) return;
  const disk=el("div",undefined,"disk");
  const kind=el("select");
  const folder=el("input");
  for(const key of roots){
    const [type,id]=key.split("/");
    const option=el("option",(type==="local"?"Server folder":"Mapped folder"+(type==="mapped"?"":" · /storage/"+type))+(id?" · "+id:""));
    option.value=key;
    kind.append(option);
  }
  kind.value=roots.includes(selected?.kind)?selected.kind:roots[0];
  folder.placeholder="Use the entire folder";
  folder.value=selected?.folder || "";
  const typeLabel=el("label","Storage location");
  typeLabel.append(kind);
  const pathLabel=el("label","Subfolder (optional)");
  pathLabel.append(folder);
  const help=el("small");
  const check=el("button","Check connection");
  check.type="button";
  const result=el("span");
  result.setAttribute("role","status");
  function describe(){
    help.textContent=kind.value==="local"?"Use a folder kept with the server's own data. No project files will be copied.":"Use a folder the host maps into the server. Allmachine marks the folder you choose and stops using it if that mark disappears, for example when a network share is not mounted.";
    result.textContent="";
    if(kind.value===selected?.kind && folder.value===selected.folder)result.textContent=selected.source || "Local storage";
  }
  kind.onchange=()=>{folder.value="";describe();};
  folder.oninput=describe;
  describe();
  check.onclick=async()=>{
    check.disabled=true;
    result.textContent="Checking…";
    try {
      const probe=await request("storage-check",{storage:choice(container)});
      result.textContent="Connected · "+(probe.source || "Local folder")+" · "+probe.count+(probe.count===1?" project":" projects");
    } catch(e){result.textContent=e.message;}
    finally {check.disabled=false;}
  };
  const browse=actionButton("Browse folders",()=>browseFolders(kind.value,folder));
  const tools=el("div",undefined,"controls wide");
  tools.append(browse,check);
  disk.append(typeLabel,pathLabel,help,tools,result);
  if(roots.includes("nas")){
    const more=el("details");
    const summary=el("summary","Attach a new NFS share");
    const address=el("input"),exportPath=el("input"),mountId=el("input");
    mountId.placeholder="Location ID, e.g. games";
    mountId.setAttribute("aria-label","NFS location ID");
    address.placeholder="NAS hostname or IPv4 address";
    exportPath.placeholder="/path/to/export";
    address.setAttribute("aria-label","NAS server");
    exportPath.setAttribute("aria-label","NFS export path");
    const download=el("button","Download NAS configuration");
    download.type="button";
    const hint=el("small","Save as compose.override.yaml beside compose.yaml, or merge the new volume into your existing override. Run docker compose up -d on the host. Reopen Storage and choose the new location ID.");
    const feedback=el("small");
    download.onclick=()=>{
      const server=address.value.trim(),path=exportPath.value.trim();
      if(!/^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$/.test(server)||!/^\/[A-Za-z0-9_./-]+$/.test(path)||path.includes("..")){
        feedback.textContent="Enter a server name and absolute export path without spaces.";
        return;
      }
      const id=mountId.value.trim();
      if(!/^[a-zA-Z0-9_]+$/.test(id)){feedback.textContent="Use a location ID with letters, digits or underscores.";return;}
      const volume="nas_"+id;
      const override={services:{allmachine:{volumes:[volume+":/storage/extra/nas/"+id]}},volumes:{[volume]:{driver:"local",driver_opts:{type:"nfs",o:"addr="+server+",nfsvers=4,rw,hard",device:":"+path}}}};
      downloadMapping(override);
      feedback.textContent="Apply the downloaded Compose file, then check the connection.";
    };
    more.append(summary,mountId,address,exportPath,download,hint,feedback);
    disk.append(more);
    const original=kind.onchange;
    kind.onchange=()=>{original();more.hidden=!kind.value.startsWith("nas");};
    more.hidden=!kind.value.startsWith("nas");
  }
  container.append(disk);
}
async function initialize(){
  try{
    const options=await request("bootstrap");
    setup=options.setup;
    $("#initial").hidden=$("#length").hidden=!setup;
    $("#token").required=setup;
    $("#welcome").textContent=setup?"Set up Allmachine":"Sign in";
    $("#start").textContent=setup?"Create administrator":"Sign in";
    $("#password").minLength=setup?12:1;
    $("#password").autocomplete=setup?"new-password":"current-password";

    if(setup) authView(true); else await refresh();
  } catch(e){failure(e);}
}
$("#login").onsubmit=async e=>{
  e.preventDefault();
  $("#start").disabled=true;
  const data={name:$("#name").value.trim(),password:$("#password").value};
  if(setup) data.token=$("#token").value.trim();
  try{
    await request(setup?"setup":"login",data);
    $("#login").reset();
    showError("");
    await initialize();
  }catch(error){failure(error);}
  finally{$("#start").disabled=false;}
};
async function settings(message=""){
  try{
    const data=await request("settings");
    $("#account").textContent=current.me.name+" · "+current.me.role;
    renderAdmin(data);
    adminLoaded=true;
    const sessions=data.saved_logins||[];
    $("#savedSessions").replaceChildren(...(sessions.length?sessions.map(item=>{
      const row=el("div",undefined,"member");
      const details=el("div",undefined,"entryInfo");
      details.append(el("strong",item.name+" · "+item.device+" · "+clientType(item.kind,current.machines.find(m=>m.id===item.device||m.name===item.device))),
        el("small",item.origin+" · Last used "+new Date(item.last_used*1000).toLocaleString()),
        el("small","Expires "+new Date(item.expires*1000).toLocaleString()));
      row.append(details,actionButton("Revoke",async()=>{
        if(!await ask("Sign "+item.name+" out on "+item.device+"? Connected folders will disconnect.","Revoke"))return;
        await request("revoke-launcher",{id:item.id});
        await settings("Saved sign-in revoked.");
      },"remove"));
      return row;
    }):[el("small",location.protocol==="https:"?"No saved client sign-ins.":"Open the HTTPS dashboard to manage client sign-ins.")]));
    $("#members").replaceChildren(...data.users.map(u=>{
      const row=el("div",undefined,"member");
      row.append(el("strong",u.name));
      if(u.name===current.me.name) {
        row.append(el("small","Admin · You"));
        return row;
      }
      const select=el("select");
      select.setAttribute("aria-label","Access for "+u.name);
      for(const role of ["viewer","operator","admin"]){
        const option=el("option",role[0].toUpperCase()+role.slice(1));
        option.value=role;
        select.append(option);
      }
      select.value=u.role;
      select.onchange=async()=>{
        if(!await ask("Change access for "+u.name+" to "+select.value+" and sign them out?","Change access")){select.value=u.role;return;}
        try{
          await request("manage",{op:"role",name:u.name,role:select.value});
          await settings("Permissions updated.");
        }catch(e){select.value=u.role;failure(e);}
      };
      const reset=el("button","Reset password");
      reset.onclick=()=>{
        $("#resetName").textContent=u.name;
        $("#resetForm").reset();
        $("#resetDialog").showModal();
      };
      const remove=el("button","Remove","remove");
      remove.onclick=async()=>{
        if(!await ask("Remove "+u.name+" and end their sessions?","Remove"))return;
        try{
          await request("manage",{op:"delete",name:u.name});
          await settings("User removed.");
        }catch(e){failure(e);}
      };
      row.append(select,reset,remove);
      return row;
    }));
    status(message);
    // Management controls also live on the home page cards.
    if(!$(".shell").hidden&&current){previous=null;draw();}
  }catch(e){failure(e);}
}
// Open the Settings view. settings() alone only reloads its data, so the
// management controls on the home page can refresh without leaving it.
function openSettings(id=""){
  panel=id;
  $("#preferences").hidden=false;
  $(".shell").hidden=true;
  return settings();
}
$("#settings").onclick=()=>openSettings();
$("#back").onclick=()=>{
  status("");
  $("#preferences").hidden=true;
  $(".shell").hidden=false;
  refresh();
  // Settings may have changed what the home cards offer: load it again.
  if(adminLoaded)settings("").catch(()=>{});
};
$("#cancelReset").onclick=()=>$("#resetDialog").close();
function submit(selector,action,payload,success){
  const form=$(selector);
  form.onsubmit=async e=>{
    e.preventDefault();
    const button=form.querySelector("button:not([type=button])");
    button.disabled=true;
    try{
      await request(action,{...Object.fromEntries(new FormData(form)),...payload()});
      form.reset();
      await settings(success);
    }catch(error){failure(error);}
    finally{
      if($("#resetDialog").open)$("#resetDialog").close();
      button.disabled=false;
    }
  };
}
submit("#addUser","manage",()=>({op:"create"}),"User created.");
submit("#passwordForm","password",()=>({}),"Password updated. Your other sessions have ended.");
submit("#resetForm","manage",()=>({op:"reset",name:$("#resetName").textContent}),"Password reset.");
initialize();
