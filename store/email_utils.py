import logging
from email.utils import formataddr
from django.conf import settings
from django.contrib.auth.models import User
from django.core.mail import EmailMultiAlternatives, get_connection
from django.utils.html import escape

from .models import StoreEmailConfig, NewsletterSubscriber, Order, EmailLog

logger = logging.getLogger(__name__)


def get_active_email_config():
    """
    Returns (is_smtp_ready, config_dict) checking StoreEmailConfig first,
    then falling back to environment/settings EMAIL_HOST_USER.
    """
    cfg = StoreEmailConfig.objects.filter(is_active=True).order_by('-updated_at').first()
    if cfg and cfg.smtp_user and cfg.smtp_password:
        return True, {
            'sender_name': cfg.sender_name or 'Sadguru Krupa Menswear',
            'host': cfg.smtp_host or 'smtp.gmail.com',
            'port': int(cfg.smtp_port or 587),
            'user': cfg.smtp_user.strip(),
            'password': cfg.smtp_password.strip(),
            'use_tls': bool(cfg.use_tls),
            'source': 'STORE_CONFIG',
        }

    env_user = getattr(settings, 'EMAIL_HOST_USER', '') or ''
    env_pass = getattr(settings, 'EMAIL_HOST_PASSWORD', '') or ''
    if env_user and env_pass:
        return True, {
            'sender_name': getattr(settings, 'STORE_SETTINGS', {}).get('NAME', 'Sadguru Krupa Menswear'),
            'host': getattr(settings, 'EMAIL_HOST', 'smtp.gmail.com'),
            'port': int(getattr(settings, 'EMAIL_PORT', 587)),
            'user': env_user,
            'password': env_pass,
            'use_tls': bool(getattr(settings, 'EMAIL_USE_TLS', True)),
            'source': 'ENV_SETTINGS',
        }

    return False, {
        'sender_name': cfg.sender_name if cfg else 'Sadguru Krupa Menswear',
        'host': cfg.smtp_host if cfg else 'smtp.gmail.com',
        'port': int(cfg.smtp_port) if cfg else 587,
        'user': cfg.smtp_user if cfg else '',
        'password': '',
        'use_tls': True,
        'source': 'LOG_ONLY',
    }


def _open_smtp_connection(cfg):
    return get_connection(
        backend='django.core.mail.backends.smtp.EmailBackend',
        host=cfg['host'],
        port=cfg['port'],
        username=cfg['user'],
        password=cfg['password'],
        use_tls=cfg['use_tls'],
        fail_silently=False,
        timeout=6,
    )


def register_email_subscriber(email, name='', source='CHECKOUT'):
    """Store unique customer email in NewsletterSubscriber for future offer broadcasts."""
    clean_email = (email or '').strip().lower()
    if not clean_email or '@' not in clean_email or '.' not in clean_email.split('@')[-1]:
        return None
    sub, created = NewsletterSubscriber.objects.get_or_create(
        email=clean_email,
        defaults={
            'name': (name or '').strip()[:120],
            'source': source,
            'is_active': True,
        },
    )
    if not created and name and not sub.name:
        sub.name = name.strip()[:120]
        sub.save(update_fields=['name'])
    return sub


def collect_audience_emails(audience='ALL', test_email=''):
    """
    Collect deduplicated list of dicts [{'email': ..., 'name': ..., 'source': ...}]
    honoring unsubscribed NewsletterSubscriber entries.
    """
    if audience == 'TEST':
        clean_test = (test_email or '').strip().lower()
        if not clean_test or '@' not in clean_test:
            return []
        return [{'email': clean_test, 'name': 'Store Preview', 'source': 'TEST'}]

    unsubscribed = set(
        e.lower() for e in NewsletterSubscriber.objects.filter(is_active=False).values_list('email', flat=True)
    )
    people = {}

    if audience in ('ALL', 'BUYERS'):
        orders = Order.objects.exclude(customer_email__isnull=True).exclude(customer_email='').order_by('-created_at')
        for o in orders.only('customer_email', 'customer_name'):
            em = (o.customer_email or '').strip().lower()
            if em and '@' in em and em not in unsubscribed and em not in people:
                people[em] = {'email': em, 'name': o.customer_name or 'Valued Customer', 'source': 'Order'}

    if audience == 'ALL':
        for u in User.objects.exclude(email='').only('email', 'first_name', 'username'):
            em = (u.email or '').strip().lower()
            if em and '@' in em and em not in unsubscribed and em not in people:
                people[em] = {'email': em, 'name': u.first_name or u.username or 'Member', 'source': 'Account'}

    if audience in ('ALL', 'SUBSCRIBERS'):
        for sub in NewsletterSubscriber.objects.filter(is_active=True):
            em = (sub.email or '').strip().lower()
            if em and '@' in em and em not in people:
                people[em] = {'email': em, 'name': sub.name or 'Subscriber', 'source': sub.source or 'Subscriber'}

    return list(people.values())


def _base_url(request=None):
    if request is not None:
        try:
            return request.build_absolute_uri('/').rstrip('/')
        except Exception:
            pass
    return 'http://127.0.0.1:8000'


def _wrap_html_template(badge, title, body_html, base_url, recipient_email=''):
    store_cfg = getattr(settings, 'STORE_SETTINGS', {})
    store_name = escape(store_cfg.get('NAME', 'Sadguru Krupa'))
    address = escape(store_cfg.get('ADDRESS', 'Shop No 01, Delhi Gate, Sarjepura, Ahilyanagar 414001'))
    phone = escape(store_cfg.get('PHONE', '+91 98765 43210'))
    unsub_html = ''
    if recipient_email:
        unsub_link = f"{base_url}/newsletter/unsubscribe/?email={recipient_email}"
        unsub_html = f'<p style="margin:8px 0 0;font-size:11px;color:#888888;">Don\'t want promotional offer emails? <a href="{escape(unsub_link)}" style="color:#b8862b;text-decoration:underline;">Unsubscribe here</a></p>'

    return f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0;padding:0;background-color:#f4f4f5;font-family:'Segoe UI',Arial,sans-serif;color:#111111;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="600" cellspacing="0" cellpadding="0" style="max-width:600px;width:100%;background:#ffffff;border-radius:16px;overflow:hidden;border:1px solid #e5e7eb;">
          <tr>
            <td style="background:#111111;padding:24px 28px;text-align:center;">
              <div style="font-size:20px;font-weight:800;letter-spacing:2px;color:#f0c870;">{store_name.upper()}</div>
              <div style="font-size:11px;letter-spacing:2px;text-transform:uppercase;color:#a1a1aa;margin-top:4px;">Everything For Mens &bull; Ahilyanagar</div>
            </td>
          </tr>
          <tr>
            <td style="padding:28px;">
              <span style="display:inline-block;background:#fef3c7;color:#92400e;border:1px solid #fde68a;font-size:11px;font-weight:700;letter-spacing:1px;text-transform:uppercase;padding:4px 10px;border-radius:999px;">{escape(badge)}</span>
              <h1 style="margin:14px 0 12px;font-size:22px;line-height:1.3;color:#111111;">{escape(title)}</h1>
              {body_html}
            </td>
          </tr>
          <tr>
            <td style="background:#fafafa;padding:20px 28px;border-top:1px solid #e5e7eb;text-align:center;font-size:12px;color:#6b7280;">
              <strong style="color:#111111;">{store_name} Menswear Showroom</strong><br>
              {address}<br>
              Call / WhatsApp: {phone}
              {unsub_html}
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def send_branded_email(recipient_email, recipient_name, subject, html_body, text_body, email_type, related_order_id=''):
    """Send a single email if SMTP is configured, otherwise record a clean SIMULATED log."""
    clean_email = (recipient_email or '').strip()
    if not clean_email or '@' not in clean_email:
        return 'SKIPPED', 'No valid recipient email.'

    is_ready, cfg = get_active_email_config()
    if not is_ready:
        EmailLog.objects.create(
            recipient_email=clean_email,
            recipient_name=(recipient_name or '')[:120],
            email_type=email_type,
            subject=subject[:255],
            status='SIMULATED',
            error_message='SMTP not active — configure Store Gmail in Promotions Dashboard to deliver live.',
            related_order_id=related_order_id or '',
        )
        return 'SIMULATED', 'Logged locally (SMTP not active yet).'

    try:
        conn = _open_smtp_connection(cfg)
        from_header = formataddr((cfg['sender_name'], cfg['user']))
        msg = EmailMultiAlternatives(
            subject=subject,
            body=text_body,
            from_email=from_header,
            to=[clean_email],
            connection=conn,
        )
        msg.attach_alternative(html_body, 'text/html')
        msg.send(fail_silently=False)
        EmailLog.objects.create(
            recipient_email=clean_email,
            recipient_name=(recipient_name or '')[:120],
            email_type=email_type,
            subject=subject[:255],
            status='SENT',
            related_order_id=related_order_id or '',
        )
        return 'SENT', ''
    except Exception as exc:
        logger.warning('Email send failed to %s: %s', clean_email, exc)
        EmailLog.objects.create(
            recipient_email=clean_email,
            recipient_name=(recipient_name or '')[:120],
            email_type=email_type,
            subject=subject[:255],
            status='FAILED',
            error_message=str(exc)[:500],
            related_order_id=related_order_id or '',
        )
        return 'FAILED', str(exc)


def send_welcome_email(user, request=None):
    """Send welcome email when a customer creates an account with an email ID."""
    if not user or not user.email:
        return 'SKIPPED', ''
    base = _base_url(request)
    name = user.first_name or user.username or 'Customer'
    register_email_subscriber(user.email, name, 'REGISTER')

    subject = "Welcome to Sadguru Krupa Menswear, Ahilyanagar!"
    body_html = f"""
        <p style="font-size:14px;line-height:1.6;color:#374151;">Namaste <strong>{escape(name)}</strong>,</p>
        <p style="font-size:14px;line-height:1.6;color:#374151;">
            Thank you for creating your account with <strong>Sadguru Krupa Menswear</strong>. You can now enjoy faster checkout, live order tracking, digital GST invoices, and exclusive seasonal menswear offers.
        </p>
        <div style="background:#fffbeb;border:1px dashed #d97706;border-radius:12px;padding:16px;text-align:center;margin:20px 0;">
            <div style="font-size:11px;text-transform:uppercase;color:#92400e;font-weight:700;">Welcome Offer Code</div>
            <div style="font-size:22px;font-weight:800;letter-spacing:2px;color:#111111;margin:4px 0;">WELCOME15</div>
            <div style="font-size:12px;color:#78350f;">15% OFF on orders above ₹999</div>
        </div>
        <div style="text-align:center;margin:24px 0;">
            <a href="{base}/products/" style="display:inline-block;background:#111111;color:#ffffff;text-decoration:none;font-weight:700;font-size:13px;padding:12px 24px;border-radius:10px;">Explore Menswear Collection &rarr;</a>
        </div>
    """
    html = _wrap_html_template('Welcome Member', subject, body_html, base, user.email)
    text = f"Namaste {name}, welcome to Sadguru Krupa Menswear! Use code WELCOME15 for 15% OFF on orders above Rs.999. Shop now: {base}/products/"
    return send_branded_email(user.email, name, subject, html, text, 'WELCOME')


def send_order_confirmation_email(order, request=None):
    """Send itemized order confirmation & digital receipt email."""
    if not order or not order.customer_email:
        return 'SKIPPED', ''
    base = _base_url(request)
    register_email_subscriber(order.customer_email, order.customer_name, 'POS' if order.delivery_type == 'COUNTER_SALE' else 'CHECKOUT')

    items_rows = ''
    items_text = []
    for item in order.items.all():
        items_rows += f"""
            <tr>
                <td style="padding:8px 0;border-bottom:1px solid #f3f4f6;font-size:13px;color:#111111;">{escape(item.product_name)} <span style="color:#6b7280;">({escape(item.size)} &times; {item.quantity})</span></td>
                <td style="padding:8px 0;border-bottom:1px solid #f3f4f6;font-size:13px;font-weight:700;text-align:right;color:#111111;">₹{int(round(float(item.total_price)))}</td>
            </tr>
        """
        items_text.append(f"- {item.quantity}x {item.product_name} ({item.size}): Rs.{int(round(float(item.total_price)))}")

    discount_row = ''
    if float(order.discount_amount or 0) > 0:
        discount_row = f"""
            <tr>
                <td style="padding:6px 0;font-size:13px;color:#047857;">Discount ({escape(order.coupon_code or 'Offer')})</td>
                <td style="padding:6px 0;font-size:13px;font-weight:700;text-align:right;color:#047857;">-₹{int(round(float(order.discount_amount)))}</td>
            </tr>
        """

    subject = f"Order Confirmed #{order.order_id} | Sadguru Krupa Menswear"
    body_html = f"""
        <p style="font-size:14px;line-height:1.6;color:#374151;">Namaste <strong>{escape(order.customer_name)}</strong>,</p>
        <p style="font-size:14px;line-height:1.6;color:#374151;">
            Thank you for shopping with Sadguru Krupa! Your order <strong>#{escape(order.order_id)}</strong> has been received.
        </p>
        <div style="background:#f9fafb;border:1px solid #e5e7eb;border-radius:12px;padding:16px;margin:16px 0;">
            <div style="font-size:12px;color:#4b5563;margin-bottom:8px;">
                <strong>Delivery:</strong> {escape(order.get_delivery_type_display())}<br>
                <strong>Payment:</strong> {escape(order.get_payment_method_display())} ({escape(order.get_payment_status_display())})
            </div>
            <table width="100%" cellspacing="0" cellpadding="0">
                {items_rows}
                {discount_row}
                <tr>
                    <td style="padding-top:10px;font-size:15px;font-weight:800;color:#111111;">Total Amount</td>
                    <td style="padding-top:10px;font-size:16px;font-weight:800;text-align:right;color:#111111;">₹{int(round(float(order.total_amount)))}</td>
                </tr>
            </table>
        </div>
        <div style="text-align:center;margin:22px 0;">
            <a href="{base}/order/{order.order_id}/invoice/" style="display:inline-block;background:#111111;color:#ffffff;text-decoration:none;font-weight:700;font-size:13px;padding:11px 20px;border-radius:10px;margin:4px;">View Digital Invoice</a>
            <a href="{base}/track-order/?order_query={order.order_id}" style="display:inline-block;background:#b8862b;color:#ffffff;text-decoration:none;font-weight:700;font-size:13px;padding:11px 20px;border-radius:10px;margin:4px;">Track Order</a>
        </div>
    """
    html = _wrap_html_template('Order Receipt', f"Order #{order.order_id} Confirmed", body_html, base, order.customer_email)
    text = f"Namaste {order.customer_name}, your order #{order.order_id} (Total Rs.{int(round(float(order.total_amount)))}) is confirmed.\n" + "\n".join(items_text) + f"\nInvoice: {base}/order/{order.order_id}/invoice/"
    return send_branded_email(order.customer_email, order.customer_name, subject, html, text, 'ORDER_CONFIRM', related_order_id=order.order_id)


def send_order_status_email(order, request=None):
    """Notify customer by email when Store Manager updates order fulfillment status."""
    if not order or not order.customer_email:
        return 'SKIPPED', ''
    base = _base_url(request)
    status_display = order.get_order_status_display()
    subject = f"Order #{order.order_id} Update: {status_display} | Sadguru Krupa"
    body_html = f"""
        <p style="font-size:14px;line-height:1.6;color:#374151;">Namaste <strong>{escape(order.customer_name)}</strong>,</p>
        <p style="font-size:14px;line-height:1.6;color:#374151;">
            There is a new update on your Sadguru Krupa Menswear order <strong>#{escape(order.order_id)}</strong>:
        </p>
        <div style="background:#ecfdf5;border:1px solid #a7f3d0;border-radius:12px;padding:16px;text-align:center;margin:18px 0;">
            <div style="font-size:11px;text-transform:uppercase;color:#065f46;font-weight:700;">Current Status</div>
            <div style="font-size:20px;font-weight:800;color:#064e3b;margin-top:4px;">{escape(status_display)}</div>
        </div>
        <div style="text-align:center;margin:22px 0;">
            <a href="{base}/track-order/?order_query={order.order_id}" style="display:inline-block;background:#111111;color:#ffffff;text-decoration:none;font-weight:700;font-size:13px;padding:12px 24px;border-radius:10px;">Track Live Status &rarr;</a>
        </div>
    """
    html = _wrap_html_template('Order Update', f"Order #{order.order_id}: {status_display}", body_html, base, order.customer_email)
    text = f"Namaste {order.customer_name}, your Sadguru Krupa order #{order.order_id} is now: {status_display}. Track at {base}/track-order/?order_query={order.order_id}"
    return send_branded_email(order.customer_email, order.customer_name, subject, html, text, 'ORDER_STATUS', related_order_id=order.order_id)


def render_offer_preview_html(badge, headline, message, coupon_code='', cta_text='Shop Offer Now', cta_url='/products/', base_url='http://127.0.0.1:8000', recipient_name='Valued Customer', recipient_email=''):
    """Builds the promotional offer email HTML used both for sending and live preview."""
    full_cta = cta_url if cta_url.startswith('http') else f"{base_url}{cta_url if cta_url.startswith('/') else '/' + cta_url}"
    coupon_block = ''
    if coupon_code:
        coupon_block = f"""
            <div style="background:#fffbeb;border:2px dashed #b8862b;border-radius:12px;padding:16px;text-align:center;margin:20px 0;">
                <div style="font-size:11px;text-transform:uppercase;letter-spacing:1px;color:#92400e;font-weight:700;">Use Coupon Code at Checkout</div>
                <div style="font-size:24px;font-weight:900;letter-spacing:3px;color:#111111;margin:6px 0;">{escape(coupon_code.upper())}</div>
                <div style="font-size:12px;color:#78350f;">Valid Online &amp; at Delhi Gate Showroom, Ahilyanagar</div>
            </div>
        """

    formatted_msg = '<br>'.join(escape(line) for line in (message or '').splitlines())
    body_html = f"""
        <p style="font-size:14px;line-height:1.6;color:#374151;">Namaste <strong>{escape(recipient_name)}</strong>,</p>
        <p style="font-size:14px;line-height:1.7;color:#374151;">{formatted_msg}</p>
        {coupon_block}
        <div style="text-align:center;margin:24px 0;">
            <a href="{escape(full_cta)}" style="display:inline-block;background:#111111;color:#f0c870;text-decoration:none;font-weight:800;font-size:14px;padding:13px 28px;border-radius:10px;">{escape(cta_text or 'Shop Offer Now')} &rarr;</a>
        </div>
    """
    return _wrap_html_template(badge or 'EXCLUSIVE OFFER', headline, body_html, base_url, recipient_email)


def send_offer_campaign(campaign, recipients, base_url='http://127.0.0.1:8000'):
    """Send a promotional offer campaign to all recipients and update campaign/log metrics."""
    is_ready, cfg = get_active_email_config()
    campaign.recipient_count = len(recipients)
    campaign.delivery_mode = 'SMTP' if is_ready else 'PREVIEW_LOG'

    sent = 0
    failed = 0
    conn = None

    if is_ready and recipients:
        try:
            conn = _open_smtp_connection(cfg)
            conn.open()
        except Exception as exc:
            logger.warning('SMTP connection failed for campaign %s: %s', campaign.id, exc)
            conn = None

    for rec in recipients:
        em = rec['email']
        name = rec.get('name') or 'Valued Customer'
        html = render_offer_preview_html(
            badge=campaign.badge,
            headline=campaign.headline,
            message=campaign.message,
            coupon_code=campaign.coupon_code,
            cta_text=campaign.cta_text,
            cta_url=campaign.cta_url,
            base_url=base_url,
            recipient_name=name,
            recipient_email=em,
        )
        full_cta = campaign.cta_url if campaign.cta_url.startswith('http') else f"{base_url}{campaign.cta_url}"
        coupon_txt = f"\nUse Coupon Code: {campaign.coupon_code.upper()}" if campaign.coupon_code else ''
        text = f"Namaste {name},\n\n{campaign.headline}\n{campaign.message}{coupon_txt}\n\nShop now: {full_cta}"

        if not is_ready:
            EmailLog.objects.create(
                recipient_email=em,
                recipient_name=name[:120],
                email_type='OFFER',
                subject=campaign.title[:255],
                status='SIMULATED',
                error_message='Logged in Preview Mode (configure Gmail SMTP to deliver live).',
            )
            sent += 1
            continue

        if conn is None:
            EmailLog.objects.create(
                recipient_email=em,
                recipient_name=name[:120],
                email_type='OFFER',
                subject=campaign.title[:255],
                status='FAILED',
                error_message='Could not connect to SMTP server. Check Gmail & App Password.',
            )
            failed += 1
            continue

        try:
            from_header = formataddr((cfg['sender_name'], cfg['user']))
            msg = EmailMultiAlternatives(
                subject=campaign.title,
                body=text,
                from_email=from_header,
                to=[em],
                connection=conn,
            )
            msg.attach_alternative(html, 'text/html')
            msg.send(fail_silently=False)
            EmailLog.objects.create(
                recipient_email=em,
                recipient_name=name[:120],
                email_type='OFFER',
                subject=campaign.title[:255],
                status='SENT',
            )
            sent += 1
        except Exception as exc:
            EmailLog.objects.create(
                recipient_email=em,
                recipient_name=name[:120],
                email_type='OFFER',
                subject=campaign.title[:255],
                status='FAILED',
                error_message=str(exc)[:500],
            )
            failed += 1

    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass

    campaign.sent_count = sent
    campaign.failed_count = failed
    campaign.save()
    return campaign


def send_otp_email(email, name, otp_code, purpose='PASSWORD_RESET', request=None):
    """Send a 6-digit OTP via email for Password Reset or Email OTP Sign-In."""
    base = _base_url(request)
    is_login = purpose == 'EMAIL_LOGIN'
    badge = 'One-Time Sign In' if is_login else 'Password Reset'
    headline = 'Your 6-Digit Sign-In Code' if is_login else 'Reset Your Sadguru Krupa Password'
    subject = f"{otp_code} is your Sadguru Krupa {'Sign-In' if is_login else 'Password Reset'} OTP"

    body_html = f"""
        <p style="font-size:14px;line-height:1.6;color:#374151;">Namaste <strong>{escape(name or 'Customer')}</strong>,</p>
        <p style="font-size:14px;line-height:1.6;color:#374151;">
            Use the 6-digit verification code below to {'sign in to your account' if is_login else 'reset your account password'}. This code is valid for <strong>10 minutes</strong>.
        </p>
        <div style="background:#f9fafb;border:2px dashed #b8862b;border-radius:14px;padding:18px;text-align:center;margin:20px 0;">
            <div style="font-size:11px;text-transform:uppercase;color:#92400e;font-weight:700;letter-spacing:1px;">Verification Code</div>
            <div style="font-size:32px;font-weight:900;letter-spacing:8px;color:#111111;margin-top:6px;font-family:monospace;">{escape(otp_code)}</div>
        </div>
        <p style="font-size:12px;color:#6b7280;">If you did not request this code, you can safely ignore this email.</p>
    """
    html = _wrap_html_template(badge, headline, body_html, base)
    text = f"Namaste {name or 'Customer'}, your Sadguru Krupa verification code is: {otp_code} (valid for 10 minutes)."
    return send_branded_email(email, name or 'Customer', subject, html, text, 'OTP')

