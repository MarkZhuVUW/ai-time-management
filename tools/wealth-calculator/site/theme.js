(()=>{const key="wealth-calculator:theme",settingsKey="ai-time-management:wealth-calculator:parameters",system=matchMedia("(prefers-color-scheme: dark)");let mode="system";const valid=x=>["system","light","dark"].includes(x);function read(){try{const saved=JSON.parse(localStorage.getItem(settingsKey));const candidate=saved?.views?.theme??localStorage.getItem(key);mode=valid(candidate)?candidate:"system"}catch{}}function apply(){document.documentElement.dataset.theme=mode==="system"?(system.matches?"dark":"light"):mode;const button=document.getElementById("themeToggle");if(button){button.textContent={system:"◐ 跟随系统",light:"☀ 浅色",dark:"☾ 深色"}[mode];button.title="点击切换系统、浅色、深色"}}function reload(){read();apply()}reload();system.addEventListener("change",apply);window.addEventListener("wealth-settings-changed",reload);window.addEventListener("storage",e=>{if(e.key===settingsKey||e.key===key||e.key===null)reload()});window.addEventListener("pageshow",reload);document.addEventListener("DOMContentLoaded",()=>{apply();document.getElementById("themeToggle").addEventListener("click",()=>{mode={system:"light",light:"dark",dark:"system"}[mode];apply();window.dispatchEvent(new CustomEvent("wealth-theme-change",{detail:mode}));})})})();

;(()=>{
  const reduced=matchMedia("(prefers-reduced-motion: reduce)");
  const fullDuration=5200, reducedDuration=1100;
  document.addEventListener("DOMContentLoaded",()=>{
    const button=document.getElementById("pipReplay");
    if(!button)return;
    const panel=document.createElement("dialog");
    panel.className="pip-startup";
    panel.setAttribute("aria-label","Pip-Boy · Please Stand By");
    panel.innerHTML=`
      <div class="pip-standby">
        <div class="pip-station"><span>ROBCO INDUSTRIES</span><span class="pip-signal">● SIGNAL ACQUIRED</span></div>
        <svg class="pip-testcard" viewBox="0 0 640 480" aria-hidden="true">
          <defs>
            <pattern id="pipGrid" width="32" height="32" patternUnits="userSpaceOnUse"><path d="M32 0H0V32" fill="none" stroke="#bcbfa8" stroke-opacity=".16"/></pattern>
            <radialGradient id="pipScreen"><stop stop-color="#34382e"/><stop offset="1" stop-color="#10130f"/></radialGradient>
            <clipPath id="pipDialClip"><circle cx="320" cy="240" r="151"/></clipPath>
          </defs>
          <rect x="7" y="7" width="626" height="466" rx="3" fill="url(#pipScreen)" stroke="#d3d5bf" stroke-width="2"/>
          <rect x="16" y="16" width="608" height="448" fill="url(#pipGrid)" stroke="#777b69"/>
          <g fill="#c6cab5" opacity=".8">
            <rect x="80" y="25" width="42" height="17" opacity="1"/><rect x="128" y="25" width="42" height="17" opacity="0.917"/><rect x="176" y="25" width="42" height="17" opacity="0.834"/><rect x="224" y="25" width="42" height="17" opacity="0.751"/><rect x="272" y="25" width="42" height="17" opacity="0.6679999999999999"/><rect x="320" y="25" width="42" height="17" opacity="0.585"/><rect x="368" y="25" width="42" height="17" opacity="0.502"/><rect x="416" y="25" width="42" height="17" opacity="0.41899999999999993"/><rect x="464" y="25" width="42" height="17" opacity="0.33599999999999997"/><rect x="512" y="25" width="42" height="17" opacity="0.253"/>
            <rect x="80" y="438" width="42" height="17" opacity="0.25"/><rect x="128" y="438" width="42" height="17" opacity="0.325"/><rect x="176" y="438" width="42" height="17" opacity="0.4"/><rect x="224" y="438" width="42" height="17" opacity="0.475"/><rect x="272" y="438" width="42" height="17" opacity="0.55"/><rect x="320" y="438" width="42" height="17" opacity="0.625"/><rect x="368" y="438" width="42" height="17" opacity="0.7"/><rect x="416" y="438" width="42" height="17" opacity="0.775"/><rect x="464" y="438" width="42" height="17" opacity="0.85"/><rect x="512" y="438" width="42" height="17" opacity="0.9249999999999999"/>
          </g>
          <g fill="none" stroke="#c6cab5" stroke-width="1.5">
            <path d="M30 240H610M320 49V430M63 81L577 399M577 81L63 399" opacity=".45"/>
            <circle cx="320" cy="240" r="181" opacity=".6"/><circle cx="320" cy="240" r="155"/>
            <circle cx="320" cy="240" r="119"/><circle cx="320" cy="240" r="78" opacity=".75"/>
            <path d="M32 100V58H74M608 100V58H566M32 380V422H74M608 380V422H566" stroke-width="4"/>
          </g>
          <g class="pip-radar-dial" stroke="#d3d5bf" transform-origin="320 240">
            <path d="M320 60V78" transform="rotate(0 320 240)" stroke-width="3"/><path d="M320 60V68" transform="rotate(6 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(12 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(18 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(24 320 240)" stroke-width="1.5"/><path d="M320 60V78" transform="rotate(30 320 240)" stroke-width="3"/><path d="M320 60V68" transform="rotate(36 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(42 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(48 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(54 320 240)" stroke-width="1.5"/><path d="M320 60V78" transform="rotate(60 320 240)" stroke-width="3"/><path d="M320 60V68" transform="rotate(66 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(72 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(78 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(84 320 240)" stroke-width="1.5"/><path d="M320 60V78" transform="rotate(90 320 240)" stroke-width="3"/><path d="M320 60V68" transform="rotate(96 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(102 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(108 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(114 320 240)" stroke-width="1.5"/><path d="M320 60V78" transform="rotate(120 320 240)" stroke-width="3"/><path d="M320 60V68" transform="rotate(126 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(132 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(138 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(144 320 240)" stroke-width="1.5"/><path d="M320 60V78" transform="rotate(150 320 240)" stroke-width="3"/><path d="M320 60V68" transform="rotate(156 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(162 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(168 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(174 320 240)" stroke-width="1.5"/><path d="M320 60V78" transform="rotate(180 320 240)" stroke-width="3"/><path d="M320 60V68" transform="rotate(186 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(192 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(198 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(204 320 240)" stroke-width="1.5"/><path d="M320 60V78" transform="rotate(210 320 240)" stroke-width="3"/><path d="M320 60V68" transform="rotate(216 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(222 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(228 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(234 320 240)" stroke-width="1.5"/><path d="M320 60V78" transform="rotate(240 320 240)" stroke-width="3"/><path d="M320 60V68" transform="rotate(246 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(252 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(258 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(264 320 240)" stroke-width="1.5"/><path d="M320 60V78" transform="rotate(270 320 240)" stroke-width="3"/><path d="M320 60V68" transform="rotate(276 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(282 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(288 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(294 320 240)" stroke-width="1.5"/><path d="M320 60V78" transform="rotate(300 320 240)" stroke-width="3"/><path d="M320 60V68" transform="rotate(306 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(312 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(318 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(324 320 240)" stroke-width="1.5"/><path d="M320 60V78" transform="rotate(330 320 240)" stroke-width="3"/><path d="M320 60V68" transform="rotate(336 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(342 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(348 320 240)" stroke-width="1.5"/><path d="M320 60V68" transform="rotate(354 320 240)" stroke-width="1.5"/>
            <path d="M320 84L308 107H332Z" fill="#d3d5bf"/><circle cx="320" cy="240" r="168" fill="none" stroke-dasharray="2 12" opacity=".55"/>
          </g>
          <g clip-path="url(#pipDialClip)" class="pip-sweep"><path d="M320 240L320 55A185 185 0 0 1 472 135Z" fill="#b9e39b" opacity=".15"/><path d="M320 240V55" stroke="#d3f0b5" stroke-width="3"/></g>
          <g class="pip-radiation-mark" transform="translate(320 240)" fill="#e1e3cc">
            <circle r="13"/><path d="M-9-21L-30-56A64 64 0 0 1 30-56L9-21Z"/><path d="M-9-21L-30-56A64 64 0 0 1 30-56L9-21Z" transform="rotate(120)"/><path d="M-9-21L-30-56A64 64 0 0 1 30-56L9-21Z" transform="rotate(240)"/>
          </g>
          <g fill="#d3d5bf" font-family="monospace" font-size="12" letter-spacing="2"><text x="34" y="122">CH 03</text><text x="606" y="122" text-anchor="end">60 HZ</text><text x="34" y="369">CAL.</text><text x="606" y="369" text-anchor="end">SYNC</text></g>
          <g class="pip-signal-bars" fill="#d3d5bf"><rect x="42" y="340" width="4" height="8" style="--i:0"/><rect x="48" y="336" width="4" height="12" style="--i:1"/><rect x="54" y="332" width="4" height="16" style="--i:2"/><rect x="60" y="328" width="4" height="20" style="--i:3"/><rect x="66" y="324" width="4" height="24" style="--i:4"/><rect x="72" y="320" width="4" height="28" style="--i:5"/><rect x="78" y="316" width="4" height="32" style="--i:6"/><rect x="84" y="312" width="4" height="36" style="--i:7"/></g>
        </svg>
        <strong class="pip-standby-title">PLEASE STAND BY</strong>
        <div class="pip-subtitle">PIP-BOY WEALTH TERMINAL <span class="pip-loading-dots">...</span></div>
        <div class="pip-track"><span class="pip-progress"></span></div>
        <div class="pip-terminal-status"><span>CALIBRATING TERMINAL</span><span>STANDBY / 03</span></div>
      </div>
      <button type="button" class="pip-skip" autofocus>轻触跳过 · TAP TO SKIP</button>
    `;
    document.body.append(panel);
    // A browsing session spans all three HTML tabs, reloads and foreground resumes.
    // sessionStorage resets on a genuinely new browsing session; do not use
    // localStorage, which would suppress future cold starts indefinitely.
    const scope=new URL("./",location.href);
    const launchKey="wealth-calculator:boot-played:"+scope.pathname;
    function internalReferrer(){
      try{
        const ref=new URL(document.referrer);
        const name=ref.pathname.slice(scope.pathname.length)||"index.html";
        return ref.origin===scope.origin&&ref.pathname.startsWith(scope.pathname)&&
          ["index.html","overview.html","retirement.html"].includes(name);
      }catch{return false;}
    }
    function firstLaunch(){
      try{
        if(sessionStorage.getItem(launchKey))return false;
        sessionStorage.setItem(launchKey,"1");
        return true;
      }catch{
        const type=performance.getEntriesByType("navigation")[0]?.type;
        return type!=="reload"&&type!=="back_forward"&&!internalReferrer();
      }
    }
    let timer,replays=0,initialPending=firstLaunch();
    panel.dataset.replays="0";
    function stop(){
      clearTimeout(timer);
      if(panel.open)panel.close();
    }
    function play(){
      if(document.hidden)return;
      stop();
      // Closing and flushing layout resets every CSS animation on replay.
      void panel.offsetWidth;
      panel.dataset.replays=String(++replays);
      panel.dataset.duration=String(reduced.matches?reducedDuration:fullDuration);
      panel.showModal();
      timer=setTimeout(stop,Number(panel.dataset.duration));
    }
    function initial(){
      if(!initialPending||document.hidden)return;
      initialPending=false;
      play();
    }
    button.addEventListener("click",()=>{initialPending=false;play();});
    panel.addEventListener("click",stop);
    panel.addEventListener("cancel",e=>{e.preventDefault();stop();});
    window.addEventListener("pagehide",()=>{initialPending=false;stop();});
    // Hide an interrupted animation. Returning to an existing app never
    // restarts it. Only a genuinely new document first loaded while hidden
    // can perform its one pending initial playback when it becomes visible.
    document.addEventListener("visibilitychange",()=>{
      if(document.hidden)stop();
      else initial();
    });
    initial();
  });
})();
