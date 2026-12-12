#!/usr/bin/env bash
set -o errexit

PROJECT_DIR="/home/ubuntu/sk-fashion"
cd "$PROJECT_DIR"

echo "==> Pulling latest code from GitHub main..."
git pull origin main

# shellcheck disable=SC1091
source venv/bin/activate

echo "==> Installing updated dependencies..."
pip install -r requirements.txt

echo "==> Applying database migrations & collecting staticfiles..."
python manage.py migrate --noinput
python manage.py collectstatic --noinput

echo "==> Syncing new media files to S3 (if configured)..."
python deploy/aws/sync_media_to_s3.py || true

echo "==> Restarting Gunicorn service..."
sudo systemctl restart sk-fashion
sudo systemctl status sk-fashion --no-pager -n 5

echo "==> Deployment update complete!"
