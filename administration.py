"""Bounded server-local operational telemetry; no raw host logs."""
import os
import shutil
import time
from collections import deque
STARTED=time.monotonic()
events=deque(maxlen=300)
def event(message):
    events.appendleft({"time":int(time.time()),"message":message})
def directory_size(root):
    total=0
    count=0
    for path,dirs,files in os.walk(root,followlinks=False):
        dirs[:]=[d for d in dirs if not os.path.islink(os.path.join(path,d))]
        for name in files:
            count+=1
            if count>200000: return {"bytes":total,"partial":True}
            try:
                p=os.path.join(path,name)
                if not os.path.islink(p): total+=os.stat(p).st_size
            except OSError: pass
    return {"bytes":total,"partial":False}
def storage(data):
    usage=shutil.disk_usage(data)
    return {"total_bytes":usage.total,"used_bytes":usage.used,"free_bytes":usage.free,
            "profiles":directory_size(data/"profiles"),"backups":directory_size(data/"profile-backups")}
