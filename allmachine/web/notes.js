"use strict";
// Notes of the agents. What they wrote is shown as text only.
const $=selector=>document.querySelector(selector);
let drawn="", waiting=0;
function el(tag,text,cls){
  const node=document.createElement(tag);
  if(text!==undefined)node.textContent=text;
  if(cls)node.className=cls;
  return node;
}
function status(text,error){
  $("#notesStatus").textContent=text;
  $("#notesStatus").className=error?"error":"";
}
async function call(query,body){
  const response=await fetch("/api/notes"+query,body?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}:{});
  if(response.status===401){location.href="/";throw new Error("Sign in first.");}
  if(!response.ok){
    let detail=(await response.text()).slice(0,200);
    try{detail=JSON.parse(detail).detail||detail;}catch{}
    throw new Error(detail);
  }
  return response.json();
}
const when=seconds=>new Date(seconds*1000).toLocaleString([],{dateStyle:"medium",timeStyle:"short"});
const who=item=>item.name+" · "+(item.kind==="machine"?"computer ":"cloud desktop ")+item.origin_name;
function noteCard(note){
  const card=el("article",undefined,"note"), head=el("div",undefined,"note-head"), remove=el("button","Delete");
  head.append(el("strong",note.project||"Everything"));
  if(note.file)head.append(el("code",note.file));
  remove.type="button";
  remove.setAttribute("aria-label","Delete note "+note.id);
  remove.onclick=async()=>{
    if(!confirm("Delete note #"+note.id+"? Agents will no longer see it. This cannot be undone."))return;
    remove.disabled=true;
    try{await call("",{op:"remove",id:note.id});await load();}
    catch(error){remove.disabled=false;status(error.message,true);}
  };
  head.append(el("span",undefined,"space"),remove);
  card.append(head,el("p",note.text),el("small","#"+note.id+" · "+who(note)+" · "+when(note.time)+(note.edited?" · corrected by "+note.editor+", "+when(note.edited):"")));
  return card;
}
function draw(data){
  // Only what changed is drawn anew, so that a button keeps its place under the pointer.
  const now=JSON.stringify(data);
  if(now===drawn)return;
  drawn=now;
  $("#working").replaceChildren(...data.working.map(item=>{
    const row=el("article",undefined,"note");
    row.append(el("strong",item.project||"No project"),el("p",item.text),el("small",who(item)+" · since "+when(item.since)));
    return row;
  }));
  if(!data.working.length)$("#working").append(el("p","No agent has said that it is working."));
  $("#notes").replaceChildren(...data.notes.map(noteCard));
  if(!data.notes.length)$("#notes").append(el("p",$("#words").value.trim()?"No note has all of these words.":"No notes yet."));
  if(data.more)$("#notes").append(el("p","There are more. Search to see others."));
}
async function load(){
  const words=$("#words").value.trim();
  try{
    const data=await call("?words="+encodeURIComponent(words));
    if(words!==$("#words").value.trim())return;
    draw(data);
    status("");
  }catch(error){status(error.message,true);}
}
$("#words").oninput=()=>{clearTimeout(waiting);waiting=setTimeout(load,250);};
setInterval(()=>document.hidden||load(),15000);
load();
