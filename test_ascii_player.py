"""Self-check: python test_ascii_player.py"""
import os
import subprocess
import tempfile
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import cv2
import numpy as np
import pygame

from ascii_player import (EDGE_GLYPHS, FONTS, LEVELS, STYLES, AsciiRenderer, Player, bayer,
                          build_atlas, download, export, fit_grid, init_pygame)

init_pygame()
font = pygame.font.SysFont(FONTS, 10)
atlas = build_atlas(font)
r = AsciiRenderer(atlas, 64, 32)


def flat(b, g, r_):
    return np.full((320, 640, 3), (b, g, r_), np.uint8)


assert len(np.unique(bayer(8))) == 64 and 0 < bayer(8).min() and bayer(8).max() < 1

ink = atlas[:LEVELS].mean(axis=(1, 2))
assert ink[0] == 0 and (np.diff(ink) >= 0).all()

# Portrait and landscape both fit and keep their shape.
for size in ((1920, 1080), (1080, 1920)):
    cols, rows = fit_grid(size, (6, 12), (1600, 900))
    assert cols * 6 <= 1600 and rows * 12 <= 900
    assert abs(cols * 6 / (rows * 12) - size[0] / size[1]) < 0.03

# Black is blank, white is densest, brightness grows in between.
assert r.render(flat(0, 0, 0)).max() == 0
assert (r.cells(flat(255, 255, 255))[0] == LEVELS - 1).all()
means = [r.render(flat(v, v, v)).mean() for v in range(0, 256, 15)]
assert (np.diff(means) > 0).all()

# Channels are not swapped: BGR red in, RGB red out.
red = r.render(flat(0, 0, 255))
assert red[..., 0].max() > 200 and red[..., 1:].max() == 0

# A still frame does not flicker.
noise = np.random.default_rng(1).integers(0, 256, (320, 640, 3), np.uint8)
assert (r.render(noise) == r.render(noise)).all()

# The intro starts blank, grows, and ends exactly on the normal picture.
white = flat(255, 255, 255)
shown = [(r.render(white, p) > 0).mean() for p in (-0.01, 0.3, 0.6)]
assert shown[0] == 0 < shown[1] < shown[2]
assert (r.render(white, 0.9999) == r.render(white)).all()

# Styles tint everything, the intro included. Custom characters keep a blank.
matrix = AsciiRenderer(atlas, 64, 32, STYLES["matrix"])
for p in (0.4, 1):
    image = matrix.render(noise, p).reshape(-1, 3).astype(int)
    assert image.max() > 0 and (image[:, 1] >= image[:, 0]).all() and (image[:, 1] >= image[:, 2]).all()
assert build_atlas(font, "#").shape == atlas.shape and build_atlas(font, "#")[0].max() == 0

for size in range(4, 41):
    assert len(build_atlas(pygame.font.SysFont(FONTS, size))) == LEVELS + len(EDGE_GLYPHS), size
assert build_atlas(font, "\u2588")[LEVELS - 1].mean() > 220  # full block
try:
    build_atlas(font, "\u3042")
except ValueError:
    pass
else:
    raise AssertionError("accepted a character the font lacks")

# Edges get the glyph that follows them, one cell wide, and hold still under noise.
y, x = np.mgrid[0:32, 0:64]
for glyph, bright in {"|": x > 30, "/": x + y > 45, "_": y > 15, "\\": x - y > 15}.items():
    picture = np.repeat(np.where(bright, 200, 40).astype(np.uint8)[..., None], 3, axis=2)
    e = AsciiRenderer(atlas, 64, 32, edges=True)
    index, _ = e.cells(picture)
    inner = index[2:-2, 2:-2]
    used = set(inner[inner >= LEVELS] - LEVELS)
    assert used == {EDGE_GLYPHS.index(glyph)}, (glyph, used)
    assert (inner >= LEVELS).sum(axis=0 if glyph == "_" else 1).max() == 1
    before = e.outline
    for _ in range(20):
        jitter = np.random.default_rng(_).integers(-6, 7, picture.shape)
        e.cells((picture + jitter).astype(np.uint8))
        assert (e.outline == before).all()

with tempfile.TemporaryDirectory() as folder:
    clip, out = f"{folder}/clip.mp4", f"{folder}/out.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
                    "-f", "lavfi", "-i", "sine", "-t", "12", "-pix_fmt", "yuv420p", clip], check=True)

    player = Player(f"{folder}/sound.wav", 20)
    assert player.step()  # nothing loaded: shows the drop hint
    player.load(f"{folder}/missing.mp4")
    assert player.video is None and "missing" in player.message
    pygame.event.post(pygame.event.Event(pygame.DROPFILE, file=clip))

    def run(seconds):
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            assert player.step()

    def in_sync():
        assert abs(player.video.time - player.sound.position()) < 0.12

    run(1)
    in_sync()
    player.handle_key(pygame.K_RIGHT)
    assert 5.5 < player.video.time < 6.8
    run(0.5)
    in_sync()
    # Jumping while paused stays paused, on the new frame.
    player.handle_key(pygame.K_SPACE)
    player.handle_key(pygame.K_LEFT)
    at = player.video.time
    assert 0.5 < at < 2
    run(0.4)
    assert player.video.time == at
    player.handle_key(pygame.K_SPACE)
    run(0.4)
    assert player.video.time > at
    in_sync()
    player.handle_key(pygame.K_LEFT)  # before the start
    assert player.video.time == 0
    for _ in range(3):  # past the end: loops
        player.handle_key(pygame.K_RIGHT)
    run(0.5)
    assert player.video.time < 1.5
    in_sync()

    cols = player.renderer.cols
    player.handle_key(0, "-")
    assert player.renderer.cols > cols
    for key in (pygame.K_f, pygame.K_ESCAPE, pygame.K_e, pygame.K_s, pygame.K_m):
        assert player.handle_key(key) and player.step()
    assert not player.fullscreen and player.edges and player.style == "matrix"
    assert pygame.mixer.music.get_volume() == 0
    player.handle_key(pygame.K_DOWN)
    assert abs(pygame.mixer.music.get_volume() - 0.9) < 0.02
    playing = player.video
    player.load(f"{folder}/missing.mp4")  # a bad drop keeps the current video
    assert player.video is playing and player.step()
    assert not player.handle_key(pygame.K_ESCAPE)
    playing.release()

    export(clip, out, 20)
    result = cv2.VideoCapture(out)
    frames = []
    while (read := result.read())[0]:
        frames.append(read[1])
    result.release()
    assert len(frames) == 360, len(frames)
    # Every source frame appears once: no repeats or skips.
    assert min(np.abs(a.astype(int) - b).mean() for a, b in zip(frames[90:], frames[91:])) > 0
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration",
                            "-of", "csv=p=0", out], capture_output=True, text=True, check=True).stdout
    assert "video,12.0" in probe and "audio,12.0" in probe, probe
    try:
        export(clip, out)
    except ValueError as error:
        assert "exists" in str(error)
    else:
        raise AssertionError("overwrote an existing file")
    # Links, against a local server so the test needs no internet.
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=folder))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    os.mkdir(f"{folder}/got")
    path = download(f"{url}/clip.mp4", f"{folder}/got")
    assert open(path, "rb").read() == open(clip, "rb").read()
    try:
        download(f"{url}/missing.mp4", f"{folder}/got")
    except ValueError as error:
        assert "Cannot download" in str(error) and "404" in str(error) and "\x1b" not in str(error)
    else:
        raise AssertionError("accepted a dead link")

    # A live stream whose picture flashes and beeps during the first 0.2 s of each second.
    encoder = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i", "color=black:size=320x180:rate=30,"
         "drawbox=color=white:t=fill:enable='lt(mod(t,1),0.2)'", "-re", "-f", "lavfi", "-i",
         "aevalsrc='0.5*sin(2764*t)*lt(mod(t,1),0.2)':s=44100", "-t", "14", "-g", "30",
         "-pix_fmt", "yuv420p", "-f", "hls", "-hls_time", "1", "-hls_list_size", "8",
         f"{folder}/live.m3u8"])
    while not os.path.exists(f"{folder}/live3.ts"):
        time.sleep(0.1)
    player = Player(f"{folder}/sound.wav", 20)
    player.load(download(f"{url}/live.m3u8", folder))
    stream = player.video
    assert stream.has_sound
    samples, flashes = [], []
    play = pygame.mixer.Sound

    def record(buffer):
        samples.append(np.frombuffer(buffer, np.int16)[::2])
        return play(buffer=buffer)

    pygame.mixer.Sound = record
    before = False
    end = time.perf_counter() + 4
    while time.perf_counter() < end:
        assert player.step()
        if (white := stream.frame.mean() > 128) and not before:
            flashes.append(stream.time)
        before = white
    pygame.mixer.Sound = play
    loud = np.abs(np.concatenate(samples).astype(int)) > 1000
    beeps = [i / 44100 for i in np.flatnonzero(loud) if not loud[max(0, i - 4410):i].any()]
    assert len(flashes) >= 3, flashes
    for flash in flashes[1:]:  # the first may be cut by the start of the stream
        assert min(abs(flash - beep) for beep in beeps) < 0.07, (flashes, beeps)
    assert 3.3 < stream.time < 4.2, stream.time  # real time
    player.handle_key(pygame.K_SPACE)
    assert stream.ffmpeg.poll() is not None and player.step()
    player.handle_key(pygame.K_SPACE)
    end = time.perf_counter() + 10
    while stream.time < 1 and time.perf_counter() < end:
        assert player.step()
    assert stream.time >= 1  # reconnected
    try:
        while time.perf_counter() < end + 15:
            player.step()
    except SystemExit as error:
        assert "ended" in str(error)
    else:
        raise AssertionError("did not notice the end of the stream")
    stream.release()
    encoder.wait()
    server.shutdown()
    pygame.quit()

print("ok")
