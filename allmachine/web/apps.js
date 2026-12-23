"use strict";

// Cloud apps on the home page. What an app says about itself (its name, its
// description, its functions) was written by an agent: text only, never markup.
const cloudAppDialog=$("#cloudAppDialog");
let cloudAppSave=null;
function cloudAppStatus(value){
  return ({new:["Waiting for you",""],healthy:["Running","success"],unhealthy:["Not answering","failed"],updating:["Updating",""]})[value]||[desktopStatus(value),""];
}
async function cloudAppRequest(body,message){
  const reply=await request("apps",body);
  previous=null;
  await refresh();
  if(message!==undefined)await settings(message);
  return reply;
}
// One dialog for three things: the switch, a choice of desktops and deletion.
function cloudAppAsk({title,note,confirm,enabled,desktops,label,chosen,name,save}){
  $("#cloudAppTitle").textContent=title;
  $("#cloudAppNote").textContent=note;
  $("#cloudAppConfirm").textContent=confirm;
  $("#cloudAppError").hidden=true;
  $("#cloudAppSwitch").hidden=enabled===undefined;
  $("#cloudAppEnabled").checked=!!enabled;
  $("#cloudAppNameRow").hidden=!name;
  $("#cloudAppNameLabel").textContent=name?"Type "+name+" to confirm":"";
  $("#cloudAppName").value="";
  const boxes=(desktops||[]).map(desktop=>{
    const label=el("label",undefined,"check"),box=el("input");
    box.type="checkbox";
    box.value=desktop.id;
    box.checked=chosen.includes(desktop.id);
    label.append(box,desktop.name);
    return {box,label};
  });
  $("#cloudAppDesktopsLabel").hidden=!boxes.length;
  $("#cloudAppDesktopsLabel").textContent=label||"";
  $("#cloudAppDesktops").replaceChildren(...boxes.map(item=>item.label));
  cloudAppSave=()=>save({enabled:$("#cloudAppEnabled").checked,desktops:boxes.filter(item=>item.box.checked).map(item=>item.box.value),name:$("#cloudAppName").value});
  cloudAppDialog.showModal();
}
$("#cloudAppCancel").onclick=()=>cloudAppDialog.close();
$("#cloudAppForm").onsubmit=async event=>{
  event.preventDefault();
  $("#cloudAppConfirm").disabled=true;
  try{await cloudAppSave();cloudAppDialog.close();}
  catch(error){$("#cloudAppError").textContent=error.message;$("#cloudAppError").hidden=false;}
  finally{$("#cloudAppConfirm").disabled=false;}
};
$("#cloudAppsSetup").onclick=()=>cloudAppAsk({
  title:"Cloud apps",
  note:"Agents in the desktops you tick can publish small web apps with allmachine app. Each app runs in a container of its own, without network access and without your files. A new app does not run until you start it here. Switching this off stops all of them.",
  confirm:"Save",label:"Desktops that may publish",enabled:adminData.apps.enabled,desktops:adminData.desktops.items,chosen:adminData.apps.publishers,
  save:({enabled,desktops})=>cloudAppRequest({op:"configure",enabled,publishers:desktops},"Cloud apps saved.")
});
function cloudAppCard(app,desktops){
  const idle=["exited","created","dead","missing"].includes(app.status);
  const busy=app.status==="updating";
  const act=(label,action,style)=>{const button=actionButton(label,action,style);button.disabled=busy;return button;};
  const start=()=>cloudAppRequest({op:"start",id:app.id});
  const menu=[];
  if(!idle&&app.status!=="new")menu.push(act("Stop",()=>cloudAppRequest({op:"stop",id:app.id})));
  menu.push(actionButton("Output",async()=>{
    const said=await request("apps",{op:"logs",id:app.id});
    await ask("What "+app.name+" printed"+(said.failed?". The last version that did not start comes first.":"."),"Done",null,[said.failed,said.text].filter(Boolean).join("\n\n")||"Nothing.");
  }));
  if(app.apis.length)menu.push(act("Who may use its functions",()=>cloudAppAsk({
    title:"Functions of "+app.name,
    note:"Agents in the desktops you tick can call: "+app.apis.map(item=>item.name).join(", ")+". Whatever this app was allowed to do, they can then have it do. The desktop that published it always can.",
    confirm:"Save",label:"Desktops that may call them",desktops:desktops.filter(desktop=>desktop.id!==app.publisher),chosen:app.callers,
    save:({desktops})=>cloudAppRequest({op:"callers",id:app.id,desktops})
  })));
  menu.push(act("Delete",()=>cloudAppAsk({
    title:"Delete "+app.name+"?",note:"This removes the app, all its versions and the data it has saved. It cannot be undone.",
    confirm:"Delete permanently",name:app.name,save:({name})=>cloudAppRequest({op:"delete",id:app.id,confirm:name})
  }),"remove"));
  const card=cardShell("app-symbol",app.name,cloudAppStatus(app.status),"cloudapp:"+app.id,menu);
  if(app.icon){
    const icon=el("img",undefined,"app-icon");
    icon.src=app.icon;
    icon.alt="";
    card.children[0].replaceChildren(icon,...[...card.children[0].children].slice(1));
  }
  if(app.description)card.append(line(app.description));
  card.append(line("Version "+app.version+(app.desktop?" · published by "+app.desktop:"")));
  if(app.apis.length)card.append(line("For agents: "+app.apis.map(item=>item.name).join(", ")));
  if(app.step)card.append(line(app.step));
  if(app.error)card.append(el("small",app.error,"app-error"));
  const actions=el("div",undefined,"controls");
  if(app.status==="new")actions.append(act("Look at it and start",async()=>{
    if(await ask(app.name+" was written by an agent in "+(app.desktop||"a cloud desktop")+", and nobody has checked its code. It runs in a container of its own, without network access and without your files. Later versions from that desktop install themselves. Start it?","Start"))await start();
  },"primary"));
  else if(idle)actions.append(act("Start",start,"primary"));
  if(actions.children.length)card.append(actions);
  for(const node of card.querySelectorAll("button"))node.dataset.key="cloudapp:"+app.id+":"+(node.getAttribute("aria-label")||node.textContent);
  return card;
}
function drawCloudApps(apps,model,desktops){
  $("#cloudAppsSetup").disabled=!model.supported&&!model.enabled;
  $("#cloudAppsHint").textContent=!model.supported?"The Allmachine manager on this host is older and cannot run apps. Update the server to use them.":
    !model.enabled?"Agents can build small web apps that run here, each in a container of its own. This is off until you set it up.":"";
  $("#cloudAppsHint").hidden=!$("#cloudAppsHint").textContent;
  sync($("#cloudApps"),model.enabled?apps:[],app=>app.id,app=>JSON.stringify([app,desktops.map(d=>[d.id,d.name])]),app=>cloudAppCard(app,desktops),
    model.enabled?model.publishers.length?"No apps yet. Ask an agent in a desktop that may publish to build one with allmachine app.":"No desktop may publish yet. Choose some under Set up.":"");
}
