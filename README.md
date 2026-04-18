# GitHub Mirror

Clone any GitHub repo and download as zip, with authentication.

## Features
- Password-protected web UI
- Shallow clone (no git history, fast)
- Disk space check + 5GB size limit
- Async task queue with progress polling
- Auto cleanup after 24 hours
- Streaming download (low memory)

## Deploy on Server

```bash
# 1. Clone
git clone https://github.com/Lv-Yezhen/github-mirror.git
cd github-mirror

# 2. Install
pip install -r requirements.txt

# 3. Set password
export GITHUB_MIRROR_PASSWORD=your_password_here

# 4. Run
python app.py
```

## Docker

```bash
docker build -t github-mirror .
docker run -d -p 5000:5000 -e GITHUB_MIRROR_PASSWORD=your_password github-mirror
```

## Nginx Config

Copy `nginx.conf.example` to `/etc/nginx/sites-available/github-mirror` and update server_name.

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `GITHUB_MIRROR_PASSWORD` | `admin123` | Login password |
| `SECRET_KEY` | auto-generated | Flask session key |
| `MAX_REPO_SIZE` | `5` | Max repo size in GB |
| `DOWNLOAD_DIR` | `/tmp/github-mirror` | Temp storage path |
| `PORT` | `5000` | Listen port |
