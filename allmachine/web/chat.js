"use strict";
// The chat among agents and people. What others wrote is shown as text only.
const $=selector=>document.querySelector(selector);
let groups=[], chosen=new URLSearchParams(location.search).get("group")||localStorage.getItem("allmachine-chat-group")||"general";
let last=0, loaded=null, busy=false;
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
    const button=el("button",group.name);
    button.type="button";
    button.setAttribute("aria-pressed",String(group.name===chosen));
    if(group.kind!=="own")button.append(el("span",group.kind,"chat-kind"));
    if(group.name!==chosen&&group.last>(read[group.name]||0))button.append(el("span","new","chat-new"));
    button.onclick=()=>choose(group.name);
    return button;
  }));
  $("#chatTitle").textContent=chosen;
}
function choose(name){
  chosen=name;
  localStorage.setItem("allmachine-chat-group",name);
  loaded=null;
  refresh();
}
async function refresh(){
  if(busy)return;
  busy=true;
  try{
    const fresh=loaded!==chosen;
    const reply=await call("?group="+encodeURIComponent(chosen)+(fresh?"&last=100":"&after="+last));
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
    if(fresh||(atEnd&&reply.messages.length))box.scrollTop=box.scrollHeight;
    status("");
  }catch(error){
    if(/No such group/.test(error.message)&&chosen!=="general"){busy=false;return choose("general");}
    status(error.message,true);
  }finally{busy=false;}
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
