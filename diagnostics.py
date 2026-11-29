"""Read-only monitoring. No raw logs, addresses, credentials or browser content."""
import asyncio
import io
import json
import time
import zipfile
from pathlib import Path
from collections import deque
from hardware import detect, PROBE_RESULTS
import os
import shutil
import subprocess
import statistics

VERSION = "0.1.0-dev.6.1.1"
history = deque(maxlen=60)
latest = {}
previous = None

def number(path):
    try:
        value = Path(path).read_text().strip()
        return int(value) if value != "max" else None
    except (OSError, ValueError):
        return None

def cpu_counter():
    try:
        for line in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines():
            key, value = line.split()
            if key == "usage_usec":
                return int(value)
    except (OSError, ValueError):
        pass
    return None

def sample_system():
    global previous
    now = time.monotonic()
    cpu = cpu_counter()
    percent = None
    if previous and cpu is not None and previous[1] is not None:
        elapsed = now - previous[0]
        if elapsed > 0 and cpu >= previous[1]:
            percent = round((cpu - previous[1]) / elapsed / 10000, 1)
    previous = (now, cpu)
    result = {"cpu_percent_one_core": percent,
              "memory_bytes": number("/sys/fs/cgroup/memory.current"),
              "memory_limit_bytes": number("/sys/fs/cgroup/memory.max")}
    # GPU utilization is deliberately null unless a reliable device counter is available.
    result["gpu_percent"] = None
    return result

def gpu_metrics():
    # Only report real counters, never infer utilisation from encoder selection.
    result=[]
    for device in Path("/sys/class/drm").glob("card[0-9]*"):
        if not device.name[4:].isdigit(): continue
        value=number(device/"device"/"gpu_busy_percent")
        if value is not None and 0<=value<=100:
            result.append({"device":device.name,"busy_percent":value,"source":"drm gpu_busy_percent"})
    if shutil.which("nvidia-smi"):
        try:
            output=subprocess.check_output(["nvidia-smi","--query-gpu=index,utilization.gpu,utilization.encoder,memory.used,memory.total","--format=csv,noheader,nounits"],timeout=2,text=True,stderr=subprocess.DEVNULL)
            for line in output.splitlines():
                fields=[x.strip() for x in line.split(",")]
                if len(fields)!=5: continue
                def parse(x): return int(x) if x.isdigit() else None
                result.append({"device":"NVIDIA "+fields[0],"busy_percent":parse(fields[1]),"encoder_percent":parse(fields[2]),"memory_used_mib":parse(fields[3]),"memory_total_mib":parse(fields[4]),"source":"nvidia-smi"})
        except (OSError,subprocess.SubprocessError): pass
    return result

def summary(values):
    values=sorted(values)
    if not values: return None
    return {"count":len(values),"median":round(statistics.median(values),2),"p95":round(values[min(len(values)-1,int(.95*(len(values)-1)))],2)}

def protection():
    current=number("/sys/fs/cgroup/memory.current")
    limit=number("/sys/fs/cgroup/memory.max")
    if current is not None and limit and current/limit>=.90: return "Container memory above 90%"
    try:
        mem={line.split(":")[0]:int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith(("MemAvailable:","MemTotal:"))}
        if mem["MemAvailable"]<max(262144,mem["MemTotal"]*.03): return "Host available memory critically low"
    except (OSError,KeyError,ValueError): pass
    return None

async def sample(manager):
    global latest
    while True:
        try:
            system = sample_system()
            system['gpu_devices']=await asyncio.to_thread(gpu_metrics)
            system['gpu_percent']=max((g['busy_percent'] for g in system['gpu_devices'] if g.get('busy_percent') is not None),default=None)
            system['resource_warning']=protection()
            latest = {"sampled_at": int(time.time()), **system,
                      "active_runtimes": len(manager.rooms),
                      "active_peers": sum(len(r.stream.peers) for r in manager.rooms.values())}
            history.append(dict(latest))
        except Exception:
            pass
        await asyncio.sleep(5)

async def snapshot(manager, rid, sessions):
    r = manager.rooms.get(rid)
    peers = []
    if r:
        for pc in list(r.stream.peers):
            identity = r.stream.identities.get(pc)
            member = next((s for s in sessions.values() if s["id"] == identity and s["room"] == rid), None)
            if not member:
                continue
            tracks = r.stream.tracks.get(pc, [])
            video = next((t for t in tracks if t.kind == "video"), None)
            stats = member.get("metrics", {})
            if time.monotonic() - member.get("metrics_at",0) > 15:
                stats = {}
            encoder = "pending"
            for t in pc.getTransceivers():
                if t.kind == "video":
                    # Pinned aiortc 1.13 private field; unavailable means unknown, not GPU.
                    enc = getattr(t.sender, "_RTCRtpSender__encoder", None)
                    if enc is not None:
                        encoder = ("cpu_h264" if enc.failed else enc.name if enc.hardware is not None else "pending") if hasattr(enc,"hardware") else "cpu_" + type(enc).__name__
            peers.append({"connection": pc.connectionState, "ice": pc.iceConnectionState,
                          "encoder": encoder, "quality": video.quality if video else None,
                          "received": stats,"frame_processing_ms":summary(video.copy_ms) if video else None,"audio_dropped_frames":getattr(next((t.source for t in tracks if t.kind=="audio"),None),"dropped",None)})
    return {"version": VERSION, "system": dict(latest), "hardware_available": list(detect()),
            "room": {"active": r is not None, "viewers": peers,"browser_startup_ms":r.startup_ms if r else None,"capture_startup_ms":summary(r.stream.capture_ms) if r else None,"negotiation_ms":summary(r.stream.offer_ms) if r else None},
            "hardware_probe":dict(PROBE_RESULTS),
            "history": list(history)}

def archive(report):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("diagnostics.json", json.dumps(report, indent=2, allow_nan=False))
        z.writestr("README.txt", "Fly Watcher diagnostics\nCPU is container CPU, 100% = one core. Memory is cgroup memory. GPU counters are reported only when supported. Viewer network figures are client-reported. No raw logs, usernames, URLs, credentials, IPs, or room IDs are included.\n")
    return buf.getvalue()
