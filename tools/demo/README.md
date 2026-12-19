# Demo stream (for manual testing)

`build_and_serve.py` makes a small local HLS stream and plays it in Firefox.
Everything stays on your own computer (`127.0.0.1`) — it never contacts a real
website.

```
python3 tools/demo/build_and_serve.py            # build + serve on :8099
python3 tools/demo/build_and_serve.py --port 8099
python3 tools/demo/build_and_serve.py --rotating-urls   # reproduce the URL-rotation bug
```

`--rotating-urls` re-signs the master playlist on **every** fetch: a new
signature in each URI, the query parameter order shuffled, and absolute and
relative URIs alternating. That is what a real site does, and it is the shape
that made the app fail to find the chosen quality — use it to check by hand
that a download still works.

Then:

1. Open `http://127.0.0.1:8099/` in Firefox — the video plays.
2. Click the **Download** button the extension puts on the player.
3. Pick a quality and download. The stream has a separate audio track, so a
   correct download has sound.

What it builds (on purpose):

- a **master playlist** with two variants of the **same height** (640x480),
  so the quality labels repeat exactly like real sites that break label
  matching;
- a **separate audio rendition** (`audio.m3u8`), the shape that used to lose
  the audio track;
- **5 second** fMP4 segments, 60 seconds of video;
- `hls.min.js` (a local copy of the hls.js player) so the page works offline.

Requires `ffmpeg`. Run with `--build-only` to just create the files.
