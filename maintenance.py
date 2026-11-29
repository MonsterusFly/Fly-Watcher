"""Extension maintenance and server-local recovery snapshots."""
import extensions as ex
import os, shutil, time, tempfile, zipfile, json, re
from pathlib import Path
import xml.etree.ElementTree as ET
from urllib.parse import urlencode
from collections import deque
latest={}
jobs={}
def package_path(kind,directory,key):
    spec=ex.CATALOG[key][kind]
    return directory/"profile"/"extensions"/(spec[2]+".xpi") if kind=="firefox" else directory/"fw-extensions"/spec[1]
def version(path):
    try:
        if path.is_dir(): m=json.loads((path/"manifest.json").read_text())
        else:
            with zipfile.ZipFile(path) as z: m=json.loads(z.read("manifest.json"))
        return str(m["version"])
    except Exception: return None
def check_all():
    for kind in ("firefox","chromium"):
        for key,entry in ex.CATALOG.items():
            try:
                spec=entry[kind]
                if kind=="firefox":
                    m=json.loads(ex.download("https://addons.mozilla.org/api/v5/addons/addon/"+spec[1]+"/",{"addons.mozilla.org","addons.cdn.mozilla.net"}))
                    if m["guid"]!=spec[2]: raise ValueError("Identity mismatch")
                    v=m["current_version"]["version"]
                else:
                    import subprocess
                    ver=re.search(r"\d+\.\d+\.\d+\.\d+",subprocess.check_output(["chromium","--version"],text=True,timeout=5)).group()
                    q=urlencode({"response":"updatecheck","prodversion":ver,"acceptformat":"crx3","x":"id="+spec[1]+"&v=0.0.0.0&uc"})
                    root=ET.fromstring(ex.download("https://clients2.google.com/service/update2/crx?"+q,{"clients2.google.com"}))
                    v=next((n.attrib.get("version") for n in root.iter() if n.tag.split("}")[-1]=="updatecheck" and n.attrib.get("version")),None)
                    if not v: raise ValueError("Store did not report a version")
                latest[(kind,key)]={"available":v,"checked":int(time.time())}
            except Exception as e: latest[(kind,key)]={"available":None,"error":str(e)[:160],"checked":int(time.time())}
def report(kind,directory):
    out={}
    for key in ex.CATALOG:
        p=package_path(kind,directory,key)
        backup=directory/"fw-extensions"/"previous"/key
        cached=directory/"fw-extensions"/(ex.CATALOG[key][kind][2]+".xpi") if kind=="firefox" else p
        out[key]={"installed":version(p),"cached":version(cached),"previous":version(backup),**latest.get((kind,key),{})}
    return out
def copy(src,dest):
    if src.is_dir(): shutil.copytree(src,dest,symlinks=True)
    else: shutil.copy2(src,dest)
def remove(p):
    if p.is_symlink() or p.is_file(): p.unlink()
    elif p.is_dir(): shutil.rmtree(p)
def exchange(source,target,previous):
    # A complete verified package is staged before the current one moves.
    target.parent.mkdir(parents=True,exist_ok=True)
    previous.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        old=Path(tmp)/"old"
        if target.exists(): os.replace(target,old)
        try: os.replace(source,target)
        except BaseException:
            if old.exists(): os.replace(old,target)
            raise
        if old.exists():
            remove(previous)
            shutil.move(str(old),str(previous))
def change(kind,directory,key,action,job):
    managed=directory/"fw-extensions";managed.mkdir(parents=True,exist_ok=True)
    p=package_path(kind,directory,key)
    prev=managed/"previous"/key
    spec=ex.CATALOG[key][kind]
    if kind=="firefox":
        owned=ex.read_json(managed/"firefox-owned.json",[])
        if p.exists() and spec[2] not in owned: raise ValueError("Independently installed extension; not modified")
    if action=="clear":
        if kind=="firefox": remove(managed/(spec[2]+".xpi"))
        elif p.exists(): raise ValueError("Deselect Chromium extension before clearing its cache")
        return
    with tempfile.TemporaryDirectory(dir=managed) as tmp:
        stage=Path(tmp)/"package"
        if action=="rollback":
            if not prev.exists(): raise ValueError("No previous package")
            copy(prev,stage)
        else:
            def progress(n,total):
                job.update(stage="Downloading",received=n,total=total)
            ex._progress.callback=progress
            try:
                if kind=="firefox": stage.write_bytes(ex.firefox_package(spec))
                else: ex.chromium_package(spec,stage)
            finally: ex._progress.callback=None
        job.update(stage="Applying",received=0,total=0)
        exchange(stage,p,prev)
        if kind=="firefox":
            if spec[2] not in owned: owned.append(spec[2])
            ex.write_atomic(managed/"firefox-owned.json",json.dumps(owned).encode())
def snapshot(directory,root):
    src=directory/"profile"
    if not src.is_dir(): raise ValueError("Browser profile not created yet")
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    name=str(time.time_ns())
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage=Path(tmp)/"snapshot"
        shutil.copytree(src,stage,symlinks=True,ignore=shutil.ignore_patterns("SingletonLock","SingletonSocket","SingletonCookie","parent.lock",".parentlock","lock"))
        os.replace(stage,root/name)
    return name
def backups(root):
    if not root.exists(): return []
    return sorted([p.name for p in root.iterdir() if p.is_dir() and not p.is_symlink() and re.fullmatch(r"\d{19}",p.name)],reverse=True)
def restore(directory,root,name):
    if name not in backups(root): raise ValueError("Backup not found")
    recovery=snapshot(directory,root) if (directory/"profile").is_dir() else None
    directory.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        stage=Path(tmp)/"new"
        shutil.copytree(root/name,stage,symlinks=True)
        old=Path(tmp)/"old"
        target=directory/"profile"
        if target.exists(): os.replace(target,old)
        try: os.replace(stage,target)
        except BaseException:
            if old.exists(): os.replace(old,target)
            raise
    return recovery
