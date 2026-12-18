"use strict";
const machine=new URLSearchParams(location.search).get("machine");
const statusLine=document.querySelector("#terminalStatus");
const button=document.querySelector("#terminalEnd");
const container=document.querySelector("#console");
function attach(){
  if(location.protocol!=="https:"||!machine||machine.includes("/"))throw Error("Choose a machine on the HTTPS dashboard.");
  document.querySelector("#terminalMachine").textContent=machine;
  if(!window.Terminal||!window.FitAddon)throw Error("The terminal assets are missing. Check the server image.");
  const term=new Terminal({cursorBlink:true,fontSize:15,scrollback:3000,allowProposedApi:false,
    theme:{background:"#0b1718",foreground:"#dfefea",cursor:"#7ce7bf",selectionBackground:"#296258"}});
  const fit=new FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open(container);
  fit.fit();
  const socket=new WebSocket("wss://"+location.host+"/api/terminal/"+encodeURIComponent(machine));
  socket.binaryType="arraybuffer";
  const decoder=new TextDecoder(),encoder=new TextEncoder();
  let active=false;
  function send(data){
    if(active && socket.readyState===WebSocket.OPEN)socket.send(encoder.encode(JSON.stringify(data)));
  }
  term.onResize(({rows,cols})=>send(["set_size",rows,cols]));
  term.onData(data=>{
    // Keep individual messages below the launcher's transport limit.
    for(let i=0;i<data.length;){
      let end=Math.min(data.length,i+8000);
      if(end<data.length && /[\ud800-\udbff]/.test(data[end-1]))end--;
      send(["stdin",data.slice(i,end)]);
      i=end;
    }
  });
  const resize=new ResizeObserver(()=>fit.fit());
  resize.observe(container);
  socket.onmessage=event=>{
    const [type,data]=JSON.parse(decoder.decode(event.data));
    if(type==="setup"){
      active=true;
      statusLine.textContent="Connected";
      send(["set_size",term.rows,term.cols]);
      term.focus();
    }else if(type==="stdout" && typeof data==="string")term.write(data);
    else if(type==="disconnect")socket.close();
  };
  socket.onclose=()=>{
    statusLine.textContent=active?"Disconnected":"Unavailable · Check launcher access and try again";
    active=false;
    resize.disconnect();
    term.dispose();
    container.replaceChildren();
    button.textContent="Reconnect";
    button.onclick=()=>location.reload();
  };
  button.onclick=()=>socket.close();
  window.addEventListener("pagehide",()=>socket.close(),{once:true});
}
try{attach();}catch(e){statusLine.textContent=e.message;button.disabled=true;}
