import os, secrets, sqlite3, hashlib, hmac, time, re, signal
from pathlib import Path
from fastapi import FastAPI, HTTPException, Header, Request, WebSocket, WebSocketDisconnect, BackgroundTasks
from fastapi.responses import FileResponse, Response
from browser import Manager
from streaming import ice_servers
from hardware import detect
import diagnostics
import extensions
import maintenance
import administration
import recovery
import deployment
import ldap_auth
from fastapi.responses import RedirectResponse
import branding
import browser_management
import json
import asyncio
from pydantic import BaseModel, Field
from typing import Literal
from urllib.parse import urlsplit
from websockets.exceptions import ConnectionClosed
from starlette.websockets import WebSocketState

app = FastAPI(title="Fly Watcher", version="0.1.0-dev.6.2", docs_url=None, redoc_url=None)
data = Path(os.getenv("DATA_DIR", "data"))
data.mkdir(parents=True, exist_ok=True)
db = sqlite3.connect(data / "rooms.db", check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS rooms(id TEXT PRIMARY KEY, name TEXT, browser TEXT, user_hash TEXT, admin_hash TEXT);
CREATE TABLE IF NOT EXISTS branding_config(scope TEXT PRIMARY KEY, config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS theme_library(id TEXT PRIMARY KEY, name TEXT NOT NULL, config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS server_limits(id INTEGER PRIMARY KEY CHECK(id=1), config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stopped_rooms(room TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS browser_settings(room TEXT PRIMARY KEY, config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS browser_bookmarks(room TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, url TEXT NOT NULL, PRIMARY KEY(room,id));
CREATE TABLE IF NOT EXISTS server_appearance(id INTEGER PRIMARY KEY CHECK(id=1), config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS extension_defaults(id INTEGER PRIMARY KEY, selected TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS extension_safe_mode(room TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS room_extensions(room TEXT PRIMARY KEY, selected TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS public_rooms(room TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS room_settings(room TEXT PRIMARY KEY, visibility TEXT NOT NULL DEFAULT 'listed', capacity INTEGER NOT NULL DEFAULT 8, archived INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS encoder_preferences(room TEXT PRIMARY KEY, encoder TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS quality(room TEXT PRIMARY KEY, height INTEGER NOT NULL, fps INTEGER NOT NULL, bitrate INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS chat(id INTEGER PRIMARY KEY, room TEXT, username TEXT, message TEXT, created REAL);
""")
sessions, controls, attempts = {}, {}, {}
ldap_sessions=ldap_auth.Sessions()
LDAP_COOKIE='fw_directory'
def ldap_config():
    return ldap_auth.Config.model_validate(deployment.load().get('ldap',{}))
def directory_account(request):
    return ldap_sessions.get(request.cookies.get(LDAP_COOKIE))
def directory_session_valid(s):
    if not ldap_config().enabled: return True
    if s.get('emergency_admin'): return s.get('dashboard_token') in admin_sessions and admin_sessions[s['dashboard_token']]>time.time()
    return ldap_sessions.get(s.get('directory_token')) is not None

manager = Manager(data)
PUBLIC_ORIGIN = os.getenv("FW_PUBLIC_ORIGIN","").rstrip("/")
def origin_ok(origin, host, scheme):
    if not origin:
        return True
    return origin == (PUBLIC_ORIGIN or f"{scheme}://{host}")

@app.middleware("http")
async def security(request: Request, call_next):
    if request.method not in ("GET","HEAD","OPTIONS") and not origin_ok(request.headers.get("origin"),request.headers.get("host"),request.url.scheme):
        return Response("Origin denied",status_code=403)
    # LDAP is an additional gate; existing room and administrator checks remain.
    path=request.url.path
    if ldap_config().enabled:
        exempt=path in ('/health','/version','/setup/status','/setup','/login','/auth/login','/auth/status','/auth/logout','/administration','/administration/login') or path.startswith('/administration/')
        # Administration routes retain their existing separate dashboard token checks.
        if not exempt and not directory_account(request):
            emergency=sessions.get(request.headers.get('x-session',''))
            if not (emergency and emergency.get('emergency_admin') and directory_session_valid(emergency)):
                if path=='/': return RedirectResponse('/login',status_code=303)
                return Response('Directory login required',status_code=401,headers={'Cache-Control':'no-store'})
    # Bound JSON bodies without changing the existing API.
    if request.method == "POST":
        try:
            size=int(request.headers.get("content-length","0"))
        except ValueError:
            return Response(status_code=400)
        if size>(recovery.MAX_BYTES if request.url.path=="/administration/recovery/import" else branding.MAX_UPLOAD if request.url.path=="/administration/branding/upload" else 131072):
            return Response(status_code=413)
    response=await call_next(request)
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["X-Frame-Options"]="DENY"
    response.headers["Referrer-Policy"]="no-referrer"
    response.headers["Permissions-Policy"]="camera=(), microphone=(), geolocation=()"
    response.headers["Cache-Control"]="no-store"
    response.headers["Content-Security-Policy"]="default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    return response

@app.on_event("startup")
async def startup():
    deployment.initialize(digest)
    app.state.backup_scheduler=asyncio.create_task(backup_schedule())
    server_limits()
    app.state.turn_supervisor=asyncio.create_task(deployment.supervise())
    await asyncio.to_thread(detect)
    async def reaper():
        while True:
            await asyncio.sleep(30)
            if not backup_busy: await manager.cleanup()
            now=time.time()
            ldap_sessions.purge()
            for rid in {s['room'] for s in sessions.values() if s['expires']<=now or not directory_session_valid(s)}:
                await disconnect_members(rid,lambda t,s:s['expires']<=now or not directory_session_valid(s))
            for key,(start,count) in list(attempts.items()):
                if start<now-60: attempts.pop(key,None)
    app.state.reaper=asyncio.create_task(reaper())
    app.state.monitor=asyncio.create_task(diagnostics.sample(manager))
    async def check_updates():
        while True:
            await asyncio.to_thread(maintenance.check_all)
            await asyncio.sleep(86400)
    app.state.extension_checks=asyncio.create_task(check_updates())
@app.on_event("shutdown")
async def shutdown():
    app.state.backup_scheduler.cancel()
    await asyncio.gather(app.state.backup_scheduler,return_exceptions=True)
    app.state.turn_supervisor.cancel()
    await asyncio.gather(app.state.turn_supervisor,return_exceptions=True)
    await deployment.shutdown()
    app.state.reaper.cancel()
    app.state.monitor.cancel()
    app.state.extension_checks.cancel()
    await asyncio.gather(app.state.reaper,app.state.monitor,return_exceptions=True)
    for r in list(manager.rooms.values()):
        async with r.lock: await r.stop()

def digest(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + ":" + hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384,r=8,p=1).hex()
def super_password(password):
    expected=deployment.load().get('admin_hash','')
    return bool(expected) and matches(password,expected)

def matches(password, value):
    return hmac.compare_digest(digest(password,value.split(":")[0]),value)
def room(rid):
    row = db.execute("SELECT * FROM rooms WHERE id=?",(rid,)).fetchone()
    if not row: raise HTTPException(404,"Room not found")
    return row
def authenticate(token):
    s = sessions.get(token or "")
    if not s or s["expires"] < time.time() or not directory_session_valid(s) or not db.execute("SELECT 1 FROM rooms WHERE id=?",(s["room"],)).fetchone() or settings(s["room"])["archived"]:
        raise HTTPException(401,"Session expired")
    return s
def rate(request):
    key = request.client.host if request.client else "unknown"
    now = time.time()
    if len(attempts)>10000:
        for k in list(attempts):
            if attempts[k][0] < now-60: attempts.pop(k,None)
    if key not in attempts and len(attempts)>=10000: raise HTTPException(429,"Too many requests")
    start, count = attempts.get(key,(now,0))
    if now-start>=60: start,count=now,0
    if count>=12: raise HTTPException(429,"Try again in a minute")
    attempts[key]=(start,count+1)
def settings(rid):
    row=db.execute("SELECT visibility,capacity,archived FROM room_settings WHERE room=?",(rid,)).fetchone()
    return dict(row) if row else {"visibility":"listed","capacity":8,"archived":0}

def occupants(rid):
    now=time.time()
    return [s for s in sessions.values() if s["room"]==rid and s["expires"]>now and s["seen"]>now-30]

ExtensionKey = Literal['adblock','darkreader','privacybadger']
def default_extensions():
    row=db.execute("SELECT selected FROM extension_defaults WHERE id=1").fetchone()
    return [k for k in json.loads(row["selected"]) if k in extensions.CATALOG] if row else ["adblock"]
def safe_mode(rid):
    return db.execute("SELECT 1 FROM extension_safe_mode WHERE room=?",(rid,)).fetchone() is not None
def effective_extensions(rid):
    return [] if safe_mode(rid) else extension_selection(rid)

class Create(BaseModel):
    name: str = Field(min_length=1,max_length=80)
    browser: str
    user_password: str = Field(default="",max_length=128)
    admin_password: str = Field(max_length=128)
    create_password: str = Field(max_length=128)
    visibility: Literal["listed","unlisted"] = "listed"
    capacity: int = Field(default=8,ge=1,le=8)
    extensions: list[ExtensionKey] = Field(default_factory=lambda:default_extensions(),max_length=3)
class Join(BaseModel):
    username: str = Field(min_length=1,max_length=40)
    password: str = Field(default="",max_length=128)
class Chat(BaseModel):
    message: str = Field(min_length=1,max_length=1000)
class Control(BaseModel):
    action: str
    target: str | None = None

@app.get("/")
async def index(): return FileResponse(Path(__file__).with_name("index.html"))
@app.get("/health")
async def health(): return {"status":"ok","boot_id":boot_id,"streaming":True,"turn":deployment.status["state"],"setup_required":deployment.setup_required()}
@app.get("/rooms")
async def rooms():
    return directory(False)

def directory(all_rooms):
    result=[]
    for r in db.execute("SELECT id,name,browser FROM rooms"):
        q=settings(r["id"])
        if q["archived"] or (not all_rooms and q["visibility"]!="listed"): continue
        result.append({"id":r["id"],"name":r["name"],"browser":r["browser"],"occupancy":len(occupants(r["id"])),"capacity":q["capacity"],"visibility":q["visibility"],"password_required":db.execute("SELECT 1 FROM public_rooms WHERE room=?",(r["id"],)).fetchone() is None,"thumbnail":public_assets(r["id"]).get(r["id"]+"-thumbnail") })
    return result

class SuperDirectory(BaseModel):
    password: str = Field(max_length=128)

@app.post("/rooms/super-directory")
async def super_directory(body:SuperDirectory,request:Request):
    rate(request)
    if not super_password(body.password): raise HTTPException(403,"Invalid server administrator password")
    return directory(True)
@app.post("/rooms")
async def create(body:Create,request:Request):
    rate(request)
    if not super_password(body.create_password):
        raise HTTPException(403,"Server administrator password required")
    if not body.admin_password: raise HTTPException(400,"Administrator password is required")
    if body.browser not in ("firefox","chromium") or body.user_password==body.admin_password:
        raise HTTPException(400,"Choose a browser and distinct passwords")
    rid=secrets.token_hex(8)
    db.execute("INSERT INTO rooms VALUES(?,?,?,?,?)",(rid,body.name,body.browser,digest(body.user_password),digest(body.admin_password)))
    db.execute("INSERT INTO room_settings VALUES(?,?,?,0)",(rid,body.visibility,body.capacity))
    db.execute("INSERT INTO encoder_preferences VALUES(?,?)",(rid,deployment.network().gpu))
    db.execute("INSERT INTO room_extensions VALUES(?,?)",(rid,json.dumps(list(dict.fromkeys(body.extensions)))))
    if not body.user_password: db.execute("INSERT INTO public_rooms VALUES(?)",(rid,))
    db.commit()
    return {"id":rid}
@app.post("/rooms/{rid}/join")
async def join(rid:str,body:Join,request:Request):
    rate(request)
    r=room(rid)
    account=directory_account(request) if ldap_config().enabled else None
    if ldap_config().enabled and not account: raise HTTPException(401,"Directory login required")
    super_admin=(account["role"]=="admin") if account else super_password(body.password)
    admin=(account["role"] in ("admin","moderator")) if account else super_admin or matches(body.password,r["admin_hash"])
    user=matches(body.password,r["user_hash"])
    if not (admin or user): raise HTTPException(403,"Invalid password")
    if room_stopped(rid) or (not super_admin and server_limits()["maintenance"]): raise HTTPException(503,"Room temporarily unavailable")
    if settings(rid)["archived"]: raise HTTPException(404,"Room unavailable")
    if not admin and len(occupants(rid))>=settings(rid)["capacity"]: raise HTTPException(409,"Room full")
    if len(sessions)>=512: raise HTTPException(503,"Session capacity reached")
    token=secrets.token_urlsafe(32)
    sessions[token]={"id":secrets.token_hex(8),"room":rid,"username":body.username,"admin":admin,"super_admin":super_admin,"expires":time.time()+86400,"seen":time.time()}
    if account:
        sessions[token].update(username=account["display_name"],directory_token=request.cookies.get(LDAP_COOKIE),role=account["role"])
    return {"token":token}
class Quality(BaseModel):
    height: Literal[480,720,1080] = 720
    fps: Literal[15,30,60] = 30
    bitrate: int = Field(default=3000,ge=500,le=3000)
    encoder: Literal["auto","cpu","h264_nvenc","h264_qsv"] = "auto"

def quality(rid):
    row=db.execute("SELECT height,fps,bitrate FROM quality WHERE room=?",(rid,)).fetchone()
    mode=db.execute("SELECT encoder FROM encoder_preferences WHERE room=?",(rid,)).fetchone()
    return {**(dict(row) if row else {"height":720,"fps":30,"bitrate":3000}),"encoder":mode["encoder"] if mode else "auto"}

def state(rid):
    return controls.setdefault(rid,{"owner":None,"locked":False,"shared":False})
@app.get("/state")
async def get_state(x_session:str|None=Header(None)):
    s=authenticate(x_session)
    s["seen"]=time.time()
    rid=s["room"]
    users=[{k:v[k] for k in ("id","username","admin")} for v in sessions.values() if v["room"]==rid and v["seen"]>time.time()-15 and v["expires"]>time.time()]
    c=state(rid)
    if c["owner"] not in {u["id"] for u in users}: c["owner"]=None
    messages=[dict(r) for r in db.execute("SELECT username,message,created FROM chat WHERE room=? ORDER BY id DESC LIMIT 100",(rid,))]
    r=room(rid)
    return {"room":{"id":rid,"name":r["name"],"browser":r["browser"],**settings(rid)},"me":{**{k:s[k] for k in ("id","username","admin")},"super_admin":s.get("super_admin",False)},"users":users,"control":c,"chat":messages[::-1],"streaming":True,"quality":quality(rid),"hardware":list(detect())}
@app.post("/chat")
async def chat(body:Chat,x_session:str|None=Header(None)):
    s=authenticate(x_session)
    if s.get("role")=="viewer": raise HTTPException(403,"Viewer cannot chat")
    if time.time()-s.get("last_chat",0)<0.5: raise HTTPException(429,"Slow down")
    s["last_chat"]=time.time()
    db.execute("INSERT INTO chat(room,username,message,created) VALUES(?,?,?,?)",(s["room"],s["username"],body.message,time.time()))
    db.commit()
    return {"ok":True}
@app.post("/control")
async def control(body:Control,x_session:str|None=Header(None)):
    s=authenticate(x_session)
    s["seen"]=time.time()
    if s.get("role")=="viewer": raise HTTPException(403,"Viewer cannot control")
    c=state(s["room"])
    if c["owner"] is not None and not any(v["room"]==s["room"] and v["id"]==c["owner"] and v["expires"]>time.time() and v["seen"]>time.time()-30 for v in sessions.values()):
        c["owner"]=None
    action=body.action
    if action=="take" and (s["admin"] or (not c["locked"] and c["owner"] in (None,s["id"]))):
        c["owner"]=s["id"]
    elif action=="release" and c["owner"]==s["id"]: c["owner"]=None
    elif s["admin"] and action in ("lock","unlock","shared","exclusive","revoke","grant"):
        if action=="lock": c.update(locked=True,shared=False,owner=s["id"])
        elif action=="unlock": c["locked"]=False
        elif action=="shared": c.update(shared=True,locked=False)
        elif action=="exclusive": c["shared"]=False
        elif action=="revoke": c.update(owner=None,shared=False)
        elif action=="grant":
            if not any(v["id"]==body.target and v["room"]==s["room"] and v["seen"]>time.time()-15 for v in sessions.values()):
                raise HTTPException(400,"Participant unavailable")
            c.update(owner=body.target,locked=False,shared=False)
    else:
        if action=="take":
            raise HTTPException(403,"Room control is locked by an administrator" if c["locked"] else "Another viewer has control. Ask them to release it or ask an administrator.")
        raise HTTPException(403,"Control denied")
    return {**c,"me":s["id"],"can_input":allowed(s)}
@app.post("/leave")
async def leave(x_session:str|None=Header(None)):
    s=authenticate(x_session)
    c=state(s["room"])
    if c["owner"]==s["id"]: c["owner"]=None
    sessions.pop(x_session,None)
    return {"ok":True}

class BrowserInput(BaseModel):
    kind: str
    x: float = Field(default=0,ge=-1,le=1,allow_inf_nan=False)
    y: float = Field(default=0,ge=-1,le=1,allow_inf_nan=False)
    delta: float = Field(default=0,ge=-10000,le=10000,allow_inf_nan=False)
    scroll_steps: int = Field(default=3,ge=1,le=10)
    button: int = Field(default=1,ge=1,le=3)
    key: str = Field(default="",max_length=40)
    text: str = Field(default="",max_length=500)
def allowed(s):
    if s.get("role")=="viewer": return False
    c=state(s["room"])
    return c["owner"]==s["id"] or (c["shared"] and not c["locked"])
# Remove retired extension choices without changing any other room settings.
with db:
    for entry in db.execute("SELECT room,selected FROM room_extensions").fetchall():
        previous=json.loads(entry["selected"])
        selected=[k for k in previous if k in extensions.CATALOG]
        if selected!=previous:
            db.execute("UPDATE room_extensions SET selected=? WHERE room=?",(json.dumps(selected),entry["room"]))

def extension_selection(rid):
    row=db.execute("SELECT selected FROM room_extensions WHERE room=?",(rid,)).fetchone()
    return [k for k in json.loads(row["selected"]) if k in extensions.CATALOG] if row else []

def runtime_for(s):
    r=room(s["room"])
    if room_stopped(r["id"]): raise HTTPException(503,"Room stopped by server administrator")
    if r["id"] not in manager.rooms and diagnostics.protection(): raise HTTPException(503,"Server memory pressure; try again later")
    if r["id"] not in manager.rooms and len(manager.rooms)>=server_limits()["max_rooms"]: raise HTTPException(503,"Active room limit reached")
    try:
        runtime=manager.get(r["id"],r["browser"],quality(r["id"]),effective_extensions(r["id"]))
        runtime.browser_settings=browser_config(r["id"])
        return runtime
    except RuntimeError as e: raise HTTPException(503,str(e))
@app.post("/browser/quality")
async def set_quality(body:Quality,x_session:str|None=Header(None)):
    s=authenticate(x_session)
    if not s["admin"]: raise HTTPException(403,"Admin required")
    runtime=runtime_for(s)
    new=body.model_dump()
    async with runtime.lock:
        if new!=runtime.quality:
            if new["height"]!=runtime.quality["height"]:
                await runtime.stop()
            else:
                await runtime.stream.close()
            runtime.quality=new
            db.execute("INSERT OR REPLACE INTO quality(room,height,fps,bitrate) VALUES(?,?,?,?)",(s["room"],new["height"],new["fps"],new["bitrate"]))
            db.execute("INSERT OR REPLACE INTO encoder_preferences VALUES(?,?)",(s["room"],new["encoder"]))
            db.commit()
            runtime.frame=b""
    return {"quality":new}

@app.get("/browser/frame")
async def frame(x_session:str|None=Header(None)):
    s=authenticate(x_session)
    s["seen"]=time.time()
    runtime=runtime_for(s)
    try: jpeg=await runtime.capture()
    except Exception as e:
        import logging
        logging.getLogger("uvicorn.error").exception("Browser frame capture failed")
        raise HTTPException(503,"Browser capture failed; inspect server logs")
    return Response(jpeg,media_type="image/jpeg",headers={"Cache-Control":"no-store"})
@app.post("/browser/input")
async def browser_input(body:BrowserInput,x_session:str|None=Header(None)):
    s=authenticate(x_session)
    if not allowed(s): raise HTTPException(403,"Browser control denied")
    runtime=runtime_for(s)
    try:
        async with runtime.lock:
            await runtime.ensure()
            if not allowed(s): raise HTTPException(403,"Browser control denied")
            await runtime.input(body)
    except ValueError as e: raise HTTPException(400,str(e))
    except RuntimeError as e: raise HTTPException(503,str(e))
    return {"ok":True}
class ClipboardRequest(BaseModel):
    action: Literal["paste","copy","read"]
    text: str = Field(default="",max_length=16384)

@app.post("/browser/clipboard")
async def browser_clipboard(body:ClipboardRequest,x_session:str|None=Header(None)):
    s=authenticate(x_session)
    if not allowed(s): raise HTTPException(403,"Take control first")
    runtime=runtime_for(s)
    try:
        async with runtime.lock:
            await runtime.ensure()
            if not allowed(authenticate(x_session)): raise HTTPException(403,"Browser control denied")
            text=await runtime.clipboard(body.action,body.text)
            if not allowed(authenticate(x_session)): raise HTTPException(403,"Browser control denied")
            return {"text":text}
    except ValueError as e: raise HTTPException(400,str(e))
    except RuntimeError as e: raise HTTPException(503,str(e))

@app.post("/browser/restart")
async def browser_restart(x_session:str|None=Header(None)):
    s=authenticate(x_session)
    if not s["admin"]: raise HTTPException(403,"Admin required")
    runtime=runtime_for(s)
    try:
        async with runtime.lock:
            await runtime.stop()
            await runtime.ensure()
    except RuntimeError as e: raise HTTPException(503,str(e))
    return {"ok":True}

class Offer(BaseModel):
    sdp: str = Field(max_length=100000)
    type: str
    profile: Literal["room","high","balanced","low","minimum"] = "room"

@app.get("/browser/ice")
async def browser_ice(x_session:str|None=Header(None)):
    s=authenticate(x_session)
    return Response(__import__("json").dumps({"iceServers":ice_servers(s["id"],browser=True)}),media_type="application/json",headers={"Cache-Control":"no-store"})

@app.post("/browser/offer")
async def browser_offer(body:Offer,x_session:str|None=Header(None)):
    s=authenticate(x_session)
    if body.type!="offer": raise HTTPException(400,"Expected offer")
    runtime=runtime_for(s)
    try:
        async with runtime.lock:
            await runtime.ensure()
            if diagnostics.protection() and not any(v==s["id"] for v in runtime.stream.identities.values()): raise HTTPException(503,"Server memory pressure; try again later")
            return await asyncio.wait_for(runtime.stream.offer(body,lambda: sessions.get(x_session) is s and s["expires"]>time.time() and directory_session_valid(s),s["id"]),timeout=60)
    except HTTPException:
        raise
    except Exception as e:
        import logging
        logging.getLogger("uvicorn.error").exception("WebRTC negotiation failed")
        raise HTTPException(503,"WebRTC negotiation failed; see server logs")

@app.websocket("/browser/input-ws")
async def input_ws(ws:WebSocket):
    scheme="https" if ws.url.scheme=="wss" else "http"
    if not origin_ok(ws.headers.get("origin"),ws.headers.get("host"),scheme):
        await ws.close(code=1008)
        return
    await ws.accept()
    token=None
    try:
        token=await asyncio.wait_for(ws.receive_text(),5)
        authenticate(token)
        await ws.send_json({"ready":True})
        while True:
            raw=await ws.receive_text()
            if backup_busy: break
            if len(raw)>4096: break
            try:
                s=authenticate(token)
                body=BrowserInput.model_validate_json(raw)
                if not allowed(s): raise HTTPException(403,"Browser control denied")
                runtime=runtime_for(s)
                async with runtime.lock:
                    if backup_busy: break
                    if not allowed(authenticate(token)): raise HTTPException(403,"Browser control denied")
                    await runtime.ensure()
                    if not allowed(authenticate(token)): raise HTTPException(403,"Browser control denied")
                    await runtime.input(body)
                await ws.send_json({"ok":True})
            except (WebSocketDisconnect, ConnectionClosed, OSError):
                break
            except HTTPException as e:
                await ws.send_json({"error":str(e.detail)[:160]})
            except Exception:
                await ws.send_json({"error":"Input failed"})
    except (WebSocketDisconnect,ConnectionClosed,OSError,asyncio.TimeoutError,HTTPException):
        pass
    finally:
        try:
            if ws.application_state==WebSocketState.CONNECTED: await ws.close()
        except (RuntimeError,WebSocketDisconnect,ConnectionClosed,OSError): pass

class ViewerMetrics(BaseModel):
    jitter_ms: float | None = Field(default=None,ge=0,le=60000,allow_inf_nan=False)
    video_buffer_ms: float | None = Field(default=None,ge=0,le=60000,allow_inf_nan=False)
    audio_buffer_ms: float | None = Field(default=None,ge=0,le=60000,allow_inf_nan=False)
    connect_ms: float | None = Field(default=None,ge=0,le=300000,allow_inf_nan=False)
    dropped_frames: int | None = Field(default=None,ge=0,le=2147483647)
    fps: float | None = Field(default=None,ge=0,le=240,allow_inf_nan=False)
    width: int | None = Field(default=None,ge=0,le=8192)
    height: int | None = Field(default=None,ge=0,le=8192)
    bitrate_mbps: float | None = Field(default=None,ge=0,le=1000,allow_inf_nan=False)
    loss_percent: float | None = Field(default=None,ge=0,le=100,allow_inf_nan=False)
    rtt_ms: float | None = Field(default=None,ge=0,le=60000,allow_inf_nan=False)
    local_path: Literal["host","srflx","prflx","relay"] | None = None
    remote_path: Literal["host","srflx","prflx","relay"] | None = None

@app.post("/monitor/viewer")
async def viewer_metrics(body:ViewerMetrics,x_session:str|None=Header(None)):
    s=authenticate(x_session)
    now=time.monotonic()
    if now-s.get("metrics_at",0)>=3:
        s["metrics"]=body.model_dump()
        s["metrics_at"]=now
    return {"ok":True}

def monitor_admin(token):
    s=authenticate(token)
    if not s["admin"]: raise HTTPException(403,"Admin required")
    return s

@app.get("/monitor")
async def monitor(x_session:str|None=Header(None)):
    s=monitor_admin(x_session)
    return await diagnostics.snapshot(manager,s["room"],sessions)

@app.get("/monitor/download")
async def monitor_download(x_session:str|None=Header(None)):
    s=monitor_admin(x_session)
    report=await diagnostics.snapshot(manager,s["room"],sessions)
    return Response(diagnostics.archive(report),media_type="application/zip",headers={"Content-Disposition":"attachment; filename=fly-watcher-diagnostics.zip"})

class RoomEdit(BaseModel):
    name: str = Field(min_length=1,max_length=80)
    visibility: Literal["listed","unlisted"]
    capacity: int = Field(ge=1,le=8)
class PasswordChange(BaseModel):
    current_admin_password: str = Field(max_length=128)
    user_password: str = Field(default="",max_length=128)
    admin_password: str = Field(max_length=128)
class Kick(BaseModel):
    target: str = Field(max_length=32)
class ArchiveRoom(BaseModel):
    current_admin_password: str = Field(max_length=128)
    confirm_name: str = Field(max_length=80)

@app.post("/room/manage")
async def manage_room(body:RoomEdit,x_session:str|None=Header(None)):
    s=monitor_admin(x_session)
    rid=s["room"]
    db.execute("UPDATE rooms SET name=? WHERE id=?",(body.name,rid))
    db.execute("INSERT OR REPLACE INTO room_settings VALUES(?,?,?,0)",(rid,body.visibility,body.capacity))
    db.commit()
    return {"ok":True}

async def disconnect_members(rid, predicate):
    ids=set()
    for token,s in list(sessions.items()):
        if s["room"]==rid and predicate(token,s):
            ids.add(s["id"])
            sessions.pop(token,None)
    if state(rid)["owner"] in ids: state(rid)["owner"]=None
    runtime=manager.rooms.get(rid)
    if runtime:
        async with runtime.lock:
            for pc,identity in list(runtime.stream.identities.items()):
                if identity in ids: await runtime.stream.close_peer(pc)

@app.post("/room/kick")
async def kick_member(body:Kick,x_session:str|None=Header(None)):
    s=monitor_admin(x_session)
    target=next((v for v in sessions.values() if v["room"]==s["room"] and v["id"]==body.target),None)
    if not target or target["admin"]: raise HTTPException(400,"Only regular viewers can be removed")
    await disconnect_members(s["room"],lambda t,v:v["id"]==body.target)
    return {"ok":True}

@app.post("/room/passwords")
async def change_passwords(body:PasswordChange,request:Request,x_session:str|None=Header(None)):
    s=monitor_admin(x_session)
    rate(request)
    rid=s["room"]
    if not (matches(body.current_admin_password,room(rid)["admin_hash"]) or (s.get("super_admin") and super_password(body.current_admin_password))): raise HTTPException(403,"Invalid administrator password")
    if not body.admin_password: raise HTTPException(400,"Administrator password is required")
    if body.user_password==body.admin_password: raise HTTPException(400,"Use distinct passwords")
    db.execute("UPDATE rooms SET user_hash=?,admin_hash=? WHERE id=?",(digest(body.user_password),digest(body.admin_password),rid))
    db.execute("DELETE FROM public_rooms WHERE room=?",(rid,))
    if not body.user_password: db.execute("INSERT INTO public_rooms VALUES(?)",(rid,))
    db.commit()
    await disconnect_members(rid,lambda t,v:t!=x_session)
    return {"ok":True}

@app.post("/room/archive")
async def archive_room(body:ArchiveRoom,request:Request,x_session:str|None=Header(None)):
    s=monitor_admin(x_session)
    rate(request)
    rid=s["room"]
    r=room(rid)
    if body.confirm_name!=r["name"] or not (matches(body.current_admin_password,r["admin_hash"]) or (s.get("super_admin") and super_password(body.current_admin_password))):
        raise HTTPException(403,"Confirmation failed")
    q=settings(rid)
    db.execute("INSERT OR REPLACE INTO room_settings VALUES(?,?,?,1)",(rid,q["visibility"],q["capacity"]))
    db.commit()
    await disconnect_members(rid,lambda t,v:True)
    runtime=manager.rooms.get(rid)
    if runtime:
        async with runtime.lock:
            await runtime.stop()
            manager.rooms.pop(rid,None)
    return {"ok":True}

class RestoreRoom(BaseModel):
    room_id: str = Field(pattern=r"^[a-f0-9]{16}$")
    admin_password: str = Field(max_length=128)

@app.post("/room/restore")
async def restore_room(body:RestoreRoom,request:Request):
    rate(request)
    r=room(body.room_id)
    if not super_password(body.admin_password): raise HTTPException(403,"Server administrator password required")
    db.execute("UPDATE room_settings SET archived=0 WHERE room=?",(body.room_id,))
    db.commit()
    return {"ok":True}

class DirectoryDelete(BaseModel):
    password: str = Field(max_length=128)
    confirm_name: str = Field(max_length=80)

@app.post("/rooms/{rid}/delete")
async def directory_delete(rid:str,body:DirectoryDelete,request:Request):
    rate(request)
    if not super_password(body.password): raise HTTPException(403,"Invalid server administrator password")
    r=room(rid)
    if body.confirm_name!=r["name"]: raise HTTPException(409,"Room name changed; refresh and confirm again")
    # Remove the room from service, but keep the profile directory on disk.
    # No filesystem removal is performed by the web application.
    with db:
        for table in ("room_settings","public_rooms","quality","encoder_preferences","chat","room_extensions","extension_safe_mode","browser_settings","browser_bookmarks","stopped_rooms"):
            db.execute(f"DELETE FROM {table} WHERE room=?",(rid,))
        db.execute("DELETE FROM rooms WHERE id=?",(rid,))
    await disconnect_members(rid,lambda t,v:True)
    runtime=manager.rooms.get(rid)
    if runtime:
        async with runtime.lock:
            await runtime.stop()
            manager.rooms.pop(rid,None)
    controls.pop(rid,None)
    return {"ok":True}

class ExtensionSettings(BaseModel):
    selected: list[ExtensionKey] = Field(max_length=3)

@app.get("/room/extensions")
async def get_extensions(x_session:str|None=Header(None)):
    s=monitor_admin(x_session)
    rid=s["room"]
    r=room(rid)
    selected=extension_selection(rid)
    runtime=manager.rooms.get(rid)
    prepared=dict(runtime.extension_status) if runtime else {}
    report=await asyncio.to_thread(extensions.inspect,r["browser"],data/"profiles"/rid,selected,prepared)
    return {"catalogue":extensions.catalogue(r["browser"]),"selected":selected,"status":report,"safe_mode":safe_mode(rid),"versions":maintenance.report(r["browser"],data/"profiles"/rid),"job":dict(maintenance.jobs.get(rid,{}))}

@app.post("/room/extensions")
async def set_extensions(body:ExtensionSettings,x_session:str|None=Header(None)):
    s=monitor_admin(x_session)
    rid=s["room"]
    r=room(rid)
    selected=list(dict.fromkeys(body.selected))
    if any(k not in {e["key"] for e in extensions.catalogue(r["browser"])} for k in selected):
        raise HTTPException(400,"Incompatible extension")
    runtime=manager.rooms.get(rid)
    if runtime:
        async with runtime.lock:
            authenticate(x_session)
            await runtime.stop()
            db.execute("INSERT OR REPLACE INTO room_extensions VALUES(?,?)",(rid,json.dumps(selected)))
            db.commit()
            runtime.selected_extensions=[] if safe_mode(rid) else selected
            runtime.extension_status={}
    else:
        db.execute("INSERT OR REPLACE INTO room_extensions VALUES(?,?)",(rid,json.dumps(selected)))
        db.commit()
    return {"ok":True,"selected":selected}

@app.get("/extension-defaults")
async def get_defaults():
    return {"selected":default_extensions()}
class DefaultsEdit(ExtensionSettings):
    password: str = Field(max_length=128)
@app.post("/extension-defaults")
async def edit_defaults(body:DefaultsEdit,request:Request):
    rate(request)
    if not super_password(body.password): raise HTTPException(403,"Server administrator required")
    db.execute("INSERT OR REPLACE INTO extension_defaults VALUES(1,?)",(json.dumps(list(dict.fromkeys(body.selected))),))
    db.commit()
    return {"ok":True}

class MaintenanceRequest(BaseModel):
    action: Literal["update","reinstall","rollback","clear","backup","restore","safe_on","safe_off","select","report"]
    key: ExtensionKey | None = None
    backup: str | None = Field(default=None,max_length=32)
    selected: list[ExtensionKey] = Field(default_factory=list,max_length=3)
    password: str = Field(default="",max_length=128)

def maintenance_report(rid):
    r=room(rid);directory=data/"profiles"/rid
    return {"catalogue":extensions.catalogue(r["browser"]),"selected":extension_selection(rid),"safe_mode":safe_mode(rid),"versions":maintenance.report(r["browser"],directory),"backups":maintenance.backups(data/"profile-backups"/rid),"job":dict(maintenance.jobs.get(rid,{}))}

async def perform_maintenance(rid,body):
    r=room(rid)
    if settings(rid)["archived"]: raise HTTPException(409,"Restore the room first")
    if body.action=="report": return maintenance_report(rid)
    if maintenance.jobs.get(rid,{}).get("running"): raise HTTPException(409,"Maintenance already running")
    if body.action in ("update","reinstall","rollback","clear") and not body.key: raise HTTPException(400,"Select extension")
    if body.action in ("update","reinstall","rollback") and body.key not in extension_selection(rid): raise HTTPException(400,"Enable extension first")
    if body.action=="clear" and body.key in extension_selection(rid): raise HTTPException(400,"Deselect extension before clearing cache")
    directory=data/"profiles"/rid
    root=data/"profile-backups"/rid
    job={"running":True,"stage":"Preparing","received":0,"total":0}
    maintenance.jobs[rid]=job
    runtime=None
    try:
        # Reserve the room runtime even when idle, so new joins cannot race maintenance.
        runtime=manager.get(rid,r["browser"],quality(rid),effective_extensions(rid))
        async with runtime.lock:
            room(rid)
            await runtime.stop()
            runtime.last_used=time.monotonic()
            if body.action in ("update","reinstall","rollback","clear"):
                await asyncio.to_thread(maintenance.change,r["browser"],directory,body.key,body.action,job)
            elif body.action=="backup":
                job["stage"]="Backing up profile"
                await asyncio.to_thread(maintenance.snapshot,directory,root)
            elif body.action=="restore":
                job["stage"]="Restoring profile"
                await asyncio.to_thread(maintenance.restore,directory,root,body.backup)
            elif body.action in ("safe_on","safe_off"):
                if body.action=="safe_on": db.execute("INSERT OR IGNORE INTO extension_safe_mode VALUES(?)",(rid,))
                else: db.execute("DELETE FROM extension_safe_mode WHERE room=?",(rid,))
                db.commit()
            elif body.action=="select":
                db.execute("INSERT OR REPLACE INTO room_extensions VALUES(?,?)",(rid,json.dumps(list(dict.fromkeys(body.selected)))))
                db.commit()
            runtime.selected_extensions=effective_extensions(rid)
            runtime.extension_status={}
        job["stage"]="Complete"
    except Exception as e:
        job["stage"]="Error";job["error"]=str(e)[:180]
        raise HTTPException(409,job["error"])
    finally: job["running"]=False
    return maintenance_report(rid)

@app.post("/room/maintenance")
async def room_maintenance(body:MaintenanceRequest,x_session:str|None=Header(None)):
    s=monitor_admin(x_session)
    if body.action in ("backup","restore") and not s.get("super_admin"): raise HTTPException(403,"Super administrator required for profile recovery")
    return await perform_maintenance(s["room"],body)

@app.post("/rooms/{rid}/maintenance")
async def lobby_maintenance(rid:str,body:MaintenanceRequest,request:Request):
    rate(request)
    if not super_password(body.password): raise HTTPException(403,"Server administrator required")
    return await perform_maintenance(rid,body)

class AppearancePreferences(BaseModel):
    theme: Literal["original","amoled","ocean","ghost","crimson","light","system"] = "original"
    accent: str | None = Field(default=None,pattern=r"^#[0-9a-fA-F]{6}$")
    background: str | None = Field(default=None,pattern=r"^#[0-9a-fA-F]{6}$")
    panel: str | None = Field(default=None,pattern=r"^#[0-9a-fA-F]{6}$")
    font: int = Field(default=14,ge=12,le=20)
    density: Literal["compact","comfortable"] = "comfortable"
    sidebar: int = Field(default=320,ge=260,le=480)

class ServerAppearance(BaseModel):
    name: str = Field(default="Fly Watcher",min_length=1,max_length=60)
    tagline: str = Field(default="Shared browsing",max_length=100)
    mark: str = Field(default="FW",max_length=4)
    preferences: AppearancePreferences = Field(default_factory=AppearancePreferences)

class ServerAppearanceEdit(ServerAppearance):
    password: str = Field(max_length=128)

@app.get("/appearance")
async def get_appearance():
    row=db.execute("SELECT config FROM server_appearance WHERE id=1").fetchone()
    if row:
        return ServerAppearance.model_validate_json(row["config"]).model_dump()
    return ServerAppearance().model_dump()

@app.post("/appearance")
async def save_appearance(body:ServerAppearanceEdit,request:Request):
    rate(request)
    if not super_password(body.password): raise HTTPException(403,"Server administrator required")
    config=ServerAppearance.model_validate(body.model_dump(exclude={"password"}))
    if not config.name.strip(): raise HTTPException(400,"Server name cannot be blank")
    db.execute("INSERT OR REPLACE INTO server_appearance VALUES(1,?)",(config.model_dump_json(),))
    db.commit()
    return config.model_dump()

def browser_config(rid):
    row=db.execute("SELECT config FROM browser_settings WHERE room=?",(rid,)).fetchone()
    return {**browser_management.DEFAULT,**json.loads(row["config"])} if row else dict(browser_management.DEFAULT)

class BrowserSettings(BaseModel):
    homepage: str = Field(default="https://example.com",max_length=2048)
    restore_tabs: bool = False
    private: bool = False

class BrowserAction(BaseModel):
    action: Literal["new","close","next","previous","switch","reopen","duplicate","zoom_in","zoom_out","zoom_reset","home","open","history","clear_data","read_address"]
    url: str = Field(default="",max_length=2048)
    tab: int = Field(default=1,ge=1,le=9)

class BookmarkEdit(BaseModel):
    action: Literal["save","delete"]
    id: str = Field(default="",max_length=32)
    name: str = Field(default="",max_length=80)
    url: str = Field(default="",max_length=2048)

@app.get("/browser/management")
async def browser_management_state(x_session:str|None=Header(None)):
    s=authenticate(x_session)
    rid=s["room"]
    runtime=manager.rooms.get(rid)
    title=""
    if runtime and not runtime.lock.locked():
        async with runtime.lock:
            title=await browser_management.title(runtime)
    return {"settings":browser_config(rid),"title":title,"bookmarks":[dict(r) for r in db.execute("SELECT id,name,url FROM browser_bookmarks WHERE room=? ORDER BY name COLLATE NOCASE,id",(rid,)).fetchall()]}

@app.post("/browser/management/settings")
async def browser_management_settings(body:BrowserSettings,x_session:str|None=Header(None)):
    s=authenticate(x_session)
    if not s["admin"]: raise HTTPException(403,"Admin required")
    try: browser_management.validate_url(body.homepage)
    except ValueError as e: raise HTTPException(400,str(e))
    if body.private and body.restore_tabs: raise HTTPException(400,"Private rooms cannot restore tabs")
    runtime=runtime_for(s)
    new=body.model_dump()
    async with runtime.lock:
        s=authenticate(x_session)
        if not s["admin"]: raise HTTPException(403,"Admin required")
        if new!=runtime.browser_settings:
            await runtime.stop()
            db.execute("INSERT OR REPLACE INTO browser_settings VALUES(?,?)",(s["room"],json.dumps(new)))
            db.commit()
            runtime.browser_settings=new
    return {"settings":new}

@app.post("/browser/management/action")
async def browser_management_action(body:BrowserAction,x_session:str|None=Header(None)):
    s=authenticate(x_session)
    def check(s):
        if not allowed(s): raise HTTPException(403,"Take control first")
        if body.action in ("history","clear_data") and not s["admin"]: raise HTTPException(403,"Admin required")
    check(s)
    runtime=runtime_for(s)
    try:
        async with runtime.lock:
            check(authenticate(x_session))
            await runtime.ensure()
            check(authenticate(x_session))
            return await browser_management.action(runtime,body.action,body.url,body.tab)
    except ValueError as e: raise HTTPException(400,str(e))
    except RuntimeError as e: raise HTTPException(503,str(e))

@app.post("/browser/management/bookmarks")
async def browser_bookmark(body:BookmarkEdit,x_session:str|None=Header(None)):
    s=authenticate(x_session)
    if not s["admin"]: raise HTTPException(403,"Admin required")
    rid=s["room"]
    if body.action=="delete":
        db.execute("DELETE FROM browser_bookmarks WHERE room=? AND id=?",(rid,body.id))
    else:
        try: browser_management.validate_url(body.url)
        except ValueError as e: raise HTTPException(400,str(e))
        if not body.name.strip(): raise HTTPException(400,"Bookmark name required")
        if body.id:
            if not db.execute("SELECT 1 FROM browser_bookmarks WHERE room=? AND id=?",(rid,body.id)).fetchone(): raise HTTPException(404,"Bookmark not found")
            db.execute("UPDATE browser_bookmarks SET name=?,url=? WHERE room=? AND id=?",(body.name.strip(),body.url,rid,body.id))
        else:
            if db.execute("SELECT COUNT(*) FROM browser_bookmarks WHERE room=?",(rid,)).fetchone()[0]>=100: raise HTTPException(409,"Maximum 100 bookmarks per room")
            db.execute("INSERT INTO browser_bookmarks VALUES(?,?,?,?)",(rid,secrets.token_hex(8),body.name.strip(),body.url))
    db.commit()
    return {"ok":True}

# Super-admin dashboard sessions are independent of room sessions.
admin_sessions={}
def server_limits():
    row=db.execute("SELECT config FROM server_limits WHERE id=1").fetchone()
    config=json.loads(row["config"]) if row else {"maintenance":False,"max_rooms":4}
    manager.limit=config['max_rooms']
    return config
def room_stopped(rid):
    return db.execute("SELECT 1 FROM stopped_rooms WHERE room=?",(rid,)).fetchone() is not None
def dashboard_auth(token):
    now=time.time()
    for key,expiry in list(admin_sessions.items()):
        if expiry<=now: admin_sessions.pop(key,None)
    if not token or token not in admin_sessions: raise HTTPException(401,"Dashboard login required")
    return token

class ServerLimits(BaseModel):
    maintenance: bool=False
    max_rooms: int=Field(default=4,ge=1,le=32)
class DashboardAction(BaseModel):
    action: Literal["start","stop","restart","edit","archive","restore","delete","disconnect","revoke","backup","restore_backup","delete_backup","extensions","update","reinstall","rollback","clear","safe_on","safe_off"]
    room: str=Field(pattern=r"^[a-f0-9]{16}$")
    name: str=Field(default="",max_length=80)
    visibility: Literal["listed","unlisted"]="listed"
    capacity: int=Field(default=8,ge=1,le=8)
    target: str=Field(default="",max_length=32)
    backup: str=Field(default="",max_length=32)
    key: ExtensionKey|None=None
    selected: list[ExtensionKey]=Field(default_factory=list,max_length=3)
    confirm: str=Field(default="",max_length=80)

@app.get("/administration")
async def administration_page():
    return FileResponse(Path(__file__).with_name("administration.html"))

@app.post("/administration/login")
async def dashboard_login(body:SuperDirectory,request:Request):
    rate(request)
    if not super_password(body.password): raise HTTPException(403,"Invalid server administrator password")
    now=time.time()
    for key,expiry in list(admin_sessions.items()):
        if expiry<=now: admin_sessions.pop(key,None)
    if len(admin_sessions)>=32: raise HTTPException(429,"Dashboard session limit reached")
    token=secrets.token_urlsafe(32)
    admin_sessions[token]=now+1800
    administration.event("Dashboard login")
    return {"token":token,"expires_in":1800}

@app.post("/administration/logout")
async def dashboard_logout(x_admin:str|None=Header(None)):
    admin_sessions.pop(x_admin,None)
    return {"ok":True}

async def dashboard_report(include_storage=False):
    rows=[]
    for r in db.execute("SELECT id,name,browser FROM rooms").fetchall():
        rid=r["id"]; runtime=manager.rooms.get(rid)
        perf=(await diagnostics.snapshot(manager,rid,sessions))["room"] if runtime else {}
        peers=perf.get("viewers",[])
        rows.append({**dict(r),**settings(rid),"stopped":room_stopped(rid),
            "running":bool(runtime and runtime.browser and runtime.browser.returncode is None),
            "users":[{k:s[k] for k in ("id","username","admin","super_admin")} for s in occupants(rid)],
            "control":dict(state(rid)),"quality":quality(rid),"peers":peers,"performance":{k:v for k,v in perf.items() if k!="viewers"},
            "extensions":extension_selection(rid),"safe_mode":safe_mode(rid),
            "backups":maintenance.backups(data/"profile-backups"/rid),
            "job":{k:v for k,v in maintenance.jobs.get(rid,{}).items() if k in ("running","stage","received","total")}})
    report={"version":app.version,"uptime_seconds":int(time.monotonic()-administration.STARTED),
            "system":dict(diagnostics.latest),"history":list(diagnostics.history),"hardware":list(detect()),"hardware_probe":dict(diagnostics.PROBE_RESULTS),
            "limits":server_limits(),"recommended_rooms":4,"rooms":rows,"events":list(administration.events)}
    if include_storage: report["storage"]=await asyncio.to_thread(administration.storage,data)
    return report

@app.get("/administration/state")
async def dashboard_state(x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    return await dashboard_report()

@app.get("/administration/storage")
async def dashboard_storage(x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    return await asyncio.to_thread(administration.storage,data)

@app.get("/administration/diagnostics")
async def dashboard_diagnostics(x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    # Do not export room names, IDs, usernames, URLs or raw logs.
    report=await dashboard_report(True)
    report.pop("events",None)
    report["rooms"]=[{k:r[k] for k in ("browser","running","stopped","quality","peers","extensions","safe_mode","performance")} for r in report["rooms"]]
    return Response(diagnostics.archive(report),media_type="application/zip",headers={"Content-Disposition":"attachment; filename=fly-watcher-server-diagnostics.zip"})

@app.post("/administration/limits")
async def dashboard_limits(body:ServerLimits,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    db.execute("INSERT OR REPLACE INTO server_limits VALUES(1,?)",(body.model_dump_json(),))
    db.commit()
    administration.event("Server limits updated")
    return server_limits()

@app.post("/administration/create")
async def dashboard_create(body:Create,request:Request,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    # Reuse established creation validation and password confirmation.
    result=await create(body,request)
    administration.event("Room created")
    return result

@app.post("/administration/action")
async def dashboard_action(body:DashboardAction,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    rid=body.room;r=room(rid);q=settings(rid);action=body.action
    if maintenance.jobs.get(rid,{}).get("running"): raise HTTPException(409,"Room maintenance already running")
    if action in ("archive","delete","restore_backup","delete_backup") and body.confirm!=r["name"]:
        raise HTTPException(409,"Type the exact room name to confirm")
    if q["archived"] and action not in ("restore","delete","edit","delete_backup"):
        raise HTTPException(409,"Restore archived room first")
    if action=="edit":
        if not body.name.strip(): raise HTTPException(400,"Room name required")
        with db:
            db.execute("UPDATE rooms SET name=? WHERE id=?",(body.name.strip(),rid))
            db.execute("INSERT OR REPLACE INTO room_settings VALUES(?,?,?,?)",(rid,body.visibility,body.capacity,q["archived"]))
    elif action=="restore":
        with db: db.execute("UPDATE room_settings SET archived=0 WHERE room=?",(rid,))
    elif action in ("stop","archive","delete"):
        # Gate new joins and runtime allocation before disconnecting current members.
        with db:
            db.execute("INSERT OR IGNORE INTO stopped_rooms VALUES(?)",(rid,))
            if action=="archive": db.execute("INSERT OR REPLACE INTO room_settings VALUES(?,?,?,1)",(rid,q["visibility"],q["capacity"]))
            if action=="delete":
                for table in ("room_settings","public_rooms","quality","encoder_preferences","chat","room_extensions","extension_safe_mode","browser_settings","browser_bookmarks","stopped_rooms"):
                    db.execute(f"DELETE FROM {table} WHERE room=?",(rid,))
                db.execute("DELETE FROM rooms WHERE id=?",(rid,))
        await disconnect_members(rid,lambda t,s:True)
        runtime=manager.rooms.get(rid)
        if runtime:
            async with runtime.lock:
                await runtime.stop()
                manager.rooms.pop(rid,None)
        controls.pop(rid,None)
    elif action in ("start","restart"):
        if rid not in manager.rooms and diagnostics.protection(): raise HTTPException(503,"Server memory pressure; try again later")
        if rid not in manager.rooms and len(manager.rooms)>=server_limits()["max_rooms"]: raise HTTPException(409,"Active room limit reached")
        try:
            runtime=manager.get(rid,r["browser"],quality(rid),effective_extensions(rid))
            async with runtime.lock:
                if action=="restart": await runtime.stop()
                runtime.browser_settings=browser_config(rid)
                await runtime.ensure()
                with db: db.execute("DELETE FROM stopped_rooms WHERE room=?",(rid,))
        except RuntimeError as e: raise HTTPException(503,str(e))
    elif action=="disconnect":
        if not any(s["room"]==rid and s["id"]==body.target for s in sessions.values()): raise HTTPException(404,"Session not found")
        await disconnect_members(rid,lambda t,s:s["id"]==body.target)
    elif action=="revoke":
        state(rid).update(owner=None,shared=False,locked=True)
    elif action=="delete_backup":
        root=data/"profile-backups"/rid
        if body.backup not in maintenance.backups(root): raise HTTPException(404,"Backup not found")
        await asyncio.to_thread(maintenance.remove,root/body.backup)
    else:
        mapped={"restore_backup":"restore","extensions":"select"}.get(action,action)
        if action=="backup":
            usage=await asyncio.to_thread(administration.storage,data)
            if usage["free_bytes"]<1024**3: raise HTTPException(409,"Less than 1 GiB free storage")
        result=await perform_maintenance(rid,MaintenanceRequest(action=mapped,key=body.key,backup=body.backup or None,selected=body.selected))
        administration.event("Room maintenance: "+action)
        return result
    administration.event("Room action: "+action)
    return {"ok":True}

@app.get("/administration/preferences")
async def dashboard_preferences(x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    return {"appearance":await get_appearance(),"extensions":default_extensions()}

class DashboardPreferences(BaseModel):
    appearance: ServerAppearance
    extensions: list[ExtensionKey]=Field(max_length=3)

@app.post("/administration/preferences")
async def dashboard_preferences_save(body:DashboardPreferences,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    if not body.appearance.name.strip(): raise HTTPException(400,"Server name required")
    with db:
        db.execute("INSERT OR REPLACE INTO server_appearance VALUES(1,?)",(body.appearance.model_dump_json(),))
        db.execute("INSERT OR REPLACE INTO extension_defaults VALUES(1,?)",(json.dumps(list(dict.fromkeys(body.extensions))),))
    administration.event("Server appearance and extension defaults updated")
    return {"ok":True}

class BackgroundStyle(BaseModel):
    mode: Literal["solid","image","gradient","dots","grid"]="solid"
    opacity: int=Field(default=35,ge=0,le=100)
    blur: int=Field(default=0,ge=0,le=30)
    position: Literal["center","top","bottom","left","right"]="center"
    scale: Literal["cover","contain","repeat"]="cover"
    color_a: str=Field(default="#0b0e14",pattern=r"^#[0-9a-fA-F]{6}$")
    color_b: str=Field(default="#7967ed",pattern=r"^#[0-9a-fA-F]{6}$")
    angle: int=Field(default=135,ge=0,le=360)

class BrandingConfig(BaseModel):
    background: BackgroundStyle=Field(default_factory=BackgroundStyle)
    login: BackgroundStyle=Field(default_factory=BackgroundStyle)
    welcome: str=Field(default="",max_length=500)
    login_title: str=Field(default="Server administrator login",max_length=100)
    join_title: str=Field(default="Join a room",max_length=100)

class BrandingEdit(BaseModel):
    room: str=Field(default="",max_length=16)
    config: BrandingConfig

class ThemeEdit(BaseModel):
    id: str=Field(default="",max_length=32)
    name: str=Field(min_length=1,max_length=60)
    preferences: AppearancePreferences

class ThemeDelete(BaseModel):
    id: str=Field(pattern=r"^[a-f0-9]{16}$")

class AssetDelete(BaseModel):
    slot: Literal["logo","favicon","lobby","login","background","thumbnail"]
    room: str=Field(default="",max_length=16)

branding_root=data/"branding"
branding_lock=asyncio.Lock()

def branding_config(scope):
    row=db.execute("SELECT config FROM branding_config WHERE scope=?",(scope,)).fetchone()
    return BrandingConfig.model_validate_json(row["config"]).model_dump() if row else BrandingConfig().model_dump()

def branding_scope(rid):
    if rid:
        if not re.fullmatch(r"[a-f0-9]{16}",rid): raise HTTPException(400,"Invalid room ID")
        room(rid)
    return rid or "server"

def branding_key(slot,rid):
    branding_scope(rid)
    try: return branding.asset_key(slot,rid)
    except ValueError as e: raise HTTPException(400,str(e))

def public_assets(scope):
    inv=branding.inventory(branding_root)
    keys=("logo","favicon","lobby","login") if scope=="server" else (scope+"-background",scope+"-thumbnail")
    return {key:inv[key] for key in keys if key in inv}

@app.get("/branding.js")
async def branding_script():
    return FileResponse(Path(__file__).with_name("branding.js"),media_type="application/javascript")

@app.get("/branding")
async def public_branding():
    return {"config":branding_config("server"),"assets":public_assets("server"),
            "themes":[{"id":r["id"],"name":r["name"],"preferences":json.loads(r["config"])} for r in db.execute("SELECT * FROM theme_library ORDER BY name COLLATE NOCASE")]}

@app.get("/branding/room")
async def room_branding(x_session:str|None=Header(None)):
    s=authenticate(x_session)
    return {"config":branding_config(s["room"]),"assets":public_assets(s["room"]),"room":s["room"]}

@app.get("/branding/assets/{key}")
async def branding_asset(key:str,x_session:str|None=Header(None),x_admin:str|None=Header(None)):
    if key not in ("logo","favicon","lobby","login"):
        m=re.fullmatch(r"([a-f0-9]{16})-(background|thumbnail)",key)
        if not m: raise HTTPException(404,"Asset not found")
        rid,slot=m.groups()
        r=room(rid);q=settings(rid)
        # Listed thumbnails may be shown in the public directory. Other room art is authenticated.
        if not (slot=="thumbnail" and q["visibility"]=="listed" and not q["archived"]):
            if x_admin: dashboard_auth(x_admin)
            else:
                s=authenticate(x_session)
                if s["room"]!=rid: raise HTTPException(403,"Room access required")
    path=branding_root/(key+".webp")
    if not path.is_file() or path.is_symlink(): raise HTTPException(404,"Asset not found")
    return FileResponse(path,media_type="image/webp")

@app.get("/administration/branding")
async def dashboard_branding(x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    return {**await public_branding(),"inventory":branding.inventory(branding_root),
            "rooms":[{"id":r["id"],"name":r["name"],"config":branding_config(r["id"])} for r in db.execute("SELECT id,name FROM rooms ORDER BY name")],
            "storage_bytes":branding.usage(branding_root),"storage_limit":branding.MAX_STORAGE}

@app.post("/administration/branding/config")
async def dashboard_branding_config(body:BrandingEdit,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    scope=branding_scope(body.room)
    with db: db.execute("INSERT OR REPLACE INTO branding_config VALUES(?,?)",(scope,body.config.model_dump_json()))
    administration.event("Branding configuration updated")
    return {"ok":True}

@app.post("/administration/branding/upload")
async def dashboard_branding_upload(request:Request,slot:str,room_id:str="",x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    key=branding_key(slot,room_id)
    async with branding_lock:
        raw=bytearray()
        async for chunk in request.stream():
            if len(raw)+len(chunk)>branding.MAX_UPLOAD: raise HTTPException(413,"Image exceeds 4 MiB")
            raw.extend(chunk)
        try:
            payload=await asyncio.to_thread(branding.encode_image,bytes(raw),slot)
            dashboard_auth(x_admin)
            branding_key(slot,room_id)
            await asyncio.to_thread(branding.store,branding_root,key,payload)
        except ValueError as e: raise HTTPException(400,str(e))
    administration.event("Branding image uploaded")
    return {"ok":True,"key":key}

@app.post("/administration/branding/remove")
async def dashboard_branding_remove(body:AssetDelete,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    key=branding_key(body.slot,body.room)
    async with branding_lock:
        (branding_root/(key+".webp")).unlink(missing_ok=True)
    administration.event("Branding image removed")
    return {"ok":True}

@app.post("/administration/branding/theme")
async def dashboard_theme_save(body:ThemeEdit,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    if not body.name.strip(): raise HTTPException(400,"Theme name required")
    if body.id:
        if not db.execute("SELECT 1 FROM theme_library WHERE id=?",(body.id,)).fetchone(): raise HTTPException(404,"Theme not found")
        with db: db.execute("UPDATE theme_library SET name=?,config=? WHERE id=?",(body.name.strip(),body.preferences.model_dump_json(),body.id))
    else:
        if db.execute("SELECT COUNT(*) FROM theme_library").fetchone()[0]>=50: raise HTTPException(409,"Maximum 50 server themes")
        with db: db.execute("INSERT INTO theme_library VALUES(?,?,?)",(secrets.token_hex(8),body.name.strip(),body.preferences.model_dump_json()))
    administration.event("Server theme saved")
    return {"ok":True}

@app.post("/administration/branding/theme/delete")
async def dashboard_theme_delete(body:ThemeDelete,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    with db: db.execute("DELETE FROM theme_library WHERE id=?",(body.id,))
    return {"ok":True}

class DashboardJoin(BaseModel):
    room: str = Field(pattern=r"^[a-f0-9]{16}$")
    username: str = Field(min_length=1,max_length=40)

@app.post("/administration/join")
async def dashboard_join(body:DashboardJoin,request:Request,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    rate(request)
    rid=body.room
    room(rid)
    username=body.username.strip()
    if not username: raise HTTPException(400,"Enter a username")
    if settings(rid)["archived"] or room_stopped(rid): raise HTTPException(409,"Room unavailable")
    runtime=manager.rooms.get(rid)
    if not runtime or not runtime.browser or runtime.browser.returncode is not None:
        raise HTTPException(409,"Start this room before joining")
    if maintenance.jobs.get(rid,{}).get("running"): raise HTTPException(409,"Room maintenance running")
    if len(sessions)>=512: raise HTTPException(503,"Session capacity reached")
    token=secrets.token_urlsafe(32)
    sessions[token]={"id":secrets.token_hex(8),"room":rid,"username":username,"admin":True,"super_admin":True,
                     "expires":admin_sessions[x_admin],"seen":time.time(),"emergency_admin":True,"dashboard_token":x_admin}
    administration.event("Super administrator joined a room")
    return {"token":token}

class SetupRequest(BaseModel):
    code: str=Field(max_length=128)
    password: str=Field(min_length=1,max_length=128)
    network: deployment.Network
    ldap: ldap_auth.Config=Field(default_factory=ldap_auth.Config)

class NetworkEdit(BaseModel):
    network: deployment.Network
    rotate: bool=False

class ServiceAction(BaseModel):
    action: Literal["start","stop","restart","test","gpu_probe"]

@app.get("/setup")
async def setup_page():
    return FileResponse(Path(__file__).with_name("setup.html"))

@app.get("/setup/status")
async def setup_status():
    return {"required":deployment.setup_required(),"addresses":await asyncio.to_thread(deployment.addresses) if deployment.setup_required() else [],"web_port":int(os.getenv("FW_WEB_PORT","8790"))}

@app.post("/setup")
async def setup_install(body:SetupRequest,request:Request):
    rate(request)
    if not deployment.setup_required(): raise HTTPException(409,"Setup already completed")
    try: expected=deployment.CODE.read_text().strip()
    except OSError: raise HTTPException(503,"Setup code unavailable")
    if not hmac.compare_digest(body.code,expected): raise HTTPException(403,"Invalid setup code")
    try: await asyncio.to_thread(deployment.validate,body.network)
    except ValueError as e: raise HTTPException(400,str(e))
    if body.ldap.enabled:
        if not secure_directory_request(request): raise HTTPException(400,"HTTPS required for LDAP setup")
        try: await asyncio.to_thread(ldap_auth.test_connection,body.ldap)
        except Exception: raise HTTPException(400,"LDAP connection or configuration failed")
    # Recheck after validation to prevent two simultaneous setup requests.
    if not deployment.setup_required(): raise HTTPException(409,"Setup already completed")
    d=deployment.load();d["admin_hash"]=digest(body.password);d["network"]=body.network.model_dump();d["ldap"]=body.ldap.model_dump()
    deployment.save(d);deployment.CODE.unlink(missing_ok=True)
    await deployment.apply(body.network)
    return {"ok":True}

@app.get("/administration/deployment")
async def deployment_state(x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    return {**await asyncio.to_thread(deployment.health),"hardware":list(detect()),"hardware_probe":dict(diagnostics.PROBE_RESULTS)}

@app.post("/administration/deployment")
async def deployment_save(body:NetworkEdit,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    try: await deployment.apply(body.network,body.rotate)
    except ValueError as e: raise HTTPException(400,str(e))
    administration.event("Network configuration updated")
    return await asyncio.to_thread(deployment.health)

@app.post("/administration/deployment/service")
async def deployment_service(body:ServiceAction,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    if body.action=="test": return await deployment.test_turn()
    if body.action=="gpu_probe":
        detect.cache_clear()
        return {"hardware":list(await asyncio.to_thread(detect)),"probe":dict(diagnostics.PROBE_RESULTS)}
    await deployment.control(body.action)
    administration.event("TURN service "+body.action)
    return await asyncio.to_thread(deployment.health)

@app.get("/version")
async def build_version():
    return {"version":app.version,"revision":os.getenv("FW_BUILD_SHA","local"),"channel":os.getenv("FW_CHANNEL","unraid")}


# Serialize recovery operations and quiesce live browser processes before copying.
backup_busy=False
restore_restarting=False
boot_id=secrets.token_hex(12)
backup_lock=asyncio.Lock()
active_requests=0
backup_error=""
@app.middleware("http")
async def recovery_gate(request,call_next):
    global active_requests
    path=request.url.path
    if restore_restarting and path not in ("/health","/version"):
        return Response("Restoration restarting",status_code=503,headers={"Retry-After":"5"})
    if path.startswith("/administration/recovery") or path in ("/health","/version"):
        return await call_next(request)
    if backup_busy:
        return Response("Backup maintenance in progress",status_code=503,headers={"Retry-After":"5"})
    active_requests+=1
    try: return await call_next(request)
    finally: active_requests-=1

async def backup_operation(fn,*args):
    global backup_busy
    if backup_lock.locked(): raise HTTPException(409,"Another recovery operation is running")
    async with backup_lock:
        backup_busy=True
        try:
            for _ in range(300):
                if not active_requests: break
                await asyncio.sleep(.1)
            else: raise ValueError("Active requests did not finish; retry")
            for r in list(manager.rooms.values()):
                async with r.lock: await r.stop()
            manager.rooms.clear()
            db.commit()
            # Shield the worker: cancellation must not release the maintenance gate early.
            task=asyncio.create_task(asyncio.to_thread(fn,*args))
            try: return await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
        except Exception as e:
            raise HTTPException(409,str(e)[:200])
        finally: backup_busy=False

async def backup_schedule():
    global backup_error
    while True:
        await asyncio.sleep(60)
        try:
            c=recovery.config(data)
            if c["hours"] and time.time()-c["last"]>=c["hours"]*3600 and not (recovery.vault(data)/"pending.json").exists():
                await backup_operation(recovery.create,data,"server","",True)
                c["last"]=int(time.time())
                recovery.atomic(recovery.vault(data)/"schedule.json",c)
                recovery.prune(data,c["keep"])
                backup_error=""
        except Exception as e: backup_error=str(e)[:200]
        
class BackupCreate(BaseModel):
    scope: Literal["server","room","profile"]="server"
    room: str=Field(default="",max_length=16)
class BackupSchedule(BaseModel):
    hours: int=Field(ge=0,le=720)
    keep: int=Field(ge=1,le=30)
class BackupChoice(BaseModel):
    id: str=Field(pattern=r"^[a-f0-9]{32}$")
    confirm: str=Field(default="",max_length=30)
    auto_restart: bool=True

@app.get("/administration/recovery")
async def recovery_state(x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    root=recovery.vault(data)
    rows=await asyncio.to_thread(recovery.listing,data)
    return {"backups":rows,"schedule":recovery.config(data),"bytes":sum(r["bytes"] for r in rows),"free":recovery.shutil.disk_usage(root).free,"busy":backup_busy,"error":backup_error,"pending":(root/"pending.json").exists(),"rooms":[dict(r) for r in db.execute("SELECT id,name FROM rooms")],"last_restore":json.loads((root/"last-restore.json").read_text()) if (root/"last-restore.json").exists() else None}
@app.post("/administration/recovery/create")
async def recovery_create(body:BackupCreate,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    if body.scope!="server": room(body.room)
    if (recovery.vault(data)/"pending.json").exists(): raise HTTPException(409,"Restart or cancel pending restore first")
    m=await backup_operation(recovery.create,data,body.scope,body.room)
    administration.event("Recovery archive created")
    return {"id":m["id"]}
@app.post("/administration/recovery/schedule")
async def recovery_schedule(body:BackupSchedule,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    if backup_lock.locked(): raise HTTPException(409,"Backup running")
    return recovery.save_config(data,body.hours,body.keep)
@app.get("/administration/recovery/download/{key}")
async def recovery_download(key:str,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    try: p=recovery.path_for(data,key)
    except ValueError as e: raise HTTPException(404,str(e))
    return FileResponse(p,media_type="application/zip",filename="fly-watcher-"+key+".zip")
@app.post("/administration/recovery/verify")
async def recovery_verify(body:BackupChoice,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    try:
        m=await asyncio.to_thread(recovery.verify,recovery.path_for(data,body.id))
        return {k:m[k] for k in ("id","scope","room","created")}
    except Exception as e: raise HTTPException(400,str(e)[:200])
@app.post("/administration/recovery/delete")
async def recovery_delete(body:BackupChoice,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    if backup_lock.locked() or body.confirm!="DELETE": raise HTTPException(409,"Confirmation or idle server required")
    try: recovery.path_for(data,body.id).unlink()
    except ValueError as e: raise HTTPException(404,str(e))
    return {"ok":True}
async def restart_after_restore():
    await asyncio.sleep(1)
    os.kill(os.getpid(),signal.SIGTERM)

@app.post("/administration/recovery/restore")
async def recovery_restore(body:BackupChoice,background_tasks:BackgroundTasks,x_admin:str|None=Header(None)):
    global restore_restarting,backup_busy
    dashboard_auth(x_admin)
    if restore_restarting or (recovery.vault(data)/"pending.json").exists(): raise HTTPException(409,"Restore already pending")
    if body.confirm!="RESTORE": raise HTTPException(400,"Type RESTORE to confirm")
    def prepare():
        recovery.verify(recovery.path_for(data,body.id))
        snapshot=recovery.create(data,recovery=True)
        recovery.stage_restore(data,body.id)
        return {"snapshot":snapshot["id"],"restart_required":True}
    result=await backup_operation(prepare)
    administration.event("Recovery staged; container restart "+("requested" if body.auto_restart else "required"))
    if body.auto_restart:
        # Docker restart policy must be enabled. Respond before requesting graceful shutdown.
        restore_restarting=True
        backup_busy=True
        result.update(auto_restart=True,boot_id=boot_id)
        background_tasks.add_task(restart_after_restore)
    else:
        result["auto_restart"]=False
    return result
@app.post("/administration/recovery/cancel")
async def recovery_cancel(x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    if backup_busy: raise HTTPException(409,"Backup running")
    root=recovery.vault(data); p=root/"pending.json"
    if p.exists():
        j=json.loads(p.read_text())
        if re.fullmatch(r"stage-[0-9a-f]{32}",j["stage"]):
            recovery.shutil.rmtree(root/j["stage"],ignore_errors=True)
        p.unlink()
    return {"ok":True}
@app.post("/administration/recovery/import")
async def recovery_import(request:Request,x_admin:str|None=Header(None)):
    dashboard_auth(x_admin)
    if backup_lock.locked(): raise HTTPException(409,"Backup running")
    async with backup_lock:
        root=recovery.vault(data)
        key=secrets.token_hex(16); tmp=root/(key+".upload")
        try:
            size=0
            with os.fdopen(os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"wb") as out:
                async for chunk in request.stream():
                    size+=len(chunk)
                    if size>recovery.MAX_BYTES or recovery.shutil.disk_usage(root).free<64*1024**2: raise ValueError("Upload exceeds limits or free space")
                    out.write(chunk)
            m=await asyncio.to_thread(recovery.verify,tmp)
            os.replace(tmp,root/(key+".zip"))
            return {"id":key,"scope":m["scope"]}
        except Exception as e: raise HTTPException(400,str(e)[:200])
        finally: tmp.unlink(missing_ok=True)

# Directory credentials must travel over HTTPS; trusted reverse proxy configuration
# is handled by the ASGI server, not arbitrary client-supplied forwarding headers.
def secure_directory_request(request):
    return request.url.scheme=="https"

class DirectoryLogin(BaseModel):
    username: str=Field(min_length=1,max_length=128)
    password: str=Field(min_length=1,max_length=1024,repr=False)

@app.get("/login")
async def directory_login_page():
    if not ldap_config().enabled: return RedirectResponse("/")
    return FileResponse(Path(__file__).with_name("login.html"))

@app.get("/auth/status")
async def directory_status(request:Request):
    a=directory_account(request)
    return {"enabled":ldap_config().enabled,"account":{k:a[k] for k in ("display_name","username","role")} if a else None}

@app.post("/auth/login")
async def directory_login(body:DirectoryLogin,request:Request):
    rate(request)
    if not ldap_config().enabled: raise HTTPException(404,"Directory login disabled")
    if not secure_directory_request(request): raise HTTPException(400,"HTTPS required")
    config=ldap_config()
    try:
        a=await asyncio.to_thread(ldap_auth.identity,config,body.username,body.password)
        if config!=ldap_config(): raise ldap_auth.DirectoryError("Configuration changed")
        token=ldap_sessions.create(a)
    except Exception: raise HTTPException(401,"Directory authentication failed")
    previous=request.cookies.get(LDAP_COOKIE)
    if previous:
        ldap_sessions.revoke(previous)
        for rid in {s["room"] for s in sessions.values() if s.get("directory_token")==previous}:
            await disconnect_members(rid,lambda t,s:s.get("directory_token")==previous)
    response=Response(json.dumps({"ok":True}),media_type="application/json")
    response.set_cookie(LDAP_COOKIE,token,max_age=1800,secure=True,httponly=True,samesite="strict",path="/")
    return response

@app.post("/auth/logout")
async def directory_logout(request:Request):
    token=request.cookies.get(LDAP_COOKIE)
    if token:
        ldap_sessions.revoke(token)
        for rid in {s["room"] for s in sessions.values() if s.get("directory_token")==token}:
            await disconnect_members(rid,lambda t,s:s.get("directory_token")==token)
    response=Response('{"ok":true}',media_type="application/json")
    response.delete_cookie(LDAP_COOKIE,path="/",secure=True,httponly=True,samesite="strict")
    return response
