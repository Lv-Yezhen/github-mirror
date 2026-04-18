#!/usr/bin/env python3
"""GitHub Mirror - Clone any GitHub repo and download as zip"""

import os
import re
import sys
import json
import time
import shutil
import hashlib
import secrets
import threading
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from flask import Flask, request, session, redirect, url_for, render_template, \
    send_file, jsonify, abort

app = Flask(__name__)

# Config
app.secret_key = os.environ.get('SECRET_KEY', secrets.token_hex(32))
PASSWORD = os.environ.get('GITHUB_MIRROR_PASSWORD', 'admin123')
MAX_REPO_SIZE = int(os.environ.get('MAX_REPO_SIZE', 5)) * 1024 * 1024 * 1024  # 5GB
DOWNLOAD_DIR = Path(os.environ.get('DOWNLOAD_DIR', '/tmp/github-mirror'))
PORT = int(os.environ.get('PORT', 5000))
MAX_CONCURRENT = 3

DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
TASKS_DIR = DOWNLOAD_DIR / 'tasks'
TASKS_DIR.mkdir(exist_ok=True)

# Thread lock for concurrency
task_lock = threading.Lock()
active_tasks = 0

GITHUB_RE = re.compile(r'^https?://github\.com/[\w.\-]+/[\w.\-]+/?$')


def get_disk_free():
    """Get free disk space in bytes"""
    stat = shutil.disk_usage(str(DOWNLOAD_DIR.parent))
    return stat.free


def task_path(task_id):
    return TASKS_DIR / f'{task_id}.json'


def load_task(task_id):
    p = task_path(task_id)
    if p.exists():
        return json.loads(p.read_text())
    return None


def save_task(task_id, data):
    task_path(task_id).write_text(json.dumps(data, indent=2, ensure_ascii=False))


def list_tasks():
    tasks = []
    for f in TASKS_DIR.glob('*.json'):
        try:
            tasks.append(json.loads(f.read_text()))
        except:
            pass
    tasks.sort(key=lambda x: x.get('created_at', ''), reverse=True)
    return tasks


def cleanup_expired():
    """Delete task files older than 24 hours"""
    cutoff = datetime.now() - timedelta(hours=24)
    for f in TASKS_DIR.glob('*.json'):
        try:
            task = json.loads(f.read_text())
            created = datetime.fromisoformat(task.get('created_at', '2020-01-01T00:00:00'))
            if created < cutoff:
                # Delete repo dir and zip
                repo_dir = task.get('repo_dir')
                if repo_dir and os.path.isdir(repo_dir):
                    shutil.rmtree(repo_dir, ignore_errors=True)
                zip_path = task.get('zip_path')
                if zip_path and os.path.exists(zip_path):
                    os.remove(zip_path)
                f.unlink()
        except:
            pass


def do_clone(task_id, repo_url):
    global active_tasks
    task = load_task(task_id)
    if not task:
        return

    repo_name = task['repo_name']
    repo_dir = os.path.join(str(DOWNLOAD_DIR), f'repos_{task_id}', repo_name)
    zip_path = os.path.join(str(DOWNLOAD_DIR), f'{task_id}_{repo_name}.zip')

    try:
        save_task(task_id, {**task, 'status': 'cloning', 'started_at': datetime.now().isoformat()})

        # Check disk space
        free = get_disk_free()
        if free < 1024 * 1024 * 1024:  # < 1GB
            save_task(task_id, {**task, 'status': 'error', 'error': 'Server disk space low'})
            return

        # Shallow clone
        env = os.environ.copy()
        env['GIT_TERMINAL_PROMPT'] = '0'
        result = subprocess.run(
            ['git', 'clone', '--depth=1', '--single-branch', repo_url, repo_dir],
            capture_output=True, text=True, timeout=600, env=env
        )

        if result.returncode != 0:
            # Try with different branch names
            for branch in ['main', 'master']:
                if os.path.isdir(repo_dir):
                    shutil.rmtree(repo_dir, ignore_errors=True)
                result = subprocess.run(
                    ['git', 'clone', '--depth=1', '-b', branch, repo_url, repo_dir],
                    capture_output=True, text=True, timeout=600, env=env
                )
                if result.returncode == 0:
                    break

        if result.returncode != 0:
            save_task(task_id, {**task, 'status': 'error',
                               'error': f'Clone failed: {result.stderr[:500]}'})
            return

        # Check size
        total_size = sum(
            os.path.getsize(os.path.join(dirpath, filename))
            for dirpath, dirnames, filenames in os.walk(repo_dir)
            for filename in filenames
        )
        if total_size > MAX_REPO_SIZE:
            shutil.rmtree(repo_dir, ignore_errors=True)
            save_task(task_id, {**task, 'status': 'error',
                               'error': f'Repo too large: {total_size / 1024 / 1024:.1f}MB > {MAX_REPO_SIZE / 1024 / 1024:.0f}MB limit'})
            return

        # Zip
        save_task(task_id, {**task, 'status': 'zipping',
                           'size_mb': round(total_size / 1024 / 1024, 2)})

        shutil.make_archive(zip_path.replace('.zip', ''), 'zip', repo_dir, repo_name)

        if not os.path.exists(zip_path):
            save_task(task_id, {**task, 'status': 'error', 'error': 'Zip failed'})
            return

        zip_size = os.path.getsize(zip_path)
        save_task(task_id, {
            **task,
            'status': 'ready',
            'zip_path': zip_path,
            'zip_size_mb': round(zip_size / 1024 / 1024, 2),
            'finished_at': datetime.now().isoformat(),
            'size_mb': round(total_size / 1024 / 1024, 2),
            'repo_dir': repo_dir,
        })

    except subprocess.TimeoutExpired:
        save_task(task_id, {**task, 'status': 'error', 'error': 'Clone timeout (10 min)'})
        if os.path.isdir(repo_dir):
            shutil.rmtree(repo_dir, ignore_errors=True)
    except Exception as e:
        save_task(task_id, {**task, 'status': 'error', 'error': str(e)[:500]})
        if os.path.isdir(repo_dir):
            shutil.rmtree(repo_dir, ignore_errors=True)
    finally:
        with task_lock:
            active_tasks -= 1


# --- Routes ---

@app.route('/')
def index():
    if 'logged_in' not in session:
        return redirect(url_for('login'))
    return render_template('index.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        if request.form.get('password') == PASSWORD:
            session['logged_in'] = True
            return redirect(url_for('index'))
        return render_template('login.html', error='Wrong password')
    return render_template('login.html')


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


@app.route('/api/clone', methods=['POST'])
def clone_repo():
    if 'logged_in' not in session:
        return jsonify({'error': 'Not logged in'}), 401

    url = request.json.get('url', '').strip().rstrip('/')
    if not GITHUB_RE.match(url):
        return jsonify({'error': 'Invalid GitHub URL. Use format: https://github.com/user/repo'}), 400

    # Sanitize repo name
    parts = url.replace('https://github.com/', '').replace('http://github.com/', '').split('/')
    repo_name = parts[-1].replace('.git', '') if len(parts) >= 2 else 'repo'
    repo_name = re.sub(r'[^\w.\-]', '_', repo_name)

    with task_lock:
        global active_tasks
        if active_tasks >= MAX_CONCURRENT:
            return jsonify({'error': f'Max {MAX_CONCURRENT} concurrent tasks. Please wait.'}), 429
        active_tasks += 1

    task_id = secrets.token_hex(8)
    task = {
        'id': task_id,
        'url': url,
        'repo_name': repo_name,
        'status': 'queued',
        'created_at': datetime.now().isoformat(),
    }
    save_task(task_id, task)

    threading.Thread(target=do_clone, args=(task_id, url), daemon=True).start()

    return jsonify({'task_id': task_id, 'status': 'queued'})


@app.route('/api/tasks')
def get_tasks():
    if 'logged_in' not in session:
        return jsonify({'error': 'Not logged in'}), 401
    cleanup_expired()
    return jsonify(list_tasks())


@app.route('/api/tasks/<task_id>')
def get_task(task_id):
    if 'logged_in' not in session:
        return jsonify({'error': 'Not logged in'}), 401
    task = load_task(task_id)
    if not task:
        return jsonify({'error': 'Task not found'}), 404
    return jsonify(task)


@app.route('/download/<task_id>')
def download(task_id):
    if 'logged_in' not in session:
        return redirect(url_for('login'))
    task = load_task(task_id)
    if not task or task['status'] != 'ready':
        abort(404)
    zip_path = task.get('zip_path')
    if not zip_path or not os.path.exists(zip_path):
        abort(404)
    repo_name = task.get('repo_name', 'repo')
    return send_file(zip_path, as_attachment=True, download_name=f'{repo_name}.zip')


# Background cleanup
def cleanup_loop():
    while True:
        time.sleep(3600)  # Every hour
        cleanup_expired()

threading.Thread(target=cleanup_loop, daemon=True).start()


if __name__ == '__main__':
    cleanup_expired()
    print(f'GitHub Mirror starting on port {PORT}')
    print(f'Download dir: {DOWNLOAD_DIR}')
    print(f'Max repo size: {MAX_REPO_SIZE / 1024 / 1024 / 1024:.0f}GB')
    app.run(host='0.0.0.0', port=PORT, debug=False)
