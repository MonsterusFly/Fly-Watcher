"""LAN WebRTC preview: one capture pair per active room, one encoder per peer."""
import asyncio
import logging
import time
import os, hmac, hashlib, base64
import aioice.ice
logging.getLogger('aioice').setLevel(logging.WARNING)
from aiortc import RTCPeerConnection, RTCSessionDescription, RTCConfiguration, RTCBundlePolicy, RTCIceServer
from aiortc.contrib.media import MediaPlayer, MediaRelay
from aiortc import MediaStreamTrack
import aiortc.rtcrtpsender as sender_module
from contextvars import ContextVar
from hardware import HardwareH264, detect
from collections import deque
encoder_mode = ContextVar('encoder_mode', default='cpu')
encoder_fps = ContextVar('encoder_fps', default=30)

# aiortc 1.13.0 uses this factory within each sender task.
room_bitrate = ContextVar("room_bitrate", default=3000000)
_original_get_encoder = sender_module.get_encoder

def get_room_encoder(codec):
    mode = encoder_mode.get()
    if codec.mimeType.lower() == 'video/h264' and mode != 'cpu':
        available = detect()
        chosen = next(iter(available),None) if mode == 'auto' else mode if mode in available else None
        if chosen:
            return HardwareH264(chosen, room_bitrate.get(), encoder_fps.get())
    encoder = _original_get_encoder(codec)
    if codec.mimeType.lower().startswith("video/") and hasattr(encoder, "target_bitrate"):
        ceiling = room_bitrate.get()
        encoder.target_bitrate = ceiling
        # REMB feedback remains active; it may lower the bitrate below the requested ceiling.
        cls = type(encoder)
        prop = getattr(cls, "target_bitrate", None)
        if isinstance(prop, property) and prop.fset:
            class CappedEncoder(cls):
                @property
                def target_bitrate(self):
                    return prop.fget(self)
                @target_bitrate.setter
                def target_bitrate(self, value):
                    prop.fset(self, min(value, ceiling))
            encoder = CappedEncoder()
            encoder.target_bitrate = ceiling
    return encoder

sender_module.get_encoder = get_room_encoder
import av

log = logging.getLogger("uvicorn.error")
logging.getLogger("aiortc").setLevel(logging.WARNING)
logging.getLogger("aiortc").addHandler(logging.StreamHandler())

def copy_frame(frame):
    # Copy native plane buffers, without numpy or pixel format conversion.
    if isinstance(frame, av.VideoFrame):
        result = av.VideoFrame(frame.width, frame.height, frame.format.name)
        for src, dst in zip(frame.planes, result.planes):
            raw = bytes(src)
            if src.line_size == dst.line_size and len(raw) == dst.buffer_size:
                dst.update(raw)
            else:
                data = bytearray(dst.buffer_size)
                stride = min(src.line_size, dst.line_size)
                for row in range(min(src.height, dst.height)):
                    start = row * dst.line_size
                    data[start:start+stride] = raw[row*src.line_size:row*src.line_size+stride]
                dst.update(data)
    elif isinstance(frame, av.AudioFrame):
        result = av.AudioFrame(format=frame.format.name, layout=frame.layout.name, samples=frame.samples)
        result.sample_rate = frame.sample_rate
        for src, dst in zip(frame.planes, result.planes):
            dst.update(bytes(src)[:dst.buffer_size].ljust(dst.buffer_size, b"\x00"))
    else:
        raise TypeError("Unsupported relay frame")
    result.pts = frame.pts
    if frame.time_base is not None:
        result.time_base = frame.time_base
    return result

VIEWER_PROFILES = {
    "room": (1080, 60, 3000),
    "high": (720, 30, 3000),
    "balanced": (720, 30, 1500),
    "low": (480, 30, 1000),
    "minimum": (480, 15, 500),
}

def viewer_quality(room, profile):
    h, fps, kbps = VIEWER_PROFILES[profile]
    return {"height": min(h, room["height"]), "fps": min(fps, room["fps"]),
            "bitrate": min(kbps, room["bitrate"])}

class BoundedAudio(MediaStreamTrack):
    """Drain the relay continuously; retain at most 120 ms of 20 ms audio frames."""
    kind = "audio"
    def __init__(self, source):
        super().__init__()
        self.source = source
        self.queue = asyncio.Queue(maxsize=6)
        self.dropped = 0
        self.task = None
    async def pump(self):
        try:
            while True:
                frame = await self.source.recv()
                if self.queue.full():
                    self.queue.get_nowait()
                    self.dropped += 1
                self.queue.put_nowait(frame)
        except asyncio.CancelledError:
            raise
        except Exception:
            if self.queue.full(): self.queue.get_nowait()
            self.queue.put_nowait(None)
    async def recv(self):
        from aiortc.mediastreams import MediaStreamError
        if self.task is None: self.task=asyncio.create_task(self.pump())
        frame = await self.queue.get()
        if frame is None: raise MediaStreamError
        return frame
    def stop(self):
        super().stop()
        if self.task: self.task.cancel()
        self.source.stop()

class ViewerTrack(MediaStreamTrack):
    def __init__(self, source, quality=None):
        super().__init__()
        self.kind = source.kind
        self.source = source
        self.count = 0
        self.quality = quality
        self.next_frame_time = None
        self.copy_ms = deque(maxlen=120)

    async def recv(self):
        frame = await self.source.recv()
        if self.kind == "video" and self.quality:
            interval = 1 / self.quality["fps"]
            while frame.pts is not None and frame.time_base is not None:
                stamp = float(frame.pts * frame.time_base)
                if self.next_frame_time is None or stamp < self.next_frame_time - 1:
                    self.next_frame_time = stamp
                if stamp + 0.001 >= self.next_frame_time:
                    self.next_frame_time = max(self.next_frame_time + interval, stamp)
                    break
                frame = await self.source.recv()
        started=time.perf_counter()
        try:
            result = copy_frame(frame)
            if self.kind == "video" and self.quality and result.height > self.quality["height"]:
                height = self.quality["height"]
                width = round(result.width * height / result.height / 2) * 2
                result = result.reformat(width=width, height=height, format="yuv420p")
        except Exception:
            log.exception("Viewer %s frame copy failed", self.kind)
            raise
        self.copy_ms.append((time.perf_counter()-started)*1000)
        self.count += 1
        if self.count == 1:
            log.info("Viewer %s first independent frame delivered", self.kind)
        return result

    def stop(self):
        super().stop()
        self.source.stop()


def ice_servers(identity, browser=False):
    public=os.getenv("TURN_PUBLIC_HOST","").strip()
    secret=os.getenv("TURN_SECRET","").strip()
    if not public or not secret:
        return []
    username=f"{int(time.time())+86400}:{identity}"
    credential=base64.b64encode(hmac.new(secret.encode(),username.encode(),hashlib.sha1).digest()).decode()
    # Server uses local TURN listener; remote browser uses public endpoint.
    host=public if browser else os.getenv("TURN_LOCAL_HOST","192.168.3.21")
    urls=[f"turn:{host}:3478?transport=udp",f"turn:{host}:3478?transport=tcp"]
    return [{"urls":[f"stun:{host}:3478"]},{"urls":urls,"username":username,"credential":credential}]

class Stream:
    def __init__(self, runtime):
        self.runtime = runtime
        self.video = self.audio = None
        self.relay = MediaRelay()
        self.peers = set()
        self.tracks = {}
        self.identities = {}
        self.offer_ms = deque(maxlen=60)
        self.capture_ms = deque(maxlen=60)
        self.source_idle = None

    async def start(self):
        if self.source_idle:
            self.source_idle.cancel()
            self.source_idle=None
        if self.video is not None:
            return
        started=time.perf_counter()
        try:
            self.video = await asyncio.to_thread(MediaPlayer, self.runtime.display,
                format="x11grab", options={"video_size":"%dx%d" % self.runtime.dimensions,"framerate":str(self.runtime.quality["fps"]),"draw_mouse":"1"})
            self.audio = await asyncio.to_thread(MediaPlayer, self.runtime.sink+".monitor",
                format="pulse", options={"sample_rate":"48000","channels":"2"})
            self.capture_ms.append((time.perf_counter()-started)*1000)
            if not self.video.video or not self.audio.audio:
                raise RuntimeError("Capture source unavailable")
        except BaseException:
            self.stop_sources()
            raise

    def stop_sources(self):
        if self.source_idle:
            self.source_idle.cancel()
            self.source_idle=None
        for player in (self.video,self.audio):
            if player:
                for track in (player.video,player.audio):
                    if track: track.stop()
        self.video = self.audio = None
        self.relay = MediaRelay()

    async def close_peer(self, pc, keep_sources=False):
        if pc not in self.peers: return
        self.peers.discard(pc)
        self.identities.pop(pc, None)
        try:
            await pc.close()
        finally:
            for track in self.tracks.pop(pc, []):
                track.stop()
        log.info('Room %s peer closed; viewers=%s', self.runtime.rid, len(self.peers))
        if not self.peers and not keep_sources:
            self.stop_sources()

    async def close(self):
        for pc in list(self.peers):
            await self.close_peer(pc)
        self.stop_sources()

    async def offer(self, body, alive, identity):
        started=time.perf_counter()
        # A replacement offer from the same viewing session must not accumulate peers.
        for old, owner in list(self.identities.items()):
            if owner == identity:
                await self.close_peer(old,keep_sources=True)
        settings = viewer_quality(self.runtime.quality, body.profile)
        mode = self.runtime.quality.get("encoder","auto")
        available = detect() if mode != "cpu" else ()
        hardware = bool(available) and (mode=="auto" or mode in available)
        if len(self.peers)>=8:
            raise RuntimeError("Room viewer limit reached")
        log.info("ICE discovered addresses: %s", aioice.ice.get_host_addresses(use_ipv4=True,use_ipv6=False))
        remote = [line for line in body.sdp.splitlines() if line.startswith("a=candidate:")]
        log.info("ICE remote candidate count=%s types=%s", len(remote), [line.split()[7] if len(line.split())>7 else "unknown" for line in remote])
        if not remote:
            if not self.peers: self.stop_sources()
            raise RuntimeError("Viewer offer has no ICE candidates")
        await self.start()
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[RTCIceServer(**s) for s in ice_servers(identity)], bundlePolicy=RTCBundlePolicy.MAX_BUNDLE))
        self.peers.add(pc)
        self.identities[pc] = identity
        @pc.on('connectionstatechange')
        async def report():
            log.info('Room %s WebRTC connection=%s ICE=%s', self.runtime.rid, pc.connectionState, pc.iceConnectionState)
        async def watch():
            since = time.monotonic()
            while pc in self.peers:
                await asyncio.sleep(2)
                if not alive() or pc.connectionState in ("failed","closed") or (pc.connectionState!="connected" and time.monotonic()-since>60):
                    async with self.runtime.lock:
                        await self.close_peer(pc)
                    break
                if pc.connectionState=="connected":
                    since=time.monotonic()
                    self.runtime.last_used=since
        try:
            # Establish the sending tracks and shared ICE transport before applying
            # the browser's bundled offer. Gather explicitly on that transport.
            video = ViewerTrack(self.relay.subscribe(self.video.video, buffered=False), settings)
            audio = ViewerTrack(BoundedAudio(self.relay.subscribe(self.audio.audio, buffered=False)))
            self.tracks[pc] = [video, audio]
            vt = pc.addTransceiver(video, direction="sendonly")
            if hardware:
                from aiortc import RTCRtpSender
                codecs = RTCRtpSender.getCapabilities("video").codecs
                vt.setCodecPreferences(sorted(codecs,key=lambda c: c.mimeType.lower()!="video/h264"))
            pc.addTransceiver(audio, direction="sendonly")
            log.info("Room %s peer added; viewers=%s", self.runtime.rid, len(self.peers))
            gatherers = {t.sender.transport.transport.iceGatherer for t in pc.getTransceivers()}
            await asyncio.gather(*(g.gather() for g in gatherers))
            log.info("ICE pre-gather candidate counts: %s", [len(g.getLocalCandidates()) for g in gatherers])
            bitrate_token = room_bitrate.set(settings["bitrate"] * 1000)
            mode_token = encoder_mode.set(mode)
            fps_token = encoder_fps.set(settings["fps"])
            try:
                await pc.setRemoteDescription(RTCSessionDescription(sdp=body.sdp,type=body.type))
            finally:
                room_bitrate.reset(bitrate_token)
                encoder_mode.reset(mode_token)
                encoder_fps.reset(fps_token)
            log.info("ICE remote offer media: %s", [line for line in body.sdp.splitlines() if line.startswith(("m=", "a=group:", "a=mid:"))])
            bitrate_token = room_bitrate.set(settings["bitrate"] * 1000)
            mode_token = encoder_mode.set(mode)
            fps_token = encoder_fps.set(settings["fps"])
            try:
                await pc.setLocalDescription(await pc.createAnswer())
            finally:
                room_bitrate.reset(bitrate_token)
                encoder_mode.reset(mode_token)
                encoder_fps.reset(fps_token)
            if not any(line.startswith("a=candidate:") for line in pc.localDescription.sdp.splitlines()):
                log.error("ICE gathering produced no candidates; gathering state=%s", pc.iceGatheringState)
                raise RuntimeError("No local ICE candidates; inspect UDP bind diagnostics")
            asyncio.create_task(watch())
            log.info("WebRTC local ICE candidate count: %s", sum(line.startswith("a=candidate:") for line in pc.localDescription.sdp.splitlines()))
            self.offer_ms.append((time.perf_counter()-started)*1000)
            return {"sdp":pc.localDescription.sdp,"type":pc.localDescription.type,"quality":settings}
        except BaseException:
            await self.close_peer(pc)
            raise
