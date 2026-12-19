"""Actual noVNC client + synthetic RFB wire server; never a live broker login."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect
from rad.server import App, handler


class NativeSocket:
    """Small RFC6455 binary fixture, so the browser uses its native WebSocket.

    Playwright route_web_socket wraps that prototype, which noVNC intentionally
    rejects during channel shape validation. No production client workaround.
    """
    def __init__(self, request):
        self.request=request
        self.path=request.path

    def send_frame(self, payload, opcode=2):
        size=len(payload)
        header=bytes([0x80|opcode,size]) if size<126 else bytes([0x80|opcode,126])+struct.pack('>H',size)
        self.request.wfile.write(header+payload);self.request.wfile.flush()

    def send(self, payload):self.send_frame(payload)
    def close(self):self.send_frame(struct.pack('>H',1000),8)

    def receive(self):
        def read(size):
            data=self.request.rfile.read(size)
            if len(data)!=size:raise EOFError()
            return data
        header=read(2);opcode=header[0]&0x0f
        assert header[0]&0x80 and header[1]&0x80, 'Expected a complete masked browser frame'
        size=header[1]&0x7f
        if size==126:size=struct.unpack('>H',read(2))[0]
        elif size==127:size=struct.unpack('>Q',read(8))[0]
        assert size<=65536
        mask,payload=read(4),read(size)
        payload=bytes(value^mask[i%4] for i,value in enumerate(payload))
        if opcode==8:return None
        if opcode==9:self.send_frame(payload,10);return b''
        assert opcode==2,'Expected binary RFB'
        return payload


class SyntheticRFB:
    def __init__(self, socket):
        self.socket, self.stage, self.buffer = socket, 0, b''
        self.keys, self.pointers = [], []
        socket.send(b'RFB 003.008\n')

    def receive(self, data):
        self.buffer += data.encode() if isinstance(data,str) else data
        while self.buffer:
            if self.stage == 0:
                if len(self.buffer)<12:return
                assert self.buffer[:12] == b'RFB 003.008\n'
                self.buffer=self.buffer[12:];self.stage=1;self.socket.send(b'\x01\x01');continue
            if self.stage == 1:
                assert self.buffer[0] == 1
                self.buffer=self.buffer[1:];self.stage=2;self.socket.send(b'\x00'*4);continue
            if self.stage == 2:
                self.buffer=self.buffer[1:];self.stage=3
                name=b'Synthetic test desktop - no broker'
                pixel=struct.pack('>BBBBHHHBBBxxx',32,24,0,1,255,255,255,16,8,0)
                self.socket.send(struct.pack('>HH',1280,800)+pixel+struct.pack('>I',len(name))+name)
                continue
            kind=self.buffer[0]
            if kind==0:size=20
            elif kind==2:
                if len(self.buffer)<4:return
                size=4+4*struct.unpack('>H',self.buffer[2:4])[0]
            elif kind==3:size=10
            elif kind==4:size=8
            elif kind==5:size=6
            elif kind==6:
                if len(self.buffer)<8:return
                size=8+struct.unpack('>I',self.buffer[4:8])[0]
            else:raise AssertionError('Unexpected synthetic RFB message type '+str(kind))
            if len(self.buffer)<size:return
            message,self.buffer=self.buffer[:size],self.buffer[size:]
            if kind==4:self.keys.append((struct.unpack('>I',message[4:8])[0],bool(message[1])))
            if kind==5:self.pointers.append(message)


def run(vendor):
    app=App(SimpleNamespace(broker=None),'test-pass','http://127.0.0.1')
    sockets=[]
    class GatewayHandler(handler(app)):
        protocol_version='HTTP/1.1'
        def do_GET(self):
            path=urlsplit(self.path).path
            if not (path=='/gateway/websockify' or path.startswith(('/gateway/core/','/gateway/vendor/'))):
                return super().do_GET()
            try:app.session(self.token())
            except PermissionError:return self.output(401,{'error':'Synthetic fixture auth required'})
            if self.headers.get('Origin') not in (None,app.origin):return self.output(403,{})
            if path!='/gateway/websockify':
                asset=(vendor/path.removeprefix('/gateway/')).resolve()
                if not asset.is_relative_to(vendor) or not asset.is_file():return self.output(404,{})
                return self.output(200,asset.read_bytes(),'text/javascript',gateway=True)
            key=self.headers.get('Sec-WebSocket-Key','')
            assert self.headers.get('Sec-WebSocket-Version')=='13' and key
            accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade')
            self.send_header('Sec-WebSocket-Accept',accept);self.end_headers();self.wfile.flush()
            # HTTP request reads have a 15s timeout, but an upgraded RFB
            # connection is intentionally idle while browser assertions run.
            # Bound the fixture separately; do not change production HTTP timeouts.
            self.connection.settimeout(120)
            socket=NativeSocket(self);fixture=SyntheticRFB(socket);sockets.append(fixture)
            try:
                while True:
                    payload=socket.receive()
                    if payload is None:break
                    fixture.receive(payload)
            except (EOFError,ConnectionError):pass
            self.close_connection=True
    server=ThreadingHTTPServer(('127.0.0.1',0),GatewayHandler);app.origin=f'http://127.0.0.1:{server.server_port}'
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with sync_playwright() as p:
            for name in os.environ.get('RAD_TEST_BROWSERS','chromium,webkit').split(','):
                browser=getattr(p,name).launch(headless=True)
                context=browser.new_context(viewport={'width':402,'height':874},is_mobile=True,has_touch=True)
                page=context.new_page();errors=[];console=[];sockets.clear();requests=[]
                page.expose_function('synthetic_key_count',lambda:len(sockets[-1].keys) if sockets else 0)
                page.expose_function('synthetic_pointer_count',lambda:len(sockets[-1].pointers) if sockets else 0)
                page.expose_function('synthetic_pointer_x',lambda:struct.unpack('>H',sockets[-1].pointers[-1][2:4])[0] if sockets and sockets[-1].pointers else -1)
                page.on('pageerror',lambda error:errors.append(str(error)))
                page.on('console',lambda message:console.append(message.text))
                page.on('request',lambda request:requests.append((request.url,request.post_data)))
                # Exercise the real HTTP session, not a fabricated auth cookie.
                login=context.request.post(app.origin+'/api/login',data={'password':'test-pass'},headers={'Origin':app.origin})
                assert login.status==200
                page.goto(app.origin+'/gateway/vnc.html?autoconnect=1&path=wss://evil.example/')
                try:
                    expect(page.locator('#gateway-state')).to_have_text('官方窗口已连接',timeout=15000)
                except AssertionError:
                    # This test uses synthetic credentials/data exclusively.
                    # Production smoke intentionally never prints such details.
                    print(json.dumps({'synthetic_rfb_diagnostic':True,'errors':errors,'console':console[-12:],
                        'sockets':[{'stage':s.stage,'pending_bytes':len(s.buffer)} for s in sockets],
                        'last_asset_requests':[url for url,_ in requests[-6:]]}))
                    raise
                assert len(sockets)==1 and sockets[0].socket.path=='/gateway/websockify'
                assert not sockets[0].keys
                for width,height in [(320,740),(402,874),(874,402),(1440,900)]:
                    page.set_viewport_size({'width':width,'height':height})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                    box=page.locator('#native-text').bounding_box()
                    assert box['height']>=44 and box['y']+box['height']<=height,box
                page.set_viewport_size({'width':402,'height':874})
                page.locator('#desktop canvas').tap(position={'x':10,'y':10})
                page.wait_for_function('async () => (await window.synthetic_pointer_count()) > 0')
                page.locator('#gateway-zoom').click();expect(page.locator('#gateway-zoom')).to_have_text('适合屏幕')
                canvas=page.locator('#desktop canvas').bounding_box()
                page.mouse.move(canvas['x']+300,canvas['y']+30);page.mouse.down()
                page.mouse.move(canvas['x']+100,canvas['y']+30,steps=5);page.mouse.up()
                page.locator('#desktop canvas').tap(position={'x':10,'y':10})
                page.wait_for_function('async () => (await window.synthetic_pointer_x()) > 100')
                page.locator('#gateway-zoom').click();expect(page.locator('#gateway-zoom')).to_have_text('放大窗口')
                text='Bookkeeper1122!$\\"汉😀 '
                field=page.locator('#native-text');field.fill(text)
                # Composition and phone key events must remain local until Send.
                field.dispatch_event('compositionstart');field.dispatch_event('keydown',{'key':'r','code':'KeyR'})
                page.locator('#text-form').dispatch_event('submit')
                expect(field).to_have_value(text)
                field.dispatch_event('input');field.dispatch_event('keyup',{'key':'r','code':'KeyR'});field.dispatch_event('compositionend')
                assert not sockets[0].keys
                page.locator('#send-text').click()
                expect(page.locator('#input-status')).to_contain_text('已发送一次')
                expect(field).to_have_value('')
                expected=[(ord(char) if ord(char)<=255 else 0x01000000+ord(char),down) for char in text for down in (True,False)]
                # Poll the wire through an ordinary browser expectation, not a sleep.
                page.wait_for_function('async n => (await window.synthetic_key_count()) === n',arg=len(expected))
                assert sockets[0].keys==expected,(sockets[0].keys,expected)
                page.locator('#send-text').click();expect(page.locator('#input-status')).to_contain_text('请输入')
                assert sockets[0].keys==expected
                before=len(expected);page.locator('[data-key="tab"]').click();page.locator('[data-key="enter"]').click()
                page.locator('[data-key="clear"]').click()
                expect(page.locator('#input-status')).to_contain_text('已清空')
                page.wait_for_function('async n => (await window.synthetic_key_count()) === n',arg=before+10)
                assert sockets[0].keys[before:]==[(0xff09,True),(0xff09,False),(0xff0d,True),(0xff0d,False),
                    (0xffe3,True),(0x61,True),(0x61,False),(0xffe3,False),(0xff08,True),(0xff08,False)]
                # Clicking/typing on the canvas cannot use a second keyboard path.
                page.locator('#desktop canvas').dispatch_event('keydown',{'key':'a','code':'KeyA'})
                page.locator('#desktop canvas').dispatch_event('keyup',{'key':'a','code':'KeyA'})
                assert len(sockets[0].keys)==before+10
                field.fill('synthetic-unsent-draft');page.locator('#show-text').check()
                expect(field).to_have_attribute('type','text')
                sockets[0].socket.close()
                expect(page.locator('#gateway-state')).to_have_text('窗口连接已断开')
                expect(field).to_have_value('');expect(field).to_have_attribute('type','password')
                expect(page.locator('#send-text')).to_be_disabled()
                page.locator('#gateway-reconnect').click();expect(page.locator('#gateway-state')).to_have_text('官方窗口已连接')
                assert len(sockets)==2 and not sockets[1].keys
                assert text not in '\n'.join(console)
                assert all(text not in url and (body is None or text not in body) for url,body in requests)
                assert page.evaluate('localStorage.length === 0 && sessionStorage.length === 0')
                assert not errors,errors
                context.close();browser.close()
                print(f'{name}: actual noVNC + synthetic RFB, native composition, exact repeated text, paired keys, no replay/storage/logging, mobile sizing PASS')
    finally:server.shutdown();server.server_close();thread.join()


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--vendor',type=Path,required=True)
    run(parser.parse_args().vendor.resolve())
