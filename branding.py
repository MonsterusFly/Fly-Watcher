"""Validated, bounded raster branding assets. No SVG or user-supplied CSS."""
import io
import os
import re
import warnings
from PIL import Image, ImageOps
from extensions import write_atomic

MAX_UPLOAD=4*1024*1024
MAX_STORAGE=64*1024*1024
MAX_PIXELS=16_000_000
Image.MAX_IMAGE_PIXELS=MAX_PIXELS
SLOTS={"logo","favicon","lobby","login","background","thumbnail"}

def asset_key(slot,rid=""):
    if slot not in SLOTS: raise ValueError("Unknown asset slot")
    if slot in ("background","thumbnail"):
        if not re.fullmatch(r"[a-f0-9]{16}",rid): raise ValueError("Invalid room")
        return rid+"-"+slot
    if rid: raise ValueError("Server asset cannot specify a room")
    return slot

def encode_image(raw,slot):
    if not raw or len(raw)>MAX_UPLOAD: raise ValueError("Image must be between 1 byte and 4 MiB")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error",Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as source:
                if source.format not in ("PNG","JPEG","WEBP","GIF","ICO"): raise ValueError("Unsupported image format")
                if source.width*source.height>MAX_PIXELS: raise ValueError("Image exceeds 16 megapixels")
                source.seek(0)
                im=ImageOps.exif_transpose(source).convert("RGBA")
                size={"logo":(512,512),"favicon":(128,128),"thumbnail":(640,360)}.get(slot,(1920,1080))
                im.thumbnail(size,Image.Resampling.LANCZOS)
                out=io.BytesIO()
                im.save(out,format="WEBP",quality=86,method=4)
                return out.getvalue()
    except (OSError,Image.DecompressionBombError,Image.DecompressionBombWarning) as e:
        raise ValueError("Invalid or oversized raster image") from e

def usage(root):
    return sum(p.stat().st_size for p in root.glob("*.webp") if p.is_file() and not p.is_symlink())

def store(root,key,payload):
    root.mkdir(parents=True,exist_ok=True)
    target=root/(key+".webp")
    previous=target.stat().st_size if target.exists() else 0
    if usage(root)-previous+len(payload)>MAX_STORAGE: raise ValueError("Branding storage limit reached (64 MiB)")
    write_atomic(target,payload)

def inventory(root):
    return {p.stem:{"bytes":p.stat().st_size,"version":p.stat().st_mtime_ns} for p in root.glob("*.webp") if p.is_file() and not p.is_symlink()}
