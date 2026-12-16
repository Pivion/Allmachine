"use strict";
(()=>{
  const media=matchMedia("(prefers-color-scheme: dark)");
  const key="allmachine-theme";
  let value="system";
  try{value=localStorage.getItem(key)||value;}catch{}
  function apply(){
    document.documentElement.dataset.theme=value==="dark" || (value==="system" && media.matches)?"dark":"light";
    const select=document.querySelector("#theme");
    if(select)select.value=value;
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
