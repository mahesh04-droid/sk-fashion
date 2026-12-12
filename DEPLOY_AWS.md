# Deploy Sadguru Krupa Menswear on AWS

Recommended AWS Region: **Asia Pacific (Mumbai) `ap-south-1`** for lowest latency in Maharashtra & India.

## Option A (Lowest Cost / Quickstart): EC2 Only (SQLite + Local Media)
Run the entire store on a single **EC2 `t3.micro` / `t2.micro`** (`Ubuntu 24.04 LTS`) with SQLite & local `media/` stored on the EC2 disk — no extra RDS or S3 setup required until you scale.

1. **Launch EC2**: In **AWS Console → EC2 → Launch instance**, choose **Ubuntu Server 24.04 LTS**, **`t3.micro`**, **20 GB gp3**, download your `.pem` key pair, and open Security Group ports **SSH (`22`)**, **HTTP (`80`)**, **HTTPS (`443`)**.
2. **Connect & Install in 1 Run**:
   ```bash
   ssh -i "your-key.pem" ubuntu@YOUR_EC2_PUBLIC_IP
   git clone https://github.com/mahesh04-droid/sk-fashion.git /home/ubuntu/sk-fashion
   cd /home/ubuntu/sk-fashion
   chmod +x deploy/aws/ec2_setup.sh deploy/aws/update_ec2.sh
   ./deploy/aws/ec2_setup.sh
   source venv/bin/activate && python manage.py createsuperuser
   ```
3. Visit `http://YOUR_EC2_PUBLIC_IP/` — your storefront (`103` products) is live!
4. *(Optional)* Copy your existing local database (`db.sqlite3`) from Windows to EC2:
   ```powershell
   scp -i "your-key.pem" "F:\dj\SK FASHION\db.sqlite3" ubuntu@YOUR_EC2_PUBLIC_IP:/home/ubuntu/sk-fashion/db.sqlite3
   ```
   Then run `sudo systemctl restart sk-fashion` on EC2.

---

## Option B (Production Scale): Add RDS PostgreSQL + Amazon S3
- **Compute**: AWS EC2 (`Ubuntu 24.04 LTS`, `t3.micro` or `t2.micro`) running **Nginx + Gunicorn**
- **Database**: AWS RDS **PostgreSQL** (`db.t4g.micro`) configured via `DATABASE_URL`
- **Media Storage**: **Amazon S3** bucket (`ap-south-1`) for product photos & banners (`media/`)
- **HTTPS**: Free **Let's Encrypt SSL** via Certbot

---

## Step 1: Create Amazon S3 Bucket (Media Files)
1. Open **AWS Console → S3 → Create bucket**.
2. Bucket name: e.g. `sadguru-krupa-media-ap-south-1`, Region: `ap-south-1`.
3. Under **Block Public Access**, uncheck *Block all public access* (needed so shoppers can load `/media/products/*.jpg` URLs cleanly) and acknowledge.
4. After creating the bucket, go to **Permissions → Bucket policy** and allow public read on `media/*`:
   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Sid": "PublicReadMedia",
         "Effect": "Allow",
         "Principal": "*",
         "Action": "s3:GetObject",
         "Resource": "arn:aws:s3:::YOUR_BUCKET_NAME/media/*"
       }
     ]
   }
   ```
5. Create an IAM Role (for EC2) or IAM User with `AmazonS3FullAccess` (or scoped `PutObject`, `GetObject`, `HeadObject`, `DeleteObject` on `arn:aws:s3:::YOUR_BUCKET_NAME/*`).

---

## Step 2: Create AWS RDS PostgreSQL Database
1. Open **AWS Console → RDS → Create database**.
2. Choose **PostgreSQL**, Free tier / `db.t4g.micro`.
3. DB identifier: `sadguru-krupa-db`, Master username: `postgres`, Initial database name: `sk_fashion`.
4. Under **Connectivity → VPC security group**, allow **PostgreSQL (TCP 5432)** inbound **only** from your EC2 Security Group.
5. Copy the RDS **Endpoint** (`sadguru-krupa-db.xxxxx.ap-south-1.rds.amazonaws.com`). Your connection URL will be:
   ```text
   postgresql://postgres:YOUR_DB_PASSWORD@sadguru-krupa-db.xxxxx.ap-south-1.rds.amazonaws.com:5432/sk_fashion
   ```

---

## Step 3: Launch AWS EC2 Instance
1. Open **AWS Console → EC2 → Launch instance**.
2. OS: **Ubuntu Server 24.04 LTS**, Instance type: **`t3.micro`** (or `t2.micro`), Storage: **20 GB gp3**.
3. Security Group inbound rules:
   - **SSH (`22`)**: Your IP
   - **HTTP (`80`)**: `0.0.0.0/0`
   - **HTTPS (`443`)**: `0.0.0.0/0`
4. Attach your IAM S3 Role under **Advanced details → IAM instance profile** (recommended over static keys).

---

## Step 4: Clone Repo, Configure `.env` & Run One-Time Setup
SSH into your EC2 server:
```bash
ssh -i your-key.pem ubuntu@YOUR_EC2_PUBLIC_IP
git clone https://github.com/mahesh04-droid/sk-fashion.git /home/ubuntu/sk-fashion
cd /home/ubuntu/sk-fashion
cp .env.example .env
nano .env
```

Set these production values inside `.env`:
```env
SECRET_KEY=<generate-50-char-random-string>
DEBUG=False
ALLOWED_HOSTS=YOUR_EC2_PUBLIC_IP,yourdomain.com,www.yourdomain.com
CSRF_TRUSTED_ORIGINS=https://yourdomain.com,https://www.yourdomain.com

DATABASE_URL=postgresql://postgres:YOUR_DB_PASSWORD@YOUR_RDS_ENDPOINT:5432/sk_fashion
DB_SSL_REQUIRE=True

AWS_STORAGE_BUCKET_NAME=YOUR_BUCKET_NAME
AWS_S3_REGION_NAME=ap-south-1

RAZORPAY_KEY_ID=your_live_or_test_key_id
RAZORPAY_KEY_SECRET=your_live_or_test_secret
EMAIL_HOST_USER=your_gmail@gmail.com
EMAIL_HOST_PASSWORD=your_16_char_app_password
```

Now run the automated setup script (installs Python/Nginx/Gunicorn, runs RDS migrations, seeds the `103` menswear products, uploads `media/` to S3, and starts the site):
```bash
chmod +x deploy/aws/ec2_setup.sh deploy/aws/update_ec2.sh
./deploy/aws/ec2_setup.sh
source venv/bin/activate
python manage.py createsuperuser
```

Visit `http://YOUR_EC2_PUBLIC_IP/` to verify the live storefront!

---

## Step 5: Attach Your Domain & Free SSL (HTTPS)
1. Point your domain's `A` record (`@` and `www`) in Route 53 / domain registrar to `YOUR_EC2_PUBLIC_IP`.
2. Update `server_name` in `/etc/nginx/sites-available/sk-fashion` and issue an SSL certificate:
   ```bash
   sudo sed -i "s/server_name _;/server_name yourdomain.com www.yourdomain.com;/" /etc/nginx/sites-available/sk-fashion
   sudo nginx -t && sudo systemctl reload nginx
   sudo certbot --nginx -d yourdomain.com -d www.yourdomain.com
   ```
3. In `.env`, enable HTTPS cookies & redirects, then restart Gunicorn:
   ```env
   SECURE_COOKIES=True
   SECURE_SSL_REDIRECT=True
   ```
   ```bash
   sudo systemctl restart sk-fashion
   ```

---

## Step 6: Automatic Deployments on GitHub Push
Once EC2 is running:
- **Manual SSH update**:
  ```bash
  /home/ubuntu/sk-fashion/deploy/aws/update_ec2.sh
  ```
- **GitHub Actions Auto-Deploy** ([`.github/workflows/deploy_aws.yml`](.github/workflows/deploy_aws.yml)):
  In GitHub **Settings → Secrets and variables → Actions**:
  1. Add **Secrets**: `EC2_HOST`, `EC2_USER` (`ubuntu`), `EC2_SSH_KEY` (your `.pem` private key).
  2. Add **Variable**: `ENABLE_AWS_DEPLOY` = `true`.
  Every push to `main` will automatically pull, migrate, sync new media to S3, and restart Gunicorn.
