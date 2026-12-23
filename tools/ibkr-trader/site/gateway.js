import RFB from './core/rfb.js';
import {initLogging} from './core/util/logging.js';
import {sendText, sendAction} from './input-model.js';

// Apply only the appearance choice shared by the parent dashboard. Never
// persist credentials or theme-specific changes to the native display.
function gatewayTheme(){
  let theme="fallout";
  try{if(JSON.parse(localStorage.getItem("rad-trader-ui-v1")||"{}")?.theme==="wuxia")theme="wuxia";}catch{}
  document.documentElement.dataset.theme=theme;
}
gatewayTheme();
window.addEventListener("storage",event=>{if(event.key==="rad-trader-ui-v1"||event.key===null)gatewayTheme();});
// noVNC's verbose key diagnostics must not record credential characters.
initLogging('warn');
const $ = selector => document.querySelector(selector);
const desktop = $('#desktop'), input = $('#native-text'), status = $('#input-status');
let rfb = null, connected = false, enlarged = false, composing = false;

function clearDraft() {
  input.value = '';
  composing = false;
  input.type = 'password';
  $('#show-text').checked = false;
}
function setConnected(value, message) {
  connected = value;
  $('#gateway-state').textContent = message;
  for (const control of document.querySelectorAll('#keyboard input, #keyboard button, #gateway-zoom')) control.disabled = !value;
  $('#gateway-reconnect').hidden = value;
  if (!value) clearDraft();
}
function connect() {
  if (rfb) rfb.disconnect();
  desktop.replaceChildren();
  setConnected(false, '连接中…');
  $('#gateway-reconnect').hidden = true;
  const url = new URL('./websockify', location.href);
  url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  // The endpoint is fixed to this protected same origin; URL arguments cannot
  // redirect typed credentials or replace the RFB server.
  const client = new RFB(desktop, url.href);
  rfb = client;
  client.focusOnClick = false;
  client.scaleViewport = !enlarged;
  client.resizeSession = false;
  client.clipViewport = enlarged;
  client.dragViewport = enlarged;
  client.addEventListener('connect', () => {
    if (client !== rfb) return;
    setConnected(true, '官方窗口已连接');
    status.textContent = '点选官方输入框后填写下方文字。此连接状态不代表 IBKR 账户已登录。';
  });
  client.addEventListener('disconnect', () => {
    if (client !== rfb) return;
    setConnected(false, '窗口连接已断开');
    status.textContent = '未自动重发任何文字。可重新连接；若网站登录过期，请返回看板登录。';
  });
  client.addEventListener('credentialsrequired', () => {
    // This server uses loopback VNC protected by website auth, never a second
    // VNC password collected in a product form.
    client.disconnect();
    setConnected(false, '远程窗口配置需要检查，请返回看板');
  });
}

// Keep the canvas for pointer/touch selection. All keyboard text takes the
// explicit native-input path, avoiding simultaneous key and input handlers.
for (const type of ['keydown', 'keyup']) desktop.addEventListener(type, event => {
  event.preventDefault();
  event.stopImmediatePropagation();
}, true);
$('#text-form').addEventListener('submit', event => {
  event.preventDefault();
  if (!connected || composing) return;
  const text = input.value;
  clearDraft();
  try {
    sendText(rfb, text);
    status.textContent = '已发送一次并清空本地文字；请检查上方官方窗口。';
  } catch (error) { status.textContent = error.message; }
});
input.addEventListener('compositionstart', () => { composing = true; });
input.addEventListener('compositionend', () => { composing = false; });
$('#show-text').addEventListener('change', event => { input.type = event.target.checked ? 'text' : 'password'; });
for (const button of document.querySelectorAll('[data-key]')) button.addEventListener('click', () => {
  if (!connected) return;
  sendAction(rfb, button.dataset.key);
  status.textContent = button.dataset.key === 'clear' ? '已清空当前选中的官方输入框。' : '已发送按键；请查看上方官方窗口。';
});
$('#gateway-zoom').addEventListener('click', () => {
  enlarged = !enlarged;
  rfb.scaleViewport = !enlarged;
  rfb.clipViewport = enlarged;
  rfb.dragViewport = enlarged;
  $('#gateway-zoom').textContent = enlarged ? '适合屏幕' : '放大窗口';
  status.textContent = enlarged ? '已放大；拖动画面查看，轻点选择输入框。' : '已适合屏幕；点选输入框后在下方发送文字。';
});
$('#gateway-reconnect').addEventListener('click', connect);
document.addEventListener('visibilitychange', () => { if (document.hidden) clearDraft(); });
window.addEventListener('pagehide', () => { clearDraft(); if (rfb) rfb.disconnect(); });
connect();
