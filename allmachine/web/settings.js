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
    const option=el("option",key==="nas"?"NAS share":"Local folder");
    option.value=key;
    kind.append(option);
  }
  kind.value=selected?.kind || roots[0];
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
    help.textContent=kind.value==="nas"?"Use the NFS or SMB share attached at /storage/nas. The server verifies the mount before opening it.":"Use the server folder attached at /storage/local. No project files will be copied.";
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
      const probe=await request("storage-check",{token:$("#token").value.trim(),storage:choice(container)});
      result.textContent="Connected · "+(probe.source || "Local folder")+" · "+probe.count+" project(s)";
    } catch(e){result.textContent=e.message;}
    finally {check.disabled=false;}
  };
  disk.append(typeLabel,pathLabel,help,check,result);
  if(roots.includes("nas")){
    const more=el("details");
    const summary=el("summary","Attach a new NFS share");
    const address=el("input"),exportPath=el("input");
    address.placeholder="NAS hostname or IPv4 address";
    exportPath.placeholder="/path/to/export";
    address.setAttribute("aria-label","NAS server");
    exportPath.setAttribute("aria-label","NFS export path");
    const download=el("button","Download NAS configuration");
    download.type="button";
    const hint=el("small","Save as compose.override.yaml beside compose.yaml, or merge the new volume into your existing override. Run docker compose up -d on the host. Reopen this page, use the latest setup token if prompted, then check the connection.");
    const feedback=el("small");
    download.onclick=()=>{
      const server=address.value.trim(),path=exportPath.value.trim();
      if(!/^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$/.test(server)||!/^\/[A-Za-z0-9_./-]+$/.test(path)||path.includes("..")){
        feedback.textContent="Enter a server name and absolute export path without spaces.";
        return;
      }
      const volume="nas_"+Array.from(crypto.getRandomValues(new Uint8Array(6)), b=>b.toString(16).padStart(2,"0")).join("");
      const override={services:{allmachine:{volumes:[volume+":/storage/nas"]}},volumes:{[volume]:{driver:"local",driver_opts:{type:"nfs",o:"addr="+server+",nfsvers=4,rw,hard",device:":"+path}}}};
      const link=el("a");
      link.download="compose.override.yaml";
      link.href=URL.createObjectURL(new Blob([JSON.stringify(override,null,2)],{type:"application/yaml"}));
      link.click();
      setTimeout(()=>URL.revokeObjectURL(link.href),1000);
      feedback.textContent="Apply the downloaded Compose file, then check the connection.";
    };
    more.append(summary,address,exportPath,download,hint,feedback);
    disk.append(more);
    const original=kind.onchange;
    kind.onchange=()=>{original();more.hidden=kind.value!=="nas";};
    more.hidden=kind.value!=="nas";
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
    renderStorage($("#firstStorage"),options.storage);
    if(setup) authView(true); else await refresh();
  } catch(e){failure(e);}
}
$("#login").onsubmit=async e=>{
  e.preventDefault();
  $("#start").disabled=true;
  const data={name:$("#name").value.trim(),password:$("#password").value};
  if(setup){
    data.token=$("#token").value.trim();
    if($("#firstStorage select")) data.storage=choice($("#firstStorage"));
  }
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
    $("#preferences").hidden=false;
    $(".shell").hidden=true;
    $("#account").textContent=current.me.name+" · "+current.me.role;
    $("#users").hidden=current.me.role!=="admin";
    $("#storagePane").hidden=!data.roots.length;
    renderStorage($("#changeStorage"),data.roots,data.selected);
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
        if(!confirm("Change access for "+u.name+" to "+select.value+" and sign them out?")){select.value=u.role;return;}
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
        if(!confirm("Remove "+u.name+" and end their sessions?"))return;
        try{
          await request("manage",{op:"delete",name:u.name});
          await settings("User removed.");
        }catch(e){failure(e);}
      };
      row.append(select,reset,remove);
      return row;
    }));
    status(message);
  }catch(e){failure(e);}
}
$("#settings").onclick=()=>settings();
$("#back").onclick=()=>{status("");$("#preferences").hidden=true;$(".shell").hidden=false;refresh();};
$("#applyStorage").onclick=async()=>{
  try{
    await request("storage",{storage:choice($("#changeStorage"))});
    previous=null;
    await settings("Storage updated.");
    await refresh();
  }catch(e){failure(e);}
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
