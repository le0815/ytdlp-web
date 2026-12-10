"""Small web front-end for yt-dlp: fetch info, download video/audio, serve the file."""
import ipaddress
import os
import shutil
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

BASE = Path(__file__).resolve().parent
DOWNLOAD_DIR = Path(os.environ.get("DOWNLOAD_DIR", BASE.parent / "downloads"))
FILE_TTL = int(os.environ.get("FILE_TTL", 3600))            # seconds a finished file is kept
MAX_FILESIZE = int(os.environ.get("MAX_FILESIZE", 2 * 1024**3))  # bytes
MAX_WORKERS = int(os.environ.get("MAX_WORKERS", 3))
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(docs_url=None, redoc_url=None)
executor = ThreadPoolExecutor(max_workers=MAX_WORKERS)
jobs: dict[str, dict] = {}
jobs_lock = threading.Lock()


class InfoReq(BaseModel):
    url: str


class DownloadReq(BaseModel):
    url: str
    kind: str = "video"      # "video" | "audio"
    quality: str = "best"    # "best" or a max height such as "720"


def check_url(url: str) -> str:
    """Accept only public http(s) URLs (blocks requests into the server's own network)."""
    url = url.strip()
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise HTTPException(400, "Please enter a valid http(s) link.")
    try:
        addrs = {ai[4][0] for ai in socket.getaddrinfo(p.hostname, None)}
    except socket.gaierror:
        raise HTTPException(400, "Could not resolve that domain.")
    for a in addrs:
        ip = ipaddress.ip_address(a.split("%")[0])
        if not ip.is_global:
            raise HTTPException(400, "That address is not allowed.")
    return url


def base_opts() -> dict:
    return {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "max_filesize": MAX_FILESIZE,
    }


def friendly_error(e: Exception) -> str:
    msg = str(e).replace("ERROR: ", "")
    return msg.split("\n")[0][:300] or "Download failed."


@app.post("/api/info")
def info(req: InfoReq):
    url = check_url(req.url)
    try:
        with yt_dlp.YoutubeDL(base_opts()) as ydl:
            d = ydl.extract_info(url, download=False)
    except Exception as e:  # yt-dlp raises many types
        raise HTTPException(400, friendly_error(e))
    if d.get("_type") == "playlist" and d.get("entries"):
        d = next(iter(d["entries"]))
    heights = sorted(
        {f["height"] for f in d.get("formats") or [] if f.get("height") and f.get("vcodec") != "none"},
        reverse=True,
    )
    return {
        "title": d.get("title"),
        "thumbnail": d.get("thumbnail"),
        "duration": d.get("duration"),
        "uploader": d.get("uploader") or d.get("channel"),
        "site": d.get("extractor_key"),
        "heights": [h for h in heights if h >= 144],
    }


def run_job(job_id: str, req: DownloadReq):
    job = jobs[job_id]
    outdir = DOWNLOAD_DIR / job_id
    outdir.mkdir(parents=True, exist_ok=True)

    def hook(d):
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            job.update(
                status="downloading",
                progress=round(done / total * 100, 1) if total else None,
                speed=d.get("speed"),
                eta=d.get("eta"),
            )
        elif d["status"] == "finished":
            job.update(status="processing", progress=100)

    opts = base_opts() | {
        "outtmpl": str(outdir / "%(title).120B [%(id)s].%(ext)s"),
        "progress_hooks": [hook],
        "concurrent_fragment_downloads": 4,
    }
    if req.kind == "audio":
        opts |= {
            "format": "ba/b",
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}],
        }
    else:
        h = f"[height<={int(req.quality)}]" if req.quality.isdigit() else ""
        opts |= {
            "format": f"bv*{h}+ba/b{h}/bv*+ba/b",
            "format_sort": ["res", "ext:mp4:m4a", "vcodec:h264"],
            "merge_output_format": "mp4",
        }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([req.url])
        files = [f for f in outdir.iterdir() if f.is_file() and not f.name.endswith((".part", ".ytdl"))]
        if not files:
            raise RuntimeError("No file was produced (it may exceed the size limit).")
        f = max(files, key=lambda p: p.stat().st_size)
        job.update(status="done", progress=100, filename=f.name, size=f.stat().st_size, finished=time.time())
    except Exception as e:
        job.update(status="error", error=friendly_error(e), finished=time.time())
        shutil.rmtree(outdir, ignore_errors=True)


@app.post("/api/download")
def download(req: DownloadReq):
    req.url = check_url(req.url)
    if req.kind not in ("video", "audio"):
        raise HTTPException(400, "Invalid type.")
    with jobs_lock:
        active = sum(1 for j in jobs.values() if j["status"] in ("queued", "downloading", "processing"))
        if active >= MAX_WORKERS * 4:
            raise HTTPException(429, "Server is busy, please try again in a minute.")
        job_id = uuid.uuid4().hex
        jobs[job_id] = {"status": "queued", "progress": 0, "created": time.time()}
    executor.submit(run_job, job_id, req)
    return {"id": job_id}


@app.get("/api/job/{job_id}")
def job_status(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found or expired.")
    return {k: v for k, v in job.items() if k not in ("created", "finished")}


@app.get("/api/file/{job_id}")
def get_file(job_id: str):
    job = jobs.get(job_id)
    if not job or job["status"] != "done":
        raise HTTPException(404, "File not available.")
    path = DOWNLOAD_DIR / job_id / job["filename"]
    if not path.exists():
        raise HTTPException(410, "File expired.")
    return FileResponse(path, filename=job["filename"], media_type="application/octet-stream")


@app.get("/")
def index():
    return FileResponse(BASE / "index.html")


def cleaner():
    while True:
        now = time.time()
        with jobs_lock:
            for jid, j in list(jobs.items()):
                if j.get("finished") and now - j["finished"] > FILE_TTL:
                    jobs.pop(jid, None)
        for d in DOWNLOAD_DIR.iterdir():
            if d.is_dir() and d.name not in jobs and now - d.stat().st_mtime > FILE_TTL:
                shutil.rmtree(d, ignore_errors=True)
        time.sleep(300)


threading.Thread(target=cleaner, daemon=True).start()
