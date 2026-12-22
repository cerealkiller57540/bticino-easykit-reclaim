"""
bticino_live.py - streams the video of a door station call live to go2rtc.

pjsua (bticino-doorbell service) writes one raw AVI per call into RUN_DIR,
named rx_<epoch>_<seq>.avi, created at 0 bytes then filled during the call.
We follow the growing file and feed it to ffmpeg through a pipe: read
directly (-follow), the AVI demuxer freezes the end of the data at the size
seen when it opened the file and stops after 2 frames.

Stops when: the file is deleted or moved (st_nlink == 0), it stops growing
for IDLE_S (or as soon as a newer call has data), or MAX_S is reached. Read-only on RUN_DIR.
Publishes to 127.0.0.1: go2rtc requires no password locally,
so there is no secret on the command line.
"""
import os
import re
import subprocess
import sys
import threading
import time

RUN_DIR = os.environ.get("BTCK_LIVE_DIR", "/run/bticino")
RTSP_URL = os.environ.get("BTCK_LIVE_URL", "rtsp://127.0.0.1:8554/portier")
IDLE_S = 10.0         # a short network gap must not end the live: a file is never streamed twice
STALL_S = 8.0         # a write blocked this long = ffmpeg stuck on its output
MAX_S = 180.0
POLL_S = 0.2
CHUNK = 262144
NAME_RE = re.compile(r"^rx_\d+_\d+\.avi$")

FFMPEG = [
    "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
    "-f", "avi", "-probesize", "200000", "-analyzeduration", "0",
    "-use_wallclock_as_timestamps", "1", "-i", "pipe:0",
    # Audio on the video's wall-clock time base (first_pts=0 shifted it by several hours:
    # HA's stream worker then dropped the video when remuxing to mp4). min_hard_comp=0.5 absorbs
    # the pipe's 50 ms bursts without gaps. "?" = no failure if the AVI has no audio.
    "-map", "0:v:0", "-map", "0:a:0?",
    "-af", "aresample=async=1:min_hard_comp=0.5", "-c:a", "aac", "-b:a", "32k", "-ar", "16000", "-ac", "1",
    # 50 fps by repeating frames (the door station sends ~15): HA opens a generic camera
    # through ffmpeg, which reads about 40 frames before it outputs anything. Repeated frames
    # cost almost nothing to encode and cut that wait from ~3.6 s to ~1.7 s.
    # A filter, not "-r 50 -fps_mode cfr": cfr drops every frame on wall-clock timestamps.
    "-vf", "fps=50", "-fps_mode", "passthrough", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-tune", "zerolatency",
    "-g", "25", "-pix_fmt", "yuv420p",
    "-rtsp_transport", "tcp", "-f", "rtsp", RTSP_URL,
]


def log(msg):
    print("[bticino-live] " + msg, flush=True)


def candidates():
    try:
        names = os.listdir(RUN_DIR)
    except OSError:
        return []
    return [n for n in names if NAME_RE.match(n)]


def file_size(name):
    try:
        return os.path.getsize(os.path.join(RUN_DIR, name))
    except OSError:
        return 0


def newer_call(name):
    """True if another recording, created after this one, already has data."""
    def key(n):
        return tuple(int(x) for x in re.findall(r"\d+", n))
    return any(key(n) > key(name) and file_size(n) > 0 for n in candidates())


def feed(proc, b):
    """Writes to ffmpeg; kills it if the write blocks, otherwise the pump would never return."""
    guard = threading.Timer(STALL_S, proc.kill)
    guard.daemon = True
    guard.start()
    try:
        proc.stdin.write(b)
        proc.stdin.flush()
        return True
    except OSError:
        return False
    finally:
        guard.cancel()


def pump(f, proc, t0, name):
    """Copies the file to ffmpeg's stdin while it is alive. Returns the reason it stopped."""
    last = time.monotonic()
    while True:
        if time.monotonic() - t0 > MAX_S:
            return "duree max"
        if proc.poll() is not None:
            return "ffmpeg sorti rc=%s" % proc.returncode
        b = f.read(CHUNK)
        if b:
            if not feed(proc, b):
                return "tube ferme"
            last = time.monotonic()
            continue
        if os.fstat(f.fileno()).st_nlink == 0:
            return "fichier retire"
        if time.monotonic() - last > IDLE_S:
            return "plus de donnees"
        if time.monotonic() - last > 1.0 and newer_call(name):
            return "nouvel appel"
        time.sleep(0.05)


def stream(path):
    t0 = time.monotonic()
    try:
        f = open(path, "rb", buffering=0)
    except OSError as e:
        log("cannot open: %s" % e)
        return
    try:
        proc = subprocess.Popen(FFMPEG, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE)
    except OSError as e:
        f.close()
        log("ffmpeg not found/unreachable: %s" % e)
        return
    err = []
    t = threading.Thread(target=lambda: err.extend(proc.stderr.read().decode(errors="replace").splitlines()[-3:]),
                         daemon=True)
    t.start()
    log("live started: " + os.path.basename(path))
    try:
        reason = pump(f, proc, t0, os.path.basename(path))
    finally:
        f.close()
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    t.join(timeout=1)
    log("live stopped (%s) after %.1f s" % (reason, time.monotonic() - t0))
    for line in err:
        if "Invalid buffer size" not in line and "Error submitting packet" not in line:
            log("ffmpeg: " + line[:200])


def main():
    # Files already present at startup belong to a current or past call:
    # they are not streamed, unless still empty (recorder armed for the next call).
    done = set(n for n in candidates() if file_size(n) > 0)
    log("watching %s (%d skipped)" % (RUN_DIR, len(done)))
    while True:
        for n in sorted(candidates()):
            if n in done:
                continue
            if file_size(n) > 0:
                done.add(n)
                stream(os.path.join(RUN_DIR, n))
        present = set(candidates())
        done &= present
        time.sleep(POLL_S)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
