"""Per-room allowlisted browser extensions. No arbitrary URL or package uploads."""
import base64
import hashlib
import io
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import urllib.request
import urllib.parse
import zipfile
from pathlib import Path, PurePosixPath
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa, ec, padding
from cryptography.exceptions import InvalidSignature

CATALOG = {
    "adblock": {"firefox": ("uBlock Origin","ublock-origin","uBlock0@raymondhill.net"), "chromium": ("uBlock Origin Lite","ddkjiahejlhfcafbddmgiahcphecmpfh")},
    "darkreader": {"firefox": ("Dark Reader","darkreader","addon@darkreader.org"), "chromium": ("Dark Reader","eimadpbcbfnmbkopoojfekhnkhdbieeh")},
}
CATALOG["privacybadger"]={"firefox":("Privacy Badger","privacy-badger17","jid1-MnnxcxisBPnSXQ@jetpack"),"chromium":("Privacy Badger","pkehgijcmpdhfbdbbnkijodmdjhbjlgp")}
LIMIT=64*1024*1024
import threading
_progress=threading.local()
def catalogue(kind):
    return [{"key":k,"name":v[kind][0]} for k,v in CATALOG.items() if kind in v]

def read_json(path, default):
    try: return json.loads(path.read_text())
    except (OSError, ValueError): return default

def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        name=f.name
        try: f.write(data)
        except BaseException:
            os.unlink(name)
            raise
    try: os.replace(name,path)
    finally:
        if os.path.exists(name): os.unlink(name)

def download(url, hosts):
    def allowed(u):
        p=urllib.parse.urlsplit(u)
        return p.scheme=="https" and p.hostname in hosts and p.port in (None,443)
    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            if not allowed(newurl): raise ValueError("Unexpected download redirect")
            return super().redirect_request(req,fp,code,msg,headers,newurl)
    if not allowed(url): raise ValueError("Unexpected download host")
    req=urllib.request.Request(url,headers={"User-Agent":"FlyWatcher/0.1 extension manager"})
    with urllib.request.build_opener(Redirect()).open(req,timeout=12) as r:
        total=int(r.headers.get("Content-Length") or 0)
        chunks=[]; received=0
        while True:
            chunk=r.read(65536)
            if not chunk: break
            received+=len(chunk)
            if received>LIMIT: raise ValueError("Package exceeds size limit")
            chunks.append(chunk)
            callback=getattr(_progress,"callback",None)
            if callback: callback(received,total)
        payload=b"".join(chunks)
    if len(payload)>LIMIT: raise ValueError("Package exceeds size limit")
    return payload

def archive_check(z):
    items=z.infolist()
    if len(items)>20000 or sum(i.file_size for i in items)>256*1024*1024:
        raise ValueError("Package exceeds extraction limit")
    for i in items:
        p=PurePosixPath(i.filename)
        if p.is_absolute() or ".." in p.parts or "\\" in i.filename or stat.S_ISLNK(i.external_attr>>16):
            raise ValueError("Unsafe archive member")

def firefox_package(spec):
    _,slug,expected=spec
    hosts={"addons.mozilla.org","addons.cdn.mozilla.net"}
    meta=json.loads(download("https://addons.mozilla.org/api/v5/addons/addon/"+slug+"/",hosts))
    if meta["guid"]!=expected: raise ValueError("Firefox add-on identity mismatch")
    file=meta["current_version"]["file"]
    payload=download(file["url"],hosts)
    if file["hash"]!="sha256:"+hashlib.sha256(payload).hexdigest(): raise ValueError("Firefox package checksum mismatch")
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        archive_check(z)
        m=json.loads(z.read("manifest.json"))
        actual=(m.get("browser_specific_settings") or m.get("applications") or {}).get("gecko",{}).get("id")
        if actual!=expected: raise ValueError("Firefox manifest identity mismatch")
    return payload

def fields(blob):
    # Minimal bounded protobuf reader for the length-delimited CRX3 fields.
    def varint(pos):
        n=0
        for shift in range(0,70,7):
            if pos>=len(blob): raise ValueError("Truncated CRX header")
            b=blob[pos];pos+=1;n|=(b&127)<<shift
            if not b&128: return n,pos
        raise ValueError("Invalid CRX varint")
    pos=0
    while pos<len(blob):
        tag,pos=varint(pos)
        wire=tag&7
        if wire==2:
            size,pos=varint(pos)
            if size>len(blob)-pos: raise ValueError("Truncated CRX field")
            yield tag>>3,blob[pos:pos+size];pos+=size
        elif wire==0: _,pos=varint(pos)
        elif wire in (1,5): pos+=8 if wire==1 else 4
        else: raise ValueError("Unsupported CRX field")
        if pos>len(blob): raise ValueError("Truncated CRX field")

def verify_crx(blob, extension_id):
    if len(blob)<12 or blob[:4]!=b"Cr24": raise ValueError("Not a CRX package")
    version,size=struct.unpack_from("<II",blob,4)
    if version!=3 or size>1024*1024 or size>len(blob)-12: raise ValueError("Invalid CRX3 header")
    header=list(fields(blob[12:12+size]))
    archive=blob[12+size:]
    signed=next((v for k,v in header if k==10000),None)
    if signed is None: raise ValueError("Missing signed CRX header")
    expected=bytes.fromhex(extension_id.translate(str.maketrans("abcdefghijklmnop","0123456789abcdef")))
    if dict(fields(signed)).get(1)!=expected: raise ValueError("CRX identity mismatch")
    message=b"CRX3 SignedData\x00"+struct.pack("<I",len(signed))+signed+archive
    for kind,proof in header:
        if kind not in (2,3): continue
        p=dict(fields(proof));key=p.get(1,b"");signature=p.get(2,b"")
        if hashlib.sha256(key).digest()[:16]!=expected: continue
        try:
            public=serialization.load_der_public_key(key)
            if kind==2 and isinstance(public,rsa.RSAPublicKey):
                public.verify(signature,message,padding.PKCS1v15(),hashes.SHA256())
            elif kind==3 and isinstance(public,ec.EllipticCurvePublicKey):
                public.verify(signature,message,ec.ECDSA(hashes.SHA256()))
            else: continue
            return archive,key
        except (ValueError,InvalidSignature): continue
    raise ValueError("CRX developer signature verification failed")

def chromium_package(spec, target):
    _,eid=spec
    version=re.search(r"\d+\.\d+\.\d+\.\d+",subprocess.check_output(["chromium","--version"],text=True,timeout=5)).group()
    query=urllib.parse.urlencode({"response":"redirect","prodversion":version,"acceptformat":"crx3","x":"id="+eid+"&installsource=ondemand&uc"})
    payload=download("https://clients2.google.com/service/update2/crx?"+query,{"clients2.google.com","clients2.googleusercontent.com","clients.google.com","edgedl.me.gvt1.com","dl.google.com","chrome.google.com","chromewebstore.google.com"})
    archive,key=verify_crx(payload,eid)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        work=Path(tmp)/"package";work.mkdir()
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            archive_check(z);z.extractall(work)
        manifest=work/"manifest.json"
        m=json.loads(manifest.read_text())
        if m.get("manifest_version")!=3: raise ValueError("Only Manifest V3 is supported")
        m["key"]=base64.b64encode(key).decode()
        manifest.write_text(json.dumps(m))
        # Store-managed metadata is not permitted in unpacked extensions.
        if (work/"_metadata").is_dir(): shutil.rmtree(work/"_metadata")
        os.replace(work,target)

def prepare(kind, directory, selected):
    """Run only while this room browser is stopped. Fail open for viewing."""
    profile=directory/"profile"
    managed=directory/"fw-extensions"
    managed.mkdir(parents=True,exist_ok=True)
    status={}
    paths=[]
    owned_path=managed/"firefox-owned.json"
    owned=read_json(owned_path,[])
    if not isinstance(owned,list): owned=[]
    if kind=="firefox":
        ext=profile/"extensions";ext.mkdir(exist_ok=True)
        # Retire the known managed SponsorBlock XPI, retaining a rollback copy.
        retired="sponsorBlocker@ajay.app"
        if retired in owned:
            dest=ext/(retired+".xpi")
            if dest.exists(): os.replace(dest,managed/(retired+".xpi"))
            owned.remove(retired)
            write_atomic(owned_path,json.dumps(owned).encode())
        for k,specs in CATALOG.items():
            spec=specs[kind];eid=spec[2];dest=ext/(eid+".xpi")
            if k not in selected and eid in owned:
                try:
                    if dest.exists():
                        backup=managed/(eid+".xpi")
                        os.replace(dest,backup)
                    owned.remove(eid)
                    write_atomic(owned_path,json.dumps(owned).encode())
                except OSError: status[k]="Removal failed"
        if selected:
            prefs=profile/"user.js"
            original=prefs.read_bytes() if prefs.exists() else b""
            marker=b'// Fly Watcher: enable profile-sideloaded signed add-ons\nuser_pref("extensions.autoDisableScopes", 0);\n'
            if marker not in original:
                write_atomic(prefs,original+b"\n"+marker)
    for k in selected:
        try:
            spec=CATALOG[k][kind]
            if kind=="firefox":
                eid=spec[2];dest=profile/"extensions"/(eid+".xpi")
                if dest.exists() and eid not in owned:
                    status[k]="Existing add-on; not modified";continue
                if not dest.exists():
                    backup=managed/(eid+".xpi")
                    if backup.exists(): payload=backup.read_bytes()
                    else: payload=firefox_package(spec)
                    write_atomic(dest,payload)
                if eid not in owned:
                    owned.append(eid)
                    write_atomic(owned_path,json.dumps(owned).encode())
                status[k]="Staged; waiting for Firefox"
            else:
                target=managed/spec[1]
                if not target.exists(): chromium_package(spec,target)
                if not (target/"manifest.json").is_file(): raise ValueError("Missing cached manifest")
                paths.append(str(target))
                status[k]="Staged; waiting for Chromium"
        except Exception as exc:
            status[k]="Error: "+type(exc).__name__+": "+str(exc)[:180]
    args=["--load-extension="+",".join(paths)] if paths else []
    return args,status

def inspect(kind,directory,selected,prepared):
    """Profile registry is an observation, not proof of filtering effectiveness."""
    profile=directory/"profile"
    result={}
    if kind=="firefox":
        reg=read_json(profile/"extensions.json",{})
        entries={a.get("id"):a for a in reg.get("addons",[]) if isinstance(a,dict)}
    else:
        entries={}
        for name in ("Preferences","Secure Preferences"):
            reg=read_json(profile/"Default"/name,{})
            entries.update(reg.get("extensions",{}).get("settings",{}))
    for k in CATALOG:
        if k not in selected:
            result[k]=prepared.get(k,"Not selected")
            continue
        label=prepared.get(k,"Pending browser startup")
        if label.startswith("Error:"): result[k]=label;continue
        spec=CATALOG[k][kind];eid=spec[2] if kind=="firefox" else spec[1]
        item=entries.get(eid)
        if kind=="firefox" and item:
            label="Active (profile registry)" if item.get("active") else "Installed but inactive"
        elif kind=="chromium" and item and label.startswith("Staged"):
            label="Registered in profile; verify in chrome://extensions"
        result[k]=label
    return result
