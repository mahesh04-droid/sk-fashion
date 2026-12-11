#!/usr/bin/env bash
set -o errexit

pip install -r requirements.txt
python manage.py collectstatic --noinput
python manage.py migrate --noinput

# Load initial storefront catalog once on fresh deploys (safe no-op if already seeded)
python -c "import os, django; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'sk_fashion.settings'); django.setup(); from store.models import Category; from django.core.management import call_command; Category.objects.exists() or call_command('loaddata', 'catalog_seed')"
