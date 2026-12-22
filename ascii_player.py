"""Play a video in real time as full-colour ASCII art.

    python ascii_player.py video.mp4
    python ascii_player.py 0                             webcam
    python ascii_player.py "https://..."                 link from YouTube or most video sites
    python ascii_player.py folder                        its videos, in order
    python ascii_player.py list.txt                      one path or link per line
    python ascii_player.py video.mp4 --export out.mp4    save instead of playing

Drop a video, folder or list on the window to open it. Sound and export need ffmpeg on the PATH.

Pausing a live stream drops the connection; it resumes at the live moment.

Keys:
    Space        pause             + / -     bigger / smaller letters
    Left/Right   jump 5 s          S         next style
    Up/Down      volume            E         outline edges
    M            mute              R         replay the intro
    F            full screen       Esc / Q   quit (Esc leaves full screen first)
    Ctrl+V       open a copied link
    N / P        next / previous   L         show the list (arrows and Enter)
"""
import argparse
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import cv2
import numpy as np
import pygame

FONTS = "consolas,cascadiamono,menlo,dejavusansmono,liberationmono,couriernew"
LEVELS = 16
INTRO_SECONDS = 2.5
SCREEN_FRACTION = 0.85
EXPORT_SIZE = (1920, 1080)
VIDEO_TYPES = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".mpg", ".mpeg", ".ts", ".wmv", ".flv"}
MENU_FONTS = "msgothic,notosanscjkjp,hiraginosans," + FONTS  # titles may be in Japanese
MENU_STEPS = {pygame.K_UP: -1, pygame.K_DOWN: 1, pygame.K_PAGEUP: -10, pygame.K_PAGEDOWN: 10}
FONT_SIZES = (4, 40)
JUMP_SECONDS = 5
MIX_LENGTH = 50
MENU_SECONDS = 4  # how long a new list stays on screen by itself
ASCII = "".join(map(chr, range(32, 127)))
STYLES = {  # RGB tint, or None for the video's own colours
    "color": None,
    "matrix": (0.2, 1.0, 0.35),
    "amber": (1.0, 0.69, 0.0),
    "mono": (1.0, 1.0, 1.0),
}
EDGE_GLYPHS = "|/_\\"  # by gradient angle: 0, 45, 90, 135 degrees
EDGE_THRESHOLD = 0.08
NO_CONSOLE = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # Windows only
# Keeps the track aligned with the video when it starts late or has gaps.
AUDIO_FORMAT = (44100, -16, 2)  # rate, signed 16 bits, stereo
ALIGN_AUDIO = "aresample=async=1:first_pts=0"


def bayer(n):
    """n x n ordered-dither thresholds in (0, 1); n is a power of two."""
    m = np.zeros((1, 1))
    while len(m) < n:
        m = np.block([[4 * m, 4 * m + 2], [4 * m + 3, 4 * m + 1]])
    return ((m + 0.5) / n**2).astype(np.float32)


def build_atlas(font, chars=ASCII):
    """Glyph masks: LEVELS from blank to densest, then the EDGE_GLYPHS."""
    # Hinting makes some glyphs a pixel wider or taller, so all are cropped to one cell.
    cell = (int(np.median([font.size(char)[0] for char in ASCII])), font.size(" ")[1])

    def mask(char):
        surface = pygame.Surface(cell, depth=24)
        surface.blit(font.render(char, True, (255, 255, 255), (0, 0, 0)), (0, 0))
        return pygame.surfarray.array3d(surface)[:, :, 0].T

    missing = mask("\uffff")  # the box drawn for characters the font lacks
    masks = np.stack([mask(char) for char in " " + chars])
    if any((m == missing).all() for m in masks):
        raise ValueError("--chars has characters this font cannot draw")
    ink = masks.mean(axis=(1, 2))
    targets = np.linspace(0, ink.max(), LEVELS)
    ramp = masks[np.abs(ink[None] - targets[:, None]).argmin(axis=1)]
    return np.concatenate([ramp, [mask(char) for char in EDGE_GLYPHS]])


def fit_grid(frame_size, cell_size, max_size):
    """Largest (cols, rows) that fits max_size and keeps the video's aspect ratio."""
    (fw, fh), (cw, ch), (mw, mh) = frame_size, cell_size, max_size
    scale = min(mw / fw, mh / fh)
    return max(1, int(fw * scale / cw)), max(1, int(fh * scale / ch))


class AsciiRenderer:
    def __init__(self, atlas, cols, rows, tint=None, edges=False, seed=0):
        self.tint, self.edges = tint, edges
        self.outline = np.zeros((rows, cols), bool)
        self.atlas, self.cols, self.rows = atlas, cols, rows
        _, self.ch, self.cw = atlas.shape
        self.size = (cols * self.cw, rows * self.ch)
        # Thresholds are fixed to the grid, so a still image never flickers.
        self.threshold = np.tile(bayer(8), (rows // 8 + 1, cols // 8 + 1))[:rows, :cols]
        self.rng = np.random.default_rng(seed)
        sweep = np.arange(rows)[:, None] / rows
        self.reveal_at = 0.65 * sweep + 0.25 * self.rng.random((rows, cols))

    def cells(self, frame):
        """BGR frame -> (glyph index per cell, RGB colour per cell)."""
        small = cv2.resize(frame, (self.cols, self.rows), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        small = cv2.addWeighted(small, 1.8, cv2.GaussianBlur(small, (0, 0), 1.0), -0.8, 0)
        rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB).astype(np.float32) / 255
        # Perceived brightness is ink * colour, so each one carries its square root.
        root = np.sqrt(rgb @ np.array([0.299, 0.587, 0.114], np.float32))
        index = (root * (LEVELS - 1) + self.threshold).astype(np.intp).clip(0, LEVELS - 1)
        if self.tint is None:
            colour = rgb / np.maximum(root, 1e-3)[..., None]
        else:
            colour = root[..., None] * np.array(self.tint, np.float32)
        colour = (colour.clip(0, 1) * 255).astype(np.uint8)
        if self.edges:
            direction = self.find_edges(gray)
            index = np.where(self.outline, LEVELS + direction, index)
            # Thin glyphs look dim, so they borrow the brightest colour around them.
            colour = np.where(self.outline[..., None], cv2.dilate(colour, np.ones((3, 3))), colour)
        return index, colour

    def find_edges(self, gray):
        """Update self.outline with one-cell-wide edges; return each cell's direction."""
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, scale=1 / 2040)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, scale=1 / 2040)
        direction = np.round(np.arctan2(gy, gx) / (np.pi / 4)).astype(np.intp) % 4
        # Cells already outlined get a head start, so noise does not make them flicker.
        strength = np.hypot(gx, gy) * (1 + 0.4 * self.outline)
        padded = np.pad(strength, 1)
        rows, cols = np.ogrid[1:self.rows + 1, 1:self.cols + 1]
        # Compare across the edge: above/below for "_", left/right for the rest.
        dy = (direction == EDGE_GLYPHS.index("_")).astype(np.intp)
        dx = 1 - dy
        self.outline = ((strength > EDGE_THRESHOLD)
                        & (strength >= padded[rows + dy, cols + dx])
                        & (strength > padded[rows - dy, cols - dx]))
        return direction

    def draw_in(self, index, colour, progress):
        """Hide cells not reached yet; scramble the ones at the leading edge."""
        age = progress - self.reveal_at
        edge = (age >= 0) & (age < 0.1)
        index = np.where(edge, self.rng.integers(1, LEVELS, index.shape), index)
        index[age < 0] = 0
        spark = 140 * np.array(self.tint or (1, 1, 1))
        colour = np.where(edge[..., None], np.maximum(colour, spark), colour).astype(np.uint8)
        return index, colour

    def render(self, frame, progress=1.0):
        """BGR frame -> RGB image made only of glyphs. progress < 1 is the intro."""
        index, colour = self.cells(frame)
        if progress < 1:
            index, colour = self.draw_in(index, colour, progress)
        mask = self.atlas[index].transpose(0, 2, 1, 3).reshape(self.size[::-1])
        ink = cv2.resize(colour, self.size, interpolation=cv2.INTER_NEAREST)
        return cv2.multiply(ink, cv2.merge([mask, mask, mask]), scale=1 / 255)


class Video:
    """A video file, or a webcam when source is an int. `time` is the frame's timestamp."""

    def __init__(self, source):
        self.source, self.live = source, isinstance(source, int)
        self.capture = None
        self.reopen()

    def reopen(self):
        if self.capture:
            self.capture.release()
        self.capture = cv2.VideoCapture(self.source)
        ok, frame = self.capture.read()
        if not ok:
            raise ValueError(f"Cannot read video: {self.source}")
        self.frame, self.time = self.flip(frame), 0.0
        self.fps = self.capture.get(cv2.CAP_PROP_FPS)
        if not 1 <= self.fps <= 240:  # some containers report 0 or nonsense
            self.fps = 30

    def release(self):
        self.capture.release()

    def flip(self, frame):
        return cv2.flip(frame, 1) if self.live else frame  # webcam acts as a mirror

    def advance(self, now):
        """Move to the frame due at `now`, skipping late ones. False at the end."""
        grabbed = advanced = self.live and self.capture.grab()
        if not self.live:
            grabbed = True
            while grabbed and self.time + 0.9 / self.fps <= now:
                grabbed = self.capture.grab()
                advanced = True
                # Real timestamps keep variable-frame-rate videos in sync.
                stamp = self.capture.get(cv2.CAP_PROP_POS_MSEC) / 1000
                self.time = stamp if stamp > self.time else self.time + 1 / self.fps
        if grabbed and advanced:
            grabbed, frame = self.capture.retrieve()
            if grabbed:
                self.frame = self.flip(frame)
        return grabbed

    def seek(self, seconds):
        self.capture.set(cv2.CAP_PROP_POS_MSEC, seconds * 1000)
        ok, frame = self.capture.read()
        if ok:
            self.frame, self.time = frame, self.capture.get(cv2.CAP_PROP_POS_MSEC) / 1000
        return ok


class Stream:
    """A live stream, with the same interface as Video but bringing its own sound.

    One ffmpeg decodes both tracks, so frame N and sample N share a timeline: pictures
    come through a pipe and sound through a local socket.
    """

    live = True
    fps = 30
    chunk = 0.5  # seconds of sound handed to the mixer at a time

    def __init__(self, info):
        self.url = info["url"]
        self.headers = "".join(f"{k}: {v}\r\n" for k, v in info.get("http_headers", {}).items())
        width, height = info.get("width") or 854, info.get("height") or 480
        scale = min(1, 480 / min(width, height))  # keeps the frame buffer small
        self.size = round(width * scale / 2) * 2, round(height * scale / 2) * 2
        self.has_sound = info.get("acodec") != "none" and pygame.mixer.get_init() == AUDIO_FORMAT
        self.volume = 1.0
        self.connect()
        try:
            self.frame = self.frames.get(timeout=30)
        except queue.Empty:
            self.frame = None
        if self.frame is None:
            self.release()
            raise ValueError("The live stream sent no image")

    def connect(self):
        rate, _, channels = AUDIO_FORMAT
        self.frames, self.chunks = queue.Queue(120), queue.Queue()
        self.time, self.origin = 0.0, None
        self.started, self.began, self.waiting, self.last_step = 0, 0.0, False, 0.0
        command = ["ffmpeg", "-v", "error", "-nostdin"]
        if self.headers:
            command += ["-headers", self.headers]
        command += ["-i", self.url,
                   "-map", "0:v:0", "-vf", "scale={}:{},fps={}:start_time=0".format(*self.size, self.fps),
                   "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]
        if self.has_sound:
            server = socket.create_server(("127.0.0.1", 0))
            server.settimeout(30)
            command += ["-map", "0:a:0", "-af", ALIGN_AUDIO, "-ac", str(channels), "-ar", str(rate),
                        "-f", "s16le", "tcp://127.0.0.1:{}".format(server.getsockname()[1])]
            threading.Thread(target=self.read_sound, args=(server, self.chunks), daemon=True).start()
        try:
            self.ffmpeg = subprocess.Popen(command, stdout=subprocess.PIPE, creationflags=NO_CONSOLE)
        except FileNotFoundError:
            raise ValueError("Live streams need ffmpeg on the PATH") from None
        self.reader = threading.Thread(target=self.read_frames, daemon=True)
        self.reader.start()

    def read_frames(self):
        width, height = self.size
        while len(data := self.ffmpeg.stdout.read(width * height * 3)) == width * height * 3:
            self.frames.put(np.frombuffer(data, np.uint8).reshape(height, width, 3))
        self.frames.put(None)

    def read_sound(self, server, chunks):
        rate, _, channels = AUDIO_FORMAT
        try:
            with server, server.accept()[0].makefile("rb") as pipe:
                while data := pipe.read(int(rate * self.chunk) * channels * 2):
                    chunks.put(data)
        except OSError:  # ffmpeg never connected, or was stopped
            pass

    def release(self):
        self.ffmpeg.kill()
        while self.reader.is_alive():  # it may be blocked on a full queue
            try:
                self.frames.get(timeout=0.05)
            except queue.Empty:
                pass
        self.ffmpeg.stdout.close()
        self.ffmpeg.wait()
        if self.has_sound:
            pygame.mixer.Channel(0).stop()

    def pause(self, paused):
        self.release() if paused else self.connect()

    def sound_clock(self, now):
        """Feed the mixer and return the seconds of sound heard so far."""
        channel = pygame.mixer.Channel(0)
        if self.waiting and channel.get_queue() is None:  # the next chunk has begun
            # Chunks play back to back; the clamp absorbs drift against the wall clock.
            self.began = min(max(self.began + self.chunk, self.last_step), now)
            self.started += 1
            self.waiting = False
        self.last_step = now
        if not channel.get_busy():
            # Start, or start again after running dry, with some margin.
            if self.chunks.qsize() >= 2:
                channel.play(pygame.mixer.Sound(buffer=self.chunks.get()))
                self.began = now
                self.started += 1
            elif self.frames.full():
                self.frames.get()  # let ffmpeg move on to the sound it still owes us
                self.time += 1 / self.fps
        elif not self.waiting and not self.chunks.empty():
            channel.queue(pygame.mixer.Sound(buffer=self.chunks.get()))
            self.waiting = True
        channel.set_volume(self.volume)
        return max(0, self.started - 1) * self.chunk + (
            min(now - self.began, self.chunk) if self.started else 0)

    def advance(self, _):
        """Move to the frame due by the stream's own clock. False when it ends."""
        now = time.perf_counter()
        if self.has_sound:
            clock = self.sound_clock(now)
        else:
            self.origin = now if self.origin is None else self.origin
            clock = now - self.origin
        while self.time + 0.9 / self.fps <= clock:
            try:
                frame = self.frames.get_nowait()
            except queue.Empty:
                self.origin = now - self.time  # stalled network: wait instead of skipping
                break
            if frame is None:
                return False
            self.frame = frame
            self.time += 1 / self.fps
        return True


class Sound:
    """The audio track of one video at a time, streamed from a temporary wav."""

    def __init__(self, wav):
        self.wav, self.length, self.offset = wav, 0, 0
        self.volume, self.muted = 1.0, False

    def load(self, path):
        """Decode the first audio track. On failure stay silent and say why."""
        self.length = 0
        command = ["ffmpeg", "-v", "error", "-y", "-i", path, "-map", "0:a:0",
                   "-af", ALIGN_AUDIO, "-ac", "2", "-ar", "44100", self.wav]
        try:
            pygame.mixer.music.unload()  # Windows cannot overwrite an open file
            subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                           check=True, creationflags=NO_CONSOLE)
            pygame.mixer.music.load(self.wav)
            with wave.open(self.wav) as audio:
                self.length = audio.getnframes() / audio.getframerate()
        except FileNotFoundError:
            print("No sound: ffmpeg not found on the PATH", file=sys.stderr)
        except subprocess.CalledProcessError as error:
            print(f"No sound: {error.stderr.decode(errors='replace').strip()}", file=sys.stderr)
        except pygame.error as error:  # e.g. no audio device
            print(f"No sound: {error}", file=sys.stderr)

    def play(self, seconds, paused):
        if not self.length:
            return
        pygame.mixer.music.stop()
        if seconds < self.length:
            self.offset = seconds
            pygame.mixer.music.play(start=seconds)
            self.pause(paused)

    def pause(self, paused):
        if self.length:
            pygame.mixer.music.pause() if paused else pygame.mixer.music.unpause()

    def position(self):
        """Seconds into the video, or None when nothing is playing."""
        elapsed = pygame.mixer.music.get_pos() if self.length else -1
        return self.offset + elapsed / 1000 if elapsed >= 0 else None

    def set_volume(self, volume, muted):
        self.volume, self.muted = min(1.0, max(0.0, volume)), muted
        if pygame.mixer.get_init():
            pygame.mixer.music.set_volume(0 if muted else self.volume)


def init_pygame():
    # A fixed format: otherwise the mixer copies the device's, such as 8 channels.
    rate, bits, channels = AUDIO_FORMAT
    pygame.mixer.pre_init(rate, bits, channels, allowedchanges=0)
    pygame.init()


def is_link(source):
    return isinstance(source, str) and source.lower().startswith(("http://", "https://"))


def list_items(source):
    """Expand a folder or .txt list into (title, source) pairs; anything else is one item."""
    if not isinstance(source, str) or is_link(source):
        return [(str(source), source)]
    path = Path(source)
    if path.is_dir():
        def natural(file):  # "Episode 2" goes before "Episode 10"
            return [int(part) if part.isdecimal() else part.lower()
                    for part in re.split(r"(\d+)", file.name)]

        files = [file for file in path.iterdir() if file.suffix.lower() in VIDEO_TYPES]
        items = [(file.stem, str(file)) for file in sorted(files, key=natural)]
    elif path.suffix.lower() == ".txt" and path.is_file():
        items = []
        for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = line.strip().strip('"')
            if not line or line.startswith("#"):
                continue
            entry = line if is_link(line) else str(path.parent / line)
            items += list_items(entry) if Path(entry).is_dir() else [(line if is_link(line) else Path(line).stem, entry)]
    else:
        return [(path.stem, source)]
    if not items:
        raise ValueError(f"No videos in: {source}")
    return items


class Download(threading.Thread):
    """Runs download() in the background so the window stays responsive."""

    def __init__(self, title, url, folder):
        super().__init__(daemon=True)
        self.title, self.url = title, url
        self.folder = tempfile.mkdtemp(dir=folder)
        self.percent, self.cancelled = "", False
        self.result = self.error = None
        self.start()

    def run(self):
        try:
            self.result = download(self.url, self.folder, self.report)
        except Exception as error:  # whatever happens, the player moves on
            self.error = str(error)

    def report(self, status):
        if self.cancelled:
            raise ValueError("Cancelled")
        self.title = status["info_dict"].get("title") or self.title
        total = status.get("total_bytes") or status.get("total_bytes_estimate")
        if total:
            self.percent = f"{status.get('downloaded_bytes', 0) / total:.0%}"


class Player:
    def __init__(self, wav, font_size=10, style="color", chars=ASCII, edges=False):
        self.font_size, self.style, self.chars, self.edges = font_size, style, chars, edges
        self.sound = Sound(wav)
        self.video = self.renderer = None
        self.message = "Drop a video here, or paste a link with Ctrl+V"
        self.folder = Path(wav).parent
        self.items, self.current, self.direction = [], 0, 1
        self.pending = None  # item to open on the next step
        self.failures = 0
        self.download, self.downloads, self.downloaded = None, [], None
        self.menu, self.cursor = False, 0
        self.menu_until = None  # when a list that opened by itself closes
        self.fullscreen = self.paused = False
        self.start = self.intro_start = 0.0
        self.clock = pygame.time.Clock()
        self.resize()

    def open(self, source):
        """Play a file, link or webcam, or everything in a folder or list."""
        try:
            self.items = list_items(source)
        except (ValueError, OSError) as error:
            self.show_error(error)
            return
        self.failures, self.direction, self.cursor = 0, 1, 0
        self.pending = 0
        self.introduce_list()

    def introduce_list(self):
        """Show a new list until its first video has been on for a few seconds."""
        if len(self.items) > 1:
            self.menu, self.menu_until = True, float("inf")

    def paste(self):
        if not pygame.scrap.get_init():
            pygame.scrap.init()
        text = (pygame.scrap.get(pygame.SCRAP_TEXT) or b"").decode(errors="replace").strip("\0 \r\n\t")
        if is_link(text) and len(text.split()) == 1:
            self.menu = False
            self.open(text)
        else:
            self.show_error("The clipboard has no link")

    def play(self, index):
        self.current = self.cursor = index
        title, source = self.items[index]
        if self.download:
            self.download.cancelled = True
            self.download = None
        if len(self.items) > 1 or is_link(source):
            self.unload()
        if is_link(source):
            self.download = Download(title, source, self.folder)
            self.downloads.append(self.download)
        elif not self.load(source):
            self.skip_broken()

    def finish_download(self):
        done, self.download = self.download, None
        if isinstance(done.result, list):  # a playlist: its videos replace the link
            alone = len(self.items) == 1
            self.items[self.current:self.current + 1] = done.result
            # A link to one video of a playlist starts there: watch?v=VIDEO&list=PLAYLIST
            video = parse_qs(urlsplit(done.url).query).get("v", [""])[0]
            links = [link for _, link in done.result]
            first = next((i for i, link in enumerate(links) if video and video in link), 0)
            self.pending = self.cursor = self.current + first
            if alone:
                self.introduce_list()
            return
        if done.error:
            self.show_error(done.error)
        else:
            title = done.result.get("title") if isinstance(done.result, dict) else done.title
            self.items[self.current] = (title or done.title, self.items[self.current][1])
        if not done.error and self.load(done.result):
            self.downloaded = done.folder
        else:
            self.skip_broken()

    def skip(self, direction):
        if len(self.items) > 1:
            self.direction = direction
            self.pending = (self.current + direction) % len(self.items)

    def skip_broken(self):
        """Try the next item, unless every one of them has failed."""
        self.failures += 1
        if self.failures < len(self.items):
            self.skip(self.direction)

    def show_error(self, error):
        self.message = str(error)
        print(error, file=sys.stderr)
        if self.video:
            pygame.display.set_caption(self.message)

    def unload(self):
        if self.video:
            self.video.release()
            self.video = None
        self.sound.length = 0
        if pygame.mixer.get_init():
            pygame.mixer.music.stop()
        if self.downloaded:
            shutil.rmtree(self.downloaded, ignore_errors=True)
            self.downloaded = None

    def close(self):
        """Windows cannot delete the temporary folder while its files are open."""
        for download in self.downloads:
            download.cancelled = True
        for download in self.downloads:
            download.join(timeout=10)
        self.unload()

    def load(self, source):
        """Open one video. Returns False, keeping the current one, if it is not playable."""
        try:
            video = Stream(source) if isinstance(source, dict) else Video(source)
        except ValueError as error:
            self.show_error(error)
            return False
        self.unload()
        self.video, self.paused, self.failures = video, False, 0
        if self.menu_until == float("inf"):
            self.menu_until = time.perf_counter() + MENU_SECONDS
        self.resize()
        if not video.live:
            self.sound.load(source)
        self.intro_start = time.perf_counter()
        self.restart_clocks()
        return True

    def resize(self):
        """Rebuild the window and grid after a change of video, font or full screen."""
        desktop = pygame.display.get_desktop_sizes()[0]
        fraction = 1 if self.fullscreen else SCREEN_FRACTION
        size = (960, 540)
        if self.video:
            atlas = build_atlas(pygame.font.SysFont(FONTS, self.font_size), self.chars)
            grid = fit_grid(self.video.frame.shape[1::-1], atlas.shape[:0:-1],
                            [side * fraction for side in desktop])
            self.renderer = AsciiRenderer(atlas, *grid, STYLES[self.style], self.edges)
            size = self.renderer.size
        flags = pygame.FULLSCREEN if self.fullscreen else 0
        self.screen = pygame.display.set_mode(desktop if self.fullscreen else size, flags)
        pygame.mouse.set_visible(not self.fullscreen)
        self.update_caption()

    def update_caption(self):
        volume = "muted" if self.sound.muted else f"volume {self.sound.volume:.0%}"
        name = "ASCII player"
        if self.items:
            place = f"[{self.current + 1}/{len(self.items)}] " if len(self.items) > 1 else ""
            name = place + self.items[self.current][0]
        grid = f" - {self.renderer.cols}x{self.renderer.rows}" if self.renderer else ""
        pygame.display.set_caption(f"{name}{grid} - {self.style} - {volume}")

    def restart_clocks(self):
        self.start = time.perf_counter() - self.video.time
        self.sound.play(self.video.time, self.paused)

    def seek(self, seconds):
        if self.video.live:
            return
        if seconds <= 0 or not self.video.seek(seconds):
            self.video.reopen()
        self.restart_clocks()

    def handle_key(self, key, char=""):
        """Returns False to quit."""
        if self.menu and key != pygame.K_q:
            self.menu_until = None  # someone is using it
            if key in MENU_STEPS:
                self.cursor = min(len(self.items) - 1, max(0, self.cursor + MENU_STEPS[key]))
            elif key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                self.menu, self.direction, self.failures = False, 1, 0
                self.pending = self.cursor
            elif key in (pygame.K_l, pygame.K_ESCAPE):
                self.menu = False
            return True
        if key == pygame.K_q or key == pygame.K_ESCAPE and not self.fullscreen:
            return False
        if key in (pygame.K_f, pygame.K_ESCAPE):
            self.fullscreen = not self.fullscreen
            self.resize()
        elif key in (pygame.K_UP, pygame.K_DOWN):
            self.sound.set_volume(self.sound.volume + (0.1 if key == pygame.K_UP else -0.1), False)
        elif key == pygame.K_m:
            self.sound.set_volume(self.sound.volume, not self.sound.muted)
        elif key == pygame.K_s:
            names = list(STYLES)
            self.style = names[(names.index(self.style) + 1) % len(names)]
        elif key == pygame.K_l:
            self.menu, self.cursor = bool(self.items), self.current
        elif key in (pygame.K_n, pygame.K_p):
            self.failures = 0
            self.skip(1 if key == pygame.K_n else -1)
        elif key == pygame.K_e:
            self.edges = not self.edges
        elif char and char in "+=-":
            low, high = FONT_SIZES
            self.font_size = min(high, max(low, self.font_size + (-1 if char == "-" else 1)))
            self.resize()
        elif self.video and key == pygame.K_r:
            self.intro_start = time.perf_counter()
        elif self.video and key == pygame.K_SPACE:
            self.paused = not self.paused
            self.start = time.perf_counter() - self.video.time
            if isinstance(self.video, Stream):
                self.video.pause(self.paused)
            self.sound.pause(self.paused)
        elif self.video and key in (pygame.K_LEFT, pygame.K_RIGHT):
            jump = JUMP_SECONDS if key == pygame.K_RIGHT else -JUMP_SECONDS
            self.seek(self.video.time + jump)
        else:
            return True
        if self.renderer:
            self.renderer.tint, self.renderer.edges = STYLES[self.style], self.edges
        self.update_caption()
        return True

    def draw_menu(self):
        shade = pygame.Surface(self.screen.get_size(), pygame.SRCALPHA)
        shade.fill((0, 0, 0, 200))
        self.screen.blit(shade, (0, 0))
        font = pygame.font.SysFont(MENU_FONTS, 20)
        line = font.get_linesize() + 6
        visible = max(1, (self.screen.get_height() - 40) // line - 1)
        hint = font.render("Up/Down + Enter: choose    L: show or hide    N/P: next, previous", True, (140, 140, 140))
        self.screen.blit(hint, (20, self.screen.get_height() - 20 - line))
        first = max(0, min(self.cursor - visible // 2, len(self.items) - visible))
        for row, (title, _) in enumerate(self.items[first:first + visible]):
            index = first + row
            marks = (">" if index == self.cursor else " ") + ("*" if index == self.current else " ")
            colour = (120, 255, 150) if index == self.cursor else (200, 200, 200)
            self.screen.blit(font.render(f"{marks} {index + 1}. {title}", True, colour), (20, 20 + row * line))

    def step(self):
        """Handle input and show one frame. Returns False to quit."""
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return False
            if event.type == pygame.KEYDOWN:
                if event.key == pygame.K_v and event.mod & (pygame.KMOD_CTRL | pygame.KMOD_META):
                    self.paste()
                elif not self.handle_key(event.key, event.unicode):
                    return False
            if event.type == pygame.DROPFILE:
                self.open(event.file)

        if self.pending is not None:
            index, self.pending = self.pending, None
            self.play(index)
        if self.download and not self.download.is_alive():
            self.finish_download()
        if self.download:
            self.message = f"Loading {self.download.title} {self.download.percent}"

        self.screen.fill((0, 0, 0))
        if self.video:
            if not self.paused:
                self.video.volume = 0 if self.sound.muted else self.sound.volume
                # The sound leads. Without it, or once it ends, the wall clock carries on.
                position = self.sound.position()
                if position is not None:
                    self.start = time.perf_counter() - position
                if not self.video.advance(time.perf_counter() - self.start):
                    if len(self.items) > 1:
                        self.failures = 0
                        self.skip(1)
                    elif self.video.live:
                        sys.exit("The live image ended")
                    else:
                        self.seek(0)  # a single video loops
            progress = (time.perf_counter() - self.intro_start) / INTRO_SECONDS
            image = self.renderer.render(self.video.frame, progress)
            picture = pygame.image.frombuffer(image.tobytes(), self.renderer.size, "RGB")
        else:
            picture = pygame.font.SysFont(MENU_FONTS, 20).render(self.message, True, (120, 255, 150))
        self.screen.blit(picture, picture.get_rect(center=self.screen.get_rect().center))
        if self.menu_until and time.perf_counter() > self.menu_until:
            self.menu, self.menu_until = False, None
        if self.menu:
            self.draw_menu()
        pygame.display.flip()
        self.clock.tick(max(self.video.fps, 30) if self.video else 30)
        return True


def download(url, folder, report=lambda status: None, playlists=True):
    """Fetch an online video into folder and return its path.

    A live stream returns its info instead, and a playlist its (title, link) pairs.
    With playlists=False, a link to a video inside a playlist fetches only that video.
    """
    import yt_dlp  # slow to import, so only when needed

    options = {
        "outtmpl": str(Path(folder) / "video.%(ext)s"),
        "format": "bv*+ba/b",
        "format_sort": ["res:720", "vcodec:h264"],  # more would be lost in the ASCII grid
        "js_runtimes": {"deno": {}, "node": {}, "bun": {}},  # YouTube needs one of these
        "noplaylist": not playlists,
        "extract_flat": "in_playlist",  # never fetch a whole playlist
        "match_filter": yt_dlp.utils.match_filter_func("!is_live"),
        "progress_hooks": [report],
        "quiet": True,
        "noprogress": False,
    }
    if "list=RD" in url:  # a YouTube mix never ends
        options["playlistend"] = MIX_LENGTH
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(url)
        if info and info.get("entries") is not None:
            items = [(entry.get("title") or entry["url"], entry["url"])
                     for entry in info["entries"] if entry]
            if not items:
                raise ValueError(f"Empty playlist: {url}")
            return items
        if info and info.get("is_live"):  # skipped by the filter: only look up its address
            options["format"] = "b/bv*"  # one address; silent if the site splits the tracks
            del options["match_filter"]
            with yt_dlp.YoutubeDL(options) as downloader:
                return downloader.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as error:  # yt-dlp already printed it in full
        reason = re.sub(r"\x1b\[[\d;]*m", "", str(error)).removeprefix("ERROR: ").split(";")[0]
        raise ValueError(f"Cannot download: {reason[:75]}") from None
    if not info or not info.get("requested_downloads"):
        raise ValueError(f"Nothing to play there: {url}")
    return info["requested_downloads"][0]["filepath"]


def export(source, target, font_size=10, style="color", chars=ASCII, edges=False):
    """Write the ASCII version of a video, intro and sound included, to an mp4."""
    if Path(target).exists():
        raise ValueError(f"Already exists, not overwriting: {target}")
    video = Video(source)
    pygame.font.init()
    atlas = build_atlas(pygame.font.SysFont(FONTS, font_size), chars)
    grid = fit_grid(video.frame.shape[1::-1], atlas.shape[:0:-1], EXPORT_SIZE)
    renderer = AsciiRenderer(atlas, *grid, STYLES[style], edges)
    command = ["ffmpeg", "-v", "error", "-n",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "{}x{}".format(*renderer.size),
               "-r", str(video.fps), "-i", "-", "-i", source,
               "-map", "0:v", "-map", "1:a:0?",
               # H.264 needs even sides; bt709 is what players assume for HD.
               "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2,scale=out_color_matrix=bt709:out_range=tv",
               "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-colorspace", "bt709",
               "-color_primaries", "bt709", "-color_trc", "bt709",
               "-af", ALIGN_AUDIO, "-c:a", "aac", "-b:a", "192k",
               "-movflags", "+faststart", target]
    try:
        ffmpeg = subprocess.Popen(command, stdin=subprocess.PIPE)
    except FileNotFoundError:
        raise ValueError("Export needs ffmpeg on the PATH") from None
    total = video.capture.get(cv2.CAP_PROP_FRAME_COUNT)
    count, done = 0, False
    try:
        while video.advance(count / video.fps):
            image = renderer.render(video.frame, count / video.fps / INTRO_SECONDS)
            ffmpeg.stdin.write(image.tobytes())
            count += 1
            if count % 30 == 0 and total > 0:
                print(f"\rExporting {min(1, count / total):.0%}", end="", flush=True)
        ffmpeg.stdin.close()
        done = ffmpeg.wait() == 0
    except OSError:  # ffmpeg quit early; it already printed why
        pass
    finally:
        video.release()
        if not done:  # also on Ctrl+C: leave no broken file behind
            ffmpeg.kill()
            ffmpeg.wait()
            Path(target).unlink(missing_ok=True)
    if not done:
        raise ValueError("Export failed")
    print(f"\rSaved {target}")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("video", nargs="?", help="video file, link, folder, .txt list, or webcam number such as 0")
    parser.add_argument("--export", metavar="OUT.mp4", help="save to a new mp4 instead of playing")
    parser.add_argument("--font-size", type=int, default=10, help="smaller = more detail (default 10)")
    parser.add_argument("--style", choices=STYLES, default="color")
    parser.add_argument("--chars", default=ASCII, help="characters to draw with, in any order")
    parser.add_argument("--edges", action="store_true", help="outline edges with | / _ \\")
    args = parser.parse_args()
    if not FONT_SIZES[0] <= args.font_size <= FONT_SIZES[1]:
        parser.error("--font-size must be between {} and {}".format(*FONT_SIZES))
    if not args.chars.strip() or not args.chars.isprintable():
        parser.error("--chars needs at least one visible character")
    source = args.video
    if source and source.isdecimal() and not Path(source).exists():
        source = int(source)
    look = (args.font_size, args.style, args.chars, args.edges)

    if args.export:
        if not isinstance(source, str):
            parser.error("--export needs a video file or link")
        if not args.export.lower().endswith(".mp4"):
            parser.error("--export must end in .mp4")
        if Path(args.export).exists():
            parser.error(f"already exists, not overwriting: {args.export}")
        if Path(source).is_dir() or source.lower().endswith(".txt"):
            parser.error("--export takes one video at a time")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        if args.export:
            if is_link(source):
                source = download(source, folder, playlists=False)
            if not isinstance(source, str):
                raise ValueError("Cannot export live streams or playlists")
            export(source, args.export, *look)
            return
        player = None
        try:
            init_pygame()
            player = Player(str(Path(folder) / "sound.wav"), *look)
            if source is not None:
                player.open(source)
            while player.step():
                pass
        finally:
            if player:
                player.close()
            pygame.quit()


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        sys.exit(str(error))
