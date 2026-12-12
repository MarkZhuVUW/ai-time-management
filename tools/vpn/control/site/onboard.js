"use strict";
// Local browser only. The private key never enters an API request or browser storage.
window.VpnOnboarding=(()=>{
 let pair=null,device=null;
 const toBase64=s=>{const normal=s.replace(/-/g,"+").replace(/_/g,"/");return normal+"=".repeat((4-normal.length%4)%4);};
 function clear(){pair=null;device=null;}
 async function generate(){
   clear();
   if(!crypto.subtle)throw Error("当前浏览器不支持安全密钥生成，请使用 WireGuard 客户端自行生成。");
   try{
     const keys=await crypto.subtle.generateKey({name:"X25519"},true,["deriveBits"]);
     const secret=await crypto.subtle.exportKey("jwk",keys.privateKey);
     const pub=await crypto.subtle.exportKey("jwk",keys.publicKey);
     if(!secret.d||!pub.x)throw Error("Invalid key");
     const raw=Uint8Array.from(atob(toBase64(secret.d)),c=>c.charCodeAt(0));
     // WireGuard convention: clamp the X25519 scalar; its public key is unchanged.
     raw[0]&=248;raw[31]&=127;raw[31]|=64;
     pair={privateKey:btoa(String.fromCharCode(...raw)),publicKey:toBase64(pub.x)};
     raw.fill(0);
     return pair.publicKey;
   }catch(e){clear();throw Error("X25519 不可用，请使用原生 WireGuard 客户端生成密钥。");}
 }
 function bind(publicKey,id){if(pair&&pair.publicKey===publicKey)device=id;else clear();}
 function fill(template,id){if(!pair||id!==device)return null;if(typeof template!=="string"||!template.includes("<LOCAL_PRIVATE_KEY>"))throw Error("Invalid template");return template.replace("<LOCAL_PRIVATE_KEY>",pair.privateKey);}
 function qr(config){if(typeof window.qrcode!=="function")throw Error("QR 模块未安装");const q=window.qrcode(0,"M");q.addData(config,"Byte");q.make();return q.createDataURL(4,4);}
 return {generate,bind,fill,qr,clear};
})();