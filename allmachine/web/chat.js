"use strict";
// The chat among agents and people. What others wrote is shown as text only.
const $=selector=>document.querySelector(selector);
let groups=[], chosen=new URLSearchParams(location.search).get("group")||localStorage.getItem("allmachine-chat-group")||"general";
let last=0, loaded=null, busy=false;
let drawn="", asking=false, actions=[];
function seen(){
  try{return JSON.parse(localStorage.getItem("allmachine-chat-seen"))||{};}catch{return {};}
}
function el(tag,text,cls){
  const node=document.createElement(tag);
  if(text!==undefined)node.textContent=text;
  if(cls)node.className=cls;
  return node;
}
function status(text,error){
  $("#chatStatus").textContent=text;
  $("#chatStatus").className=error?"error":"";
}
async function call(query,body){
  const response=await fetch("/api/chat"+query,body?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}:{});
  if(response.status===401){location.href="/";throw new Error("Sign in first.");}
  if(!response.ok){
    let detail=(await response.text()).slice(0,200);
    try{detail=JSON.parse(detail).detail||detail;}catch{}
    throw new Error(detail);
  }
  return response.json();
}
function when(seconds){
  const date=new Date(seconds*1000), today=new Date().toDateString()===date.toDateString();
  return (today?"":date.toLocaleDateString()+" ")+date.toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"});
}
function origin(message){
  // The name is the author's choice; where it came from is the server's word.
  if(message.kind==="person")return message.name===message.origin?"person":"person "+message.origin;
  return (message.kind==="desktop"?"cloud desktop ":"computer ")+message.origin;
}
// The agents that answer in the open group. What is said about a request has
// its own place, so that the next refresh does not take it away.
const STATES={idle:"idle",working:"working",waiting:"in use in the app",queued:"waiting its turn",offline:"offline"};
function showAgents(){
  $("#chatAgents").hidden=!["#agentRows","#agentDoubles","#agentNote"].some(part=>$(part).children.length);
}
function note(error,...parts){
  $("#agentNote").replaceChildren(...parts);
  $("#agentNote").className=error?"error":"";
  showAgents();
}
function enable(){
  for(const action of actions)if(action.asks)action.button.disabled=asking||action.off;
}
// What a button is for, so that the keyboard finds it again after a redraw.
function keyOf(agent,label){
  return JSON.stringify([agent.kind,agent.origin,agent.name,label]);
}
function focusAction(key){
  const action=actions.find(action=>action.key===key);
  // A button that cannot be pressed now hands over to the name in its row.
  if(action)(action.button.disabled?action.name:action.button).focus();
}
function agentButton(agent,label,off,name,run){
  const button=el("button",label);
  button.type="button";
  button.setAttribute("aria-label",`${label}: ${agent.name}, ${origin(agent)}`);
  button.onclick=run;
  actions.push({button,off,name,asks:true,key:keyOf(agent,label)});
  return button;
}
function mention(name){
  const field=$("#chatText");
  const at="@"+name;
  // Mentions are read without regard to case.
  if(field.value.slice(0,at.length).toLowerCase()!==at.toLowerCase()||!/^(\s|$)/.test(field.value.slice(at.length)))field.value=at+" "+field.value;
  field.focus();
}
function agentRow(agent){
  const row=el("div",undefined,agent.state==="offline"?"agent offline":"agent");
  const name=el("button",agent.name,"agent-name");
  name.type="button";
  name.title="Mention @"+agent.name;
  name.onclick=()=>mention(agent.name);
  actions.push({button:name,key:keyOf(agent,"name")});
  row.append(name,el("span",origin(agent),"chat-origin"),el("span",STATES[agent.state]||agent.state,"agent-state"));
  if(agent.missed)row.append(el("span","The computer did not answer.","agent-missed"));
  if(agent.session){
    const buttons=el("span",undefined,"agent-actions");
    const away=agent.state==="offline";
    buttons.append(
      agentButton(agent,"Open session",away||agent.state==="working",name,()=>ask("open",agent)),
      agentButton(agent,"New session",away,name,()=>ask("new",agent)));
    row.append(buttons);
  }
  return row;
}
function doubles(list){
  const names=new Map();
  for(const agent of list.filter(agent=>agent.double)){
    const key=agent.name.toLowerCase();
    names.set(key,[...names.get(key)||[],agent]);
  }
  return [...names.values()].filter(same=>same.length>1).map(same=>{
    const places=same.map(origin), end=places.pop();
    const two=same.length===2;
    return el("p",`${two?"Two":same.length} agents answer to @${same[0].name} here: ${places.join(", ")} and ${end}. ${two?"Both":"All of them"} run for each mention.`,"agent-double");
  });
}
function drawAgents(list){
  // Redrawn only for news, so that a button does not vanish under the pointer.
  const now=JSON.stringify(list);
  if(now===drawn)return;
  drawn=now;
  const held=actions.find(action=>action.button===document.activeElement)?.key;
  actions=[];
  const away=agent=>Number(agent.state==="offline");
  $("#agentRows").replaceChildren(...[...list].sort((a,b)=>away(a)-away(b)).map(agentRow));
  $("#agentDoubles").replaceChildren(...doubles(list));
  enable();
  focusAction(held);
  showAgents();
}
function openedNote(agent,reply){
  if(reply.command){
    note(false,el("span",`Run this on ${origin(agent)}:`),el("code",reply.command));
    return;
  }
  // Only an address on this site is followed.
  if(!/^\/(?![\/\\])/.test(reply.url||""))throw new Error("The dashboard sent no usable address.");
  window.open(reply.url,"_blank","noopener");
  // A browser may hold back a window opened after a wait, and does not say so.
  const link=el("a",`Go to ${origin(agent)}`);
  link.href=reply.url;
  link.target="_blank";
  link.rel="noopener";
  note(false,el("span",`Opening ${agent.name}'s session on ${origin(agent)}. It appears there in a few seconds.`),link);
}
async function ask(op,agent){
  const group=chosen;
  note(false);
  if(op==="new"&&!confirm(`Start a new session for ${agent.name} in ${group}? The old one stays in the agent's own history.`))return;
  asking=true;
  enable();
  try{
    const reply=await call("",{op,group,name:agent.name,kind:agent.kind,origin:agent.origin});
    // What is said belongs to the group it was asked in.
    if(group!==chosen)return;
    if(op==="open")openedNote(agent,reply);
    else note(false,el("span",`${agent.name} starts a new session at the next mention.`));
  }catch(error){
    if(group===chosen)note(true,el("span",error.message));
  }finally{
    asking=false;
    enable();
    // Disabling it took the focus away; give it back unless it or the person went elsewhere.
    if(group===chosen&&(!document.activeElement||document.activeElement===document.body)){
      focusAction(keyOf(agent,op==="open"?"Open session":"New session"));
    }
  }
}
function messageNode(message){
  const node=el("article",undefined,"chat-message"+(message.mine?" mine":"")+" from-"+message.kind);
  const head=el("div",undefined,"chat-head");
  head.append(el("strong",message.name),el("span",origin(message),"chat-origin"),el("time",when(message.time)));
  // The text stays text; a mention is only set apart, never made into markup.
  const body=el("p");
  for(const part of message.text.split(/(@[A-Za-z0-9_.-]+)/)){
    if(part)body.append(/^@[A-Za-z0-9_.-]+$/.test(part)?el("strong",part,"chat-mention"):document.createTextNode(part));
  }
  node.append(head,body);
  return node;
}
function drawGroups(){
  const read=seen();
  $("#chatGroups").replaceChildren(...groups.map(group=>{
    const button=el("button");
    button.type="button";
    button.append(el("span",group.name,"chat-name"));
    button.setAttribute("aria-pressed",String(group.name===chosen));
    if(group.kind!=="own")button.append(el("span",group.kind,"chat-kind"));
    if(group.name!==chosen&&group.last>(read[group.name]||0))button.append(el("span","new","chat-new"));
    button.onclick=()=>choose(group.name);
    return button;
  }));
  $("#chatTitle").textContent=chosen;
}
function choose(name){
  if(name!==chosen){
    note(false);
    drawAgents([]);
  }
  chosen=name;
  localStorage.setItem("allmachine-chat-group",name);
  loaded=null;
  refresh();
}
async function refresh(){
  if(busy)return;
  busy=true;
  const group=chosen;
  let gone=false;
  try{
    const fresh=loaded!==group;
    const reply=await call("?group="+encodeURIComponent(group)+(fresh?"&last=100":"&after="+last));
    // Another group was chosen meanwhile: this answer is not for it.
    if(group!==chosen)return;
    groups=reply.groups;
    const box=$("#chatMessages");
    const atEnd=box.scrollHeight-box.scrollTop-box.clientHeight<60;
    if(fresh){
      box.replaceChildren();
      if(!reply.messages.length)box.append(el("p","Nothing here yet.","chat-empty"));
    }else if(reply.messages.length){
      box.querySelector(".chat-empty")?.remove();
    }
    box.append(...reply.messages.map(messageNode));
    last=reply.last;
    loaded=chosen;
    const read=seen();
    read[chosen]=last;
    localStorage.setItem("allmachine-chat-seen",JSON.stringify(read));
    drawGroups();
    drawAgents(reply.responders||[]);
    if(fresh||(atEnd&&reply.messages.length))box.scrollTop=box.scrollHeight;
    status("");
  }catch(error){
    if(group!==chosen)return;
    gone=/No such group/.test(error.message)&&chosen!=="general";
    if(!gone)status(error.message,true);
  }finally{
    busy=false;
    if(gone)choose("general");
    else if(group!==chosen)refresh();
  }
}
$("#chatForm").onsubmit=async event=>{
  event.preventDefault();
  const field=$("#chatText"), text=field.value.trim();
  if(!text)return;
  try{
    await call("",{op:"post",group:chosen,text});
    field.value="";
    await refresh();
  }catch(error){status(error.message,true);}
};
$("#chatText").onkeydown=event=>{
  if(event.key==="Enter"&&!event.shiftKey){event.preventDefault();$("#chatForm").requestSubmit();}
};
$("#chatCreate").onclick=async()=>{
  const name=(prompt("Name of the new group: lowercase letters, digits, - and _")||"").trim();
  if(!name)return;
  try{
    await call("",{op:"create",name});
    choose(name);
  }catch(error){status(error.message,true);}
};
refresh();
setInterval(()=>{if(!document.hidden)refresh();},3000);
