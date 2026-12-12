"""Upload local media/ assets (product photos, banners) to Amazon S3.

Reads AWS_STORAGE_BUCKET_NAME and AWS_S3_REGION_NAME from .env / environment
and uploads files under s3://<bucket>/media/ so catalog_seed URLs resolve cleanly.
"""

import mimetypes
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
ENV_FILE = BASE_DIR / '.env'

if ENV_FILE.exists():
    for raw_line in ENV_FILE.read_text(encoding='utf-8').splitlines():
        line = raw_line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def sync_media():
    bucket = os.getenv('AWS_STORAGE_BUCKET_NAME', '').strip()
    if not bucket:
        print('AWS_STORAGE_BUCKET_NAME is not set; skipping S3 media upload.')
        return

    import boto3
    from botocore.exceptions import ClientError

    region = os.getenv('AWS_S3_REGION_NAME', 'ap-south-1').strip()
    media_root = BASE_DIR / 'media'
    if not media_root.exists():
        print('No local media/ directory found.')
        return

    client_kwargs = {'region_name': region}
    access_key = os.getenv('AWS_ACCESS_KEY_ID', '').strip()
    secret_key = os.getenv('AWS_SECRET_ACCESS_KEY', '').strip()
    if access_key and secret_key:
        client_kwargs['aws_access_key_id'] = access_key
        client_kwargs['aws_secret_access_key'] = secret_key

    s3 = boto3.client('s3', **client_kwargs)

    uploaded = 0
    skipped = 0
    for file_path in sorted(media_root.rglob('*')):
        if not file_path.is_file():
            continue
        rel = file_path.relative_to(media_root).as_posix()
        key = f'media/{rel}'
        size = file_path.stat().st_size

        try:
            head = s3.head_object(Bucket=bucket, Key=key)
            if head.get('ContentLength') == size:
                skipped += 1
                continue
        except ClientError:
            pass

        content_type, _ = mimetypes.guess_type(str(file_path))
        extra = {'CacheControl': 'public, max-age=2592000'}
        if content_type:
            extra['ContentType'] = content_type

        s3.upload_file(str(file_path), bucket, key, ExtraArgs=extra)
        uploaded += 1

    print(f'S3 media sync finished for s3://{bucket}/media/: uploaded={uploaded}, skipped={skipped}')


if __name__ == '__main__':
    sync_media()
