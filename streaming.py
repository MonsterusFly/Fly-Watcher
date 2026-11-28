"""LAN WebRTC preview: one capture pair per active room, one encoder per peer."""
import asyncio
import logging
import time
import aioice.ice
logging.getLogger('aioice').setLevel(logging.DEBUG)
from aiortc import RTCPeerConnection, RTCSessionDescription, RTCConfiguration, RTCBundlePolicy
from aiortc.contrib.media import MediaPlayer, MediaRelay
from aiortc import MediaStreamTrack
import av

class ViewerTrack(MediaStreamTrack):
    # Relay frames are shared objects; each encoder needs its own writable frame.
    def __init__(self, source):
        super().__init__()
        self.source = source
        self.kind = source.kind

    async def recv(self):
        frame = await self.source.recv()
        if self.kind == 'video':
            copy = av.VideoFrame.from_ndarray(frame.to_ndarray(format='yuv420p'), format='yuv420p')
        else:
            copy = av.AudioFrame.from_ndarray(frame.to_ndarray(), format=frame.format.name, layout=frame.layout.name)
            copy.sample_rate = frame.sample_rate
        copy.pts = frame.pts
        copy.time_base = frame.time_base
        return copy

    def stop(self):
        super().stop()
        self.source.stop()


log = logging.getLogger("uvicorn.error")

class Stream:
    def __init__(self, runtime):
        self.runtime = runtime
        self.video = self.audio = None
        self.relay = MediaRelay()
        self.peers = set()
        self.tracks = {}

    async def start(self):
        if self.video is not None:
            return
        try:
            self.video = await asyncio.to_thread(MediaPlayer, self.runtime.display,
                format="x11grab", options={"video_size":"1280x720","framerate":"30","draw_mouse":"1"})
            self.audio = await asyncio.to_thread(MediaPlayer, self.runtime.sink+".monitor",
                format="pulse", options={"sample_rate":"48000","channels":"2"})
            if not self.video.video or not self.audio.audio:
                raise RuntimeError("Capture source unavailable")
        except Exception:
            self.stop_sources()
            raise

    def stop_sources(self):
        for player in (self.video,self.audio):
            if player:
                for track in (player.video,player.audio):
                    if track: track.stop()
        self.video = self.audio = None
        self.relay = MediaRelay()

    async def close_peer(self, pc):
        if pc not in self.peers: return
        self.peers.discard(pc)
        try:
            await pc.close()
        finally:
            for track in self.tracks.pop(pc, []):
                track.stop()
        log.info('Room %s peer closed; viewers=%s', self.runtime.rid, len(self.peers))
        if not self.peers:
            self.stop_sources()

    async def close(self):
        for pc in list(self.peers):
            await self.close_peer(pc)
        self.stop_sources()

    async def offer(self, body, alive):
        if len(self.peers)>=8:
            raise RuntimeError("Room viewer limit reached")
        log.info("ICE discovered addresses: %s", aioice.ice.get_host_addresses(use_ipv4=True,use_ipv6=False))
        remote = [line for line in body.sdp.splitlines() if line.startswith("a=candidate:")]
        log.info("ICE remote candidate count=%s types=%s", len(remote), [line.split()[7] if len(line.split())>7 else "unknown" for line in remote])
        if not remote:
            raise RuntimeError("Viewer offer has no ICE candidates")
        await self.start()
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[], bundlePolicy=RTCBundlePolicy.MAX_BUNDLE))
        self.peers.add(pc)
        @pc.on('connectionstatechange')
        async def report():
            log.info('Room %s WebRTC connection=%s ICE=%s', self.runtime.rid, pc.connectionState, pc.iceConnectionState)
        async def watch():
            since = time.monotonic()
            while pc in self.peers:
                await asyncio.sleep(2)
                if not alive() or pc.connectionState in ("failed","closed") or (pc.connectionState!="connected" and time.monotonic()-since>25):
                    async with self.runtime.lock:
                        await self.close_peer(pc)
                    break
                if pc.connectionState=="connected":
                    since=time.monotonic()
                    self.runtime.last_used=since
        try:
            # Establish the sending tracks and shared ICE transport before applying
            # the browser's bundled offer. Gather explicitly on that transport.
            video = ViewerTrack(self.relay.subscribe(self.video.video, buffered=False))
            audio = ViewerTrack(self.relay.subscribe(self.audio.audio, buffered=True))
            self.tracks[pc] = [video, audio]
            pc.addTransceiver(video, direction="sendonly")
            pc.addTransceiver(audio, direction="sendonly")
            log.info("Room %s peer added; viewers=%s", self.runtime.rid, len(self.peers))
            gatherers = {t.sender.transport.transport.iceGatherer for t in pc.getTransceivers()}
            await asyncio.gather(*(g.gather() for g in gatherers))
            log.info("ICE pre-gather candidate counts: %s", [len(g.getLocalCandidates()) for g in gatherers])
            await pc.setRemoteDescription(RTCSessionDescription(sdp=body.sdp,type=body.type))
            log.info("ICE remote offer media: %s", [line for line in body.sdp.splitlines() if line.startswith(("m=", "a=group:", "a=mid:"))])
            await pc.setLocalDescription(await pc.createAnswer())
            if not any(line.startswith("a=candidate:") for line in pc.localDescription.sdp.splitlines()):
                log.error("ICE gathering produced no candidates; gathering state=%s", pc.iceGatheringState)
                raise RuntimeError("No local ICE candidates; inspect UDP bind diagnostics")
            asyncio.create_task(watch())
            log.info("WebRTC local ICE candidates: %s", [line for line in pc.localDescription.sdp.splitlines() if line.startswith("a=candidate:")])
            return {"sdp":pc.localDescription.sdp,"type":pc.localDescription.type}
        except Exception:
            await self.close_peer(pc)
            raise
