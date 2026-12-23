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
// One field of an app's settings. A stored secret is never sent here, so an
// empty field leaves it and a box beside it forgets it (null).
function cloudAppField(field){
  const input=el(field.type==="choice"?"select":"input");
  const label=el("label",undefined,field.type==="switch"?"check":"");
  const node=el("div");
  let read=()=>input.value;
  if(field.type==="switch"){
    input.type="checkbox";input.checked=field.value;read=()=>input.checked;
    label.append(input,field.label);
  }else{
    if(field.type==="choice")for(const option of field.options)input.add(new Option(option,option));
    else input.type={number:"number",secret:"password"}[field.type]||"text";
    if(field.type==="number"){input.step="any";input.required=true;read=()=>Number(input.value);}
    input.value=field.value;
    label.append(field.label,input);
  }
  node.append(label);
  if(field.type==="secret"){
    input.autocomplete="new-password";
    if(field.stored){
      input.placeholder="Stored. Leave empty to keep it";
      const forget=el("label",undefined,"check"),box=el("input");
      box.type="checkbox";
      forget.append(box,"Forget the stored one");
      node.append(forget);
      read=()=>box.checked?null:input.value;
    }
  }
  if(field.description)node.append(el("small",field.description));
  return {key:field.key,node,read};
}
// One thing an app asks for. What it means is Allmachine's text, the reason is
// the app's and is marked as such. Nothing is ticked that was not allowed before.
function cloudAppPermission(item){
  const node=el("div",undefined,"app-permission"),label=el("label",undefined,"check"),box=el("input"),means=el("span",item.means);
  box.type="checkbox";
  box.checked=item.allowed;
  if(item.high)means.append(" ",el("strong","High risk","app-risk"));
  if(item.new)means.append(" ",el("strong","New","app-new"));
  label.append(box,means);
  node.append(label,el("small","The app says: “"+item.reason+"”"+(item.optional?" It can do without.":"")));
  if(item.problem)node.append(el("small",item.problem,"app-error"));
  return {key:item.key,node,box};
}
function cloudAppCallers(app,desktops){
  if(!app.apis.length)return "";
  const names=desktops.filter(desktop=>desktop.id===app.publisher||app.callers.includes(desktop.id)).map(desktop=>desktop.name);
  return names.length?" Agents in "+names.join(", ")+" can call its functions, and so have it use what you allow.":"";
}
function cloudAppAllow(app,desktops){
  cloudAppAsk({
    title:"What "+app.name+" may use",
    note:"It can use only what you tick, and you can take it back here at any time."+cloudAppCallers(app,desktops),
    confirm:"Save",permissions:app.permissions,
    save:({allowed})=>cloudAppRequest({op:"permissions",id:app.id,version:app.version,allowed})
  });
}
function cloudAppReview(app,desktops){
  const waiting=app.waiting;
  cloudAppAsk({
    title:waiting?"Version "+waiting.version+" of "+app.name:"Start "+app.name,
    note:(waiting?"An agent in "+(app.desktop||"a cloud desktop")+" published this version, and nobody has checked its code. Version "+app.version+" stays until you decide."
      :app.name+" was written by an agent in "+(app.desktop||"a cloud desktop")+", and nobody has checked its code. It runs in a container of its own and can use only what you tick.")
      +" Later versions wait for you if they ask for more, or if you allow something marked high risk."+cloudAppCallers(app,desktops),
    confirm:waiting?"Use version "+waiting.version:"Start",permissions:(waiting||app).permissions,
    save:({allowed})=>cloudAppRequest({op:"approve",id:app.id,version:(waiting||app).version,allowed})
  });
}
function cloudAppAge(seconds){
  return seconds<60?"just now":seconds<3600?Math.floor(seconds/60)+" min ago":seconds<86400?Math.floor(seconds/3600)+" h ago":Math.floor(seconds/86400)+" d ago";
}
// The part of a card that is the app's own. It is set apart, so that nothing
// in it can pass for a button or a notice of Allmachine.
function cloudAppOwn(app){
  const box=el("div",undefined,"app-own");
  const card=app.card;
  if(card?.info.length){
    const list=el("dl");
    for(const row of card.info)list.append(el("dt",row.label),el("dd",row.value));
    box.append(list);
  }
  if(card?.status)box.append(el("span",card.status));
  if(typeof card?.progress==="number"){
    const bar=el("progress");
    bar.max=100;bar.value=card.progress;
    bar.setAttribute("aria-label","Progress of "+app.name);
    box.append(bar);
  }
  if(box.children.length)box.append(el("small",cloudAppAge(card.age)));
  if(app.status==="healthy"&&app.actions.length){
    const row=el("div",undefined,"app-actions");
    for(const action of app.actions)row.append(actionButton(action.label,async()=>{
      if(action.confirm&&!await ask(app.name+" asks: "+action.confirm,action.label))return;
      await cloudAppRequest({op:"action",id:app.id,action:action.id});
    }));
    box.append(row);
  }
  if(app.said)box.append(el("small",app.said.label+": "+(app.said.text||"done")));
  return box.children.length?box:null;
}
// One dialog for the switch, a choice of desktops, an app's settings and deletion.
function cloudAppAsk({title,note,confirm,enabled,desktops,label,chosen,name,fields,permissions,save}){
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
  const inputs=(fields||[]).map(cloudAppField);
  const wanted=(permissions||[]).map(cloudAppPermission);
  $("#cloudAppFields").hidden=!inputs.length&&!wanted.length;
  $("#cloudAppFields").replaceChildren(...[...inputs,...wanted].map(item=>item.node));
  cloudAppSave=()=>save({allowed:wanted.filter(item=>item.box.checked).map(item=>item.key),values:Object.fromEntries(inputs.map(item=>[item.key,item.read()])),enabled:$("#cloudAppEnabled").checked,desktops:boxes.filter(item=>item.box.checked).map(item=>item.box.value),name:$("#cloudAppName").value});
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
  if(app.settings.length)menu.push(act("Settings",()=>cloudAppAsk({
    title:"Settings of "+app.name,
    note:"The app asks for these. It gets what you type here, secrets included.",
    confirm:"Save",fields:app.settings,save:({values})=>cloudAppRequest({op:"settings",id:app.id,values})
  })));
  if(app.permissions.length&&app.status!=="new"){
    menu.push(actionButton("Permissions",()=>cloudAppAllow(app,desktops)));
    menu.push(actionButton("What it has done",async()=>{
      const {history}=await request("apps",{op:"history",id:app.id});
      await ask("What "+app.name+" has done with its permissions.","Done",null,history.map(item=>
        new Date(item.time*1000).toLocaleString()+"  "+item.action+(item.count>1?" ×"+item.count:"")+(item.status===200?"":" (not done)")).join("\n")||"Nothing that is recorded. Reading is not.");
    }));
    if(app.trusted)menu.push(act("Hold back new versions",()=>cloudAppRequest({op:"trust",id:app.id,trusted:false})));
    else if(app.permissions.some(item=>item.high&&item.allowed))menu.push(act("Let new versions install themselves",async()=>{
      if(await ask("Let new versions of "+app.name+" install themselves? Code that an agent in "+(app.desktop||"its cloud desktop")+" writes then gets everything you allowed this app, without anyone looking at it first. A version that asks for more still waits.","Let them"))
        await cloudAppRequest({op:"trust",id:app.id,trusted:true});
    }));
  }
  if(app.waiting)menu.push(act("Discard version "+app.waiting.version,()=>cloudAppRequest({op:"discard",id:app.id,version:app.waiting.version})));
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
  const own=cloudAppOwn(app);
  if(own)card.append(own);
  const allowed=app.permissions.filter(item=>item.allowed).length;
  if(app.waiting)card.append(el("small","Version "+app.waiting.version+" waits for you to look at it.","app-wants"));
  else if(app.wants&&app.status!=="new")card.append(el("small","Wants permission. See Permissions.","app-wants"));
  else if(allowed)card.append(line(allowed===1?"1 permission":allowed+" permissions"));
  if(app.trusted)card.append(line("New versions install themselves"));
  if(app.step)card.append(line(app.step));
  if(app.error)card.append(el("small",app.error,"app-error"));
  const actions=el("div",undefined,"controls");
  if(app.status==="new")actions.append(act("Look at it and start",async()=>{
    if(app.permissions.length)return cloudAppReview(app,desktops);
    if(await ask(app.name+" was written by an agent in "+(app.desktop||"a cloud desktop")+", and nobody has checked its code. It runs in a container of its own, without network access and without your files. Later versions install themselves, unless they ask for more. Start it?","Start"))await start();
  },"primary"));
  else if(idle)actions.append(act("Start",start,"primary"));
  else if(app.url)actions.append(link("Open ↗",app.url,"primary"));
  else if(!busy)actions.append(unavailable("Open","Apps need an address of their own. Set APP_URL on the Allmachine container."));
  if(app.waiting)actions.append(act("Look at version "+app.waiting.version,()=>cloudAppReview(app,desktops)));
  else if(app.wants&&app.status!=="new")actions.append(actionButton("Permissions",()=>cloudAppAllow(app,desktops)));
  if(actions.children.length)card.append(actions);
  for(const node of card.querySelectorAll("a,button"))node.dataset.key="cloudapp:"+app.id+":"+(node.getAttribute("aria-label")||node.textContent);
  return card;
}
function drawCloudApps(apps,model,desktops){
  $("#cloudAppsSetup").disabled=!model.supported&&!model.enabled;
  $("#cloudAppsHint").textContent=!model.supported?"The Allmachine manager on this host is older and cannot run apps. Update the server to use them.":
    !model.enabled?"Agents can build small web apps that run here, each in a container of its own. This is off until you set it up.":
    !model.address?"Apps cannot be opened in the browser yet: set APP_URL on the Allmachine container, such as https://allmachine-app-*.example.com. Agents can already use their functions.":"";
  $("#cloudAppsHint").hidden=!$("#cloudAppsHint").textContent;
  sync($("#cloudApps"),model.enabled?apps:[],app=>app.id,app=>JSON.stringify([app,desktops.map(d=>[d.id,d.name])]),app=>cloudAppCard(app,desktops),
    model.enabled?model.publishers.length?"No apps yet. Ask an agent in a desktop that may publish to build one with allmachine app.":"No desktop may publish yet. Choose some under Set up.":"");
}
