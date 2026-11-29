"""Read-only monitoring. No raw logs, addresses, credentials or browser content."""
import asyncio
import io
import json
import time
import zipfile
from pathlib import Path
from collections import deque
from hardware import detect

VERSION = "0.1.0-dev.5.0.4.1"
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

async def sample(manager):
    global latest
    while True:
        try:
            system = sample_system()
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
                          "received": stats})
    return {"version": VERSION, "system": dict(latest), "hardware_available": list(detect()),
            "room": {"active": r is not None, "viewers": peers},
            "history": list(history)}

def archive(report):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("diagnostics.json", json.dumps(report, indent=2, allow_nan=False))
        z.writestr("README.txt", "Fly Watcher diagnostics\nCPU is container CPU, 100% = one core. Memory is cgroup memory. GPU utilization unavailable. Viewer network figures are client-reported. No raw logs, usernames, URLs, credentials, IPs, or room IDs are included.\n")
    return buf.getvalue()
