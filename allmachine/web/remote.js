import RFB from "/novnc/core/rfb.js";
const $=id=>document.getElementById(id);
const machine=new URLSearchParams(location.search).get("machine");
$("machine").textContent=machine;
document.title=machine+" · Allmachine";
let stopped=false;
// A phone or tablet: touch is the main input and no mouse or trackpad is attached.
const phone=matchMedia("(pointer:coarse)").matches && !matchMedia("(any-pointer:fine)").matches;
const PAD_HINT="Trackpad: drag to move, tap to click, hold or double-tap then drag to drag, two fingers to scroll or right-click.";

// Touch as a laptop touchpad. The viewer itself clicks where a finger lands,
// which is unusable on a phone-sized picture of a desktop. In this mode touches
// on the screen never reach the viewer; they move a pointer of our own and reach
// the viewer as the mouse events of that pointer.
function trackpad(screen) {
  const dot=document.createElement("div");
  dot.id="pointer";
  dot.hidden=true;
  document.body.append(dot);
  const canvas=()=>screen.querySelector("canvas");
  let on=false,p=null,last=null,start=null,moved=false,fingers=0,holding=false,lastTap=0,timer=0;
  const center=list=>{
    let x=0,y=0;
    for(const t of list){x+=t.clientX;y+=t.clientY;}
    return {x:x/list.length,y:y/list.length};
  };
  function place(x,y) {
    const c=canvas();
    if(!c)return false;
    const r=c.getBoundingClientRect();
    if(!r.width || !r.height)return false;
    p={x:Math.min(r.right-1,Math.max(r.left,x??r.left+r.width/2)),y:Math.min(r.bottom-1,Math.max(r.top,y??r.top+r.height/2))};
    dot.style.left=p.x+"px";
    dot.style.top=p.y+"px";
    dot.hidden=!on;
    return true;
  }
  function fire(type,buttons,more) {
    const c=canvas();
    if(!c || !p)return;
    const Kind=type==="wheel"?WheelEvent:MouseEvent;
    c.dispatchEvent(new Kind(type,{bubbles:true,cancelable:true,view:window,clientX:p.x,clientY:p.y,buttons,...more}));
  }
  const click=(buttons,button)=>{fire("mousedown",buttons,{button});fire("mouseup",0,{button});};
  function touch(ev) {
    if(!on)return;
    ev.stopPropagation();
    if(ev.cancelable)ev.preventDefault();
    if(!p && !place())return;
    const now=performance.now(),count=ev.touches.length;
    if(ev.type==="touchstart"){
      clearTimeout(timer);
      last=center(ev.touches);
      if(!start){
        start={...last,t:now};
        moved=false;
        fingers=count;
      }else{
        // Another finger landed: measure movement from where the fingers are now.
        fingers=Math.max(fingers,count);
        if(!moved)start={...last,t:start.t};
      }
      if(count===1){
        if(now-lastTap<300){
          holding=true;
          fire("mousedown",1,{button:0});
        }else timer=setTimeout(()=>{
          if(moved || fingers!==1)return;
          holding=true;
          fire("mousedown",1,{button:0});
          navigator.vibrate?.(15);
        },500);
      }
    }else if(ev.type==="touchmove" && count && last){
      const c=center(ev.touches),dx=c.x-last.x,dy=c.y-last.y;
      last=c;
      if(start && Math.hypot(c.x-start.x,c.y-start.y)>8 && !moved){
        moved=true;
        clearTimeout(timer);
      }
      if(!moved)return;
      if(count===1 && fingers===1){
        // Slow fingers are precise, fast ones cross the screen.
        const gain=1+Math.min(2,Math.hypot(dx,dy)/12);
        place(p.x+dx*gain,p.y+dy*gain);
        fire("mousemove",holding?1:0);
      }else if(count===2)fire("wheel",0,{deltaX:-dx*3,deltaY:-dy*3,deltaMode:0});
    }else if(ev.type==="touchend" || ev.type==="touchcancel"){
      if(count){
        last=center(ev.touches);
        return;
      }
      clearTimeout(timer);
      if(holding){
        holding=false;
        fire("mouseup",0,{button:0});
      }else if(ev.type==="touchend" && start && !moved && now-start.t<300){
        if(fingers===1){
          click(1,0);
          lastTap=now;
        }else if(fingers===2)click(2,2);
        else click(4,1);
      }
      start=last=null;
    }
  }
  for(const type of ["touchstart","touchmove","touchend","touchcancel"])screen.addEventListener(type,touch,{capture:true,passive:false});
  addEventListener("resize",()=>{if(p)place(p.x,p.y);});
  return enabled=>{
    on=enabled;
    screen.classList.toggle("pad",on);
    if(on)place(p?.x,p?.y);
    else{
      clearTimeout(timer);
      if(holding){
        holding=false;
        fire("mouseup",0,{button:0});
      }
      dot.hidden=true;
    }
  };
}
// Why the other computer takes no mouse and keyboard at the moment.
const BLOCKED={
  "input-window":"A window with administrator rights is in front on that computer, so Windows blocks the mouse and keyboard from here.",
  "input-window-admin":"A window with administrator rights is in front on that computer, so Windows blocks the mouse and keyboard from here.",
  "input-prompt":"Windows shows a protected screen, such as a permission prompt or the lock screen. It can only be used at that computer.",
};
const CONTROLLED="You control windows with administrator rights on that computer.";
// Why that ended, by the number the computer gives.
const ENDED={
  1:"",
  2:"Somebody at that computer stopped the control of administrator windows.",
  3:"The control of administrator windows ended because it was not used.",
  4:"The control of administrator windows ended: the connection was too slow, and input arrived late.",
  5:"The helper on that computer refused an input and ended.",
  6:"The connection to the helper on that computer ended.",
  7:"The helper on that computer could not go on.",
  8:"The helper on that computer did not start.",
};
function connect() {
  if(!machine || location.protocol!=="https:"){
    $("connection").textContent="Open the machine from the HTTPS dashboard.";
    return;
  }
  // The pictures' own connection also carries short texts, which the viewer passes over.
  const channel=new WebSocket("wss://"+location.host+"/api/remote/"+encodeURIComponent(machine));
  const viewer=new RFB($("screen"),channel);
  let blocked="",controls=false,ended="";
  function showBlocked() {
    const window=blocked==="input-window" || blocked==="input-window-admin";
    // While administrator windows are controlled, only a protected screen is in the way.
    const why=controls && blocked!=="input-prompt"?CONTROLLED:[ended,BLOCKED[blocked]].filter(Boolean).join(" ");
    $("blockedWhy").textContent=why;
    $("blocked").hidden=!why;
    $("showDesktop").hidden=!window || controls || viewer.viewOnly;
    $("adminInput").hidden=viewer.viewOnly || !(controls || blocked==="input-window-admin");
    $("adminInput").textContent=controls?"Stop":"Control administrator windows";
  }
  channel.addEventListener("message",ev=>{
    if(typeof ev.data!=="string")return;
    const [kind,number]=ev.data.split(":");
    if(kind==="admin-on"){
      controls=true;
      ended="";
    }else if(kind==="admin-off"){
      controls=false;
      ended=ENDED[number]||"";
      if(ended)setTimeout(()=>{ended="";showBlocked();},15000);
    }else blocked=ev.data;
    showBlocked();
  });
  $("adminInput").onclick=()=>{
    if(controls){
      channel.send("admin-stop");
      viewer.focus();
      return;
    }
    $("adminPassword").value="";
    $("adminError").hidden=true;
    // Or the viewer would take the keys of the password for the computer.
    viewer.blur();
    $("adminDialog").showModal();
  };
  async function allow() {
    $("adminAllow").disabled=true;
    try{
      const reply=await fetch("/api/admin-input",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({machine,authorize:$("adminPassword").value})});
      if(!reply.ok)throw new Error((await reply.text()).trim()||"The server refused.");
      $("adminDialog").close();
      viewer.focus();
    }catch(error){
      $("adminError").textContent=error.message;
      $("adminError").hidden=false;
    }finally{
      $("adminPassword").value="";
      $("adminAllow").disabled=false;
    }
  }
  $("adminAllow").onclick=allow;
  $("adminPassword").onkeydown=ev=>{
    if(ev.key!=="Enter")return;
    ev.preventDefault();
    allow();
  };
  $("showDesktop").onclick=()=>{
    channel.send("show-desktop");
    viewer.focus();
  };
  viewer.scaleViewport=true;
  viewer.resizeSession=false;
  const setPad=trackpad($("screen"));
  function pad(enabled,remember) {
    $("pad").setAttribute("aria-pressed",enabled);
    setPad(enabled);
    if(remember){
      try{localStorage.setItem("allmachine.trackpad",enabled?"1":"0");}catch{}
      $("connection").textContent=enabled?PAD_HINT:"Direct touch: tap where you want to click.";
    }
  }
  if(navigator.maxTouchPoints>0){
    let saved=null;
    try{saved=localStorage.getItem("allmachine.trackpad");}catch{}
    $("pad").hidden=false;
    $("pad").onclick=()=>pad($("pad").getAttribute("aria-pressed")!=="true",true);
    pad(saved===null?phone:saved==="1",false);
  }
  viewer.addEventListener("connect",()=>{
    $("connection").textContent=$("pad").getAttribute("aria-pressed")==="true"?"Connected · "+PAD_HINT:"Connected";
    $("view").disabled=false;
    $("capture").disabled=false;
  });
  viewer.addEventListener("disconnect",()=>{
    $("connection").textContent=stopped?"Disconnected":"Session ended. Check sharing, sign-in or another active viewer.";
    blocked=ended="";
    controls=false;
    showBlocked();
    $("disconnect").disabled=true;
    $("retry").hidden=false;
    $("view").disabled=true;
    $("capture").disabled=true;
  });
  $("view").onclick=()=>{
    viewer.viewOnly=!viewer.viewOnly;
    $("view").textContent=viewer.viewOnly?"Take control":"View only";
    showBlocked();
    viewer.focus();
  };
  $("capture").onclick=()=>viewer.toBlob(blob=>{
    if(!blob)return;
    const link=document.createElement("a");
    link.download=machine+"-"+Date.now()+".png";
    link.href=URL.createObjectURL(blob);
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),2000);
  },"image/png");
  $("disconnect").onclick=()=>{stopped=true;viewer.disconnect();};
  $("full").onclick=()=>document.fullscreenElement?document.exitFullscreen():document.documentElement.requestFullscreen();
  $("retry").onclick=()=>location.reload();
  window.addEventListener("pagehide",()=>viewer.disconnect());
}
connect();
