// A completed native text value becomes explicit, paired RFB key events.
// Never forward composition/input/keydown events from the phone's text box.
export const keys = Object.freeze({tab:0xff09, enter:0xff0d, backspace:0xff08, escape:0xff1b});

function press(rfb, keysym) {
  try { rfb.sendKey(keysym, undefined, true); }
  finally { rfb.sendKey(keysym, undefined, false); }
}

export function sendText(rfb, text) {
  if (typeof text !== 'string' || !text.length || text.length > 256) throw new Error('请输入 1–256 个字符');
  const codes = Array.from(text, character => character.codePointAt(0));
  if (codes.some(code => code < 0x20 || (code >= 0x7f && code < 0xa0) || (code >= 0xd800 && code <= 0xdfff))) {
    throw new Error('请只发送单行文字；换行请使用 Enter 按钮');
  }
  for (const code of codes) press(rfb, code <= 0xff ? code : 0x01000000 + code);
  return codes.length;
}

export function sendAction(rfb, action) {
  if (action === 'clear') {
    try {
      rfb.sendKey(0xffe3, undefined, true); // Control_L
      press(rfb, 0x61); // select all in the field the owner selected
    } finally { rfb.sendKey(0xffe3, undefined, false); }
    press(rfb, keys.backspace);
  } else if (Object.hasOwn(keys, action)) press(rfb, keys[action]);
  else throw new Error('不支持的按键');
}
