"""Persistent single-container configuration and supervised TURN process."""
import asyncio
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import time
from pathlib import Path
from pydantic import BaseModel, Field
from typing import Literal

ROOT=Path(os.getenv("DATA_DIR","data"))
FILE=ROOT/"deployment.json"
CODE=ROOT/"setup-code"
CONFIG=Path("/tmp/fw-runtime/turnserver.conf")
process=None
lock=asyncio.Lock()
status={"state":"disabled","restarts":0,"error":None}
stopping=False
next_start=0

class Network(BaseModel):
    enabled: bool=False
    local_ip: str=""
    public_host: str=Field(default="",max_length=253)
    public_ip: str=""
    port: int=Field(default=3478,ge=1024,le=65535)
    relay_min: int=Field(default=49160,ge=1024,le=65535)
    relay_max: int=Field(default=49200,ge=1024,le=65535)
    gpu: Literal["auto","cpu","h264_qsv","h264_nvenc"]="auto"

def atomic(path,payload):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+"."+secrets.token_hex(8))
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    try:
        with os.fdopen(fd,"w") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)

def addresses():
    try:
        rows=json.loads(subprocess.check_output(["ip","-j","-4","addr","show","up"],timeout=3))
        return sorted({a["local"] for r in rows for a in r.get("addr_info",[]) if a.get("scope")=="global" and not r.get("ifname","").startswith(("docker","veth"))})
    except (OSError,ValueError,subprocess.SubprocessError): return []

def load():
    return json.loads(FILE.read_text()) if FILE.exists() else {}

def save(d):
    atomic(FILE,json.dumps(d,indent=2))

def initialize(digest):
    if FILE.exists():
        if setup_required() and not CODE.exists(): atomic(CODE,secrets.token_urlsafe(24))
        return
    old=os.getenv("SUPER_ADMIN_PASSWORD","")
    n=Network(enabled=bool(os.getenv("TURN_PUBLIC_HOST") and os.getenv("TURN_PUBLIC_IP") and os.getenv("TURN_SECRET")),local_ip=os.getenv("TURN_LOCAL_HOST",""),public_host=os.getenv("TURN_PUBLIC_HOST",""),public_ip=os.getenv("TURN_PUBLIC_IP",""))
    d={"network":n.model_dump(),"secret":os.getenv("TURN_SECRET") or secrets.token_hex(32),"admin_hash":digest(old) if old else ""}
    save(d)
    if not old and not CODE.exists(): atomic(CODE,secrets.token_urlsafe(24))
    if old: CODE.unlink(missing_ok=True)

def setup_required():
    return not bool(load().get("admin_hash"))

def validate(n):
    web_port=int(os.getenv("FW_WEB_PORT","8790"))
    if not n.enabled: return
    if n.local_ip:
        local=ipaddress.IPv4Address(n.local_ip)
        if str(local) not in addresses(): raise ValueError("Local IP must be assigned to an available interface")
    if n.public_ip:
        public=ipaddress.IPv4Address(n.public_ip)
        if not public.is_global: raise ValueError("Public IPv4 address must be globally routable")
    if n.public_host and not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?",n.public_host): raise ValueError("Enter a hostname or IPv4 address without scheme or port")
    if n.relay_max<n.relay_min+15 or n.relay_max-n.relay_min>4095: raise ValueError("Relay range must contain 16 to 4096 ports")
    if n.relay_min<=n.port<=n.relay_max or n.relay_min<=web_port<=n.relay_max or n.port==web_port: raise ValueError("TURN ports must not overlap the web port or each other")
    if n.enabled and not all((n.local_ip,n.public_host,n.public_ip)): raise ValueError("Remote streaming requires local IP, public hostname/IP and public IPv4 address")

def network():
    return Network.model_validate(load().get("network",{}))

def turn_values():
    d=load();n=Network.model_validate(d.get("network",{}))
    if not n.enabled or status["state"]!="running": return None
    return n,d["secret"]

def render(n,secret):
    # Peer ACL retains the tested local server exception. No TCP relay, CLI or TLS listener.
    lines=["no-cli","no-tls","no-dtls","no-ipv6-relay","fingerprint","use-auth-secret","static-auth-secret="+secret,"realm=fly-watcher",
           "listening-ip="+n.local_ip,"relay-ip="+n.local_ip,"external-ip="+n.public_ip+"/"+n.local_ip,
           "listening-port="+str(n.port),"min-port="+str(n.relay_min),"max-port="+str(n.relay_max),"no-tcp-relay","no-multicast-peers","user-quota=4","total-quota=32","max-bps=1000000","log-file=stdout","userdb=/var/lib/turn/turndb","relay-threads=2","pidfile=/tmp/fw-runtime/turnserver.pid"]
    # Preserve prior ACLs; local exception needed for direct server-side ICE.
    for ip in ("0.0.0.0-0.255.255.255","10.0.0.0-10.255.255.255","127.0.0.0-127.255.255.255","169.254.0.0-169.254.255.255","172.16.0.0-172.31.255.255","192.168.0.0-192.168.255.255","100.64.0.0-100.127.255.255","224.0.0.0-255.255.255.255","::-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff","192.0.0.0-192.0.0.255","198.18.0.0-198.19.255.255"):
        lines.append("denied-peer-ip="+ip)
    lines.append("allowed-peer-ip="+n.local_ip)
    return "\n".join(lines)+"\n"

async def stop():
    global process
    p=process;process=None
    if p and p.returncode is None:
        p.terminate()
        try: await asyncio.wait_for(p.wait(),5)
        except asyncio.TimeoutError:
            p.kill();await p.wait()
    status.update(state="disabled",error=None)

async def start():
    global process,next_start
    n=network()
    if not n.enabled: return
    try:
        await asyncio.to_thread(validate,n)
        secret=load()["secret"]
        if not re.fullmatch(r"[A-Za-z0-9_+/=.-]{16,256}",secret): raise ValueError("Imported TURN secret is invalid; rotate credentials")
        atomic(CONFIG,render(n,secret))
        process=await asyncio.create_subprocess_exec("turnserver","-c",str(CONFIG),stdout=None,stderr=None)
        await asyncio.sleep(.6)
        if process.returncode is not None: raise RuntimeError(f"TURN exited ({process.returncode}); check container logs, assigned local IP and TCP/UDP port {n.port}")
        try:
            reader,writer=await asyncio.wait_for(asyncio.open_connection(n.local_ip,n.port),3)
            writer.close();await writer.wait_closed()
        except (OSError,asyncio.TimeoutError) as e:
            raise RuntimeError(f"TURN TCP listener unavailable at {n.local_ip}:{n.port}; check port conflicts and container logs") from e
        status.update(state="running",error=None)
    except Exception as e:
        if process and process.returncode is None:
            await stop()
        status.update(state="error",error=str(e)[:200])
        next_start=time.monotonic()+15

async def supervise():
    global next_start
    while True:
        async with lock:
            if not setup_required() and network().enabled and not stopping and (process is None or process.returncode is not None) and time.monotonic()>=next_start:
                status["restarts"]+=1
                await start()
        await asyncio.sleep(3)

async def apply(n,rotate=False):
    global stopping,next_start
    await asyncio.to_thread(validate,n)
    async with lock:
        d=load();d["network"]=n.model_dump()
        if rotate: d["secret"]=secrets.token_hex(32)
        save(d)
        stopping=False;next_start=0
        await stop()
        await start()

async def shutdown():
    async with lock: await stop()

async def control(action):
    global stopping,next_start
    async with lock:
        if action=="stop":
            stopping=True
            await stop()
            status["state"]="stopped"
        else:
            stopping=False;next_start=0
            await stop()
            await start()

async def test_turn():
    n=network()
    if status["state"]!="running": return {"ok":False,"detail":"TURN is not running"}
    try:
        reader,writer=await asyncio.wait_for(asyncio.open_connection(n.local_ip,n.port),3)
        writer.close();await writer.wait_closed()
        return {"ok":True,"detail":"Local TCP listener reachable; public UDP relay requires a remote playback test."}
    except (OSError,asyncio.TimeoutError): return {"ok":False,"detail":"Local TCP listener unreachable"}

def health():
    n=network()
    return {"network":n.model_dump(),"turn":dict(status),"addresses":addresses(),"setup_required":setup_required(),"web_port":int(os.getenv("FW_WEB_PORT","8790"))}
