export async function setupPwa(){
 if(!('serviceWorker' in navigator))return;
 const sw=navigator.serviceWorker,dialog=document.getElementById('updatePopup'),now=document.getElementById('updateNow'),later=document.getElementById('updateLater'),message=document.getElementById('updateMessage');
 let approved=false,dismissed=false,registration;
 sw.addEventListener('controllerchange',()=>{if(approved)location.reload()});
 const offer=()=>{if(registration?.waiting&&sw.controller&&!dismissed&&!dialog.open&&!document.hidden)dialog.showModal()};
 registration=await sw.register('./sw.js',{updateViaCache:'none'});
 const watch=worker=>worker?.addEventListener('statechange',()=>{if(worker.state==='installed')offer()});
 registration.addEventListener('updatefound',()=>{dismissed=false;watch(registration.installing)});
 watch(registration.installing);offer();
 later.onclick=()=>{dismissed=true;dialog.close()};
 dialog.addEventListener('cancel',()=>{dismissed=true});
 now.onclick=()=>{if(!registration.waiting)return;approved=true;now.disabled=true;later.disabled=true;message.textContent='Installing update…';registration.waiting.postMessage('SKIP_WAITING');setTimeout(()=>{if(approved){approved=false;now.disabled=false;later.disabled=false;message.textContent='Update not completed. Please retry.'}},15000)};
 const check=()=>{offer();if(navigator.onLine&&!document.hidden)registration.update().catch(()=>{})};
 window.addEventListener('online',check);document.addEventListener('visibilitychange',check);setInterval(check,60000);
}
