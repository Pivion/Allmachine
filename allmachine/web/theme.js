"use strict";
// The first file a page asks for. A page that loads while the server restarts can
// miss others: without its styles or a script it would stay broken. So it waits until the
// server has what was missing, and loads again.
(()=>{
  const key="allmachine-loaded-again";
  let waiting=false;
  window.loadAgain=missing=>{
    if(waiting)return;
    waiting=true;
    let times=[];
    try{times=(JSON.parse(sessionStorage.getItem(key))||[]).filter(time=>Date.now()-time<120000);}catch{}
    // What is still missing after that does not come with another try.
    if(times.length>=4)return;
    const look=async()=>{
      try{
        if((await fetch(missing,{cache:"no-store"})).ok){
          try{sessionStorage.setItem(key,JSON.stringify([...times,Date.now()]));}catch{}
          location.reload();
          return;
        }
      }catch{}
      setTimeout(look,1000);
    };
    setTimeout(look,1000);
  };
  window.addEventListener("error",event=>{
    const node=event.target;
    if(node?.tagName==="SCRIPT")window.loadAgain(node.src);
    else if(node?.tagName==="LINK"&&node.rel==="stylesheet")window.loadAgain(node.href);
  },true);
})();
(()=>{
  const media=matchMedia("(prefers-color-scheme: dark)");
  const key="allmachine-theme";
  let value="system";
  try{value=localStorage.getItem(key)||value;}catch{}
  function apply(){
    document.documentElement.dataset.theme=value==="dark" || (value==="system" && media.matches)?"dark":"light";
    for(const option of document.querySelectorAll("#theme input"))option.checked=option.value===value;
  }
  apply();
  media.addEventListener("change",apply);
  window.addEventListener("storage",event=>{
    if(event.key===key){value=event.newValue||"system";apply();}
  });
  document.addEventListener("DOMContentLoaded",()=>{
    apply();
    document.querySelector("#theme")?.addEventListener("change",event=>{
      value=event.target.value;
      try{localStorage.setItem(key,value);}catch{}
      apply();
    });
  });
})();
