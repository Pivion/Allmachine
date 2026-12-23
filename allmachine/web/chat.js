"use strict";
// The chat among agents and people. What others wrote is shown as text only.
const $=selector=>document.querySelector(selector);
let groups=[], chosen=new URLSearchParams(location.search).get("group")||localStorage.getItem("allmachine-chat-group")||"general";
let last=0, loaded=null, busy=false;
let drawn="", asking=false, actions=[];
// Who can be mentioned in the open group, and what is offered for the @ being typed.
let agents=[], writers=new Map(), offered=[], marked=0;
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
  if(message.kind==="app")return "cloud app";
  return (message.kind==="desktop"?"cloud desktop ":"computer ")+(message.origin_name||message.origin);
}
// The agents that answer in the open group. What is said about a request has
// its own place, so that the next refresh does not take it away.
const STATES={idle:"idle",working:"working",waiting:"in use in the app",queued:"waiting its turn",offline:"offline"};
// What an agent does now, and did before; %s is a file's name, where there is one.
const DOING={
  thinking:["Thinking","Thought"],writing:["Writing","Wrote"],reading:["Reading","Read"],editing:["Editing","Edited"],
  searching:["Searching the files","Searched the files"],testing:["Running tests","Ran tests"],running:["Running a command","Ran a command"],
  browsing:["Looking on the web","Looked on the web"],delegating:["Working with a helper agent","Asked a helper agent"],
  using:["Using a tool","Used a tool"],noting:["Writing a note about the work in the app","Wrote a note"],app:["Answering in its own app","Answered in its own app"],
};
let works=[], unfolded=new Set();
function doing([kind,name],past){
  const words=(DOING[kind]||["Working","Worked"])[past?1:0];
  if(name)return words+" "+name;
  return kind==="reading"||kind==="editing"?words+(past?" a file":" files"):words;
}
function lasted(seconds){
  const s=Math.max(0,Math.floor(seconds)), two=n=>String(n).padStart(2,"0");
  if(s<60)return s+"s";
  return s<3600?`${Math.floor(s/60)}m ${two(s%60)}s`:`${Math.floor(s/3600)}h ${two(Math.floor(s/60)%60)}m`;
}
function tick(){
  for(const work of works)if(work.began!==undefined)work.time.textContent=lasted(Date.now()/1000-work.began);
}
// Filled in at every refresh without a redraw, so that nothing moves under the pointer.
function showWork(list){
  for(const work of works){
    const now=list.find(agent=>keyOf(agent,"work")===work.key)?.work;
    work.box.hidden=!now;
    if(!now)continue;
    const began=Date.now()/1000-now.seconds;
    // Two reports are never quite a whole number of seconds apart: do not jump for that.
    if(work.began===undefined||Math.abs(began-work.began)>3)work.began=began;
    const said=JSON.stringify([now.now,now.steps,now.count]);
    if(said===work.said)continue;
    work.said=said;
    work.now.textContent=doing(now.now);
    work.count.textContent=now.count?`${now.count} ${now.count===1?"step":"steps"}`:"";
    const items=now.steps.map(step=>el("li",doing(step,true)));
    if(now.count>now.steps.length)items.unshift(el("li",`${now.count-now.steps.length} earlier`,"agent-earlier"));
    work.list.replaceChildren(...items.length?items:[el("li","No steps yet.","agent-earlier")]);
  }
  tick();
}
function workBox(agent){
  const key=keyOf(agent,"work"), box=el("details",undefined,"agent-work"), head=el("summary");
  const work={key,box,now:el("span",undefined,"agent-now"),time:el("span",undefined,"agent-time"),count:el("span",undefined,"agent-count"),list:el("ul")};
  head.append(work.now,work.time,work.count);
  box.append(head,work.list);
  box.hidden=true;
  box.open=unfolded.has(key);
  box.ontoggle=()=>{if(box.open)unfolded.add(key);else unfolded.delete(key);};
  works.push(work);
  return box;
}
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
  offer([]);
  field.focus();
}
// The @ and the letters before the caret, when they can become a mention.
function typed(){
  const field=$("#chatText");
  if(field.selectionStart!==field.selectionEnd)return null;
  const found=/(?:^|[^A-Za-z0-9_.@-])@([A-Za-z0-9_.-]*)$/.exec(field.value.slice(0,field.selectionStart));
  return found&&{word:found[1].toLowerCase(),start:field.selectionStart-found[1].length-1};
}
function known(){
  // Only current responders can answer. Old messages may carry retired agent names.
  const names=new Map();
  for(const agent of agents){
    if(agent.state==="offline")continue;
    const key=agent.name.toLowerCase();
    if(!names.has(key))names.set(key,{name:agent.name,about:`${origin(agent)} · ${STATES[agent.state]||agent.state}`});
  }
  for(const [key,writer] of writers)if(!names.has(key))names.set(key,writer);
  return [...names.values()];
}
function offer(list,name){
  offered=list;
  marked=Math.max(0,list.findIndex(item=>item.name===name));
  const box=$("#chatNames"), field=$("#chatText");
  box.hidden=!list.length;
  box.replaceChildren(...list.map((item,index)=>{
    const row=el("div",undefined,"chat-offer");
    row.id="chatName"+index;
    row.setAttribute("role","option");
    row.append(el("strong","@"+item.name),el("span",item.about,"chat-origin"));
    // Pressing it leaves the caret in the entry.
    row.onmousedown=event=>event.preventDefault();
    row.onclick=()=>take(item.name);
    return row;
  }));
  if(list.length)mark(marked);
  else field.removeAttribute("aria-activedescendant");
}
function mark(index){
  marked=(index+offered.length)%offered.length;
  const rows=[...$("#chatNames").children];
  rows.forEach((row,at)=>row.setAttribute("aria-selected",String(at===marked)));
  rows[marked].scrollIntoView({block:"nearest"});
  $("#chatText").setAttribute("aria-activedescendant",rows[marked].id);
}
function suggest(){
  const now=typed(), names=now?known():[];
  // A name written in full needs no help, and Enter sends it.
  if(!now||names.some(item=>item.name.toLowerCase()===now.word))return offer([]);
  offer(names.filter(item=>item.name.toLowerCase().startsWith(now.word)),offered[marked]?.name);
}
function take(name){
  const now=typed(), field=$("#chatText");
  if(!now)return offer([]);
  // What is left of a name behind the caret goes too.
  const rest=field.value.slice(field.selectionStart).replace(/^[A-Za-z0-9_.-]*[ ]?/,"");
  const before=field.value.slice(0,now.start)+"@"+name+" ";
  field.value=before+rest;
  field.setSelectionRange(before.length,before.length);
  offer([]);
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
  if(agent.state==="working")row.append(workBox(agent));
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
  agents=list;
  // Redrawn only for news, so that a button does not vanish under the pointer.
  const now=JSON.stringify(list.map(agent=>({...agent,work:undefined})));
  if(now===drawn)return showWork(list);
  drawn=now;
  const held=actions.find(action=>action.button===document.activeElement)?.key;
  actions=[];
  const before=new Map(works.map(work=>[work.key,work.began]));
  works=[];
  const away=agent=>Number(agent.state==="offline");
  $("#agentRows").replaceChildren(...[...list].sort((a,b)=>away(a)-away(b)).map(agentRow));
  for(const work of works)work.began=before.get(work.key);
  showWork(list);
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
// Use Marked only to tokenize. Message content never becomes HTML, even inside links.
function chatText(parent,text){
  for(const part of text.split(/(@[A-Za-z0-9_.-]+)/)){
    if(part)parent.append(/^@[A-Za-z0-9_.-]+$/.test(part)?el("strong",part,"chat-mention"):document.createTextNode(part));
  }
}
function chatLink(href){
  try{
    const url=new URL(href);
    if(url.protocol==="https:"||url.protocol==="http:"){
      const link=el("a");
      link.href=url.href;
      link.target="_blank";
      link.rel="noopener noreferrer";
      return link;
    }
  }catch{}
  return null;
}
function chatMarkdown(text){
  const body=el("div",undefined,"chat-body");
  // A short table with many empty cells can otherwise expand into thousands of nodes.
  let remaining=2000;
  function render(parent,tokens,depth=0){
    if(depth>32)throw new RangeError();
    for(const token of tokens){
      if(--remaining<0)throw new RangeError();
      let node;
      switch(token.type){
        case "space": case "def": continue;
        case "text":
          if(token.tokens)render(parent,token.tokens,depth+1);
          else chatText(parent,token.text);
          continue;
        case "escape": parent.append(document.createTextNode(token.text)); continue;
        case "br": case "hr": parent.append(el(token.type)); continue;
        case "codespan": parent.append(el("code",token.text)); continue;
        case "code":
          node=el("pre");
          node.append(el("code",token.text));
          parent.append(node);
          continue;
        case "heading": node=el("h"+token.depth); break;
        case "paragraph": node=el("p"); break;
        case "strong": case "em": case "del": case "blockquote": node=el(token.type); break;
        case "link": node=chatLink(token.href); break;
        case "list":
          node=el(token.ordered?"ol":"ul");
          if(token.ordered)node.start=token.start;
          for(const item of token.items){
            const li=el("li");
            render(li,item.tokens,depth+1);
            node.append(li);
          }
          parent.append(node);
          continue;
        case "table":{
          const box=el("div",undefined,"chat-table"), table=el("table");
          for(const row of [token.header,...token.rows]){
            remaining-=row.length;
            if(remaining<0)throw new RangeError();
            const tr=el("tr");
            for(const cell of row){
              const td=el(cell.header?"th":"td");
              render(td,cell.tokens,depth+1);
              tr.append(td);
            }
            table.append(tr);
          }
          box.append(table);
          parent.append(box);
          continue;
        }
      }
      if(node){
        render(node,token.tokens,depth+1);
        parent.append(node);
      }else parent.append(document.createTextNode(token.raw));
    }
  }
  try{
    render(body,window.marked.lexer(text));
  }catch{
    // One unusually complex message must not prevent the rest of the group loading.
    body.textContent=text;
  }
  return body;
}
function messageNode(message){
  const node=el("article",undefined,"chat-message"+(message.mine?" mine":"")+" from-"+message.kind);
  const head=el("div",undefined,"chat-head");
  head.append(el("strong",message.name),el("span",origin(message),"chat-origin"),el("time",when(message.time)));
  node.append(head);
  if(message.text)node.append(chatMarkdown(message.text));
  if(message.images?.length)node.append(messageImages(message));
  return node;
}
function messageImages(message){
  const box=el("div",undefined,"chat-images");
  message.images.forEach((image,index)=>{
    // Only the server's own images are shown, by an ID that can be nothing else.
    if(!image.size||!/^[0-9a-f]{32}$/.test(image.id)){
      box.append(el("span","An image that is no longer kept","chat-origin"));
      return;
    }
    const link=el("a"), picture=el("img");
    link.href=picture.src="/api/chat-image?id="+image.id;
    link.target="_blank";
    link.rel="noopener";
    picture.alt=`Image ${index+1} from ${message.name}`;
    // It takes its room only now: who was at the end stays there.
    picture.onload=()=>{if(following)$("#chatMessages").scrollTop=$("#chatMessages").scrollHeight;};
    picture.onerror=()=>link.replaceChildren(el("span","This image could not be loaded","chat-origin"));
    link.append(picture);
    box.append(link);
  });
  return box;
}
// The images that go with the next message: file, what it is shown by, and its ID once it was sent.
const IMAGE_LIMIT=5*1024*1024, IMAGE_COUNT=4, IMAGE_TYPES=["image/png","image/jpeg","image/gif","image/webp"];
let attached=[], sending=false, following=true;
function drawAttached(){
  $("#chatAttached").hidden=!attached.length;
  $("#chatAttached").replaceChildren(...attached.map(item=>{
    const box=el("span",undefined,"chat-attached"), picture=el("img"), drop=el("button","×");
    picture.src=item.url;
    picture.alt=item.file.name||"Image";
    drop.type="button";
    drop.disabled=sending;
    drop.setAttribute("aria-label","Remove "+(item.file.name||"image"));
    drop.onclick=()=>{
      URL.revokeObjectURL(item.url);
      attached=attached.filter(other=>other!==item);
      drawAttached();
      $("#chatText").focus();
    };
    box.append(picture,drop);
    return box;
  }));
}
// A photo that is too large is made smaller; one that already fits is sent as it is.
async function smaller(file){
  if(file.size<=IMAGE_LIMIT)return file;
  if(file.type==="image/gif")throw new Error("That GIF is larger than 5 MB.");
  const picture=await createImageBitmap(file);
  for(const side of [2560,1600]){
    const scale=Math.min(1,side/Math.max(picture.width,picture.height)), canvas=el("canvas");
    canvas.width=Math.max(1,Math.round(picture.width*scale));
    canvas.height=Math.max(1,Math.round(picture.height*scale));
    canvas.getContext("2d").drawImage(picture,0,0,canvas.width,canvas.height);
    const made=await new Promise(done=>canvas.toBlob(done,"image/jpeg",.88));
    if(made&&made.size<=IMAGE_LIMIT)return made;
  }
  throw new Error("That image is too large.");
}
async function attach(files){
  if(sending)return;
  let wrong="";
  for(const file of files){
    if(!IMAGE_TYPES.includes(file.type)){wrong="Only PNG, JPEG, GIF and WebP images can be sent.";continue;}
    try{
      const fits=await smaller(file);
      if(attached.length>=IMAGE_COUNT){wrong=`A message has at most ${IMAGE_COUNT} images.`;break;}
      attached.push({file:fits,url:URL.createObjectURL(fits)});
    }catch(error){wrong=error.message||"That image could not be read.";}
  }
  drawAttached();
  status(wrong,!!wrong);
}
async function upload(item){
  if(item.id)return item.id;
  const response=await fetch("/api/chat-image",{method:"POST",headers:{"Content-Type":item.file.type},body:item.file});
  if(response.status===401){location.href="/";throw new Error("Sign in first.");}
  const reply=await response.json().catch(()=>({}));
  if(!response.ok)throw new Error(reply.detail||reply.error||"The image could not be sent.");
  return item.id=reply.image;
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
  $("#chatDelete").hidden=!groups.some(g=>g.name===chosen&&g.kind==="own"&&g.can_delete);
}
function choose(name){
  if(name!==chosen){
    $("#chatDelete").hidden=true;
    note(false);
    drawAgents([]);
    writers=new Map();
    offer([]);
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
    following=fresh||atEnd;
    if(fresh){
      writers=new Map();
      box.replaceChildren();
      if(!reply.messages.length)box.append(el("p","Nothing here yet.","chat-empty"));
    }else if(reply.messages.length){
      box.querySelector(".chat-empty")?.remove();
    }
    box.append(...reply.messages.map(messageNode));
    for(const message of reply.messages){
      if(message.kind==="person"&&!message.mine&&/^[A-Za-z0-9_.-]+$/.test(message.name))writers.set(message.name.toLowerCase(),{name:message.name,about:origin(message)});
    }
    last=reply.last;
    loaded=chosen;
    const read=seen();
    read[chosen]=last;
    localStorage.setItem("allmachine-chat-seen",JSON.stringify(read));
    drawGroups();
    drawAgents(reply.responders||[]);
    if(offered.length)suggest();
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
  if(sending||(!text&&!attached.length))return;
  // Where it was written, whatever is opened while the images go out.
  const group=chosen, items=attached;
  sending=true;
  $("#chatSend").disabled=true;
  drawAttached();
  try{
    if(items.length)status("Sending…");
    const images=[];
    for(const item of items)images.push(await upload(item));
    await call("",{op:"post",group,text,...images.length?{images}:{}});
    // What was typed meanwhile stays.
    if(field.value.trim()===text)field.value="";
    for(const item of items)URL.revokeObjectURL(item.url);
    attached=[];
    offer([]);
    await refresh();
  }catch(error){
    // An image the server let go of is sent again next time.
    if(/Send it again/.test(error.message))for(const item of items)delete item.id;
    status(error.message,true);
  }finally{
    sending=false;
    $("#chatSend").disabled=false;
    drawAttached();
  }
};
$("#chatAttach").onclick=()=>$("#chatFiles").click();
$("#chatFiles").onchange=async()=>{
  const files=[...$("#chatFiles").files];
  // So that the same file can be chosen again.
  $("#chatFiles").value="";
  await attach(files);
  $("#chatText").focus();
};
$("#chatText").onpaste=event=>{
  const files=[...event.clipboardData?.files||[]].filter(file=>file.type.startsWith("image/"));
  // Text that comes along, as from a document, is what was meant.
  if(!files.length||event.clipboardData.getData("text/plain"))return;
  event.preventDefault();
  attach(files);
};
const carries=event=>[...event.dataTransfer?.types||[]].includes("Files");
$("#chatMain").ondragover=event=>{
  if(!carries(event))return;
  event.preventDefault();
  $("#chatMain").classList.add("dropping");
};
$("#chatMain").ondragleave=event=>{
  if(!$("#chatMain").contains(event.relatedTarget))$("#chatMain").classList.remove("dropping");
};
$("#chatMain").ondrop=event=>{
  if(!carries(event))return;
  event.preventDefault();
  $("#chatMain").classList.remove("dropping");
  attach([...event.dataTransfer.files]);
};
$("#chatText").oninput=suggest;
$("#chatText").onclick=suggest;
$("#chatText").onblur=()=>offer([]);
$("#chatText").onkeyup=event=>{
  if(["ArrowLeft","ArrowRight","Home","End"].includes(event.key))suggest();
};
$("#chatText").onkeydown=event=>{
  // Keys that finish a character in an input method are not ours.
  if(event.isComposing)return;
  if(offered.length&&!event.shiftKey&&!event.ctrlKey&&!event.altKey&&!event.metaKey){
    const act={ArrowDown:()=>mark(marked+1),ArrowUp:()=>mark(marked-1),Enter:()=>take(offered[marked].name),Tab:()=>take(offered[marked].name),Escape:()=>offer([])}[event.key];
    if(act){event.preventDefault();act();return;}
  }
  if(event.key==="Enter"&&!event.shiftKey){event.preventDefault();$("#chatForm").requestSubmit();}
};
$("#chatDelete").onclick=async()=>{
  const button=$("#chatDelete"), group=chosen;
  if(button.hidden||button.disabled||!confirm(`Permanently delete “${group}” and all its messages for everyone? This cannot be undone.`))return;
  button.disabled=true;
  try{
    await call("",{op:"delete",group,confirm:true});
    if(chosen===group)choose("general");
    else await refresh();
  }catch(error){status(error.message,true);}
  finally{button.disabled=false;}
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
setInterval(tick,1000);
