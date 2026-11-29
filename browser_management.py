"""Browser-native controls without exposing a remote debugging endpoint."""
import json
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from extensions import write_atomic

DEFAULT = {"homepage":"https://example.com","restore_tabs":False,"private":False}

def validate_url(value):
    if not isinstance(value,str) or len(value)>2048 or any(ord(c)<33 or ord(c)>126 for c in value):
        raise ValueError("Enter an HTTP or HTTPS URL without spaces")
    try:
        p=urlsplit(value)
        if p.scheme not in ("http","https") or not p.hostname or p.username or p.password:
            raise ValueError("Enter an HTTP or HTTPS URL without embedded credentials")
        _=p.port
    except ValueError:
        raise ValueError("Enter a valid HTTP or HTTPS URL without embedded credentials")
    return value

def firefox_startup(profile, settings):
    prefs=Path(profile)/"user.js"
    original=prefs.read_text(errors="replace") if prefs.exists() else ""
    begin="// BEGIN FLY WATCHER BROWSER SETTINGS"
    end="// END FLY WATCHER BROWSER SETTINGS"
    original=re.sub(re.escape(begin)+r"[\s\S]*?"+re.escape(end)+r"\n?", "",original)
    block=begin+"\n"
    for k,v in {
        "browser.startup.homepage":settings["homepage"],
        "browser.startup.page":3 if settings["restore_tabs"] and not settings["private"] else 1,
    }.items():
        block+="user_pref("+json.dumps(k)+", "+json.dumps(v)+");\n"
    write_atomic(prefs,(original.rstrip()+"\n"+block+end+"\n").encode())

def launch_profile(runtime):
    if runtime.browser_settings["private"]:
        if runtime.private_profile is None:
            runtime.private_profile=tempfile.TemporaryDirectory(prefix="fw-private-")
        return Path(runtime.private_profile.name)
    return runtime.directory/"profile"

async def action(runtime, name, url="", tab=1):
    key={
        "new":"ctrl+t","close":"ctrl+w","next":"ctrl+Page_Down","previous":"ctrl+Page_Up",
        "reopen":"ctrl+shift+t","zoom_in":"ctrl+plus","zoom_out":"ctrl+minus","zoom_reset":"ctrl+0",
        "history":"ctrl+h","clear_data":"ctrl+shift+Delete",
    }.get(name)
    if key:
        if name=="close":
            # Browser native close; the existing runtime restarts if the last window exits.
            pass
        await runtime.command("xdotool","key","--clearmodifiers",key)
    elif name=="switch":
        if not 1<=tab<=9: raise ValueError("Tab number must be 1–9")
        await runtime.command("xdotool","key","--clearmodifiers","ctrl+"+str(tab))
    elif name in ("home","open"):
        from types import SimpleNamespace
        await runtime.input(SimpleNamespace(kind="navigate",text=validate_url(runtime.browser_settings["homepage"] if name=="home" else url)))
    elif name=="duplicate":
        # Open the selected address in a new foreground tab (not a full history clone).
        await runtime.command("xdotool","key","--clearmodifiers","ctrl+l","alt+Return")
    elif name=="read_address":
        # Explicit read only: never steal focus or overwrite the remote clipboard in a background poll.
        await runtime.command("xdotool","key","--clearmodifiers","ctrl+l")
        try:
            address=await runtime.clipboard("copy")
            return {"address":validate_url(address)}
        finally:
            await runtime.command("xdotool","key","--clearmodifiers","Escape")
    else:
        raise ValueError("Unsupported browser action")
    return {"ok":True}

async def title(runtime):
    if runtime.browser is None or runtime.browser.returncode is not None:
        return ""
    try:
        return (await runtime.command("xdotool","getactivewindow","getwindowname",timeout=1)).decode(errors="replace").strip()[:250]
    except RuntimeError:
        return ""
