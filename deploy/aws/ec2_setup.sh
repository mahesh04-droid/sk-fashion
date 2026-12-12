#!/usr/bin/env bash
set -o errexit

PROJECT_DIR="/home/ubuntu/sk-fashion"

echo "==> Installing system dependencies (Python, Postgres client libs, Nginx, Certbot)..."
sudo apt-get update -y
sudo apt-get install -y python3-pip python3-venv python3-dev libpq-dev nginx certbot python3-certbot-nginx git

cd "$PROJECT_DIR"

if [ ! -d venv ]; then
    echo "==> Creating Python virtual environment..."
    python3 -m venv venv
fi

# shellcheck disable=SC1091
source venv/bin/activate

echo "==> Installing Python packages..."
pip install --upgrade pip
pip install -r requirements.txt

if [ ! -f .env ]; then
    echo "==> Creating .env from .env.example (update Razorpay/Email/RDS/S3 values later as needed)..."
    cp .env.example .env
    RAND_KEY=$(python -c "import secrets; print(secrets.token_urlsafe(50))")
    sed -i "s|SECRET_KEY=replace-with-strong-random-secret-key|SECRET_KEY=${RAND_KEY}|" .env
    sed -i "s|DEBUG=True|DEBUG=False|" .env
    sed -i "s|ALLOWED_HOSTS=.*|ALLOWED_HOSTS=*|" .env
fi

echo "==> Running database migrations..."
python manage.py migrate --noinput

echo "==> Seeding initial catalog if database is empty..."
python -c "import os, django; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'sk_fashion.settings'); django.setup(); from store.models import Category; from django.core.management import call_command; Category.objects.exists() or call_command('loaddata', 'catalog_seed')"

echo "==> Collecting static files & ensuring Nginx permissions..."
python manage.py collectstatic --noinput
sudo usermod -a -G ubuntu www-data
sudo chmod g+rx /home/ubuntu
chmod -R a+rX "$PROJECT_DIR/staticfiles" "$PROJECT_DIR/media"

echo "==> Syncing media/ to S3 if AWS_STORAGE_BUCKET_NAME is configured..."
python deploy/aws/sync_media_to_s3.py || true

echo "==> Installing systemd service & Nginx site..."
sudo cp deploy/aws/sk-fashion.service /etc/systemd/system/sk-fashion.service
sudo cp deploy/aws/nginx_sk_fashion.conf /etc/nginx/sites-available/sk-fashion
sudo ln -sf /etc/nginx/sites-available/sk-fashion /etc/nginx/sites-enabled/sk-fashion
sudo rm -f /etc/nginx/sites-enabled/default

sudo nginx -t
sudo systemctl daemon-reload
sudo systemctl enable --now sk-fashion
sudo systemctl restart nginx

echo "==> EC2 setup complete! Next: create admin user with 'python manage.py createsuperuser'."
