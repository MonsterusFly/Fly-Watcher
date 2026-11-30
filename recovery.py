"""Server recovery archives. Only trusted administrator-owned archives may be restored."""
import hashlib, json, os, re, shutil, sqlite3, stat, tempfile, time, uuid, zipfile
from pathlib import Path, PurePosixPath

ROOTS=("rooms.db","deployment.json","branding","profiles","profile-backups","setup-code")
MAX_BYTES=20*1024**3
MAX_FILES=200000
ID=re.compile(r"[0-9a-f]{32}")
ROOM=re.compile(r"[0-9a-f]{16}")
LOCKS={"SingletonLock","SingletonSocket","SingletonCookie","parent.lock",".parentlock","lock"}
def vault(data):
    p=data/"server-backups"
    p.mkdir(mode=0o700,exist_ok=True)
    if p.is_symlink(): raise ValueError("Invalid backup directory")
    return p

def atomic(p,d):
    tmp=p.with_name(p.name+"."+uuid.uuid4().hex)
    try:
        with os.fdopen(os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as f:
            json.dump(d,f); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,p)
    finally: tmp.unlink(missing_ok=True)

def config(data):
    p=vault(data)/"schedule.json"
    return {"hours":0,"keep":5,"last":0,**(json.loads(p.read_text()) if p.exists() else {})}

def save_config(data,hours,keep):
    c=config(data); c.update(hours=hours,keep=keep); atomic(vault(data)/"schedule.json",c); return c

def path_for(data,key):
    if not ID.fullmatch(key): raise ValueError("Invalid backup ID")
    p=vault(data)/(key+".zip")
    if not p.is_file() or p.is_symlink(): raise ValueError("Backup not found")
    return p

def safe_name(name):
    p=PurePosixPath(name)
    if not p.parts or p.is_absolute() or str(p)!=name or "\\" in name or any(x in ("..",".") for x in p.parts) or p.parts[0] not in ROOTS:
        raise ValueError("Unsafe archive path")
    if p.parts[0] in ("rooms.db","deployment.json","setup-code") and len(p.parts)!=1: raise ValueError("Invalid file path")
    return p

def files(root):
    if root.is_symlink(): return
    if root.is_file(): yield root; return
    for folder,dirs,names in os.walk(root,followlinks=False):
        dirs[:]=[n for n in dirs if not (Path(folder)/n).is_symlink()]
        for n in names:
            p=Path(folder)/n
            if n not in LOCKS and not p.is_symlink() and stat.S_ISREG(p.stat().st_mode): yield p

def digest_stream(f,out=None):
    h=hashlib.sha256(); n=0
    while chunk:=f.read(1024*1024):
        n+=len(chunk); h.update(chunk)
        if out is not None: out.write(chunk)
    return h.hexdigest(),n

def database_copy(source,target,room=None):
    with sqlite3.connect(source) as src,sqlite3.connect(target) as dst:
        src.backup(dst)
        if room:
            # Preserve schema and only rows owned by this room, not server-wide secrets.
            for (table,) in dst.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
                q='"'+table.replace('"','""')+'"'
                cols={r[1] for r in dst.execute("PRAGMA table_info("+q+")")}
                if table=="rooms": dst.execute("DELETE FROM rooms WHERE id!=?",(room,))
                elif "room" in cols: dst.execute("DELETE FROM "+q+" WHERE room!=?",(room,))
                elif table=="branding_config": dst.execute("DELETE FROM branding_config WHERE scope!=?",(room,))
                else: dst.execute("DELETE FROM "+q)
            dst.commit()
            dst.execute("VACUUM")
        if dst.execute("PRAGMA quick_check").fetchone()[0]!="ok": raise ValueError("Database integrity check failed")

def create(data,scope="server",room="",automatic=False,recovery=False):
    if scope not in ("server","room","profile") or scope!="server" and not ROOM.fullmatch(room): raise ValueError("Invalid backup scope")
    root=vault(data); key=uuid.uuid4().hex; target=root/(key+".zip")
    with tempfile.TemporaryDirectory(dir=root) as t:
        tmp=Path(t); source_db=tmp/"rooms.db"; entries=[]
        if scope!="profile":
            database_copy(data/"rooms.db",source_db,room if scope=="room" else None)
            entries.append((source_db,"rooms.db"))
        if scope=="server":
            for n in ROOTS[1:]:
                entries.extend((p,p.relative_to(data).as_posix()) for p in files(data/n))
        else:
            for n in (("profiles","profile-backups") if scope=="room" else ("profiles",)):
                entries.extend((p,p.relative_to(data).as_posix()) for p in files(data/n/room))
            if scope=="room":
                entries.extend((p,p.relative_to(data).as_posix()) for p in files(data/"branding") if room in p.name)
        if scope=="profile" and not entries: raise ValueError("No browser profile to back up")
        size=sum(p.stat().st_size for p,n in entries)
        if len(entries)>MAX_FILES or size>MAX_BYTES or shutil.disk_usage(root).free<size+64*1024**2: raise ValueError("Backup exceeds limits or free disk space")
        meta={"format":1,"id":key,"scope":scope,"room":room,"created":int(time.time()),"automatic":automatic,"recovery":recovery,"files":{}}
        archive=tmp/"archive.zip"
        with zipfile.ZipFile(archive,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=3,allowZip64=True) as z:
            for p,n in entries:
                safe_name(n)
                with p.open("rb") as src,z.open(n,"w",force_zip64=True) as dst:
                    h,b=digest_stream(src,dst)
                meta["files"][n]={"sha256":h,"bytes":b}
            z.writestr("manifest.json",json.dumps(meta,separators=(",",":")))
        os.chmod(archive,0o600)
        verify(archive)
        os.replace(archive,target)
    return meta

def verify(path,stage=None):
    with zipfile.ZipFile(path) as z:
        infos=z.infolist()
        names=[i.filename for i in infos]
        if len(names)>MAX_FILES+1 or len(set(names))!=len(names) or "manifest.json" not in names: raise ValueError("Invalid archive index")
        if sum(i.file_size for i in infos)>MAX_BYTES or z.getinfo("manifest.json").file_size>64*1024**2: raise ValueError("Archive exceeds limits")
        m=json.loads(z.read("manifest.json"))
        if m.get("format")!=1 or m.get("scope") not in ("server","room","profile") or not ID.fullmatch(m.get("id","")): raise ValueError("Unsupported backup format")
        room=m.get("room","")
        if m["scope"]!="server" and not ROOM.fullmatch(room): raise ValueError("Invalid room identifier")
        if set(m["files"])!=set(names)-{"manifest.json"}: raise ValueError("Archive manifest mismatch")
        if m["scope"]!="profile" and "rooms.db" not in m["files"]: raise ValueError("Missing database")
        if m["scope"]=="server" and "deployment.json" not in m["files"]: raise ValueError("Missing deployment configuration")
        for i in infos:
            if i.filename=="manifest.json": continue
            p=safe_name(i.filename)
            if i.is_dir() or stat.S_ISLNK(i.external_attr>>16): raise ValueError("Archive links are not supported")
            if m["scope"]!="server":
                allowed=(p.parts[0] in ("profiles","profile-backups") and len(p.parts)>2 and p.parts[1]==room) or (m["scope"]=="room" and (i.filename=="rooms.db" or p.parts[0]=="branding" and room in p.name))
                if not allowed: raise ValueError("Unexpected room archive path")
            with z.open(i) as src:
                if stage is None: h,n=digest_stream(src)
                else:
                    dst=stage.joinpath(*p.parts);dst.parent.mkdir(parents=True,exist_ok=True)
                    with dst.open("xb") as out: h,n=digest_stream(src,out)
                    os.chmod(dst,0o600)
            if m["files"][i.filename]!={"sha256":h,"bytes":n}: raise ValueError("Backup checksum mismatch")
        return m

def listing(data):
    out=[]
    for p in vault(data).glob("*.zip"):
        if not ID.fullmatch(p.stem) or p.is_symlink(): continue
        try:
            with zipfile.ZipFile(p) as z:
                if z.getinfo("manifest.json").file_size>64*1024**2: continue
                m=json.loads(z.read("manifest.json"))
            out.append({k:m.get(k) for k in ("scope","room","created","automatic","recovery")}|{"id":p.stem,"bytes":p.stat().st_size})
        except (OSError,ValueError,KeyError,zipfile.BadZipFile): continue
    return sorted(out,key=lambda x:x["created"] or 0,reverse=True)

def prune(data,keep):
    rows=[r for r in listing(data) if r["automatic"] and not r["recovery"]]
    for r in rows[keep:]: path_for(data,r["id"]).unlink()

def stage_restore(data,key):
    root=vault(data)
    if (root/"pending.json").exists(): raise ValueError("A restore is already pending")
    p=path_for(data,key)
    # Validate and extract to an isolated same-filesystem staging directory.
    stage=root/("stage-"+uuid.uuid4().hex);stage.mkdir(mode=0o700)
    try:
        with zipfile.ZipFile(p) as z:
            if 2*sum(i.file_size for i in z.infolist())+64*1024**2>shutil.disk_usage(root).free: raise ValueError("Insufficient staging space")
        m=verify(p,stage)
        if (stage/"rooms.db").exists():
            with sqlite3.connect(stage/"rooms.db") as db:
                if db.execute("PRAGMA integrity_check").fetchone()[0]!="ok": raise ValueError("Invalid SQLite backup")
                db.execute("SELECT id,name,browser,user_hash,admin_hash FROM rooms").fetchall()
        if m["scope"]=="server":
            d=json.loads((stage/"deployment.json").read_text())
            if not isinstance(d.get("network"),dict) or not isinstance(d.get("admin_hash"),str) or not isinstance(d.get("secret"),str): raise ValueError("Invalid deployment backup")
        atomic(root/"pending.json",{"stage":stage.name,"id":key,"scope":m["scope"],"room":m["room"]})
        return m
    except BaseException:
        shutil.rmtree(stage,ignore_errors=True);raise

def merge_room(current,source,rid):
    # Existing schema is authoritative. Only insert known columns from the archive.
    with sqlite3.connect(current) as db:
        db.execute("ATTACH DATABASE ? AS incoming",(str(source),))
        tables=[r[0] for r in db.execute("SELECT name FROM main.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        incoming={r[0] for r in db.execute("SELECT name FROM incoming.sqlite_master WHERE type='table'")}
        for t in tables:
            if t not in incoming: continue
            q='"'+t.replace('"','""')+'"'
            cols=[r[1] for r in db.execute("PRAGMA main.table_info("+q+")")]
            k="id" if t=="rooms" else "scope" if t=="branding_config" else "room" if "room" in cols else None
            if not k: continue
            other={r[1] for r in db.execute("PRAGMA incoming.table_info("+q+")")}
            if not set(cols)<=other: raise ValueError("Room backup schema incompatible")
            fields=",".join('"'+c.replace('"','""')+'"' for c in cols)
            db.execute("DELETE FROM main."+q+" WHERE "+k+"=?",(rid,))
            # Chat IDs are server-local; allocate new IDs to avoid collisions.
            if t=="chat": fields=",".join('"'+c+'"' for c in cols if c!="id")
            db.execute("INSERT INTO main."+q+"("+fields+") SELECT "+fields+" FROM incoming."+q+" WHERE "+k+"=?",(rid,))
        db.commit()

def apply_pending(data):
    root=vault(data); pending=root/"pending.json"
    if not pending.exists():
        (root/"restore-journal.json").unlink(missing_ok=True)
        return
    j=json.loads(pending.read_text())
    if not re.fullmatch(r"stage-[0-9a-f]{32}",j["stage"]): raise ValueError("Invalid restoration stage")
    stage=root/j["stage"]; old=root/("rollback-"+j["stage"])
    # A journal survives abrupt shutdown: roll back every moved path before retrying.
    journal=root/"restore-journal.json"
    if journal.exists():
        prev=json.loads(journal.read_text())
        for name,existed in reversed(prev["paths"]):
            dest=data/name; saved=old/name
            if saved.exists():
                if dest.is_dir(): shutil.rmtree(dest)
                else: dest.unlink(missing_ok=True)
                dest.parent.mkdir(parents=True,exist_ok=True);os.replace(saved,dest)
            elif not existed:
                if dest.is_dir(): shutil.rmtree(dest)
                else: dest.unlink(missing_ok=True)
        journal.unlink(); shutil.rmtree(old,ignore_errors=True)
    # Stage source is copied, never moved, so an interrupted restore is retryable.
    scope=j["scope"];rid=j["room"]
    if scope=="server": names=["rooms.db-wal","rooms.db-shm","rooms.db-journal"]+list(ROOTS)
    else:
        if not ROOM.fullmatch(rid): raise ValueError("Invalid room")
        names=["profiles/"+rid]
        if scope=="room":
            names+=["rooms.db-wal","rooms.db-shm","rooms.db-journal","rooms.db","profile-backups/"+rid]
            names+=["branding/"+p.name for p in files(stage/"branding")]
    if scope!="server":
        with sqlite3.connect(data/"rooms.db") as db:
            if scope=="profile" and not db.execute("SELECT 1 FROM rooms WHERE id=?",(rid,)).fetchone(): raise ValueError("Profile room does not exist")
    if scope=="room":
        with sqlite3.connect(data/"rooms.db") as db: db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    old.mkdir(mode=0o700,exist_ok=True)
    atomic(journal,{"paths":[[n,(data/n).exists()] for n in names]})
    try:
        for n in names:
            dest=data/n; src=stage/n; saved=old/n
            if dest.exists():
                saved.parent.mkdir(parents=True,exist_ok=True);os.replace(dest,saved)
            if scope=="room" and n=="rooms.db":
                shutil.copy2(saved,dest);merge_room(dest,src,rid)
            elif src.is_dir(): dest.parent.mkdir(parents=True,exist_ok=True);shutil.copytree(src,dest)
            elif src.is_file(): dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,dest)
        # Database sidecars from the previous server must not be replayed.
        pending.unlink();journal.unlink();shutil.rmtree(old,ignore_errors=True);shutil.rmtree(stage,ignore_errors=True)
        atomic(root/"last-restore.json",{"id":j["id"],"time":int(time.time()),"status":"complete"})
    except BaseException:
        # Next startup recovers from the journal before retrying.
        raise

if __name__=="__main__":
    apply_pending(Path(os.environ.get("DATA_DIR","/data")))
