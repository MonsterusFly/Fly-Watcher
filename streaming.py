"""LAN WebRTC preview: one capture pair per active room, one encoder per peer."""
import asyncio
import logging
import time
import os
import aioice.ice

# Limit advertised local ICE interfaces to the configured reachable LAN address.
_original_addresses = aioice.ice.get_host_addresses
def lan_addresses(*args, **kwargs):
    addresses = _original_addresses(*args, **kwargs)
    preferred = os.getenv('FLY_ICE_IP', '').strip()
    return [preferred] if preferred and preferred in addresses else addresses
aioice.ice.get_host_addresses = lan_addresses
logging.getLogger('aioice').setLevel(logging.INFO)
from aiortc import RTCPeerConnection, RTCSessionDescription, RTCConfiguration
from aiortc.contrib.media import MediaPlayer, MediaRelay

log = logging.getLogger("uvicorn.error")

class Stream:
    def __init__(self, runtime):
        self.runtime = runtime
        self.video = self.audio = None
        self.relay = MediaRelay()
        self.peers = set()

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
        await pc.close()
        if not self.peers:
            self.stop_sources()

    async def close(self):
        for pc in list(self.peers):
            await self.close_peer(pc)
        self.stop_sources()

    async def offer(self, body, alive):
        if len(self.peers)>=8:
            raise RuntimeError("Room viewer limit reached")
        await self.start()
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.peers.add(pc)
        @pc.on('connectionstatechange')
        async def report():
            log.info('Room %s WebRTC connection=%s ICE=%s', self.runtime.rid, pc.connectionState, pc.iceConnectionState)
        async def watch():
            since = time.monotonic()
            while pc in self.peers:
                await asyncio.sleep(2)
                if not alive() or pc.connectionState in ("failed","closed") or (pc.connectionState!="connected" and time.monotonic()-since>25):
                    await self.close_peer(pc)
                    break
                if pc.connectionState=="connected":
                    since=time.monotonic()
                    self.runtime.last_used=since
        try:
            await pc.setRemoteDescription(RTCSessionDescription(sdp=body.sdp,type=body.type))
            pc.addTrack(self.relay.subscribe(self.video.video, buffered=False))
            pc.addTrack(self.relay.subscribe(self.audio.audio, buffered=True))
            await pc.setLocalDescription(await pc.createAnswer())
            asyncio.create_task(watch())
            log.info("WebRTC local ICE candidates: %s", [line for line in pc.localDescription.sdp.splitlines() if line.startswith("a=candidate:")])
            return {"sdp":pc.localDescription.sdp,"type":pc.localDescription.type}
        except Exception:
            await self.close_peer(pc)
            raise
