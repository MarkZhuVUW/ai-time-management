import {bisector,pointer} from "./d3-charts.mjs";

const escape = value => String(value).replace(/[&<>"']/g,ch=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[ch]);
const number = new Intl.NumberFormat("en-NZ",{minimumFractionDigits:1,maximumFractionDigits:1});
const nearest = bisector(p=>p[0]).center;
const cache = new WeakMap();
const pointers = new Map();
let visible;

// All chart types share the same D3 nearest-point lookup and accessible readout.
export function scrubPlot(name,unit,svg,points,{axis="x",start=0,end=0,initial=0,colors=[],line=false,patternKey=0}={}){
 const i=Math.max(0,Math.min(points.length-1,initial)), label=points[i]?.[1]??"";
 const settings=escape(JSON.stringify({points,axis,start,end,unit,colors,line,patternKey}));
 return `<div class="plot-scrub" data-axis="${axis}" data-scrub="${settings}">${svg.replace("<svg",`<svg role="slider" tabindex="0" aria-label="${escape(name)}" aria-valuemin="0" aria-valuemax="${Math.max(0,points.length-1)}" aria-valuenow="${i}" aria-valuetext="${escape(label)}"`).replace("</svg>",'<path class="plot-scrub-marker" visibility="hidden"/><g class="plot-scrub-dots" pointer-events="none" visibility="hidden"/></svg>')}<div class="plot-scrub-tip" hidden></div></div>`;
}

function target(node){
 const root=node?.closest?.("[data-scrub]");
 if(!root)return null;
 const raw=root.dataset.scrub,previous=cache.get(root);
 if(previous?.raw===raw)return previous;
 const data={...JSON.parse(raw),raw,root,svg:root.querySelector("svg"),tip:root.querySelector(".plot-scrub-tip")};
 cache.set(root,data);return data;
}
// A live FX/settings update can change the data while the same chart is being
// inspected. Preserve the selected point, but rebuild the readout from fresh data.
export function captureInspection(root,incoming){
 if(!root.hasAttribute("data-inspecting")||!incoming.hasAttribute("data-scrub"))return null;
 const svg=root.querySelector("svg"),next=incoming.querySelector("svg");
 if(!svg||!next||svg.getAttribute("aria-label")!==next.getAttribute("aria-label")||root.dataset.axis!==incoming.dataset.axis)return null;
 return {index:Number(svg.getAttribute("aria-valuenow")),keyboard:cache.get(root)?.keyboard??false};
}
export function restoreInspection(root,inspection){
 if(inspection)select(target(root),inspection.index,inspection.keyboard);
}
function indexAt(data,x,y,node){
 if(data.axis==="flow"){
  const hit=node?.closest?.("[data-flow-index]");if(hit)return Number(hit.dataset.flowIndex);
  return data.points.reduce((best,p,i)=>Math.hypot(p[3]-x,p[0]-y)<Math.hypot(data.points[best][3]-x,data.points[best][0]-y)?i:best,0);
 }
 if(data.axis==="ring"){
  const turn=(Math.atan2(y-80,x-80)/(2*Math.PI)+1.25)%1;
  return Math.max(0,data.points.findIndex((p,i)=>turn>=p[0]&&turn<(data.points[i+1]?.[0]??1)));
 }
 return nearest(data.points,data.axis==="y"?y:x);
}
function clear(data=visible){
 if(!data)return;
 data.tip.hidden=true;
 delete data.root.dataset.inspecting;
 data.svg.querySelector(".plot-scrub-marker")?.setAttribute("visibility","hidden");
 data.svg.querySelector(".plot-scrub-dots")?.setAttribute("visibility","hidden");
 if(visible?.root===data.root)visible=null;
}
function position(data,at){
 const {svg,tip,axis}=data, bounds=svg.getBoundingClientRect(), matrix=svg.getScreenCTM();
 if(!matrix)return;
 const p=svg.createSVGPoint();
 p.x=axis==="flow"?data.points[Number(svg.getAttribute("aria-valuenow"))][3]:axis==="x"?at:svg.viewBox.baseVal.width/2;
 p.y=axis==="y"||axis==="flow"?at:svg.viewBox.baseVal.height/2;
 const anchor=p.matrixTransform(matrix), viewport=window.visualViewport;
 const left=viewport?.offsetLeft??0,top=viewport?.offsetTop??0,
 right=left+(viewport?.width??window.innerWidth),bottom=top+(viewport?.height??window.innerHeight);
 const padding=10,gap=12;
 // Use the opposite side of the cursor, with a viewport clamp for tiny charts,
 // narrow screens, or the seven-series tax chart. Never cover the touch point.
 const width=tip.offsetWidth,height=tip.offsetHeight;
 const useLeft=(axis==="x"||axis==="flow")&&anchor.x>(bounds.left+bounds.right)/2;
 tip.dataset.side=useLeft?"left":"right";
 let x=useLeft?anchor.x-width-gap:anchor.x+gap;
 let y=axis==="y"||axis==="flow"?anchor.y-height-gap:bounds.top+4;
 if(x<left+padding||x+width>right-padding){
  const alternate=useLeft?anchor.x+gap:anchor.x-width-gap;
  if(alternate>=left+padding&&alternate+width<=right-padding)x=alternate;
  else {x=Math.max(left+padding,Math.min(right-width-padding,x));y=bounds.top-height-gap;
    if(y<top+padding)y=bounds.bottom+gap;}
 }
 // For rings and sparklines, keep the data off the drawing itself.
 if(axis==="ring"||svg.classList.contains("sparkline")||(data.points[0]?.[2].length>5&&bounds.top-height-gap>=top+padding)){
  y=bounds.top-height-gap;if(y<top+padding)y=bounds.bottom+gap;
 }
 tip.style.left=Math.max(left+padding,Math.min(right-width-padding,x))+"px";
 tip.style.top=Math.max(top+padding,Math.min(bottom-height-padding,y))+"px";
}
function select(data,i,keyboard=false){
 const {svg,tip,axis,unit,start,end,points,colors,line}=data;
 if(!points.length)return;
 if(visible&&visible.root!==data.root)clear();
 visible=data;data.keyboard=keyboard;data.root.dataset.inspecting="";i=Math.max(0,Math.min(points.length-1,i));
 const [at,label,entries]=points[i], inks=axis==="ring"?[colors[i]]:colors[i]??[];
 const marker=svg.querySelector(".plot-scrub-marker"),dots=svg.querySelector(".plot-scrub-dots");
 marker.setAttribute("d",axis==="x"?`M ${at} ${start} V ${end}`:axis==="y"?`M ${start} ${at} H ${end}`:axis==="flow"?`M ${points[i][3]-7} ${at} H ${points[i][3]+7}`:"");
 marker.setAttribute("visibility",axis==="ring"?"hidden":"visible");
 const changed=tip.hidden||Number(svg.getAttribute("aria-valuenow"))!==i;
 // Put the selection inside the actual arc, including when two slices have
 // identical values or some zero-valued categories have been omitted.
 if(axis==="ring"&&changed&&colors.length){
  const angle=Math.PI*(at+(points[i+1]?.[0]??1));
  const dot=svg.ownerDocument.createElementNS("http://www.w3.org/2000/svg","circle");
  dot.setAttribute("cx",80+60*Math.sin(angle));
  dot.setAttribute("cy",80-60*Math.cos(angle));
  dot.setAttribute("r","4");
  dots.replaceChildren(dot);dots.setAttribute("visibility","visible");
 }
 if(line&&changed){
  // Match the actual plotted coordinates rather than re-computing model values.
  const marks=[...svg.querySelectorAll("polyline")].map((curve,j)=>{
   const p=curve.points.getItem(i),dot=svg.ownerDocument.createElementNS("http://www.w3.org/2000/svg","circle");
   dot.setAttribute("cx",p.x);dot.setAttribute("cy",p.y);dot.setAttribute("r",svg.classList.contains("sparkline")?"2.2":"4");
   dot.setAttribute("fill",inks[j]);return dot;
  });
  dots.replaceChildren(...marks);dots.setAttribute("visibility","visible");
 }
 if(changed){
  const doc=svg.ownerDocument,heading=doc.createElement("strong");
  heading.textContent=label;
  const rows=entries.map(([series,value],j)=>{
   const row=doc.createElement("div"),name=doc.createElement("span"),amount=doc.createElement("b");
   row.className="plot-tip-row";name.className="plot-tip-name";name.textContent=series||"数值";
   const color=inks[j];
   if(color){const dot=doc.createElement("i");dot.style.background=color;if(line)dot.dataset.line=svg.querySelectorAll("polyline")[j]?.dataset.pattern??j;name.prepend(dot);}
   amount.textContent=typeof value==="number"?number.format(value):String(value);
   row.append(name,amount);return row;
  });
  const units=doc.createElement("small");units.textContent=unit;
  tip.replaceChildren(heading,...rows,units);
  svg.setAttribute("aria-valuenow",String(i));
  svg.setAttribute("aria-valuetext",[label,...entries.map(([name,value])=>name+"："+(typeof value==="number"?number.format(value)+" "+unit:value))].join("，"));
 }
 tip.hidden=false;position(data,at);
}
function onPointer(event){
 const data=target(event.target);
 if(!data||event.type==="pointermove"&&event.pointerType!=="mouse"&&pointers.get(event.pointerId)!==data.root)return;
 if(!data.svg.getScreenCTM())return;
 const [x,y]=pointer(event,data.svg);
 if(event.type==="pointerdown"){
  pointers.set(event.pointerId,data.root);
  data.svg.dataset.pointerFocus="";
  if(event.isTrusted)data.svg.setPointerCapture?.(event.pointerId);
 }
 select(data,indexAt(data,x,y,event.target));
}
function outside(event){if(visible&&!visible.root.contains(event.target))clear();}
if(typeof document!=="undefined"){
 document.addEventListener("pointerdown",event=>{outside(event);onPointer(event);},true);
 document.addEventListener("click",outside,true);
 document.addEventListener("pointermove",onPointer);
 document.addEventListener("pointerup",event=>pointers.delete(event.pointerId));
 document.addEventListener("pointercancel",event=>{clear(target(event.target)??undefined);pointers.delete(event.pointerId);});
 document.addEventListener("pointerout",event=>{const data=target(event.target);if(data&&!data.keyboard&&event.pointerType==="mouse"&&!data.root.contains(event.relatedTarget))clear(data);});
 document.addEventListener("focusout",event=>{const data=target(event.target);if(data){delete data.svg.dataset.pointerFocus;if(visible?.root===data.root&&visible.keyboard)clear(data);}});
 document.addEventListener("keydown",event=>{
  const data=target(event.target);if(!data)return;
  delete data.svg.dataset.pointerFocus;
  const current=Number(data.svg.getAttribute("aria-valuenow")),next={Home:0,End:data.points.length-1,ArrowLeft:current-1,ArrowRight:current+1,ArrowDown:current-1,ArrowUp:current+1}[event.key];
  if(next===undefined&&event.key!=="Escape")return;
  event.preventDefault();if(next===undefined)clear(data);else select(data,next,true);
 });
 // Keep a visible selection anchored through delayed viewport/scroll events.
 // Outside taps, pointer cancellation, mouse-out, Escape or leaving the
 // viewport dismiss it; keyboard selection additionally follows focus.
 function viewportChanged(){
  if(!visible)return;
  const {svg,points,keyboard}=visible,r=svg.getBoundingClientRect(),v=window.visualViewport;
  const left=v?.offsetLeft??0,top=v?.offsetTop??0,right=left+(v?.width??innerWidth),bottom=top+(v?.height??innerHeight);
  if((keyboard&&document.activeElement!==svg)||!svg.isConnected||r.bottom<=top||r.top>=bottom||r.right<=left||r.left>=right){clear();return;}
  position(visible,points[Number(svg.getAttribute("aria-valuenow"))][0]);
 }
 window.addEventListener("scroll",viewportChanged,{passive:true,capture:true});
 window.addEventListener("resize",viewportChanged,{passive:true});
}
