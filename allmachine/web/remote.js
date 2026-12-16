import RFB from "/novnc/core/rfb.js";
const $=id=>document.getElementById(id);
const machine=new URLSearchParams(location.search).get("machine");
$("machine").textContent=machine;
document.title=machine+" · Allmachine";
let stopped=false;
function connect() {
  if(!machine || location.protocol!=="https:"){
    $("connection").textContent="Open the machine from the HTTPS dashboard.";
    return;
  }
  const viewer=new RFB($("screen"),"wss://"+location.host+"/api/remote/"+encodeURIComponent(machine));
  viewer.scaleViewport=true;
  viewer.resizeSession=false;
  viewer.addEventListener("connect",()=>{
    $("connection").textContent="Connected";
    $("view").disabled=false;
    $("capture").disabled=false;
  });
  viewer.addEventListener("disconnect",()=>{
    $("connection").textContent=stopped?"Disconnected":"Session ended. Check sharing, sign-in or another active viewer.";
    $("disconnect").disabled=true;
    $("retry").hidden=false;
    $("view").disabled=true;
    $("capture").disabled=true;
  });
  $("view").onclick=()=>{
    viewer.viewOnly=!viewer.viewOnly;
    $("view").textContent=viewer.viewOnly?"Take control":"View only";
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
