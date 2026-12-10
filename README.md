# ytdlp-web

A small web front-end for [yt-dlp](https://github.com/yt-dlp/yt-dlp): paste a link, preview it, and download the video (MP4, chosen max resolution) or audio (MP3). Built with FastAPI and a single static HTML page.

## Features

- Info lookup (title, thumbnail, duration, available resolutions)
- Background download jobs with progress, speed and ETA
- Only public http(s) URLs are accepted (blocks requests into the server's own network)
- Finished files are deleted automatically after `FILE_TTL`
- Simple load limit (rejects new jobs when the queue is full)

## Requirements

- Python 3.10+
- ffmpeg (for merging video/audio and MP3 extraction)

## Run locally

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
cd app
../venv/bin/uvicorn main:app --host 127.0.0.1 --port 8090
```

Open http://127.0.0.1:8090.

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `DOWNLOAD_DIR` | `../downloads` | Where downloaded files are stored |
| `FILE_TTL` | `3600` | Seconds a finished file is kept |
| `MAX_FILESIZE` | `2147483648` | Max file size in bytes (2 GiB) |
| `MAX_WORKERS` | `3` | Concurrent downloads |

## Deploying

`deploy/` contains what runs in production:

- `ytdlp-web.service` — systemd unit (app in `/opt/ytdlp-web/app`, venv in `/opt/ytdlp-web/venv`, runs as user `ytdlp`, hardened)
- `ytdlp-update.service` + `ytdlp-update.timer` — updates yt-dlp daily and restarts the app
- `nginx.conf.example` — reverse proxy with rate limiting on the API

```bash
sudo useradd --system --home /opt/ytdlp-web ytdlp
sudo mkdir -p /opt/ytdlp-web/{downloads,.cache}
sudo cp -r app /opt/ytdlp-web/
sudo python3 -m venv /opt/ytdlp-web/venv
sudo /opt/ytdlp-web/venv/bin/pip install -r requirements.txt
sudo chown -R ytdlp:ytdlp /opt/ytdlp-web/downloads /opt/ytdlp-web/.cache
sudo cp deploy/ytdlp-*.service deploy/ytdlp-update.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ytdlp-web.service ytdlp-update.timer
```

## Disclaimer

Only download content you have the right to download. Respect the terms of service of the sites you use.
