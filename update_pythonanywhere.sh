#!/usr/bin/env bash
set -o errexit

if [ -f db.sqlite3 ]; then
  cp db.sqlite3 "db.sqlite3.bak.$(date +%Y%m%d_%H%M%S)"
fi

git pull origin main

if [ -f venv/bin/activate ]; then
  # shellcheck disable=SC1091
  source venv/bin/activate
fi

pip install -r requirements.txt
python manage.py migrate --noinput
python manage.py collectstatic --noinput

if [ "${1:-}" = "--seed" ]; then
  python manage.py shell -c "from store.models import Category, Product, ProductVariant, StoreBanner, Coupon; ProductVariant.objects.all().delete(); Product.objects.all().delete(); Category.objects.all().delete(); StoreBanner.objects.all().delete(); Coupon.objects.all().delete()"
  python manage.py loaddata catalog_seed
fi

echo "Update complete! Now click Reload on the PythonAnywhere Web tab."
