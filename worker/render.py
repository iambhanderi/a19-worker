#!/usr/bin/env python3
"""
The Article 19 — GitHub worker.
Asks the website for jobs, makes vertical Reels/Shorts videos (Gujarati text is
drawn by a real browser, so it is shaped correctly), checks draft photos for
faces, and sends the results back. Settings come from repository secrets:
  SITE_URL  = https://thearticle19.com
  A19_TOKEN = the worker token shown in Admin → Video, podcast & GitHub
"""
import base64, html, json, os, subprocess, sys, tempfile, time
import requests

SITE = os.environ.get("SITE_URL", "").rstrip("/")
TOKEN = os.environ.get("A19_TOKEN", "")
UA = {"User-Agent": "A19-GitHub-Worker/1.0"}
W, H, FPS = 1080, 1920, 30


def api_jobs(peek=False):
    # Try 3 times — a busy or briefly slow site should not fail the whole run.
    last = None
    for attempt in range(3):
        try:
            r = requests.get(f"{SITE}/gh-jobs", params={"token": TOKEN, "peek": "1" if peek else "0"}, headers=UA, timeout=60)
            if r.status_code in (401, 403):
                raise SystemExit(f"The site refused the token ({r.status_code}). Check the A19_TOKEN secret matches the token on the site.")
            r.raise_for_status()
            return r.json()
        except SystemExit:
            raise
        except Exception as e:
            last = e
            print(f"  site not answering properly (try {attempt + 1}/3): {e}")
            time.sleep(20)
    raise RuntimeError(f"site did not answer after 3 tries: {last}")


def send(data, files=None):
    r = requests.post(f"{SITE}/gh-result", data={"token": TOKEN, **data}, files=files, headers=UA, timeout=300)
    print("  result:", r.status_code, r.text[:200])


def fetch(url, path):
    r = requests.get(url, headers=UA, timeout=60)
    r.raise_for_status()
    with open(path, "wb") as f:
        f.write(r.content)
    return path


def slide_html(job, kind, text, img_b64):
    esc = html.escape
    brand = esc(job.get("site", "The Article 19"))
    tag = '<div class="tag">🔴 બ્રેકિંગ</div>' if job.get("breaking") and kind == "cover" else ""
    body = (f'{tag}<h1>{esc(text)}</h1>' if kind == "cover"
            else f'<p>{esc(text)}</p>' if kind == "text"
            else f'<h1>પૂરા સમાચાર વાંચો</h1><p class="url">{esc(job.get("domain", ""))}</p>')
    return f"""<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+Gujarati:wght@500;800&display=swap" rel="stylesheet">
<style>
*{{margin:0;box-sizing:border-box}}
body{{width:{W}px;height:{H}px;overflow:hidden;font-family:'Noto Sans Gujarati','FreeSerif',sans-serif;background:#0b1630;color:#fff}}
.img{{position:absolute;inset:0 0 {'38%' if kind != 'end' else '0'} 0;background:url(data:image/jpeg;base64,{img_b64}) center/cover}}
.shade{{position:absolute;inset:0;background:linear-gradient(180deg,rgba(11,22,48,0) 35%,rgba(11,22,48,.96) 62%)}}
.box{{position:absolute;left:70px;right:70px;bottom:{'210px' if kind != 'end' else '760px'}}}
.brand{{position:absolute;top:60px;left:70px;font:800 38px sans-serif;letter-spacing:2px;background:#c8102e;padding:10px 22px;border-radius:8px}}
h1{{font-size:{'78px' if kind == 'cover' else '84px'};line-height:1.32;font-weight:800;{'text-align:center' if kind == 'end' else ''}}}
p{{font-size:60px;line-height:1.5;font-weight:500}}
p.url{{text-align:center;font-size:56px;margin-top:30px;color:#ffd166}}
.tag{{display:inline-block;background:#c8102e;font-size:44px;font-weight:800;padding:8px 22px;border-radius:8px;margin-bottom:26px}}
</style></head><body><div class="img"></div><div class="shade"></div><div class="brand">{brand}</div><div class="box">{body}</div></body></html>"""


def render_slides(job, img_path, outdir):
    from playwright.sync_api import sync_playwright
    with open(img_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    slides = [("cover", job["title"])] + [("text", t) for t in job.get("lines", [])[:3]] + [("end", "")]
    paths = []
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH") or None)
        pg = b.new_page(viewport={"width": W, "height": H})
        for i, (kind, text) in enumerate(slides):
            pg.set_content(slide_html(job, kind, text, b64), wait_until="networkidle", timeout=30000)
            path = os.path.join(outdir, f"s{i}.png")
            pg.screenshot(path=path)
            paths.append((path, kind, text))
        b.close()
    return paths


def audio_seconds(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path], capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


def make_video(job, workdir):
    img = fetch(job["image"], os.path.join(workdir, "photo.jpg"))
    slides = render_slides(job, img, workdir)
    audio = None
    if job.get("audio"):
        try:
            audio = fetch(job["audio"], os.path.join(workdir, "voice.mp3"))
        except Exception as e:
            print("  no audio:", e)
    weights = [2.5 if k == "end" else max(3.5 if k == "cover" else 2.5, len(t) / 18) for _, k, t in slides]
    total = audio_seconds(audio) + 1.0 if audio else sum(weights)
    total = max(8.0, min(total, 58.0))
    durs = [total * w / sum(weights) for w in weights]
    segs = []
    for i, ((png, _, _), d) in enumerate(zip(slides, durs)):
        seg = os.path.join(workdir, f"seg{i}.mp4")
        frames = int(d * FPS)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", png, "-t", f"{d:.2f}",
                        "-vf", f"scale={int(W*1.1)}:{int(H*1.1)},zoompan=z='min(zoom+0.0006,1.06)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},format=yuv420p",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", seg], check=True)
        segs.append(seg)
    lst = os.path.join(workdir, "list.txt")
    with open(lst, "w") as f:
        f.writelines(f"file '{s}'\n" for s in segs)
    silent = os.path.join(workdir, "silent.mp4")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", silent], check=True)
    out = os.path.join(workdir, "reel.mp4")
    if audio:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", silent, "-i", audio, "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
                        "-af", "apad", "-shortest", "-movflags", "+faststart", out], check=True)
    else:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", silent, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                        "-c:v", "copy", "-c:a", "aac", "-shortest", "-movflags", "+faststart", out], check=True)
    return out


def cascade(name):
    import cv2
    path = os.path.join(getattr(getattr(cv2, "data", None), "haarcascades", ""), name)
    if not os.path.isfile(path):  # some OpenCV builds ship without the model files
        path = os.path.join(tempfile.gettempdir(), name)
        if not os.path.isfile(path):
            fetch("https://raw.githubusercontent.com/opencv/opencv/4.x/data/haarcascades/" + name, path)
    return cv2.CascadeClassifier(path)


def card_html(job):
    esc = html.escape
    tag = '<div class="tag">🔴 બ્રેકિંગ</div>' if job.get("breaking") else ""
    return f"""<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+Gujarati:wght@500;800&display=swap" rel="stylesheet">
<style>
*{{margin:0;box-sizing:border-box}}
body{{width:1080px;min-height:1350px;font-family:'Noto Sans Gujarati','FreeSerif',sans-serif;background:#0b1630;color:#fff;padding:70px 64px 120px;position:relative}}
.brand{{display:inline-block;font:800 34px sans-serif;letter-spacing:2px;background:#c8102e;padding:10px 22px;border-radius:8px;margin-bottom:34px}}
h1{{font-size:62px;line-height:1.32;font-weight:800;margin-bottom:26px}}
.body{{font-size:34px;line-height:1.5}}
.body p{{margin:0 0 18px}} .body em{{font-size:26px;opacity:.75;font-style:normal}}
.body h3{{font-size:38px;margin:24px 0 10px;color:#ffd166}}
.body ul{{margin:0 0 18px 40px}}
table{{width:100%;border-collapse:collapse;background:#fff;color:#111;border-radius:14px;overflow:hidden;font-size:32px;margin:10px 0 24px}}
th,td{{padding:14px 18px;text-align:left;border-bottom:1px solid #e5e7eb}} th{{background:#eef2f8}}
.tag{{display:inline-block;background:#c8102e;font-size:36px;font-weight:800;padding:6px 18px;border-radius:8px;margin:0 0 20px 16px}}
.foot{{position:absolute;left:64px;right:64px;bottom:44px;font-size:34px;color:#ffd166;text-align:center}}
</style></head><body><div class="brand">{esc(job.get("site", "The Article 19"))}</div>{tag}<h1>{esc(job["title"])}</h1>
<div class="body">{job.get("html", "")}</div><div class="foot">{esc(job.get("domain", ""))}</div></body></html>"""


def make_card(job, workdir):
    from playwright.sync_api import sync_playwright
    path = os.path.join(workdir, "card.png")
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH") or None)
        pg = b.new_page(viewport={"width": 1080, "height": 1350})
        pg.set_content(card_html(job), wait_until="networkidle", timeout=30000)
        h = pg.evaluate("document.body.scrollHeight")
        if h > 1350:  # too long for one card: shrink to fit Instagram's 4:5
            pg.evaluate(f"document.body.style.zoom = {1350 / h:.3f}")
        pg.screenshot(path=path, clip={"x": 0, "y": 0, "width": 1080, "height": 1350})
        b.close()
    return path


def thumb_html(job):
    """v5.18: branded 1200x675 headline card for stories without a photo."""
    esc = html.escape
    logo = f'<img class="logo" src="{esc(job["logo"])}">' if job.get("logo") else f'<b class="logo-t">{esc(job.get("site", "The Article 19"))}</b>'
    cat = f'<span class="cat" style="background:{esc(job.get("color", "#c8102e"))}">{esc(job["category"])}</span>' if job.get("category") else ""
    brk = '<span class="brk">🔴 બ્રેકિંગ</span>' if job.get("breaking") else ""
    dist = f'📍 {esc(job["district"])}' if job.get("district") else ""
    return f"""<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+Gujarati:wght@600;800&display=swap" rel="stylesheet">
<style>
*{{margin:0;box-sizing:border-box}}
body{{width:1200px;height:675px;overflow:hidden;font-family:'Noto Sans Gujarati','FreeSerif',sans-serif;background:#0b1630;color:#fff;position:relative}}
.top{{height:120px;background:#fff;display:flex;align-items:center;justify-content:space-between;padding:0 48px;border-bottom:8px solid {esc(job.get("color", "#c8102e"))}}}
.logo{{max-height:84px;max-width:560px}} .logo-t{{font:800 44px sans-serif;color:#0b1630}}
.cat{{color:#fff;font-weight:800;font-size:34px;padding:8px 26px;border-radius:999px}}
.mid{{position:absolute;left:56px;right:56px;top:150px;bottom:96px;display:flex;flex-direction:column;justify-content:center}}
.brk{{align-self:flex-start;background:#c8102e;font-weight:800;font-size:30px;padding:4px 18px;border-radius:8px;margin-bottom:18px}}
h1{{font-weight:800;line-height:1.38;font-size:64px}}
.bot{{position:absolute;left:0;right:0;bottom:0;height:72px;background:#c8102e;display:flex;align-items:center;justify-content:space-between;padding:0 48px;font-size:30px;font-weight:600}}
</style></head><body>
<div class="top">{logo}{cat}</div>
<div class="mid">{brk}<h1 id="h">{esc(job["title"])}</h1></div>
<div class="bot"><span>{dist}</span><span>{esc(job.get("domain", ""))}</span></div>
<script>
// shrink the headline until it fits the middle area
const h = document.getElementById('h'), box = h.parentElement; let fs = 64;
while (box.scrollHeight > box.clientHeight && fs > 30) {{ fs -= 2; h.style.fontSize = fs + 'px'; }}
</script></body></html>"""


def make_thumbs(jobs):
    """Render all headline cards with one browser and send each back."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH") or None)
        pg = b.new_page(viewport={"width": 1200, "height": 675})
        for job in jobs:
            with tempfile.TemporaryDirectory() as d:
                try:
                    path = os.path.join(d, "thumb.png")
                    pg.set_content(thumb_html(job), wait_until="networkidle", timeout=30000)
                    pg.evaluate("document.fonts.ready")
                    pg.screenshot(path=path, clip={"x": 0, "y": 0, "width": 1200, "height": 675})
                    with open(path, "rb") as f:
                        send({"type": "thumb", "article_id": job["id"], "sig": job.get("sig", "")}, {"file": ("thumb.png", f, "image/png")})
                except Exception as e:
                    print("  headline card failed:", job["id"], e)
                    send({"type": "thumb_failed", "article_id": job["id"], "error": str(e)[:300]})
        b.close()


def make_epaper_pdf(job, workdir):
    """Open the e-paper page in a real browser and save it as a print-quality PDF."""
    from playwright.sync_api import sync_playwright
    path = os.path.join(workdir, "epaper.pdf")
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH") or None)
        pg = b.new_page(viewport={"width": 1240, "height": 1754})
        pg.goto(job["url"], wait_until="networkidle", timeout=90000)
        pg.emulate_media(media="print")
        pg.pdf(path=path, format="A4", print_background=True,
               margin={"top": "12mm", "bottom": "12mm", "left": "10mm", "right": "10mm"})
        b.close()
    return path


def count_faces(path):
    import cv2
    img = cv2.imread(path)
    if img is None:
        return 0
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    n = 0
    for c in ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml"):
        det = cascade(c)
        faces = det.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6, minSize=(36, 36))
        n = max(n, len(faces))
    return n


def main():
    if not SITE or not TOKEN:
        sys.exit("Set the SITE_URL and A19_TOKEN repository secrets.")
    jobs = api_jobs()
    print(f"{len(jobs.get('videos', []))} videos, {len(jobs.get('cards', []))} cards, {len(jobs.get('faces', []))} face checks, {len(jobs.get('epapers', []))} e-papers, {len(jobs.get('thumbs', []))} headline cards")
    for job in jobs.get("videos", []):
        print("video", job["id"], job["title"][:60])
        with tempfile.TemporaryDirectory() as d:
            try:
                mp4 = make_video(job, d)
                with open(mp4, "rb") as f:
                    send({"type": "video", "article_id": job["id"]}, {"file": ("reel.mp4", f, "video/mp4")})
            except Exception as e:
                print("  failed:", e)
                send({"type": "video_failed", "article_id": job["id"], "error": str(e)[:300]})
    for job in jobs.get("cards", []):
        print("card", job["id"], job["title"][:60])
        with tempfile.TemporaryDirectory() as d:
            try:
                with open(make_card(job, d), "rb") as f:
                    send({"type": "card", "article_id": job["id"]}, {"file": ("card.png", f, "image/png")})
            except Exception as e:
                print("  card failed:", e)
    for job in jobs.get("audios", []):
        print("podcast audio", job["id"])
        with tempfile.TemporaryDirectory() as d:
            try:
                src = fetch(job["url"], os.path.join(d, "in.wav"))
                out = os.path.join(d, "out.mp3")
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-ac", "1", "-b:a", "64k", out], check=True)
                with open(out, "rb") as f:
                    send({"type": "audio", "episode_id": job["id"]}, {"file": ("episode.mp3", f, "audio/mpeg")})
            except Exception as e:
                print("  audio failed:", e)
    for job in jobs.get("epapers", []):
        print("e-paper PDF", job["date"])
        with tempfile.TemporaryDirectory() as d:
            try:
                with open(make_epaper_pdf(job, d), "rb") as f:
                    send({"type": "epaper", "date": job["date"]}, {"file": (f"epaper-{job['date']}.pdf", f, "application/pdf")})
            except Exception as e:
                print("  e-paper failed:", e)
    if jobs.get("thumbs"):
        print(f"{len(jobs['thumbs'])} headline cards")
        make_thumbs(jobs["thumbs"])
    for job in jobs.get("faces", []):
        with tempfile.TemporaryDirectory() as d:
            try:
                n = count_faces(fetch(job["image"], os.path.join(d, "p.jpg")))
                send({"type": "faces", "article_id": job["id"], "count": n})
            except Exception as e:
                print("  face check failed:", e)
                send({"type": "faces", "article_id": job["id"], "count": -1})


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "peek":
        try:
            j = api_jobs(peek=True)
            print("has_jobs=" + ("true" if j.get("count", 0) else "false"))
        except RuntimeError as e:
            # The site was busy/down: skip this run quietly (no failure email); the next run in 30 minutes tries again.
            print(f"::warning::Skipped — {e}", file=sys.stderr)
            print("has_jobs=false")
    else:
        main()
