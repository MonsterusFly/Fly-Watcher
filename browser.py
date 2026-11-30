"""Experimental X11 browser runtime. Not a security boundary between rooms."""
import asyncio
import os
import re
import signal
import time
import logging
from pathlib import Path
from Xlib import X, display
from Xlib.ext import xtest
from streaming import Stream
import extensions
import browser_management

log = logging.getLogger("uvicorn.error")
WIDTH, HEIGHT = 1280, 720
MAX_ROOMS = 32

class Runtime:
    def __init__(self, rid, kind, directory, number, quality, selected_extensions=None):
        self.rid, self.kind, self.directory = rid, kind, directory
        self.quality = dict(quality)
        self.selected_extensions = list(selected_extensions or [])
        self.extension_status = {}
        self.browser_settings = dict(browser_management.DEFAULT)
        self.private_profile = None
        self.display = f":{number}"
        self.env = dict(os.environ, DISPLAY=self.display, HOME=str(directory))
        self.x = self.browser = self.wm = None
        self.lock = asyncio.Lock()
        self.last_used = time.monotonic()
        self.frame = b""
        self.frame_at = 0
        self.sink = "fw_"+rid
        self.sink_module = None
        self.env["PULSE_SINK"] = self.sink
        self.stream = Stream(self)
        self.input_display = None
        self.startup_ms = None

    @property
    def dimensions(self):
        h=self.quality["height"]
        return {480:(854,480),720:(1280,720),1080:(1920,1080)}[h]

    async def spawn(self, *args):
        return await asyncio.create_subprocess_exec(*args, env=self.env,
            stdout=asyncio.subprocess.DEVNULL, stderr=None, start_new_session=True)

    async def command(self, *args, timeout=5):
        p = await asyncio.create_subprocess_exec(*args, env=self.env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(p.communicate(), timeout)
        except asyncio.TimeoutError:
            p.kill()
            await p.wait()
            raise RuntimeError("Display command timed out")
        if p.returncode:
            log.warning("Room %s: %s failed (%s): %s", self.rid, args[0], p.returncode, err.decode(errors="replace")[:500])
            raise RuntimeError("Display command failed: "+args[0])
        return out

    async def stop_process(self, p):
        if p is None: return
        try: os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError: pass
        try: await asyncio.wait_for(p.wait(), 3)
        except asyncio.TimeoutError:
            try: os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            await p.wait()

    async def stop(self):
        await self.stream.close()
        if self.input_display is not None:
            try: self.input_display.close()
            except Exception: pass
            self.input_display=None
        await self.stop_process(self.browser)
        await self.stop_process(self.wm)
        await self.stop_process(self.x)
        self.browser = self.x = self.wm = None
        if self.private_profile is not None:
            await asyncio.to_thread(self.private_profile.cleanup)
            self.private_profile = None
        self.frame = b""
        if self.sink_module is not None:
            try: await self.command("pactl", "unload-module", self.sink_module)
            except RuntimeError: pass
            self.sink_module = None

    def clear_chromium_locks(self, profile):
        # Only called before launching, under the room runtime lock.
        # Refuse cleanup if a live process in this container owns this profile.
        marker = ("--user-data-dir="+profile).encode()
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit(): continue
            try:
                args = (proc/"cmdline").read_bytes().split(b"\x00")
            except (OSError, PermissionError):
                continue
            if marker in args:
                raise RuntimeError("Chromium profile still has a live process; restart container")
        for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
            lock = Path(profile)/name
            if lock.is_symlink() or lock.is_file():
                lock.unlink()
                log.info("Removed stale Chromium %s in room %s", name, self.rid)

    def clear_firefox_locks(self, profile):
        # Only under the runtime lock and exclusive appdata lock.
        marker = os.fsencode(profile)
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit(): continue
            try:
                args = (proc/"cmdline").read_bytes().split(b"\x00")
            except OSError:
                continue
            if marker in args and any(b"firefox" in arg for arg in args[:1]):
                raise RuntimeError("Firefox profile has a live process; restart container")
        for name in (".parentlock", "parent.lock", "lock"):
            p = Path(profile)/name
            if p.is_symlink() or p.is_file():
                p.unlink()
                log.info("Removed stale Firefox %s in room %s", name, self.rid)

    async def ensure(self):
        self.last_used = time.monotonic()
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.x is None or self.x.returncode is not None:
            await self.stop()
            self.x = await self.spawn("Xvfb", self.display, "-screen", "0", f"{self.dimensions[0]}x{self.dimensions[1]}x24", "-nolisten", "tcp", "-noreset")
            for _ in range(40):
                try:
                    await self.command("xdpyinfo", timeout=1)
                    break
                except RuntimeError:
                    await asyncio.sleep(.1)
            else:
                await self.stop()
                raise RuntimeError("Virtual display failed to start")
            await self.command("xset", "s", "off")
            self.wm = await self.spawn("openbox")
            await asyncio.sleep(.2)
        if self.sink_module is None:
            self.sink_module = (await self.command("pactl", "load-module", "module-null-sink", "sink_name="+self.sink, "rate=48000", "channels=2")).decode().strip()
        if self.browser is None or self.browser.returncode is not None:
            started=time.perf_counter()
            profile = str(browser_management.launch_profile(self))
            Path(profile).mkdir(exist_ok=True)
            config=self.browser_settings
            restore=config["restore_tabs"] and not config["private"]
            homepage=config["homepage"]
            if self.kind == "firefox":
                self.clear_firefox_locks(profile)
                browser_management.firefox_startup(profile,config)
                args = ["firefox-esr", "--no-remote", "--profile", profile]
                if config["private"]: args.extend(["--private-window",homepage])
                elif not restore: args.append(homepage)
            else:
                self.clear_chromium_locks(profile)
                args = ["chromium", "--no-sandbox", "--disable-dev-shm-usage", "--no-first-run",
                        "--disable-gpu", "--ozone-platform=x11", "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding", "--disable-background-timer-throttling", "--no-default-browser-check", "--start-maximized", "--user-data-dir="+profile]
                if config["private"]: args.extend(["--incognito",homepage])
                elif restore and (Path(profile)/"Default"/"Sessions").exists(): args.append("--restore-last-session")
                else: args.append(homepage)
            if config['private']:
                self.extension_status={k:'Unavailable in isolated private profile' for k in self.selected_extensions}
            elif self.selected_extensions or (self.directory/'fw-extensions').exists():
                try:
                    extra,self.extension_status=await asyncio.to_thread(extensions.prepare,self.kind,self.directory,self.selected_extensions)
                    args[1:1]=extra
                except Exception as exc:
                    self.extension_status={k:'Error: '+type(exc).__name__ for k in self.selected_extensions}
                    log.warning('Extension preparation failed: %s',type(exc).__name__)
            self.browser = await self.spawn(*args)
            log.info("Started %s for room %s", self.kind, self.rid)
            await asyncio.sleep(.25)
            if self.browser.returncode is not None:
                raise RuntimeError("Browser exited; inspect container logs")
            try:
                await self.command("xdotool", "search", "--sync", "--onlyvisible", "--class", "firefox|chromium", "windowactivate", "--sync", "%1", timeout=8)
                if self.kind == "firefox": await self.command("xdotool", "key", "alt+F10")
            except RuntimeError:
                pass
            self.startup_ms=round((time.perf_counter()-started)*1000,1)

    async def capture(self):
        async with self.lock:
            await self.ensure()
            if self.frame and time.monotonic()-self.frame_at < .25:
                return self.frame
            self.frame = await self.command("ffmpeg", "-loglevel", "error", "-f", "x11grab",
                "-video_size", f"{self.dimensions[0]}x{self.dimensions[1]}", "-i", self.display, "-frames:v", "1",
                "-q:v", "5", "-f", "image2pipe", "-vcodec", "mjpeg", "-")
            self.frame_at = time.monotonic()
            return self.frame

    async def clipboard(self, action, text=""):
        # xclip owns the X11 clipboard on this room's isolated display.
        if action == "paste":
            payload=text.encode("utf-8")
            if len(payload)>16384 or "\x00" in text:
                raise ValueError("Clipboard text exceeds 16 KiB or contains NUL")
            p=await asyncio.create_subprocess_exec("xclip","-selection","clipboard","-in","-silent",env=self.env,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL,start_new_session=True)
            try:
                await asyncio.wait_for(p.communicate(payload),5)
            except asyncio.TimeoutError:
                p.kill()
                await p.wait()
                raise RuntimeError("Clipboard write timed out")
            if p.returncode: raise RuntimeError("Clipboard write failed")
            await self.command("xdotool","key","--clearmodifiers","ctrl+v")
            return ""
        if action == "copy":
            await self.command("xdotool","key","--clearmodifiers","ctrl+c")
            await asyncio.sleep(.2)
        p=await asyncio.create_subprocess_exec("xclip","-selection","clipboard","-out",env=self.env,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
        try:
            out=await asyncio.wait_for(p.stdout.readexactly(16385),3)
            raise ValueError("Remote clipboard exceeds 16 KiB")
        except asyncio.IncompleteReadError as e:
            out=e.partial
            await p.wait()
            if p.returncode: raise ValueError("No remote text clipboard available")
            return out.decode("utf-8",errors="replace")
        except asyncio.TimeoutError:
            raise RuntimeError("Clipboard read timed out")
        finally:
            if p.returncode is None:
                try: p.kill()
                except ProcessLookupError: pass
                await p.wait()

    async def input(self, body):
        # Use complete clicks and key presses, not held state, in this preview.
        if body.kind in ("move", "click", "scroll"):
            WIDTH, HEIGHT = self.dimensions
            x = min(WIDTH-1, max(0, round(body.x*(WIDTH-1))))
            y = min(HEIGHT-1, max(0, round(body.y*(HEIGHT-1))))
            if self.input_display is None: self.input_display=display.Display(self.display)
            d = self.input_display
            try:
                xtest.fake_input(d, X.MotionNotify, x=x, y=y)
                if body.kind != "move" and (body.kind != "scroll" or body.delta != 0):
                    button = body.button if body.kind == "click" else (4 if body.delta<0 else 5)
                    for _ in range(1 if body.kind == "click" else body.scroll_steps):
                        xtest.fake_input(d, X.ButtonPress, button)
                        xtest.fake_input(d, X.ButtonRelease, button)
                d.sync()
            except Exception:
                try: d.close()
                except Exception: pass
                self.input_display=None
                raise
        elif body.kind == "key":
            key = re.sub(r"Backspace$", "BackSpace", body.key)
            if not re.fullmatch(r"(?:(?:ctrl|alt|shift)\+){0,2}(?:[A-Za-z0-9]|BackSpace|Return|Tab|Escape|Delete|Home|End|Left|Right|Up|Down|Page_Up|Page_Down|space)", key):
                raise ValueError("Unsupported key")
            await self.command("xdotool", "key", "--clearmodifiers", key)
        elif body.kind == "text":
            if not body.text or len(body.text)>500 or any(ord(c)<32 or ord(c)>126 for c in body.text):
                raise ValueError("Preview supports printable ASCII text only")
            await self.command("xdotool", "type", "--clearmodifiers", "--delay", "5", body.text)
        elif body.kind == "navigate":
            if not body.text.startswith(("https://","http://")) or any(ord(c)<33 or ord(c)>126 for c in body.text):
                raise ValueError("Enter an HTTP or HTTPS URL")
            await self.command("xdotool", "key", "ctrl+l")
            await self.command("xdotool", "type", body.text)
            await self.command("xdotool", "key", "Return")
        else:
            raise ValueError("Unsupported input")

class Manager:
    def __init__(self, data):
        self.data = data
        self.rooms = {}
        self.limit = 4

    def get(self, rid, kind, quality, selected_extensions=None):
        if rid not in self.rooms:
            if len(self.rooms)>=self.limit:
                raise RuntimeError("Maximum active rooms reached")
            used = {r.display for r in self.rooms.values()}
            number = next(n for n in range(90, 90+MAX_ROOMS) if f":{n}" not in used)
            self.rooms[rid] = Runtime(rid, kind, self.data / "profiles" / rid, number, quality, selected_extensions)
        return self.rooms[rid]

    async def cleanup(self):
        for rid, runtime in list(self.rooms.items()):
            if time.monotonic()-runtime.last_used>600 and not runtime.lock.locked():
                async with runtime.lock:
                    await runtime.stop()
                    self.rooms.pop(rid, None)
