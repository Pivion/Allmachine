"use strict";

// Cloud apps on the home page. What an app says about itself (its name, its
// card, its functions) was written by an agent: text only, never markup.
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
// One thing an app asks for, by the name of the API and in Allmachine's words.
// The full meaning and the app's own reason are in the tooltip. Nothing is
// ticked that was not allowed before.
function cloudAppPermission(item){
  const node=el("div",undefined,"app-permission"),label=el("label",undefined,"check"),box=el("input"),name=el("span");
  box.type="checkbox";
  box.checked=item.allowed;
  name.append(el("code",item.use));
  if(item.high)name.append(" ",el("strong","High risk","app-risk"));
  if(item.new)name.append(" ",el("strong","New","app-new"));
  label.append(box,name);
  node.title=item.means+" The app says: “"+item.reason+"”"+(item.optional?" It can do without.":"");
  node.append(label,el("small",item.brief));
  if(item.problem)node.append(el("small",item.problem,"app-error"));
  return {key:item.key,node,box};
}
// Two logs of an app: what it had Allmachine do, and what it printed.
let cloudAppLogsShown=0;
async function cloudAppShowLogs(app,own){
  const mine=++cloudAppLogsShown,body=$("#cloudAppLogsBody");
  $("#cloudAppLogsApi").setAttribute("aria-selected",String(!own));
  $("#cloudAppLogsApp").setAttribute("aria-selected",String(own));
  body.setAttribute("aria-labelledby",own?"cloudAppLogsApp":"cloudAppLogsApi");
  body.replaceChildren(el("p","Loading…"));
  let rows;
  try{
    const said=await request("apps",{op:own?"logs":"history",id:app.id});
    rows=own?[said.failed&&"The last version that did not start:\n"+said.failed,said.text].filter(Boolean).map(text=>el("pre",text))
      :said.history.map(item=>{
        const row=el("div",undefined,"log-row");
        row.append(el("time",new Date(item.time*1000).toLocaleString()),el("span",item.action+(item.count>1?" ×"+item.count:"")+(item.status===200?"":" · failed")));
        return row;
      });
  }catch(error){rows=[el("p",error.message,"app-error")];}
  // Another tab or app may have been opened while this was on its way.
  if(mine!==cloudAppLogsShown)return;
  body.replaceChildren(...(rows.length?rows:[el("p",own?"Nothing printed yet.":"No API calls yet.")]));
  body.scrollTop=own?body.scrollHeight:0;
}
function cloudAppLogs(app){
  $("#cloudAppLogsTitle").textContent="Logs of "+app.name;
  $("#cloudAppLogsApi").onclick=()=>cloudAppShowLogs(app,false);
  $("#cloudAppLogsApp").onclick=()=>cloudAppShowLogs(app,true);
  $("#cloudAppLogs").showModal();
  return cloudAppShowLogs(app,false);
}
$("#cloudAppLogsClose").onclick=()=>$("#cloudAppLogs").close();
function cloudAppCallers(app,desktops){
  if(!app.apis.length)return "";
  const names=desktops.filter(desktop=>desktop.id===app.publisher||app.callers.includes(desktop.id)).map(desktop=>desktop.name);
  return names.length?" Agents in "+names.join(", ")+" can call its functions, and so have it use what you allow.":"";
}
function cloudAppAllow(app,desktops){
  cloudAppAsk({
    title:"Permissions of "+app.name,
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
    confirm:waiting?"Update":"Start",permissions:(waiting||app).permissions,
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
  menu.push(actionButton("Logs",()=>cloudAppLogs(app)));
  if(app.apis.length)menu.push(act("Access",()=>cloudAppAsk({
    title:"Access to "+app.name,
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
    if(app.trusted)menu.push(act("Auto update: on",()=>cloudAppRequest({op:"trust",id:app.id,trusted:false})));
    else if(app.permissions.some(item=>item.high&&item.allowed))menu.push(act("Auto update: off",async()=>{
      if(await ask("Turn on auto update for "+app.name+"? Code that an agent in "+(app.desktop||"its cloud desktop")+" writes then gets everything you allowed this app, without anyone looking at it first. A version that asks for more still waits.","Turn on"))
        await cloudAppRequest({op:"trust",id:app.id,trusted:true});
    }));
  }
  if(app.waiting)menu.push(act("Discard",()=>cloudAppRequest({op:"discard",id:app.id,version:app.waiting.version})));
  menu.push(act("Delete",()=>cloudAppAsk({
    title:"Delete "+app.name+"?",note:"This removes the app, all its versions and the data it has saved. It cannot be undone.",
    confirm:"Delete",name:app.name,save:({name})=>cloudAppRequest({op:"delete",id:app.id,confirm:name})
  }),"remove"));
  const card=cardShell("app-symbol",app.name,cloudAppStatus(app.status),"cloudapp:"+app.id,menu);
  if(app.icon){
    const icon=el("img",undefined,"app-icon");
    icon.src=app.icon;
    icon.alt="";
    card.children[0].replaceChildren(icon,...[...card.children[0].children].slice(1));
  }
  const own=cloudAppOwn(app);
  if(own)card.append(own);
  const allowed=app.permissions.filter(item=>item.allowed).length;
  if(app.waiting)card.append(el("small","Update waiting","app-wants"));
  else if(app.wants&&app.status!=="new")card.append(el("small","Wants permission","app-wants"));
  else if(allowed)card.append(line(allowed===1?"1 permission":allowed+" permissions"));
  if(app.trusted)card.append(line("Auto update"));
  if(app.step)card.append(line(app.step));
  if(app.error)card.append(el("small",app.error,"app-error"));
  const actions=el("div",undefined,"controls");
  if(app.status==="new")actions.append(act("Review",async()=>{
    if(app.permissions.length)return cloudAppReview(app,desktops);
    if(await ask(app.name+" was written by an agent in "+(app.desktop||"a cloud desktop")+", and nobody has checked its code. It runs in a container of its own, without network access and without your files. Updates install by themselves, unless they ask for more. Start it?","Start"))await start();
  },"primary"));
  else if(idle)actions.append(act("Start",start,"primary"));
  else if(app.url)actions.append(link("Open ↗",app.url,"primary"));
  else if(!busy)actions.append(unavailable("Open","Apps need an address of their own. Set APP_URL on the Allmachine container."));
  if(app.waiting)actions.append(act("Review",()=>cloudAppReview(app,desktops)));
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
