#!/usr/bin/env python3
"""Build a small local HLS stream and serve it, for manual testing.

Creates a master playlist with two variants (same height, different bitrate,
like real sites that repeat labels) plus a SEPARATE audio rendition - the exact
shape that used to lose the audio track - with 5 second segments, and serves
it on 127.0.0.1 with a small page that plays it through hls.js.

    python3 tools/demo/build_and_serve.py [--port 8099]

Then open http://127.0.0.1:8099/ in Firefox and use the extension.
Nothing here touches the network except 127.0.0.1.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
import http.server
import os
import shutil
import socketserver

HERE = Path(__file__).resolve().parent
SITE = HERE / "site"
sys.path.insert(0, str(HERE.parent.parent))   # so "app" is importable

DURATION = 60          # seconds of video
SEG = 5                # 5 second segments
PORT = 8099

MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",DEFAULT=YES,URI="audio.m3u8",LANGUAGE="en"
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x480,AUDIO="aud"
low.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1600000,RESOLUTION=640x480,AUDIO="aud"
high.m3u8
"""

PAGE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>Haulbay demo stream</title>
<style>
 body { margin:0; background:#111; color:#eee; font:14px system-ui, sans-serif }
 video { width:100%; max-width:720px; background:#000; display:block; margin:0 auto }
 h1 { text-align:center; font-size:15px; padding:8px }
</style>
</head>
<body>
<h1>Haulbay demo stream (video only, 60 s, 5 s segments)</h1>
<video id="v" controls poster=""></video>
<script src="/hls.min.js"></script>
<script>
 var v = document.getElementById("v");
 var url = "/master.m3u8";
 if (window.Hls && Hls.isSupported()) {
   var h = new Hls();
   h.loadSource(url);
   h.attachMedia(v);
   h.on(Hls.Events.MANIFEST_PARSED, function () { v.play(); });
 } else if (v.canPlayType("application/vnd.apple.mpegurl")) {
   v.src = url;
   v.play();
 }
</script>
</body>
</html>
"""


def _run(cmd, cwd):
    import subprocess

    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"ffmpeg failed:\n{r.stderr[-2000:]}")


def build() -> None:
    from app.media.tools import find_tool

    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        sys.exit("ffmpeg not found - install it (sudo apt install ffmpeg)")
    if SITE.exists():
        shutil.rmtree(SITE)
    SITE.mkdir(parents=True)

    common = ["-g", "75", "-keyint_min", "75", "-sc_threshold", "0",
              "-hls_time", str(SEG), "-hls_list_size", "0",
              "-hls_segment_type", "fmp4"]
    for name, rate, size in (("low", "10", "640x480"), ("high", "15", "640x480")):
        _run([ffmpeg, "-y", "-f", "lavfi", "-i",
              f"testsrc2=size={size}:rate={rate}:duration={DURATION}",
              "-c:v", "libx264", "-preset", "ultrafast", *common,
              "-hls_fmp4_init_filename", f"init-{name}.mp4",
              "-hls_segment_filename", f"{name}-%d.m4s", f"{name}.m3u8"],
             cwd=SITE)
    _run([ffmpeg, "-y", "-f", "lavfi", "-i",
          f"sine=frequency=440:sample_rate=44100:duration={DURATION}",
          "-c:a", "aac", *common,
          "-hls_fmp4_init_filename", "init-audio.mp4",
          "-hls_segment_filename", "audio-%d.m4s", "audio.m3u8"],
         cwd=SITE)
    (SITE / "master.m3u8").write_text(MASTER)
    # one media playlist per rotating variant target (same real content)
    vtext = (SITE / "low.m3u8").read_text()
    for idx in range(len(VARIANTS)):
        (SITE / f"itag{idx}-{idx}.m3u8").write_text(vtext)


VARIANTS = [
    (480, "avc1.4d401f", 500000, "30", "SDR"),
    (480, "avc1.4d401f", 900000, "30", "SDR"),      # same height, other bitrate
    (480, "av01.0.04M.08", 1200000, "30", "SDR"),   # same height, other codec
    (720, "avc1.4d401f", 1500000, "30", "SDR"),
    (720, "avc1.4d401f", 2500000, "60", "SDR"),    # same height, other rate
    (1080, "avc1.640028", 4000000, "60", "SDR"),
]

# query parameters that a real site rotates between two fetches
_VOLATILE = ("sig", "itag", "expire")


def _rotated_master(n: int, mix_uri_style: bool) -> str:
    """The master as a real site hands it out: new signature every time,
    shuffled query order, and absolute/relative URIs alternating."""
    lines = ["#EXTM3U", "#EXT-X-VERSION:7"]
    for idx, (h, codecs, bw, rate, vr) in enumerate(VARIANTS):
        tag, sig = f"itag{idx}", f"sig{n}"
        if n % 2 == 0:
            uri = f"/stream/{tag}-{idx}.m3u8?{sig}&{tag}&expire=9999"
        else:
            uri = f"/stream/{tag}%2D{idx}.m3u8?{tag}&{sig}&expire=9999"
            if mix_uri_style and n % 4 == 1:
                uri = f"stream/{tag}-{idx}.m3u8?{tag}&{sig}"      # relative
        lines.append(
            f"#EXT-X-STREAM-INF:BANDWIDTH={bw},RESOLUTION=640x{h},"
            f'CODECS="{codecs},mp4a.40.2",FRAME-RATE={rate},VIDEO-RANGE={vr},AUDIO="aud"')
        lines.append(uri)
    lines.append(
        '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",DEFAULT=YES,'
        f'LANGUAGE="en",CHANNELS="2",URI="audio.m3u8?itag=aud&sig=sig{n}"')
    return "\n".join(lines) + "\n"


def serve(port: int, rotating: bool = False) -> None:
    os.chdir(SITE)   # serve the stream from the site directory

    if not rotating:
        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass

    else:
        counter = {"n": 0}

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                # the master is regenerated per request: the app fetches it
                # again for the download, so the URIs it saw in the dialog are
                # gone by then - exactly like a real site
                if self.path.split("?")[0] == "/master.m3u8":
                    counter["n"] += 1
                    body = _rotated_master(counter["n"], True).encode()
                    self.send_response(200)
                    self.send_header("Content-Type",
                                     "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                super().do_GET()

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with Server(("127.0.0.1", port), Handler) as httpd:
        print(f"demo stream on http://127.0.0.1:{port}/")
        print(f"master playlist: http://127.0.0.1:{port}/master.m3u8")
        if rotating:
            print("ROTATING URLS: every master fetch is re-signed, with the"
                  " query order shuffled and absolute/relative URIs mixed -"
                  " the shape that broke real downloads")
        print("press Ctrl+C to stop")
        httpd.serve_forever()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--build-only", action="store_true")
    ap.add_argument("--rotating-urls", action="store_true",
                    help="re-sign every master fetch (shuffled queries, mixed "
                         "absolute/relative URIs) to reproduce the variant "
                         "matching bug by hand")
    args = ap.parse_args()
    build()                      # creates the site directory
    # the player page needs hls.js from the tool directory
    shutil.copy(HERE / "hls.min.js", SITE / "hls.min.js")
    (SITE / "index.html").write_text(PAGE)
    if args.build_only:
        return 0
    serve(args.port, rotating=args.rotating_urls)
    return 0


if __name__ == "__main__":
    sys.exit(main())
