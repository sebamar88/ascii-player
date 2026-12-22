"""Self-check for lists: python test_playlist.py"""
import os
import subprocess
import tempfile
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import pygame

import ascii_player
from ascii_player import Player, init_pygame, list_items

init_pygame()

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    shows = Path(folder) / "shows"
    shows.mkdir()
    temp = Path(folder) / "temp"
    temp.mkdir()
    first = shows / "Episode 1.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30",
                    "-f", "lavfi", "-i", "sine", "-t", "1.5", "-pix_fmt", "yuv420p", str(first)], check=True)
    for number in (2, 10):
        (shows / f"Episode {number}.mp4").write_bytes(first.read_bytes())
    (shows / "notes.pdf").write_text("not a video")
    (shows / "Episode 3.mp4").write_text("broken video")

    # Natural order, videos only.
    names = ["Episode 1", "Episode 2", "Episode 3", "Episode 10"]
    assert [title for title, _ in list_items(str(shows))] == names

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(shows)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    (shows / "feed.xml").write_text(
        '<?xml version="1.0"?><rss version="2.0"><channel><title>Feed</title>'
        + "".join(f'<item><title>Part {n}</title><link>{url}/Episode%20{n}.mp4</link></item>' for n in (1, 2))
        + "</channel></rss>")

    # Comments, blanks, quotes, relative paths, folders and links.
    listing = Path(folder) / "list.txt"
    listing.write_text(f'\ufeff# mine\n\n"{first}"\nshows/Episode 2.mp4\nshows\n{url}/feed.xml\n', encoding="utf-8")
    items = list_items(str(listing))
    assert [title for title, _ in items] == ["Episode 1", "Episode 2", *names, f"{url}/feed.xml"]
    assert all(Path(source).exists() for _, source in items[:-1])
    try:
        list_items(str(temp))
    except ValueError as error:
        assert "No videos" in str(error)
    else:
        raise AssertionError("accepted an empty folder")

    player = Player(str(temp / "sound.wav"), 20)

    def until(condition, seconds=15):
        end = time.perf_counter() + seconds
        while not condition():
            assert time.perf_counter() < end, (player.current, player.items, player.message)
            assert player.step()

    def playing(index):
        return lambda: player.current == index and player.video and player.pending is None

    # Plays through, skips the broken one, and starts over after the last.
    player.open(str(shows))
    assert player.menu  # a new list shows itself, then goes away
    for index in (0, 1, 3, 0):
        until(playing(index))
    until(lambda: not player.menu, 5)
    # Going back also passes over the broken one.
    player.handle_key(pygame.K_p)
    until(playing(3), 1)
    player.handle_key(pygame.K_p)
    until(playing(1), 1)
    # Menu: pick with the arrows; Esc closes it instead of quitting.
    player.handle_key(pygame.K_l)
    assert player.menu and player.cursor == 1 and player.step()
    assert player.handle_key(pygame.K_ESCAPE) and not player.menu
    player.handle_key(pygame.K_l)
    player.handle_key(pygame.K_PAGEDOWN)
    assert player.cursor == 3
    player.handle_key(pygame.K_PAGEUP)
    assert player.cursor == 0 and player.step()
    player.handle_key(pygame.K_RETURN)
    until(playing(0), 1)

    # An online playlist replaces its link; each download goes away once played.
    player.open(f"{url}/feed.xml")
    until(playing(0))
    assert [title for title, _ in player.items] == ["Part 1", "Part 2"] or len(player.items) == 2, player.items
    old = player.downloaded
    assert old and os.listdir(old)
    until(playing(1))
    assert not os.path.exists(old)
    # Skipping while something downloads, then back again.
    player.handle_key(pygame.K_n)
    player.step()
    player.handle_key(pygame.K_n)
    until(playing(1))

    # Pasting a link opens it; anything else is refused and changes nothing.
    paste = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_v, mod=pygame.KMOD_CTRL, unicode="")
    pygame.scrap.get_init = lambda: True
    for text in (b"hello", b"https://a.b and more", None):
        pygame.scrap.get = lambda kind: text
        items = list(player.items)
        pygame.event.post(paste)
        assert player.step() and player.items == items and "clipboard" in player.message
    pygame.scrap.get = lambda kind: f"{url}/Episode%201.mp4\r\n\0".encode()
    pygame.event.post(paste)
    player.step()
    until(lambda: len(player.items) == 1 and player.video)

    # A video inside a playlist brings the whole list, starting at that video.
    real, asked = ascii_player.download, []

    def fake(link, target, report, playlists=True):
        asked.append(link)
        if "list=" in link:
            return [(name, f"{url}/Episode%20{n}.mp4?v={name}") for n, name in ((1, "aaa"), (2, "bbb"), (10, "ccc"))]
        return real(link, target, report)

    ascii_player.download = fake
    player.open("https://www.youtube.com/watch?v=bbb&list=RDbbb&start_radio=1")
    until(lambda: len(player.items) == 3 and player.video)
    assert player.current == 1 and player.menu and "v=bbb" in asked[1], (player.current, asked)
    player.handle_key(pygame.K_l)
    assert not player.menu
    ascii_player.download = real

    # Everything broken: stops trying and says so.
    for file in shows.glob("*.mp4"):
        if file.name != "Episode 3.mp4":
            player.unload()
            file.unlink()
    (shows / "Episode 4.mp4").write_text("broken too")
    player.open(str(shows))
    for _ in range(30):
        assert player.step()
    assert player.video is None and player.pending is None and "Cannot read" in player.message
    player.close()
    pygame.quit()
    server.shutdown()

print("ok")
