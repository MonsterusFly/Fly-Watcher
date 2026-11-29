"""Optional H264 hardware encoding through PyAV; CPU remains the safe default."""
import os
import logging
from fractions import Fraction
from functools import lru_cache
import av
from aiortc.codecs.h264 import H264Encoder

log = logging.getLogger("uvicorn.error")
# VAAPI needs hardware frame contexts; do not claim it works with software frames.
PROBE_RESULTS = {}
CANDIDATES = ("h264_nvenc", "h264_qsv")

def context(name, width, height, fps, bitrate):
    c = av.CodecContext.create(name, "w")
    c.width, c.height = width, height
    c.pix_fmt = "nv12"
    c.time_base = Fraction(1, 90000)
    c.framerate = Fraction(fps, 1)
    c.bit_rate = bitrate
    c.gop_size = fps
    c.max_b_frames = 0
    c.options = ({"preset":"p1","tune":"ull","rc":"cbr","zerolatency":"1","profile":"baseline"}
                 if name == "h264_nvenc" else {"preset":"veryfast","async_depth":"1","profile":"baseline"})
    c.open()
    return c

@lru_cache(maxsize=1)
def detect():
    if os.getenv("FW_GPU", "0") != "1" and not os.path.exists("/dev/dri/renderD128") and not os.path.exists("/dev/nvidia0"):
        PROBE_RESULTS["status"]="Disabled (FW_GPU not enabled)"
        return ()
    supported = []
    for name in CANDIDATES:
        try:
            c = context(name, 854, 480, 30, 1000000)
            packets = []
            for i in range(8):
                f = av.VideoFrame(854,480,"nv12")
                for p in f.planes: p.update(bytes(p.buffer_size))
                f.pts = i*3000
                f.time_base = Fraction(1,90000)
                packets.extend(c.encode(f))
            if not packets:
                raise RuntimeError("no realtime output")
            supported.append(name)
            PROBE_RESULTS[name]={'available':True,'packets':len(packets)}
        except Exception as exc:
            PROBE_RESULTS[name]={"available":False,"error":type(exc).__name__}
            log.warning("GPU probe %s unavailable: %s",name,exc)
    return tuple(supported)

class HardwareH264(H264Encoder):
    def __init__(self, name, ceiling, fps):
        super().__init__()
        self.name, self.ceiling, self.fps = name, ceiling, fps
        self.hardware = None
        self.hardware_key = None
        self.failed = False
        self.target_bitrate = ceiling

    @property
    def target_bitrate(self):
        return H264Encoder.target_bitrate.fget(self)

    @target_bitrate.setter
    def target_bitrate(self, value):
        H264Encoder.target_bitrate.fset(self, min(value, self.ceiling))

    def _encode_frame(self, frame, force_keyframe):
        if not self.failed:
            try:
                key = (frame.width, frame.height)
                if self.hardware is None or self.hardware_key != key or abs(self.hardware.bit_rate-self.target_bitrate)>max(100000,self.hardware.bit_rate//5):
                    self.hardware = context(self.name,*key,self.fps,self.target_bitrate)
                    self.hardware_key = key
                    force_keyframe = True
                    log.info("Active video encoder: %s",self.name)
                f = frame.reformat(format="nv12")
                f.pict_type = av.video.frame.PictureType.I if force_keyframe else av.video.frame.PictureType.NONE
                packets = self.hardware.encode(f)
                data = b"".join(bytes(p) for p in packets)
                if data:
                    yield from self._split_bitstream(data)
                return
            except Exception:
                self.failed = True
                self.hardware = None
                log.exception("Hardware encoder failed; switching viewer to CPU H264")
                force_keyframe = True
        yield from super()._encode_frame(frame, force_keyframe)
