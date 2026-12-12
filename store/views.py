import re
import json
import random
import urllib.parse
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import JsonResponse
from django.db.models import Q, Sum, F, Count
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from datetime import timedelta
from django.conf import settings
try:
    import razorpay
except ImportError:
    razorpay = None
from .models import (
    Category, Product, ProductVariant, StoreBanner, Order, OrderItem,
    CustomerReview, Coupon, CustomerProfile,
    StoreEmailConfig, NewsletterSubscriber, OfferCampaign, EmailLog, EmailOTP
)
from .email_utils import (
    get_active_email_config, register_email_subscriber, collect_audience_emails,
    send_welcome_email, send_order_confirmation_email, send_order_status_email,
    send_branded_email, send_offer_campaign, send_otp_email, render_offer_preview_html, _base_url
)


def _validate_customer_contact(customer_phone, delivery_type, pincode, address_line):
    """
    Strict validation for anti-fake order protection:
    - 10-digit Indian mobile number starting with 6, 7, 8, or 9
    - Rejects dummy/repetitive numbers (e.g. 0000000000, 9999999999, 1234567890)
    - Valid 6-digit Indian PIN code for home delivery
    - Complete street address with at least 8 characters
    """
    raw_phone = str(customer_phone or '').strip()
    clean_phone = re.sub(r'\D', '', raw_phone)
    if clean_phone.startswith('91') and len(clean_phone) == 12:
        clean_phone = clean_phone[2:]

    DUMMY_PHONES = {
        '0000000000', '1111111111', '2222222222', '3333333333', '4444444444',
        '5555555555', '6666666666', '7777777777', '8888888888', '9999999999',
        '1234567890', '0123456789', '9876543210'
    }

    if not re.match(r'^[6-9]\d{9}$', clean_phone) or clean_phone in DUMMY_PHONES:
        return False, clean_phone, 'Please enter a genuine 10-digit Indian mobile number starting with 6, 7, 8, or 9.'

    if delivery_type == 'HOME_DELIVERY':
        clean_pin = re.sub(r'\D', '', str(pincode or ''))
        if not re.match(r'^[1-9]\d{5}$', clean_pin):
            return False, clean_phone, 'Please enter a valid 6-digit Indian postal PIN code (e.g. 414001).'
        if len((address_line or '').strip()) < 8:
            return False, clean_phone, 'Please enter a complete delivery address (House/Shop No, Street, Landmark) with at least 8 characters.'

    return True, clean_phone, ''


def home(request):
    banners = StoreBanner.objects.filter(is_active=True).order_by('order', 'id')
    categories = Category.objects.filter(is_featured=True).exclude(slug='test-category').order_by('order', 'name')
    featured_products = Product.objects.filter(is_available=True, is_featured=True)[:8]
    new_arrivals = Product.objects.filter(is_available=True, is_new_arrival=True)[:8]
    bestsellers = Product.objects.filter(is_available=True, is_bestseller=True)[:8]
    reviews = CustomerReview.objects.filter(is_approved=True)[:6]

    context = {
        'banners': banners,
        'categories': categories,
        'featured_products': featured_products,
        'new_arrivals': new_arrivals,
        'bestsellers': bestsellers,
        'reviews': reviews,
    }
    return render(request, 'store/home.html', context)


def product_list(request):
    from django.core.paginator import Paginator

    products = Product.objects.filter(is_available=True).select_related('category').prefetch_related('variants')
    categories = Category.objects.exclude(slug='test-category').order_by('order', 'name')
    selected_category = request.GET.get('category')
    search_query = request.GET.get('q')
    selected_fit = request.GET.get('fit')
    selected_size = request.GET.get('size')
    sort_by = request.GET.get('sort')

    current_category = None
    if selected_category:
        current_category = get_object_or_404(Category, slug=selected_category)
        products = products.filter(category=current_category)

    if search_query:
        products = products.filter(
            Q(name__icontains=search_query) |
            Q(description__icontains=search_query) |
            Q(fabric__icontains=search_query) |
            Q(category__name__icontains=search_query)
        )

    if selected_fit:
        products = products.filter(fit=selected_fit)

    if selected_size:
        products = products.filter(variants__size=selected_size, variants__stock_quantity__gt=0).distinct()

    if sort_by == 'price_low':
        products = products.order_by('discount_price')
    elif sort_by == 'price_high':
        products = products.order_by('-discount_price')
    elif sort_by == 'newest':
        products = products.order_by('-created_at')

    total_count = products.count()
    paginator = Paginator(products, 24)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    context = {
        'products': page_obj,
        'page_obj': page_obj,
        'categories': categories,
        'current_category': current_category,
        'search_query': search_query,
        'selected_fit': selected_fit,
        'selected_size': selected_size,
        'sort_by': sort_by,
        'total_count': total_count,
    }
    return render(request, 'store/product_list.html', context)


def product_detail(request, slug):
    product = get_object_or_404(Product, slug=slug, is_available=True)
    variants = product.variants.all().order_by('size')
    related_products = Product.objects.filter(category=product.category, is_available=True).exclude(id=product.id)[:4]
    
    # Approved product-specific reviews
    product_reviews = product.reviews.filter(is_approved=True).order_by('-created_at')

    # Generate WhatsApp pre-filled order text
    store_phone = getattr(settings, 'STORE_SETTINGS', {}).get('WHATSAPP_NUMBER', '919876543210')
    default_text = f"Hello Sadguru Krupa! I want to order:\n\n👕 Item: {product.name}\n💰 Price: ₹{product.discount_price}\n📍 Deliver to: [Please enter your City/Address]\n\nPlease confirm size availability!"
    whatsapp_url = f"https://wa.me/{store_phone}?text={urllib.parse.quote(default_text)}"

    context = {
        'product': product,
        'variants': variants,
        'related_products': related_products,
        'whatsapp_url': whatsapp_url,
        'product_reviews': product_reviews,
        'star_distribution': product.star_distribution,
    }
    return render(request, 'store/product_detail.html', context)


def submit_review(request, slug):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)

    product = get_object_or_404(Product, slug=slug)

    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    customer_name = data.get('customer_name', '').strip()
    customer_phone = data.get('customer_phone', '').strip()
    city = data.get('city', 'Ahilyanagar').strip() or 'Ahilyanagar'
    try:
        rating = int(data.get('rating', 5))
        if rating < 1 or rating > 5:
            rating = 5
    except (ValueError, TypeError):
        rating = 5

    headline = data.get('headline', '').strip()
    comment = data.get('comment', '').strip()

    if not customer_name:
        return JsonResponse({'status': 'error', 'message': 'Please enter your name.'}, status=400)
    if not comment:
        return JsonResponse({'status': 'error', 'message': 'Please write your review comment.'}, status=400)

    # Check verified buyer status
    is_verified = False
    if customer_phone:
        has_ordered = OrderItem.objects.filter(
            order__customer_phone__icontains=customer_phone,
            product=product
        ).exists()
        is_verified = has_ordered

    review = CustomerReview.objects.create(
        product=product,
        product_name=product.name,
        customer_name=customer_name,
        customer_phone=customer_phone,
        city=city,
        rating=rating,
        headline=headline,
        comment=comment,
        is_verified=is_verified,
        is_approved=True,
    )

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({
            'status': 'success',
            'message': 'Thank you! Your review has been published.',
            'review': {
                'customer_name': review.customer_name,
                'city': review.city,
                'rating': review.rating,
                'headline': review.headline,
                'comment': review.comment,
                'is_verified': review.is_verified,
                'created_at': review.created_at.strftime('%d %b %Y'),
            },
            'new_rating': float(product.rating),
            'new_count': product.reviews_count,
        })

    messages.success(request, 'Thank you! Your review has been published.')
    return redirect('product_detail', slug=product.slug)



def _get_cart_data(request):
    cart = request.session.get('cart', {})
    cart_items = []
    subtotal = 0

    for item_key, item_data in list(cart.items()):
        try:
            product = Product.objects.get(id=item_data['product_id'])
            item_total = float(product.discount_price) * int(item_data['quantity'])
            subtotal += item_total
            cart_items.append({
                'key': item_key,
                'product': product,
                'size': item_data.get('size', 'Standard'),
                'quantity': item_data.get('quantity', 1),
                'item_total': item_total,
            })
        except Product.DoesNotExist:
            continue

    applied_coupon_code = request.session.get('applied_coupon')
    discount_amount = 0
    applied_coupon = None

    if applied_coupon_code:
        try:
            coupon = Coupon.objects.get(code__iexact=applied_coupon_code, is_active=True)
            if subtotal >= float(coupon.min_order_amount):
                discount_amount = round(subtotal * (coupon.discount_percentage / 100.0), 2)
                applied_coupon = coupon
            else:
                del request.session['applied_coupon']
                request.session.modified = True
        except Coupon.DoesNotExist:
            if 'applied_coupon' in request.session:
                del request.session['applied_coupon']
                request.session.modified = True

    return {
        'cart_items': cart_items,
        'subtotal': subtotal,
        'discount_amount': discount_amount,
        'applied_coupon': applied_coupon,
    }


def cart_view(request):
    cart_data = _get_cart_data(request)
    cart_items = cart_data['cart_items']
    subtotal = cart_data['subtotal']
    discount_amount = cart_data['discount_amount']
    applied_coupon = cart_data['applied_coupon']

    delivery_charge = 0 if subtotal >= 999 or subtotal == 0 else 70
    grand_total = max(0, subtotal - discount_amount + delivery_charge)

    context = {
        'cart_items': cart_items,
        'subtotal': subtotal,
        'discount_amount': discount_amount,
        'applied_coupon': applied_coupon,
        'delivery_charge': delivery_charge,
        'grand_total': grand_total,
        'free_shipping_threshold': 999,
        'remaining_for_free_shipping': max(0, 999 - subtotal),
    }
    return render(request, 'store/cart.html', context)


def add_to_cart(request):
    if request.method == 'POST':
        product_id = request.POST.get('product_id')
        size = request.POST.get('size', 'M')
        quantity = int(request.POST.get('quantity', 1))

        product = get_object_or_404(Product, id=product_id)
        cart = request.session.get('cart', {})
        item_key = f"{product_id}_{size}"

        if item_key in cart:
            cart[item_key]['quantity'] += quantity
        else:
            cart[item_key] = {
                'product_id': product.id,
                'size': size,
                'quantity': quantity,
            }

        request.session['cart'] = cart
        request.session.modified = True

        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            total_items = sum(item['quantity'] for item in cart.values())
            return JsonResponse({'status': 'success', 'cart_count': total_items, 'message': f'Added {product.name} (Size: {size}) to cart!'})

        messages.success(request, f'Added {product.name} (Size: {size}) to your cart!')
        return redirect('cart_view')
    return redirect('home')


def update_cart(request):
    if request.method == 'POST':
        item_key = request.POST.get('item_key')
        action = request.POST.get('action')  # 'increase', 'decrease', or 'remove'
        cart = request.session.get('cart', {})

        if item_key in cart:
            if action == 'increase':
                cart[item_key]['quantity'] += 1
            elif action == 'decrease':
                if cart[item_key]['quantity'] > 1:
                    cart[item_key]['quantity'] -= 1
                else:
                    del cart[item_key]
            elif action == 'remove':
                del cart[item_key]

        request.session['cart'] = cart
        request.session.modified = True
        return redirect('cart_view')
    return redirect('cart_view')


def wishlist_view(request):
    wishlist_ids = request.session.get('wishlist', [])
    products = []
    if wishlist_ids:
        product_map = {
            p.id: p for p in Product.objects.filter(id__in=wishlist_ids, is_available=True).prefetch_related('variants')
        }
        for pid in reversed(wishlist_ids):
            if pid in product_map:
                products.append(product_map[pid])

    context = {
        'wishlist_products': products,
        'wishlist_total_count': len(products),
    }
    return render(request, 'store/wishlist.html', context)


def toggle_wishlist(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)

    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    product_id = data.get('product_id')
    if not product_id:
        return JsonResponse({'status': 'error', 'message': 'Product ID is required.'}, status=400)

    try:
        product_id = int(product_id)
        product = Product.objects.get(id=product_id, is_available=True)
    except (ValueError, TypeError, Product.DoesNotExist):
        return JsonResponse({'status': 'error', 'message': 'Product not found.'}, status=404)

    wishlist = request.session.get('wishlist', [])
    if product_id in wishlist:
        wishlist = [pid for pid in wishlist if pid != product_id]
        action = 'removed'
        msg = f"Removed '{product.name}' from your Wishlist."
    else:
        wishlist.append(product_id)
        action = 'added'
        msg = f"Added '{product.name}' to your Wishlist!"

    request.session['wishlist'] = wishlist
    request.session.modified = True

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({
            'status': 'success',
            'action': action,
            'product_id': product_id,
            'wishlist_count': len(wishlist),
            'message': msg,
        })

    messages.success(request, msg)
    return redirect(request.META.get('HTTP_REFERER', 'wishlist_view'))


def wishlist_move_to_bag(request):
    if request.method != 'POST':
        return redirect('wishlist_view')

    product_id = request.POST.get('product_id')
    size = request.POST.get('size', 'M')

    try:
        product_id = int(product_id)
        product = get_object_or_404(Product, id=product_id, is_available=True)
    except (ValueError, TypeError):
        return redirect('wishlist_view')

    # Add to cart
    cart = request.session.get('cart', {})
    item_key = f"{product_id}_{size}"
    if item_key in cart:
        cart[item_key]['quantity'] += 1
    else:
        cart[item_key] = {
            'product_id': product.id,
            'size': size,
            'quantity': 1,
        }
    request.session['cart'] = cart

    # Remove from wishlist
    wishlist = request.session.get('wishlist', [])
    if product_id in wishlist:
        wishlist = [pid for pid in wishlist if pid != product_id]
        request.session['wishlist'] = wishlist

    request.session.modified = True

    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        total_items = sum(item['quantity'] for item in cart.values())
        return JsonResponse({
            'status': 'success',
            'message': f"Moved '{product.name}' (Size {size}) to Bag!",
            'cart_count': total_items,
            'wishlist_count': len(wishlist),
        })

    messages.success(request, f"Moved '{product.name}' (Size {size}) to your Bag!")
    return redirect('wishlist_view')


def clear_wishlist(request):
    if request.method == 'POST':
        request.session['wishlist'] = []
        request.session.modified = True
        messages.success(request, "Your Wishlist has been cleared.")
    return redirect('wishlist_view')


def _quick_create_checkout_account(request, customer_name, customer_phone, customer_email, address_line, city, state, pincode, delivery_type, create_flag, raw_password=''):
    """
    Optionally create and sign in a new customer account during guest checkout.
    Returns (user_to_attach, created_new_bool). Never logs into an existing account without auth.
    """
    if request.user.is_authenticated:
        return request.user, False
    if str(create_flag or '').lower() not in ('1', 'true', 'on', 'yes'):
        return None, False

    clean_email = (customer_email or '').strip().lower()
    if User.objects.filter(username=customer_phone).exists() or CustomerProfile.objects.filter(phone=customer_phone).exists():
        return None, False
    if clean_email and User.objects.filter(email__iexact=clean_email).exists():
        return None, False

    pw = (raw_password or '').strip()
    user = User(username=customer_phone, email=clean_email, first_name=customer_name)
    if len(pw) >= 6:
        user.set_password(pw)
    else:
        user.set_unusable_password()
    user.save()

    prof, _ = CustomerProfile.objects.get_or_create(user=user)
    prof.phone = customer_phone
    if delivery_type == 'HOME_DELIVERY' and address_line and 'Store Pickup' not in address_line:
        prof.address_line = address_line
        prof.city = city
        prof.state = state
        prof.pincode = pincode
    prof.save()

    Order.objects.filter(customer_phone__icontains=customer_phone, user__isnull=True).update(user=user)
    if clean_email:
        send_welcome_email(user, request)

    login(request, user)
    request.session.set_expiry(60 * 60 * 24 * 30)
    return user, True


def checkout(request):
    cart_data = _get_cart_data(request)
    cart_items = cart_data['cart_items']
    subtotal = cart_data['subtotal']
    discount_amount = cart_data['discount_amount']
    applied_coupon = cart_data['applied_coupon']

    if not cart_items:
        messages.warning(request, 'Your cart is empty. Please add items before checking out!')
        return redirect('product_list')

    delivery_charge = 0 if subtotal >= 999 else 70
    grand_total = max(0, subtotal - discount_amount + delivery_charge)

    razorpay_key_id = getattr(settings, 'RAZORPAY_KEY_ID', 'rzp_test_skfashion_demo')
    store_upi_id = getattr(settings, 'STORE_UPI_ID', 'skfashion@oksbi')
    store_upi_name = getattr(settings, 'STORE_UPI_NAME', 'Sadguru Krupa')

    if request.method == 'POST':
        customer_name = request.POST.get('customer_name', '').strip()
        customer_phone = request.POST.get('customer_phone', '').strip()
        customer_email = request.POST.get('customer_email', '').strip()
        raw_delivery_type = request.POST.get('delivery_type', 'HOME_DELIVERY').strip().upper()

        if 'STORE_PICKUP' in raw_delivery_type:
            delivery_type = 'STORE_PICKUP'
            delivery_charge = 0
            address_line = 'In-Store Pickup at Delhi Gate Showroom'
            city = 'Ahilyanagar'
            state = 'Maharashtra'
            pincode = '414001'
        else:
            delivery_type = 'HOME_DELIVERY'
            delivery_charge = 0 if subtotal >= 999 else 70
            address_line = request.POST.get('address_line') or request.POST.get('delivery_address', '').strip()
            city = request.POST.get('city', 'Ahilyanagar').strip()
            state = request.POST.get('state', 'Maharashtra').strip()
            pincode = request.POST.get('pincode', '414001').strip()

        # Strict anti-fake customer validation
        if not customer_name or len(customer_name) < 2:
            messages.error(request, 'Please enter your full name (at least 2 characters).')
            return redirect('checkout')

        is_valid, clean_phone, error_msg = _validate_customer_contact(customer_phone, delivery_type, pincode, address_line)
        if not is_valid:
            messages.error(request, error_msg)
            return redirect('checkout')

        customer_phone = clean_phone
        payment_method = request.POST.get('payment_method', 'RAZORPAY').strip()
        upi_transaction_id = request.POST.get('upi_transaction_id', '').strip()
        notes = request.POST.get('notes', '').strip()
        grand_total = max(0, subtotal - discount_amount + delivery_charge)

        if payment_method not in ['RAZORPAY', 'UPI_QR']:
            payment_method = 'RAZORPAY'

        if payment_method == 'UPI_QR':
            payment_status = 'PENDING'
            order_status = 'CONFIRMED' if upi_transaction_id else 'PLACED'
        else:
            payment_status = 'PENDING'
            order_status = 'PLACED'

        attached_user, created_acct = _quick_create_checkout_account(
            request, customer_name, customer_phone, customer_email,
            address_line, city, state, pincode, delivery_type,
            request.POST.get('create_account'), request.POST.get('account_password')
        )

        order = Order.objects.create(
            user=attached_user,
            customer_name=customer_name,
            customer_phone=customer_phone,
            customer_email=customer_email,
            delivery_type=delivery_type,
            address_line=address_line,
            city=city,
            state=state,
            pincode=pincode,
            payment_method=payment_method,
            payment_status=payment_status,
            order_status=order_status,
            call_verification_status='PENDING',
            subtotal=subtotal,
            coupon_code=applied_coupon.code if applied_coupon else '',
            discount_amount=discount_amount,
            delivery_charge=delivery_charge,
            total_amount=grand_total,
            upi_transaction_id=upi_transaction_id,
            notes=notes,
        )

        if request.user.is_authenticated and hasattr(request.user, 'profile'):
            prof = request.user.profile
            if not prof.phone and customer_phone:
                prof.phone = customer_phone
            if not prof.address_line and address_line and 'Store Pickup' not in address_line:
                prof.address_line = address_line
                prof.city = city
                prof.state = state
                prof.pincode = pincode
            prof.save()

        for item in cart_items:
            OrderItem.objects.create(
                order=order,
                product=item['product'],
                product_name=item['product'].name,
                size=item['size'],
                quantity=item['quantity'],
                price=item['product'].discount_price,
            )
            # Real-time stock sync: deduct from showroom inventory
            variant = ProductVariant.objects.filter(product=item['product'], size=item['size']).first()
            if variant:
                variant.stock_quantity = max(0, variant.stock_quantity - item['quantity'])
                variant.save(update_fields=['stock_quantity'])

        # Send order confirmation & receipt email automatically if customer email is provided
        if order.customer_email:
            send_order_confirmation_email(order, request)

        # Clear cart and session coupon
        request.session['cart'] = {}
        if 'applied_coupon' in request.session:
            del request.session['applied_coupon']
        request.session.modified = True

        if created_acct:
            messages.success(request, f'Account created for {customer_name}! Your order history and saved address are ready.')

        return redirect('order_success', order_id=order.order_id)

    upi_intent_string = f"upi://pay?pa={store_upi_id}&pn={urllib.parse.quote(store_upi_name)}&am={grand_total:.2f}&cu=INR&tn=SK_Fashion_Order"

    context = {
        'cart_items': cart_items,
        'subtotal': subtotal,
        'discount_amount': discount_amount,
        'applied_coupon': applied_coupon,
        'delivery_charge': delivery_charge,
        'grand_total': grand_total,
        'razorpay_key_id': razorpay_key_id,
        'store_upi_id': store_upi_id,
        'store_upi_name': store_upi_name,
        'upi_intent_string': upi_intent_string,
    }
    return render(request, 'store/checkout.html', context)


def create_razorpay_order(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)

    cart_data = _get_cart_data(request)
    cart_items = cart_data['cart_items']
    subtotal = cart_data['subtotal']
    discount_amount = cart_data['discount_amount']
    applied_coupon = cart_data['applied_coupon']

    if not cart_items:
        return JsonResponse({'status': 'error', 'message': 'Your cart is empty.'}, status=400)

    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    customer_name = data.get('customer_name', '').strip()
    customer_phone = data.get('customer_phone', '').strip()
    customer_email = data.get('customer_email', '').strip()
    raw_delivery_type = data.get('delivery_type', 'HOME_DELIVERY').strip().upper()

    if not customer_name or len(customer_name) < 2:
        return JsonResponse({'status': 'error', 'message': 'Please provide your full name (at least 2 characters).'}, status=400)

    if 'STORE_PICKUP' in raw_delivery_type:
        delivery_type = 'STORE_PICKUP'
        delivery_charge = 0
        address_line = 'In-Store Pickup at Delhi Gate Showroom'
        city = 'Ahilyanagar'
        state = 'Maharashtra'
        pincode = '414001'
    else:
        delivery_type = 'HOME_DELIVERY'
        delivery_charge = 0 if subtotal >= 999 else 70
        address_line = data.get('address_line') or data.get('delivery_address', '').strip()
        city = data.get('city', 'Ahilyanagar').strip()
        state = data.get('state', 'Maharashtra').strip()
        pincode = data.get('pincode', '414001').strip()

    # Strict anti-fake customer validation
    is_valid, clean_phone, error_msg = _validate_customer_contact(customer_phone, delivery_type, pincode, address_line)
    if not is_valid:
        return JsonResponse({'status': 'error', 'message': error_msg}, status=400)

    customer_phone = clean_phone
    notes = data.get('notes', '').strip()
    grand_total = max(0, subtotal - discount_amount + delivery_charge)

    attached_user, _ = _quick_create_checkout_account(
        request, customer_name, customer_phone, customer_email,
        address_line, city, state, pincode, delivery_type,
        data.get('create_account'), data.get('account_password')
    )

    order = Order.objects.create(
        user=attached_user,
        customer_name=customer_name,
        customer_phone=customer_phone,
        customer_email=customer_email,
        delivery_type=delivery_type,
        address_line=address_line,
        city=city,
        state=state,
        pincode=pincode,
        payment_method='RAZORPAY',
        payment_status='PENDING',
        order_status='PLACED',
        call_verification_status='PENDING',
        subtotal=subtotal,
        coupon_code=applied_coupon.code if applied_coupon else '',
        discount_amount=discount_amount,
        delivery_charge=delivery_charge,
        total_amount=grand_total,
        notes=notes,
    )

    if request.user.is_authenticated and hasattr(request.user, 'profile'):
        prof = request.user.profile
        if not prof.phone and customer_phone:
            prof.phone = customer_phone
        if not prof.address_line and address_line and 'Store Pickup' not in address_line:
            prof.address_line = address_line
            prof.city = city
            prof.state = state
            prof.pincode = pincode
        prof.save()

    for item in cart_items:
        OrderItem.objects.create(
            order=order,
            product=item['product'],
            product_name=item['product'].name,
            size=item['size'],
            quantity=item['quantity'],
            price=item['product'].discount_price,
        )

    # Razorpay Order initiation
    amount_in_paise = int(round(float(grand_total) * 100))
    key_id = getattr(settings, 'RAZORPAY_KEY_ID', 'rzp_test_skfashion_demo')
    key_secret = getattr(settings, 'RAZORPAY_KEY_SECRET', 'skfashion_secret_demo')

    razorpay_order_id = None
    try:
        client = razorpay.Client(auth=(key_id, key_secret))
        rzp_order = client.order.create({
            'amount': amount_in_paise,
            'currency': 'INR',
            'receipt': order.order_id,
            'payment_capture': 1
        })
        razorpay_order_id = rzp_order['id']
    except Exception:
        # Fallback mock order ID for demo/testing mode
        razorpay_order_id = f"order_demo_{order.order_id}_{amount_in_paise}"

    order.razorpay_order_id = razorpay_order_id
    order.save()

    is_sandbox = (
        key_id == 'rzp_test_skfashion_demo' or
        'demo' in key_id.lower() or
        razorpay_order_id.startswith('order_demo_')
    )

    return JsonResponse({
        'status': 'success',
        'order_id': order.order_id,
        'razorpay_order_id': razorpay_order_id,
        'razorpay_key': key_id,
        'is_sandbox': is_sandbox,
        'amount': amount_in_paise,
        'currency': 'INR',
        'name': 'Sadguru Krupa',
        'description': f'Order #{order.order_id} - Menswear',
        'customer_name': order.customer_name,
        'customer_email': order.customer_email or 'customer@sadgurukrupamens.com',
        'customer_phone': order.customer_phone,
    })


def verify_razorpay_payment(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)

    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    order_id = data.get('order_id')
    razorpay_payment_id = data.get('razorpay_payment_id')
    razorpay_order_id = data.get('razorpay_order_id')
    razorpay_signature = data.get('razorpay_signature')

    order = get_object_or_404(Order, order_id=order_id)
    key_id = getattr(settings, 'RAZORPAY_KEY_ID', 'rzp_test_skfashion_demo')
    key_secret = getattr(settings, 'RAZORPAY_KEY_SECRET', 'skfashion_secret_demo')

    is_verified = False
    try:
        client = razorpay.Client(auth=(key_id, key_secret))
        client.utility.verify_payment_signature({
            'razorpay_order_id': razorpay_order_id,
            'razorpay_payment_id': razorpay_payment_id,
            'razorpay_signature': razorpay_signature
        })
        is_verified = True
    except Exception:
        # In test / demo environment or sandbox simulation
        if (
            (razorpay_order_id and razorpay_order_id.startswith('order_demo_')) or
            (razorpay_payment_id and (razorpay_payment_id.startswith('pay_test_') or razorpay_payment_id.startswith('pay_sim_') or razorpay_payment_id.startswith('pay_demo_'))) or
            key_id == 'rzp_test_skfashion_demo' or
            'demo' in key_id.lower() or
            (razorpay_signature and ('demo' in razorpay_signature or 'sim' in razorpay_signature or razorpay_signature in ('verified_signature', 'demo_verified')))
        ):
            is_verified = True

    if is_verified:
        order.payment_method = 'RAZORPAY'
        order.payment_status = 'COMPLETED'
        order.order_status = 'CONFIRMED'
        order.razorpay_payment_id = razorpay_payment_id
        order.razorpay_order_id = razorpay_order_id
        order.razorpay_signature = razorpay_signature or 'verified_signature'
        order.save()

        # Real-time stock sync: deduct from showroom inventory
        for item in order.items.all():
            if item.product:
                variant = ProductVariant.objects.filter(product=item.product, size=item.size).first()
                if variant:
                    variant.stock_quantity = max(0, variant.stock_quantity - item.quantity)
                    variant.save(update_fields=['stock_quantity'])

        # Send order confirmation email once Razorpay payment succeeds
        if order.customer_email:
            send_order_confirmation_email(order, request)

        # Clear cart and applied coupon
        request.session['cart'] = {}
        if 'applied_coupon' in request.session:
            del request.session['applied_coupon']
        request.session.modified = True

        return JsonResponse({
            'status': 'success',
            'redirect_url': f"/order-success/{order.order_id}/"
        })
    else:
        order.payment_status = 'FAILED'
        order.save()
        return JsonResponse({
            'status': 'error',
            'message': 'Payment verification failed. Please try again or choose another payment method.'
        }, status=400)


def apply_coupon(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request.'}, status=400)

    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    code = data.get('coupon_code', '').strip().upper()
    cart_data = _get_cart_data(request)
    subtotal = cart_data['subtotal']

    if not code:
        return JsonResponse({'status': 'error', 'message': 'Please enter a coupon code.'})

    try:
        coupon = Coupon.objects.get(code__iexact=code, is_active=True)
    except Coupon.DoesNotExist:
        return JsonResponse({'status': 'error', 'message': f"Coupon '{code}' is not valid or expired."})

    if subtotal < float(coupon.min_order_amount):
        return JsonResponse({
            'status': 'error',
            'message': f"Coupon '{coupon.code}' requires a minimum order of ₹{coupon.min_order_amount:.0f}. (Current: ₹{subtotal:.0f})"
        })

    discount = round(subtotal * (coupon.discount_percentage / 100.0), 2)
    request.session['applied_coupon'] = coupon.code
    request.session.modified = True

    return JsonResponse({
        'status': 'success',
        'code': coupon.code,
        'discount_percentage': coupon.discount_percentage,
        'discount_amount': discount,
        'message': f"Success! Coupon {coupon.code} applied ({coupon.discount_percentage}% OFF)."
    })


def remove_coupon(request):
    if 'applied_coupon' in request.session:
        del request.session['applied_coupon']
        request.session.modified = True
    return JsonResponse({'status': 'success', 'message': 'Coupon removed.'})


def order_invoice(request, order_id):
    order = get_object_or_404(Order, order_id=order_id)
    items = order.items.all()
    context = {
        'order': order,
        'items': items,
        'store_settings': getattr(settings, 'STORE_SETTINGS', {}),
    }
    return render(request, 'store/invoice.html', context)


def order_success(request, order_id):
    order = get_object_or_404(Order, order_id=order_id)
    store_phone = getattr(settings, 'STORE_SETTINGS', {}).get('WHATSAPP_NUMBER', '919876543210')
    
    # Pre-formatted WhatsApp confirmation
    msg = (
        f"Hello Sadguru Krupa! I have placed Order #{order.order_id} on your website.\n"
        f"👤 Customer: {order.customer_name} ({order.customer_phone})\n"
        f"💰 Total Amount: ₹{order.total_amount}\n"
        f"📦 Delivery: {order.get_delivery_type_display()}\n"
        f"💳 Payment: {order.get_payment_method_display()} ({order.get_payment_status_display()})\n\n"
        f"Please confirm my order delivery details. Thank you!"
    )
    whatsapp_confirm_url = f"https://wa.me/{store_phone}?text={urllib.parse.quote(msg)}"

    store_upi_id = getattr(settings, 'STORE_UPI_ID', 'skfashion@oksbi')
    store_upi_name = getattr(settings, 'STORE_UPI_NAME', 'Sadguru Krupa')
    upi_intent_url = f"upi://pay?pa={store_upi_id}&pn={urllib.parse.quote(store_upi_name)}&am={order.total_amount:.2f}&cu=INR&tn=SK_{order.order_id}"

    context = {
        'order': order,
        'items': order.items.all(),
        'whatsapp_confirm_url': whatsapp_confirm_url,
        'upi_intent_url': upi_intent_url,
        'store_upi_id': store_upi_id,
    }
    return render(request, 'store/order_success.html', context)



def track_order(request):
    order = None
    searched = False
    query = request.GET.get('order_query')

    if query:
        searched = True
        query = query.strip()
        orders = Order.objects.filter(Q(order_id__iexact=query) | Q(customer_phone=query))
        if orders.exists():
            order = orders.first()

    context = {
        'order': order,
        'searched': searched,
        'query': query,
    }
    return render(request, 'store/track_order.html', context)


def store_locator(request):
    return render(request, 'store/store_locator.html')


def service_worker(request):
    from django.http import HttpResponse
    return HttpResponse("// Sadguru Krupa Service Worker", content_type="application/javascript")


def _safe_next_url(request, raw_next, fallback='customer_account'):
    """Return raw_next only if it is a safe same-host URL or internal route name."""
    candidate = (raw_next or '').strip()
    if not candidate:
        return fallback
    if candidate.startswith('/') and url_has_allowed_host_and_scheme(candidate, allowed_hosts={request.get_host()}):
        return candidate
    if candidate in ('home', 'product_list', 'cart_view', 'checkout', 'wishlist_view', 'customer_account'):
        return candidate
    return fallback


def customer_register(request):
    if request.user.is_authenticated:
        return redirect('customer_account')

    next_url = _safe_next_url(request, request.GET.get('next') or request.POST.get('next'))

    if request.method == 'POST':
        full_name = request.POST.get('full_name', '').strip()
        phone = request.POST.get('phone', '').strip()
        email = request.POST.get('email', '').strip().lower()
        password = request.POST.get('password', '').strip()
        confirm_password = request.POST.get('confirm_password', '').strip()

        if not full_name:
            messages.error(request, 'Please enter your full name.')
            return render(request, 'store/register.html', {'full_name': full_name, 'phone': phone, 'email': email, 'next': next_url})

        is_valid, clean_phone, error_msg = _validate_customer_contact(phone, 'STORE_PICKUP', '', '')
        if not is_valid:
            messages.error(request, error_msg)
            return render(request, 'store/register.html', {'full_name': full_name, 'phone': phone, 'email': email, 'next': next_url})
        phone = clean_phone

        if len(password) < 6:
            messages.error(request, 'Password must be at least 6 characters long.')
            return render(request, 'store/register.html', {'full_name': full_name, 'phone': phone, 'email': email, 'next': next_url})

        if password != confirm_password:
            messages.error(request, 'Passwords do not match. Please re-enter.')
            return render(request, 'store/register.html', {'full_name': full_name, 'phone': phone, 'email': email, 'next': next_url})

        username = phone
        if User.objects.filter(username=username).exists() or CustomerProfile.objects.filter(phone=phone).exists():
            messages.error(request, f'An account with mobile number {phone} already exists. Please sign in instead.')
            return redirect(f"/account/login/?identifier={phone}&next={urllib.parse.quote(next_url)}")

        if email and User.objects.filter(email=email).exists():
            messages.error(request, f'An account with email {email} already exists. Please sign in instead.')
            return redirect(f"/account/login/?identifier={urllib.parse.quote(email)}&next={urllib.parse.quote(next_url)}")

        user = User.objects.create_user(
            username=username,
            email=email,
            password=password,
            first_name=full_name
        )

        profile, _ = CustomerProfile.objects.get_or_create(user=user)
        profile.phone = phone
        profile.save()

        # Link past guest orders matching this phone number
        Order.objects.filter(customer_phone__icontains=phone, user__isnull=True).update(user=user)

        if email:
            send_welcome_email(user, request)

        login(request, user)
        messages.success(request, f"Welcome to Sadguru Krupa, {full_name}! Your account has been created.")
        return redirect(next_url)

    return render(request, 'store/register.html', {'next': next_url})


def customer_login(request):
    if request.user.is_authenticated:
        return redirect('customer_account')

    next_url = _safe_next_url(request, request.GET.get('next') or request.POST.get('next'))
    identifier = request.GET.get('identifier', '')

    if request.method == 'POST':
        identifier = request.POST.get('identifier', '').strip()
        password = request.POST.get('password', '').strip()
        remember_me = request.POST.get('remember_me') == 'on'

        if not identifier or not password:
            messages.error(request, 'Please provide your mobile number/email and password.')
            return render(request, 'store/login.html', {'identifier': identifier, 'next': next_url})

        # Normalize Indian phone formats (e.g. +91 98765 43210 -> 9876543210)
        digits = re.sub(r'\D', '', identifier)
        if digits.startswith('91') and len(digits) == 12:
            digits = digits[2:]

        user = authenticate(request, username=identifier, password=password)

        if user is None:
            phone_query = (Q(profile__phone=digits) | Q(username=digits)) if len(digits) == 10 else Q(pk__in=[])
            found = User.objects.filter(
                Q(email__iexact=identifier) | Q(username__iexact=identifier) | phone_query
            ).first()
            if found and found.check_password(password):
                user = found

        if user is not None:
            login(request, user)
            request.session.set_expiry(60 * 60 * 24 * 30 if remember_me else 0)

            if hasattr(user, 'profile') and user.profile.phone:
                Order.objects.filter(customer_phone__icontains=user.profile.phone, user__isnull=True).update(user=user)

            messages.success(request, f"Welcome back, {user.first_name or user.username}!")
            return redirect(next_url)
        else:
            messages.error(request, 'Invalid mobile number/email or password. Please try again.')

    return render(request, 'store/login.html', {'identifier': identifier, 'next': next_url})


def customer_logout(request):
    logout(request)
    messages.success(request, 'You have been safely signed out. Visit again soon!')
    return redirect('home')


def forgot_password(request):
    """2-step Password Reset via 6-digit Email OTP."""
    if request.user.is_authenticated:
        return redirect('customer_account')

    step = request.POST.get('step', 'request')
    identifier = (request.POST.get('identifier') or request.GET.get('identifier') or '').strip()
    email = (request.POST.get('email') or '').strip().lower()
    dev_otp_hint = None

    if request.method == 'POST':
        if step == 'request':
            if not identifier:
                messages.error(request, 'Please enter your registered email address or mobile number.')
                return render(request, 'store/forgot_password.html', {'step': 'request', 'identifier': identifier})

            digits = re.sub(r'\D', '', identifier)
            if digits.startswith('91') and len(digits) == 12:
                digits = digits[2:]

            user = User.objects.filter(
                Q(email__iexact=identifier) |
                Q(username__iexact=identifier) |
                (Q(profile__phone=digits) if len(digits) == 10 else Q(pk__in=[]))
            ).first()

            if not user or not user.email:
                messages.error(request, 'No account with a linked email address was found for that mobile/email.')
                return render(request, 'store/forgot_password.html', {'step': 'request', 'identifier': identifier})

            otp_code = f"{random.randint(100000, 999999)}"
            EmailOTP.objects.filter(email=user.email.lower(), purpose='PASSWORD_RESET', is_used=False).update(is_used=True)
            EmailOTP.objects.create(
                email=user.email.lower(),
                otp_code=otp_code,
                purpose='PASSWORD_RESET',
                expires_at=timezone.now() + timedelta(minutes=10),
            )
            status, _ = send_otp_email(user.email, user.first_name or user.username, otp_code, purpose='PASSWORD_RESET', request=request)

            if status == 'SENT':
                messages.success(request, f'A 6-digit reset OTP has been sent to {user.email}.')
            elif status == 'SIMULATED' and getattr(settings, 'DEBUG', False):
                dev_otp_hint = otp_code
                messages.info(request, f'Preview Mode (SMTP not active): Use test OTP {otp_code} to complete reset.')
            else:
                messages.error(request, 'Could not send OTP email right now. Please try again or contact showroom support.')

            return render(request, 'store/forgot_password.html', {
                'step': 'verify',
                'email': user.email.lower(),
                'identifier': identifier,
                'dev_otp_hint': dev_otp_hint,
            })

        elif step == 'reset':
            otp_input = (request.POST.get('otp_code') or '').strip()
            new_password = (request.POST.get('new_password') or '').strip()
            confirm_password = (request.POST.get('confirm_password') or '').strip()

            if not email or not otp_input:
                messages.error(request, 'Please enter the 6-digit OTP.')
                return render(request, 'store/forgot_password.html', {'step': 'verify', 'email': email})

            otp_obj = EmailOTP.objects.filter(
                email=email,
                purpose='PASSWORD_RESET',
                is_used=False,
                expires_at__gte=timezone.now(),
            ).order_by('-created_at').first()

            if not otp_obj:
                messages.error(request, 'OTP expired or invalid. Please request a new OTP.')
                return render(request, 'store/forgot_password.html', {'step': 'request', 'identifier': email})

            if otp_obj.attempts >= 5:
                otp_obj.is_used = True
                otp_obj.save(update_fields=['is_used'])
                messages.error(request, 'Too many wrong attempts. Please request a fresh OTP.')
                return render(request, 'store/forgot_password.html', {'step': 'request', 'identifier': email})

            if otp_obj.otp_code != otp_input:
                otp_obj.attempts += 1
                otp_obj.save(update_fields=['attempts'])
                messages.error(request, f'Incorrect OTP ({5 - otp_obj.attempts} attempts remaining).')
                return render(request, 'store/forgot_password.html', {'step': 'verify', 'email': email})

            if len(new_password) < 6:
                messages.error(request, 'New password must be at least 6 characters long.')
                return render(request, 'store/forgot_password.html', {'step': 'verify', 'email': email})

            if new_password != confirm_password:
                messages.error(request, 'Passwords do not match. Please re-enter.')
                return render(request, 'store/forgot_password.html', {'step': 'verify', 'email': email})

            user = User.objects.filter(email__iexact=email).first()
            if not user:
                messages.error(request, 'Account not found.')
                return render(request, 'store/forgot_password.html', {'step': 'request'})

            user.set_password(new_password)
            user.save()
            otp_obj.is_used = True
            otp_obj.save(update_fields=['is_used'])

            login(request, user)
            messages.success(request, 'Password reset successfully! You are now signed in.')
            return redirect('customer_account')

    return render(request, 'store/forgot_password.html', {'step': 'request', 'identifier': identifier})


def customer_otp_login(request):
    """Passwordless Sign In / Quick Sign Up via 6-digit Email OTP."""
    if request.user.is_authenticated:
        return redirect('customer_account')

    next_url = _safe_next_url(request, request.GET.get('next') or request.POST.get('next'))
    step = request.POST.get('step', 'request')
    email = (request.POST.get('email') or request.GET.get('email') or '').strip().lower()
    dev_otp_hint = None

    if request.method == 'POST':
        if step == 'request':
            if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
                messages.error(request, 'Please enter a valid email address.')
                return render(request, 'store/otp_login.html', {'step': 'request', 'email': email, 'next': next_url})

            existing_user = User.objects.filter(email__iexact=email).first()
            name_hint = (existing_user.first_name or existing_user.username) if existing_user else email.split('@')[0].title()

            otp_code = f"{random.randint(100000, 999999)}"
            EmailOTP.objects.filter(email=email, purpose='EMAIL_LOGIN', is_used=False).update(is_used=True)
            EmailOTP.objects.create(
                email=email,
                otp_code=otp_code,
                purpose='EMAIL_LOGIN',
                expires_at=timezone.now() + timedelta(minutes=10),
            )
            status, _ = send_otp_email(email, name_hint, otp_code, purpose='EMAIL_LOGIN', request=request)

            if status == 'SENT':
                messages.success(request, f'A 6-digit sign-in OTP has been sent to {email}.')
            elif status == 'SIMULATED' and getattr(settings, 'DEBUG', False):
                dev_otp_hint = otp_code
                messages.info(request, f'Preview Mode (SMTP not active): Use test OTP {otp_code} to sign in.')
            else:
                messages.error(request, 'Could not send OTP email right now. Please try password sign-in.')

            return render(request, 'store/otp_login.html', {
                'step': 'verify',
                'email': email,
                'next': next_url,
                'is_new_user': existing_user is None,
                'dev_otp_hint': dev_otp_hint,
            })

        elif step == 'verify':
            otp_input = (request.POST.get('otp_code') or '').strip()
            full_name = (request.POST.get('full_name') or '').strip()
            phone = (request.POST.get('phone') or '').strip()

            if not email or not otp_input:
                messages.error(request, 'Please enter the 6-digit OTP.')
                return render(request, 'store/otp_login.html', {'step': 'verify', 'email': email, 'next': next_url})

            otp_obj = EmailOTP.objects.filter(
                email=email,
                purpose='EMAIL_LOGIN',
                is_used=False,
                expires_at__gte=timezone.now(),
            ).order_by('-created_at').first()

            if not otp_obj:
                messages.error(request, 'OTP expired or invalid. Please request a new OTP.')
                return render(request, 'store/otp_login.html', {'step': 'request', 'email': email, 'next': next_url})

            if otp_obj.attempts >= 5:
                otp_obj.is_used = True
                otp_obj.save(update_fields=['is_used'])
                messages.error(request, 'Too many wrong attempts. Please request a fresh OTP.')
                return render(request, 'store/otp_login.html', {'step': 'request', 'email': email, 'next': next_url})

            if otp_obj.otp_code != otp_input:
                otp_obj.attempts += 1
                otp_obj.save(update_fields=['attempts'])
                messages.error(request, f'Incorrect OTP ({5 - otp_obj.attempts} attempts remaining).')
                return render(request, 'store/otp_login.html', {'step': 'verify', 'email': email, 'next': next_url})

            user = User.objects.filter(email__iexact=email).first()
            is_new = False
            if not user:
                is_new = True
                base_uname = re.sub(r'[^a-zA-Z0-9_.-]', '', email.split('@')[0])[:24] or 'customer'
                uname = base_uname
                suffix = 1
                while User.objects.filter(username=uname).exists():
                    uname = f"{base_uname}{suffix}"
                    suffix += 1
                display_name = full_name or email.split('@')[0].replace('.', ' ').title()
                user = User(username=uname, email=email, first_name=display_name)
                user.set_unusable_password()
                user.save()

                prof, _ = CustomerProfile.objects.get_or_create(user=user)
                if phone:
                    ok_ph, clean_ph, _ = _validate_customer_contact(phone, 'STORE_PICKUP', '', '')
                    if ok_ph and not CustomerProfile.objects.filter(phone=clean_ph).exists():
                        prof.phone = clean_ph
                        prof.save(update_fields=['phone'])

                send_welcome_email(user, request)

            otp_obj.is_used = True
            otp_obj.save(update_fields=['is_used'])
            register_email_subscriber(email, user.first_name or user.username, 'OTP_LOGIN')

            login(request, user)
            request.session.set_expiry(60 * 60 * 24 * 30)
            if hasattr(user, 'profile') and user.profile.phone:
                Order.objects.filter(customer_phone__icontains=user.profile.phone, user__isnull=True).update(user=user)

            messages.success(request, f"{'Account created & signed in' if is_new else 'Welcome back'}, {user.first_name or user.username}!")
            return redirect(next_url)

    return render(request, 'store/otp_login.html', {'step': 'request', 'email': email, 'next': next_url})


@login_required(login_url='customer_login')
def customer_account(request):
    user = request.user
    profile, _ = CustomerProfile.objects.get_or_create(user=user)

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'update_profile':
            full_name = request.POST.get('full_name', '').strip()
            phone = request.POST.get('phone', '').strip()
            email = request.POST.get('email', '').strip().lower()
            address_line = request.POST.get('address_line', '').strip()
            city = request.POST.get('city', 'Ahilyanagar').strip()
            state = request.POST.get('state', 'Maharashtra').strip()
            pincode = request.POST.get('pincode', '414001').strip()

            clean_phone = ''
            if phone:
                ok_ph, clean_phone, err_ph = _validate_customer_contact(phone, 'STORE_PICKUP', '', '')
                if not ok_ph:
                    messages.error(request, err_ph)
                    return redirect('customer_account')
                if CustomerProfile.objects.filter(phone=clean_phone).exclude(user=user).exists():
                    messages.error(request, f'Mobile number {clean_phone} is already linked to another account.')
                    return redirect('customer_account')

            if email:
                if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
                    messages.error(request, 'Please enter a valid email address.')
                    return redirect('customer_account')
                if User.objects.filter(email__iexact=email).exclude(id=user.id).exists():
                    messages.error(request, f'Email {email} is already registered to another account.')
                    return redirect('customer_account')

            if pincode and not re.match(r'^[1-9]\d{5}$', re.sub(r'\D', '', pincode)):
                messages.error(request, 'Please enter a valid 6-digit Indian PIN code.')
                return redirect('customer_account')

            if full_name:
                user.first_name = full_name
            if email:
                user.email = email
                register_email_subscriber(email, full_name or user.first_name, 'ACCOUNT')
            user.save()

            if clean_phone:
                profile.phone = clean_phone
                Order.objects.filter(customer_phone__icontains=clean_phone, user__isnull=True).update(user=user)
            profile.address_line = address_line
            profile.city = city
            profile.state = state
            profile.pincode = re.sub(r'\D', '', pincode) or '414001'
            profile.save()

            messages.success(request, 'Your profile and delivery address have been updated.')
            return redirect('customer_account')

        elif action == 'change_password':
            current_pw = (request.POST.get('current_password') or '').strip()
            new_pw = (request.POST.get('new_password') or '').strip()
            confirm_pw = (request.POST.get('confirm_password') or '').strip()

            if user.has_usable_password() and not user.check_password(current_pw):
                messages.error(request, 'Your current password is incorrect.')
                return redirect('customer_account')
            if len(new_pw) < 6:
                messages.error(request, 'New password must be at least 6 characters long.')
                return redirect('customer_account')
            if new_pw != confirm_pw:
                messages.error(request, 'New passwords do not match.')
                return redirect('customer_account')

            user.set_password(new_pw)
            user.save()
            update_session_auth_hash(request, user)
            messages.success(request, 'Your password has been updated successfully!')
            return redirect('customer_account')

    orders = Order.objects.filter(
        Q(user=user) | (Q(customer_phone__icontains=profile.phone) if profile.phone else Q(pk__in=[]))
    ).distinct().prefetch_related('items__product').order_by('-created_at')

    total_spent = sum(o.total_amount for o in orders)
    wishlist_ids = request.session.get('wishlist', [])

    context = {
        'user': user,
        'profile': profile,
        'orders': orders,
        'orders_count': orders.count(),
        'total_spent': total_spent,
        'wishlist_count': len(wishlist_ids),
        'store_settings': getattr(settings, 'STORE_SETTINGS', {}),
    }
    return render(request, 'store/account.html', context)


@login_required(login_url='customer_login')
def reorder_items(request, order_id):
    order = get_object_or_404(Order, order_id=order_id)
    cart = request.session.get('cart', {})
    added_count = 0

    for item in order.items.all():
        if item.product and item.product.is_available:
            item_key = f"{item.product.id}_{item.size}"
            if item_key in cart:
                cart[item_key]['quantity'] += item.quantity
            else:
                cart[item_key] = {
                    'product_id': item.product.id,
                    'size': item.size,
                    'quantity': item.quantity,
                }
            added_count += 1

    request.session['cart'] = cart
    request.session.modified = True

    if added_count > 0:
        messages.success(request, f"Added items from Order #{order.order_id} back to your shopping bag!")
        return redirect('cart_view')
    else:
        messages.warning(request, "Could not reorder: items may no longer be available.")
        return redirect('customer_account')


def staff_or_admin_required(view_func):
    """Decorator ensuring only staff / superuser can access Store Manager Dashboard."""
    def _wrapped_view(request, *args, **kwargs):
        if not request.user.is_authenticated:
            messages.warning(request, 'Please sign in with your store staff account to access the Store Manager Dashboard.')
            return redirect(f"/account/login/?next={request.path}")
        if not (request.user.is_staff or request.user.is_superuser):
            messages.error(request, 'Access restricted to Sadguru Krupa store management.')
            return redirect('home')
        return view_func(request, *args, **kwargs)
    return _wrapped_view


@staff_or_admin_required
def store_manager_dashboard(request):
    today = timezone.now().date()
    start_of_today = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)

    # 1. KPIs
    today_orders = Order.objects.filter(created_at__gte=start_of_today)
    today_orders_count = today_orders.count()
    today_revenue = today_orders.aggregate(total=Sum('total_amount'))['total'] or 0

    all_orders = Order.objects.all()
    total_orders_count = all_orders.count()
    total_revenue = all_orders.filter(payment_status__in=['COMPLETED', 'PAID']).aggregate(total=Sum('total_amount'))['total'] or 0

    pending_orders_count = Order.objects.filter(order_status__in=['PLACED', 'CONFIRMED', 'PACKED', 'READY_FOR_PICKUP']).count()
    delivered_orders_count = Order.objects.filter(order_status='DELIVERED').count()
    pickup_orders_count = Order.objects.filter(delivery_type='STORE_PICKUP').count()

    # 2. Low Stock Alerts (variants with stock <= 5)
    low_stock_variants = ProductVariant.objects.filter(stock_quantity__lte=5).select_related('product').order_by('stock_quantity')[:20]
    total_low_stock_count = ProductVariant.objects.filter(stock_quantity__lte=5).count()

    # 3. Last 7 Days Revenue Trend for Chart.js
    daily_sales = []
    for i in range(6, -1, -1):
        day = today - timedelta(days=i)
        day_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=i)
        day_end = day_start + timedelta(days=1)
        day_orders = Order.objects.filter(created_at__gte=day_start, created_at__lt=day_end)
        day_rev = day_orders.aggregate(total=Sum('total_amount'))['total'] or 0
        daily_sales.append({
            'date': day.strftime('%d %b'),
            'revenue': float(day_rev),
            'orders': day_orders.count(),
        })

    # 4. Filtered Orders List
    status_filter = request.GET.get('status', 'all')
    search_q = request.GET.get('q', '').strip()

    orders_qs = Order.objects.all().prefetch_related('items__product').order_by('-created_at')
    if search_q:
        orders_qs = orders_qs.filter(
            Q(order_id__icontains=search_q) |
            Q(customer_name__icontains=search_q) |
            Q(customer_phone__icontains=search_q) |
            Q(city__icontains=search_q)
        )
    elif status_filter == 'pending':
        orders_qs = orders_qs.filter(order_status__in=['PLACED', 'CONFIRMED', 'PACKED', 'READY_FOR_PICKUP'])
    elif status_filter == 'shipped':
        orders_qs = orders_qs.filter(order_status__in=['SHIPPED', 'OUT_FOR_DELIVERY'])
    elif status_filter == 'delivered':
        orders_qs = orders_qs.filter(order_status='DELIVERED')
    elif status_filter == 'pickup':
        orders_qs = orders_qs.filter(delivery_type='STORE_PICKUP')
    elif status_filter == 'home':
        orders_qs = orders_qs.filter(delivery_type='HOME_DELIVERY')

    recent_orders = orders_qs[:50]

    # 5. Top Selling Garments
    top_products = OrderItem.objects.values('product_name').annotate(
        units_sold=Sum('quantity'),
        revenue=Sum(F('price') * F('quantity'))
    ).order_by('-units_sold')[:6]

    # 6. Customer Reviews Moderation
    recent_reviews = CustomerReview.objects.select_related('product').order_by('-created_at')[:10]

    # 7. Categories, Banners & Fit Choices for Inventory, Appearance & Add Garment Modal
    categories = Category.objects.exclude(slug='test-category').annotate(product_count=Count('products')).order_by('order', 'name')
    banners = StoreBanner.objects.all().order_by('order', 'id')
    banners_data = [
        {
            'id': b.id,
            'title': b.title,
            'subtitle': b.subtitle,
            'badge': b.badge,
            'button_text': b.button_text,
            'button_link': b.button_link,
            'image_url': b.image_url,
            'banner_image': b.banner_image,
            'has_uploaded_image': bool(b.image),
            'order': b.order,
            'is_active': b.is_active,
        }
        for b in banners
    ]
    categories_data = [
        {
            'id': c.id,
            'name': c.name,
            'slug': c.slug,
            'description': c.description,
            'icon': c.icon or 'shirt',
            'order': c.order,
            'is_featured': c.is_featured,
            'product_count': c.product_count,
        }
        for c in categories
    ]
    total_products_count = Product.objects.count()

    context = {
        'today_revenue': today_revenue,
        'today_orders_count': today_orders_count,
        'total_revenue': total_revenue,
        'total_orders_count': total_orders_count,
        'pending_orders_count': pending_orders_count,
        'delivered_orders_count': delivered_orders_count,
        'pickup_orders_count': pickup_orders_count,
        'low_stock_variants': low_stock_variants,
        'total_low_stock_count': total_low_stock_count,
        'daily_sales_json': json.dumps(daily_sales),
        'orders': recent_orders,
        'status_filter': status_filter,
        'search_q': search_q,
        'top_products': top_products,
        'recent_reviews': recent_reviews,
        'categories': categories,
        'banners': banners,
        'banners_data': banners_data,
        'categories_data': categories_data,
        'fit_choices': Product.FIT_CHOICES,
        'total_products_count': total_products_count,
        'order_status_choices': Order.ORDER_STATUS_CHOICES,
        'payment_status_choices': Order.PAYMENT_STATUS_CHOICES,
        'call_verification_choices': Order.CALL_VERIFICATION_CHOICES,
    }
    return render(request, 'store/store_manager.html', context)


@staff_or_admin_required
def manager_update_order_status(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    order_id = data.get('order_id')
    new_order_status = data.get('order_status')
    new_payment_status = data.get('payment_status')

    order = get_object_or_404(Order, order_id=order_id)
    prev_status = order.order_status
    if new_order_status:
        order.order_status = new_order_status
    if new_payment_status:
        order.payment_status = new_payment_status
    order.save()

    email_note = ''
    if new_order_status and new_order_status != prev_status and order.customer_email:
        st, _ = send_order_status_email(order, request)
        if st in ('SENT', 'SIMULATED'):
            email_note = f" Email update sent to {order.customer_email}."

    return JsonResponse({
        'status': 'success',
        'message': f'Order #{order.order_id} updated successfully.{email_note}',
        'order_status': order.order_status,
        'order_status_display': order.get_order_status_display(),
        'payment_status': order.payment_status,
        'payment_status_display': order.get_payment_status_display(),
    })


@staff_or_admin_required
def manager_update_call_verification(request):
    """
    Manager endpoint to verify orders by phone call before dispatching:
    - PENDING: Needs Call
    - VERIFIED: Spoke to customer, confirmed fit/address (auto-promotes to CONFIRMED)
    - UNREACHABLE: No answer
    - FAKE: Prank / Invalid (cancels order and restores stock!)
    """
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    order_id = data.get('order_id')
    new_call_status = data.get('call_status', '').strip().upper()
    call_notes = data.get('call_notes', '').strip()

    order = get_object_or_404(Order, order_id=order_id)
    valid_statuses = dict(Order.CALL_VERIFICATION_CHOICES)

    if new_call_status not in valid_statuses:
        return JsonResponse({'status': 'error', 'message': 'Invalid call verification status.'}, status=400)

    order.call_verification_status = new_call_status
    if call_notes:
        order.call_notes = call_notes

    # Business Anti-Fake logic:
    if new_call_status == 'VERIFIED':
        if order.order_status == 'PLACED':
            order.order_status = 'CONFIRMED'
    elif new_call_status == 'FAKE':
        # Prank / fake order: cancel and restore stock immediately
        if order.order_status != 'CANCELLED':
            order.order_status = 'CANCELLED'
            for item in order.items.all():
                if item.product:
                    variant = ProductVariant.objects.filter(product=item.product, size=item.size).first()
                    if variant:
                        variant.stock_quantity += item.quantity
                        variant.save(update_fields=['stock_quantity'])

    order.save()

    return JsonResponse({
        'status': 'success',
        'message': f'Call status for #{order.order_id} updated to {order.get_call_verification_status_display()}.',
        'order_id': order.order_id,
        'call_verification_status': order.call_verification_status,
        'call_verification_display': order.get_call_verification_status_display(),
        'order_status': order.order_status,
        'order_status_display': order.get_order_status_display(),
    })


@staff_or_admin_required
def manager_update_stock(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    variant_id = data.get('variant_id')
    try:
        new_quantity = int(data.get('stock_quantity'))
        if new_quantity < 0:
            new_quantity = 0
    except (ValueError, TypeError):
        return JsonResponse({'status': 'error', 'message': 'Invalid quantity.'}, status=400)

    variant = get_object_or_404(ProductVariant, id=variant_id)
    variant.stock_quantity = new_quantity
    variant.save()

    return JsonResponse({
        'status': 'success',
        'message': f"Stock for {variant.product.name} ({variant.size}) updated to {variant.stock_quantity}.",
        'variant_id': variant.id,
        'new_quantity': variant.stock_quantity,
    })


@staff_or_admin_required
def manager_toggle_review(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    review_id = data.get('review_id')
    review = get_object_or_404(CustomerReview, id=review_id)
    review.is_approved = not review.is_approved
    review.save()

    # Update product rating & count if product is linked
    if review.product:
        approved = review.product.reviews.filter(is_approved=True)
        if approved.exists():
            from django.db.models import Avg
            avg_val = approved.aggregate(Avg('rating'))['rating__avg'] or 5.0
            review.product.rating = round(float(avg_val), 1)
            review.product.reviews_count = approved.count()
            review.product.save(update_fields=['rating', 'reviews_count'])

    return JsonResponse({
        'status': 'success',
        'message': f"Review by {review.customer_name} {'approved' if review.is_approved else 'hidden'}.",
        'is_approved': review.is_approved,
    })


@staff_or_admin_required
def pos_terminal(request):
    """Showroom Counter Point of Sale (POS) interface for in-store walk-in sales."""
    today = timezone.now().date()
    start_of_today = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)

    # Today's counter metrics
    today_counter_orders = Order.objects.filter(delivery_type='COUNTER_SALE', created_at__gte=start_of_today)
    today_counter_revenue = today_counter_orders.aggregate(total=Sum('total_amount'))['total'] or 0
    today_counter_count = today_counter_orders.count()

    categories = Category.objects.all().order_by('name')
    products = Product.objects.filter(is_available=True).prefetch_related('variants').order_by('name')

    context = {
        'products': products,
        'categories': categories,
        'today_counter_revenue': today_counter_revenue,
        'today_counter_count': today_counter_count,
        'store_settings': getattr(settings, 'STORE_SETTINGS', {}),
    }
    return render(request, 'store/pos_terminal.html', context)


@staff_or_admin_required
def pos_search_products(request):
    """Instant JSON search for POS counter barcode / product / SKU."""
    q = request.GET.get('q', '').strip()
    barcode_scan = request.GET.get('barcode', '').strip()
    category_id = request.GET.get('category')

    exact_item = None
    scan_query = barcode_scan or q

    # Check for direct variant barcode or SKU scan
    if scan_query:
        # Check SKU-SIZE format (e.g. SKF-MENS-D33C-L)
        if '-' in scan_query:
            parts = scan_query.rsplit('-', 1)
            cand_sku, cand_size = parts[0].strip(), parts[1].strip()
            matched_var = ProductVariant.objects.filter(
                Q(product__sku__iexact=cand_sku) | Q(product__sku__iexact=scan_query),
                size__iexact=cand_size
            ).select_related('product', 'product__category').first()

            if not matched_var:
                for v in ProductVariant.objects.filter(product__sku__iexact=cand_sku).select_related('product'):
                    if v.size.replace(' ', '').upper() == cand_size.upper():
                        matched_var = v
                        break

            if matched_var:
                exact_item = {
                    'product_id': matched_var.product.id,
                    'name': matched_var.product.name,
                    'sku': matched_var.product.sku,
                    'size': matched_var.size,
                    'price': float(matched_var.product.discount_price),
                    'stock_quantity': matched_var.stock_quantity,
                    'barcode': matched_var.barcode,
                }

        if not exact_item:
            # Check if scan_query matches a product SKU or ID exactly
            prod = Product.objects.filter(
                Q(sku__iexact=scan_query) | Q(id__iexact=scan_query if scan_query.isdigit() else -1)
            ).prefetch_related('variants').first()
            if prod:
                variants_list = list(prod.variants.all())
                if len(variants_list) == 1:
                    v = variants_list[0]
                    exact_item = {
                        'product_id': prod.id,
                        'name': prod.name,
                        'sku': prod.sku,
                        'size': v.size,
                        'price': float(prod.discount_price),
                        'stock_quantity': v.stock_quantity,
                        'barcode': v.barcode,
                    }

    products = Product.objects.filter(is_available=True).prefetch_related('variants').order_by('name')
    if q:
        clean_q = q.rsplit('-', 1)[0] if ('-' in q and len(q) > 6) else q
        products = products.filter(
            Q(name__icontains=q) |
            Q(sku__icontains=q) |
            Q(sku__icontains=clean_q) |
            Q(fabric__icontains=q) |
            Q(category__name__icontains=q)
        )
    if category_id:
        products = products.filter(category_id=category_id)

    results = []
    for p in products[:200]:
        variants = []
        for v in p.variants.all():
            variants.append({
                'id': v.id,
                'size': v.size,
                'stock_quantity': v.stock_quantity,
                'barcode': v.barcode,
            })
        results.append({
            'id': p.id,
            'name': p.name,
            'sku': p.sku or f'SKF-{p.id}',
            'barcode': p.barcode,
            'category': p.category.name if p.category else 'Menswear',
            'price': float(p.price),
            'discount_price': float(p.discount_price),
            'main_image': p.main_image,
            'variants': variants,
        })

    return JsonResponse({'status': 'success', 'products': results, 'exact_match': exact_item})


@staff_or_admin_required
def pos_complete_sale(request):
    """Processes an in-store counter transaction and immediately updates inventory."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)

    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    customer_name = data.get('customer_name', '').strip() or 'Walk-in Customer'
    customer_phone = data.get('customer_phone', '').strip() or '9999999999'
    customer_email = data.get('customer_email', '').strip()
    payment_method = data.get('payment_method', 'IN_STORE_CASH')
    discount_amount = float(data.get('discount_amount', 0) or 0)
    cart_items = data.get('cart_items', [])

    if not cart_items:
        return JsonResponse({'status': 'error', 'message': 'Cannot complete sale: no garments in register cart.'}, status=400)

    subtotal = 0
    items_to_create = []

    # Validate stock and calculate total
    for item in cart_items:
        product_id = item.get('product_id')
        size = item.get('size')
        quantity = int(item.get('quantity', 1))

        product = get_object_or_404(Product, id=product_id)
        variant = ProductVariant.objects.filter(product=product, size=size).first()

        unit_price = float(product.discount_price)
        subtotal += unit_price * quantity

        items_to_create.append({
            'product': product,
            'product_name': product.name,
            'size': size,
            'quantity': quantity,
            'price': unit_price,
            'variant': variant,
        })

    grand_total = max(0, subtotal - discount_amount)

    # Create Order
    order = Order.objects.create(
        customer_name=customer_name,
        customer_phone=customer_phone,
        customer_email=customer_email if customer_email else None,
        delivery_type='COUNTER_SALE',
        address_line='Showroom Counter Sale (Delhi Gate Flagship)',
        city='Ahilyanagar',
        state='Maharashtra',
        pincode='414001',
        payment_method=payment_method,
        payment_status='COMPLETED',
        order_status='DELIVERED',
        subtotal=subtotal,
        discount_amount=discount_amount,
        delivery_charge=0,
        total_amount=grand_total,
        notes='In-Store Walk-in Counter Sale',
    )

    # Create items and decrement unified stock in real time
    updated_variants = []
    for item_data in items_to_create:
        OrderItem.objects.create(
            order=order,
            product=item_data['product'],
            product_name=item_data['product_name'],
            size=item_data['size'],
            quantity=item_data['quantity'],
            price=item_data['price'],
        )
        variant = item_data['variant']
        if variant:
            variant.stock_quantity = max(0, variant.stock_quantity - item_data['quantity'])
            variant.save(update_fields=['stock_quantity'])
            updated_variants.append({
                'product_id': item_data['product'].id,
                'size': variant.size,
                'stock_quantity': variant.stock_quantity,
            })

    start_of_today = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    today_counter_orders = Order.objects.filter(delivery_type='COUNTER_SALE', created_at__gte=start_of_today)
    today_counter_revenue = today_counter_orders.aggregate(total=Sum('total_amount'))['total'] or 0
    today_counter_count = today_counter_orders.count()

    if order.customer_email:
        send_order_confirmation_email(order, request)

    return JsonResponse({
        'status': 'success',
        'message': f"In-Store Bill #{order.order_id} generated successfully!",
        'order_id': order.order_id,
        'customer_name': order.customer_name,
        'customer_phone': order.customer_phone,
        'customer_email': order.customer_email or '',
        'total_amount': float(order.total_amount),
        'subtotal': float(order.subtotal),
        'discount_amount': float(order.discount_amount),
        'payment_method': order.get_payment_method_display(),
        'created_at': order.created_at.strftime('%d %b %Y, %I:%M %p'),
        'today_counter_revenue': float(today_counter_revenue),
        'today_counter_count': today_counter_count,
        'updated_variants': updated_variants,
        'items': [
            {
                'name': i.product_name,
                'size': i.size,
                'quantity': i.quantity,
                'price': float(i.price),
                'total': float(i.total_price),
            } for i in order.items.all()
        ]
    })


@staff_or_admin_required
def pos_customer_lookup(request):
    """Look up repeat showroom/online customer details by mobile number."""
    raw_phone = re.sub(r'\D', '', request.GET.get('phone', '').strip())
    if len(raw_phone) > 10 and raw_phone.startswith('91'):
        raw_phone = raw_phone[2:]
    if len(raw_phone) < 10 or raw_phone == '9999999999':
        return JsonResponse({'status': 'success', 'found': False})

    matching_orders = Order.objects.filter(customer_phone__icontains=raw_phone).order_by('-created_at')
    total_orders = matching_orders.count()
    if total_orders > 0:
        latest = matching_orders.first()
        latest_with_email = matching_orders.exclude(customer_email__isnull=True).exclude(customer_email='').first()
        total_spent = matching_orders.aggregate(total=Sum('total_amount'))['total'] or 0
        return JsonResponse({
            'status': 'success',
            'found': True,
            'customer_name': latest.customer_name,
            'customer_email': latest_with_email.customer_email if latest_with_email else '',
            'total_orders': total_orders,
            'total_spent': float(total_spent),
            'last_visit': latest.created_at.strftime('%d %b %Y'),
        })

    profile = CustomerProfile.objects.filter(phone__icontains=raw_phone).select_related('user').first()
    if profile:
        return JsonResponse({
            'status': 'success',
            'found': True,
            'customer_name': profile.user.get_full_name() or profile.user.username,
            'customer_email': profile.user.email or '',
            'total_orders': 0,
            'total_spent': 0,
            'last_visit': 'Registered Account',
        })

    return JsonResponse({'status': 'success', 'found': False})


@staff_or_admin_required
def pos_recent_bills(request):
    """Return latest in-store counter bills for quick 1-click receipt reprint or WhatsApp share."""
    bills = Order.objects.filter(delivery_type='COUNTER_SALE').prefetch_related('items').order_by('-created_at')[:15]
    results = []
    for o in bills:
        results.append({
            'order_id': o.order_id,
            'customer_name': o.customer_name,
            'customer_phone': o.customer_phone,
            'total_amount': float(o.total_amount),
            'subtotal': float(o.subtotal),
            'discount_amount': float(o.discount_amount),
            'payment_method': o.get_payment_method_display(),
            'created_at': o.created_at.strftime('%d %b %Y, %I:%M %p'),
            'items': [
                {
                    'name': it.product_name,
                    'size': it.size,
                    'quantity': it.quantity,
                    'price': float(it.price),
                    'total': float(it.total_price),
                } for it in o.items.all()
            ]
        })
    return JsonResponse({'status': 'success', 'bills': results})


@staff_or_admin_required
def manager_inventory_search(request):
    """JSON inventory feed for Store Manager quick price, stock & availability editing."""
    q = request.GET.get('q', '').strip()
    cat_id = request.GET.get('category', '').strip()
    stock_filter = request.GET.get('stock', 'all').strip()

    products = Product.objects.select_related('category').prefetch_related('variants').exclude(name='Test Anti-Fake Shirt').order_by('name')
    if q:
        products = products.filter(
            Q(name__icontains=q) |
            Q(sku__icontains=q) |
            Q(fabric__icontains=q) |
            Q(color__icontains=q)
        )
    if cat_id:
        products = products.filter(category_id=cat_id)
    if stock_filter == 'low':
        products = products.filter(variants__stock_quantity__gt=0, variants__stock_quantity__lte=5).distinct()
    elif stock_filter == 'out':
        products = products.filter(variants__stock_quantity=0).distinct()
    elif stock_filter == 'hidden':
        products = products.filter(is_available=False)

    results = []
    for p in products[:60]:
        variants = [
            {'id': v.id, 'size': v.size, 'stock_quantity': v.stock_quantity}
            for v in p.variants.all()
        ]
        results.append({
            'id': p.id,
            'name': p.name,
            'slug': p.slug,
            'sku': p.sku,
            'category_name': p.category.name if p.category else 'Menswear',
            'fabric': p.fabric,
            'fit': p.fit,
            'price': float(p.price),
            'discount_price': float(p.discount_price),
            'is_available': p.is_available,
            'main_image': p.main_image,
            'variants': variants,
            'total_stock': sum(v['stock_quantity'] for v in variants),
        })

    return JsonResponse({'status': 'success', 'products': results, 'count': len(results)})


@staff_or_admin_required
def manager_product_quick_update(request):
    """Update product MRP, selling price, availability, or restock all sizes in 1 click."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    product = get_object_or_404(Product, id=data.get('product_id'))

    if 'price' in data and data.get('price') != '':
        try:
            product.price = max(0, float(data['price']))
        except (ValueError, TypeError):
            return JsonResponse({'status': 'error', 'message': 'Invalid MRP price.'}, status=400)

    if 'discount_price' in data and data.get('discount_price') != '':
        try:
            product.discount_price = max(0, float(data['discount_price']))
        except (ValueError, TypeError):
            return JsonResponse({'status': 'error', 'message': 'Invalid selling price.'}, status=400)

    if 'is_available' in data:
        product.is_available = bool(data['is_available'])

    product.save()

    # Optional per-size exact quantity map: {"S": 10, "M": 15, ...}
    size_quantities = data.get('size_quantities')
    if isinstance(size_quantities, dict) and size_quantities:
        for sz, qty_raw in size_quantities.items():
            clean_sz = str(sz).strip()
            if not clean_sz:
                continue
            try:
                qty_val = max(0, int(qty_raw))
            except (ValueError, TypeError):
                continue
            variant, created = ProductVariant.objects.get_or_create(
                product=product,
                size=clean_sz,
                defaults={'stock_quantity': qty_val}
            )
            if not created:
                variant.stock_quantity = qty_val
                variant.save(update_fields=['stock_quantity'])

    # Optional bulk restock across all sizes
    add_stock = data.get('add_all_stock')
    if add_stock is not None:
        try:
            delta = int(add_stock)
            if delta != 0:
                for v in product.variants.all():
                    v.stock_quantity = max(0, v.stock_quantity + delta)
                    v.save(update_fields=['stock_quantity'])
        except (ValueError, TypeError):
            pass

    variants = [{'id': v.id, 'size': v.size, 'stock_quantity': v.stock_quantity} for v in product.variants.all()]
    return JsonResponse({
        'status': 'success',
        'message': f"Updated {product.name} (₹{int(product.discount_price)}).",
        'product_id': product.id,
        'price': float(product.price),
        'discount_price': float(product.discount_price),
        'is_available': product.is_available,
        'variants': variants,
    })


@staff_or_admin_required
def manager_add_product(request):
    """Add a new menswear garment with photo & size stock directly from Store Manager."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)

    name = request.POST.get('name', '').strip()
    category_id = request.POST.get('category_id', '').strip()
    fabric = request.POST.get('fabric', '').strip() or '100% Premium Cotton'
    fit = request.POST.get('fit', '').strip() or 'Slim Fit'
    color = request.POST.get('color', '').strip() or 'Classic'
    description = request.POST.get('description', '').strip() or f'{name} crafted for everyday showroom & online styling.'

    if not name or not category_id:
        return JsonResponse({'status': 'error', 'message': 'Product name and category are required.'}, status=400)

    try:
        price = float(request.POST.get('price', 0))
        discount_price = float(request.POST.get('discount_price', 0))
    except (ValueError, TypeError):
        return JsonResponse({'status': 'error', 'message': 'Please enter valid numeric prices.'}, status=400)

    if price <= 0 or discount_price <= 0:
        return JsonResponse({'status': 'error', 'message': 'MRP and Selling Price must be greater than zero.'}, status=400)

    category = get_object_or_404(Category, id=category_id)
    image_file = request.FILES.get('image')
    image_url = request.POST.get('image_url', '').strip()

    product = Product.objects.create(
        name=name,
        category=category,
        description=description,
        fabric=fabric,
        fit=fit,
        color=color,
        price=price,
        discount_price=discount_price,
        image=image_file if image_file else None,
        image_url=image_url if not image_file else '',
        is_available=True,
        is_new_arrival=True,
    )

    size_quantities_raw = request.POST.get('size_quantities_json', '').strip()
    created_variants = 0

    if size_quantities_raw:
        try:
            sq_map = json.loads(size_quantities_raw)
        except Exception:
            sq_map = {}
        if isinstance(sq_map, dict):
            for sz, qty_raw in sq_map.items():
                clean_sz = str(sz).strip()
                if not clean_sz:
                    continue
                try:
                    qty_val = max(0, int(qty_raw))
                except (ValueError, TypeError):
                    qty_val = 10
                ProductVariant.objects.get_or_create(
                    product=product,
                    size=clean_sz,
                    defaults={'stock_quantity': qty_val}
                )
                created_variants += 1

    if created_variants == 0:
        sizes_raw = request.POST.getlist('sizes') or [s.strip() for s in request.POST.get('sizes_csv', 'S,M,L,XL,XXL').split(',') if s.strip()]
        try:
            default_qty = max(0, int(request.POST.get('initial_stock', 10)))
        except (ValueError, TypeError):
            default_qty = 10
        for sz in sizes_raw:
            ProductVariant.objects.get_or_create(product=product, size=sz, defaults={'stock_quantity': default_qty})
            created_variants += 1

    return JsonResponse({
        'status': 'success',
        'message': f'Added "{product.name}" (SKU: {product.sku}) with {created_variants} sizes!',
        'product_id': product.id,
        'sku': product.sku,
    })


@staff_or_admin_required
def manager_save_banner(request):
    """Create or update a homepage Hero StoreBanner from Store Manager."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)

    banner_id = request.POST.get('banner_id', '').strip()
    title = request.POST.get('title', '').strip()
    subtitle = request.POST.get('subtitle', '').strip()
    badge = request.POST.get('badge', '').strip() or "Ahilyanagar's Exclusive Menswear Hub"
    button_text = request.POST.get('button_text', '').strip() or 'Explore Collection'
    button_link = request.POST.get('button_link', '').strip() or '/products/'
    image_url = request.POST.get('image_url', '').strip()
    image_file = request.FILES.get('image')
    clear_image = request.POST.get('clear_image', '').lower() in ('true', '1', 'on')
    is_active = request.POST.get('is_active', '').lower() in ('true', '1', 'on', 'yes')

    try:
        order = max(0, int(request.POST.get('order', 0) or 0))
    except (ValueError, TypeError):
        order = 0

    if not title:
        return JsonResponse({'status': 'error', 'message': 'Banner title is required.'}, status=400)

    if banner_id:
        banner = get_object_or_404(StoreBanner, id=banner_id)
        action_label = 'Updated'
    else:
        banner = StoreBanner()
        action_label = 'Created'

    banner.title = title
    banner.subtitle = subtitle or banner.subtitle or 'Explore refined formal shirts, linen, denim, and ethnic menswear.'
    banner.badge = badge
    banner.button_text = button_text
    banner.button_link = button_link
    banner.order = order
    banner.is_active = is_active

    if image_file:
        banner.image = image_file
        if not image_url:
            banner.image_url = ''
    elif clear_image:
        banner.image = None

    if image_url:
        banner.image_url = image_url
        if not image_file and not clear_image and not banner.image:
            banner.image = None

    banner.save()

    return JsonResponse({
        'status': 'success',
        'message': f'{action_label} hero banner "{banner.title}".',
        'banner': {
            'id': banner.id,
            'title': banner.title,
            'subtitle': banner.subtitle,
            'badge': banner.badge,
            'button_text': banner.button_text,
            'button_link': banner.button_link,
            'image_url': banner.image_url,
            'banner_image': banner.banner_image,
            'has_uploaded_image': bool(banner.image),
            'order': banner.order,
            'is_active': banner.is_active,
        },
    })


@staff_or_admin_required
def manager_delete_banner(request):
    """Delete a StoreBanner from Store Manager."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    banner = get_object_or_404(StoreBanner, id=data.get('banner_id'))
    title = banner.title
    banner.delete()
    return JsonResponse({
        'status': 'success',
        'message': f'Deleted hero banner "{title}".',
    })


@staff_or_admin_required
def manager_save_category(request):
    """Create or update a storefront Category (name, icon, order, featured flag)."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    cat_id = str(data.get('category_id', '')).strip()
    name = str(data.get('name', '')).strip()
    description = str(data.get('description', '')).strip()
    icon = str(data.get('icon', '')).strip() or 'shirt'
    raw_featured = data.get('is_featured', True)
    is_featured = raw_featured if isinstance(raw_featured, bool) else str(raw_featured).lower() in ('true', '1', 'on', 'yes')

    try:
        order = max(0, int(data.get('order', 0) or 0))
    except (ValueError, TypeError):
        order = 0

    if not name:
        return JsonResponse({'status': 'error', 'message': 'Category name is required.'}, status=400)

    if cat_id:
        cat = get_object_or_404(Category, id=cat_id)
        action_label = 'Updated'
    else:
        from django.utils.text import slugify
        base_slug = slugify(name) or 'category'
        unique_slug = base_slug
        counter = 2
        while Category.objects.filter(slug=unique_slug).exists():
            unique_slug = f'{base_slug}-{counter}'
            counter += 1
        cat = Category(slug=unique_slug)
        action_label = 'Created'

    cat.name = name
    cat.description = description
    cat.icon = icon
    cat.order = order
    cat.is_featured = is_featured
    cat.save()

    return JsonResponse({
        'status': 'success',
        'message': f'{action_label} category "{cat.name}".',
        'category': {
            'id': cat.id,
            'name': cat.name,
            'slug': cat.slug,
            'description': cat.description,
            'icon': cat.icon,
            'order': cat.order,
            'is_featured': cat.is_featured,
            'product_count': cat.products.count(),
        },
    })


@staff_or_admin_required
def manager_delete_category(request):
    """Delete an empty Category (blocks if products still belong to it)."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    cat = get_object_or_404(Category, id=data.get('category_id'))
    prod_count = cat.products.count()
    if prod_count > 0:
        return JsonResponse({
            'status': 'error',
            'message': f'Cannot delete "{cat.name}" while {prod_count} garment(s) belong to it.',
        }, status=400)

    cat_name = cat.name
    cat.delete()
    return JsonResponse({
        'status': 'success',
        'message': f'Deleted category "{cat_name}".',
    })


@staff_or_admin_required
def barcode_label_generator(request):
    """
    Showroom utility to generate printable barcode & QR price tags for garments.
    Supports A4 sticker sheets (24 labels: 3x8) and 50x25mm / 50x35mm thermal rolls.
    """
    category_id = request.GET.get('category', '').strip()
    search_q = request.GET.get('q', '').strip()
    product_id = request.GET.get('product_id', '').strip()

    categories = Category.objects.all().order_by('name')
    products = Product.objects.filter(is_available=True).prefetch_related('variants', 'category').order_by('name')

    if product_id:
        products = products.filter(id=product_id)
    if category_id:
        products = products.filter(category_id=category_id)
    if search_q:
        products = products.filter(
            Q(name__icontains=search_q) |
            Q(sku__icontains=search_q) |
            Q(fabric__icontains=search_q)
        )

    product_list_data = []
    for p in products[:60]:
        variants_data = []
        for v in p.variants.all():
            variants_data.append({
                'id': v.id,
                'size': v.size,
                'stock_quantity': v.stock_quantity,
                'barcode': v.barcode,
            })
        product_list_data.append({
            'product': p,
            'variants': variants_data,
            'has_variants': len(variants_data) > 0,
        })

    context = {
        'categories': categories,
        'selected_category': category_id,
        'search_q': search_q,
        'selected_product_id': product_id,
        'products_data': product_list_data,
        'store_settings': getattr(settings, 'STORE_SETTINGS', {}),
    }
    return render(request, 'store/barcode_labels.html', context)


def subscribe_newsletter(request):
    """Public newsletter/offer opt-in endpoint (called from footer signup form)."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    email = (data.get('email') or '').strip().lower()
    name = (data.get('name') or '').strip()

    if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
        return JsonResponse({'status': 'error', 'message': 'Please enter a valid email address.'}, status=400)

    sub, created = NewsletterSubscriber.objects.get_or_create(
        email=email,
        defaults={'name': name[:120], 'source': 'FOOTER', 'is_active': True}
    )
    if not created:
        if not sub.is_active:
            sub.is_active = True
            sub.save(update_fields=['is_active'])
            return JsonResponse({'status': 'success', 'message': f'Welcome back! {email} is re-subscribed for exclusive offers.'})
        return JsonResponse({'status': 'success', 'message': f'{email} is already subscribed to Sadguru Krupa offers!'})

    return JsonResponse({'status': 'success', 'message': f'Subscribed! Exclusive offers will be sent to {email}.'})


def unsubscribe_newsletter(request):
    """1-click unsubscribe page for promotional offer emails."""
    email = (request.GET.get('email') or request.POST.get('email') or '').strip().lower()
    unsubscribed = False
    if email:
        NewsletterSubscriber.objects.filter(email=email).update(is_active=False)
        if not NewsletterSubscriber.objects.filter(email=email).exists():
            NewsletterSubscriber.objects.create(email=email, source='UNSUBSCRIBED', is_active=False)
        unsubscribed = True
    return render(request, 'store/unsubscribe.html', {'email': email, 'unsubscribed': unsubscribed})


@staff_or_admin_required
def promotions_dashboard(request):
    """Dedicated Promotional Mails & Offer Campaigns Dashboard for store owners."""
    is_smtp_ready, smtp_cfg = get_active_email_config()
    email_config_obj = StoreEmailConfig.objects.order_by('-updated_at').first()

    all_audience = collect_audience_emails('ALL')
    buyers_audience = collect_audience_emails('BUYERS')
    subs_audience = collect_audience_emails('SUBSCRIBERS')

    campaigns = OfferCampaign.objects.all()[:20]
    recent_logs = EmailLog.objects.all()[:40]
    coupons = Coupon.objects.all().order_by('-created_at')

    total_sent_smtp = EmailLog.objects.filter(status='SENT').count()
    total_logged = EmailLog.objects.filter(status='SIMULATED').count()
    total_failed = EmailLog.objects.filter(status='FAILED').count()

    context = {
        'is_smtp_ready': is_smtp_ready,
        'smtp_cfg': smtp_cfg,
        'email_config_obj': email_config_obj,
        'audience_all': all_audience,
        'all_count': len(all_audience),
        'buyers_count': len(buyers_audience),
        'subs_count': len(subs_audience),
        'campaigns': campaigns,
        'campaigns_count': OfferCampaign.objects.count(),
        'recent_logs': recent_logs,
        'coupons': coupons,
        'active_coupons_count': coupons.filter(is_active=True).count(),
        'total_sent_smtp': total_sent_smtp,
        'total_logged': total_logged,
        'total_failed': total_failed,
    }
    return render(request, 'store/promotions_dashboard.html', context)


@staff_or_admin_required
def manager_save_email_config(request):
    """Save Gmail / SMTP settings directly from the Promotions Dashboard."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    sender_name = (data.get('sender_name') or 'Sadguru Krupa Menswear').strip()
    smtp_host = (data.get('smtp_host') or 'smtp.gmail.com').strip()
    try:
        smtp_port = int(data.get('smtp_port') or 587)
    except (ValueError, TypeError):
        smtp_port = 587
    smtp_user = (data.get('smtp_user') or '').strip()
    smtp_password = (data.get('smtp_password') or '').strip()
    use_tls = bool(data.get('use_tls', True))
    is_active = bool(data.get('is_active', True))

    cfg = StoreEmailConfig.objects.order_by('-updated_at').first() or StoreEmailConfig()
    cfg.sender_name = sender_name
    cfg.smtp_host = smtp_host
    cfg.smtp_port = smtp_port
    cfg.smtp_user = smtp_user
    if smtp_password:
        cfg.smtp_password = smtp_password
    cfg.use_tls = use_tls
    cfg.is_active = is_active and bool(cfg.smtp_user and cfg.smtp_password)
    cfg.save()

    return JsonResponse({
        'status': 'success',
        'message': f"Email settings saved ({'Live SMTP Active' if cfg.is_active else 'Preview / Log Mode'}).",
        'is_active': cfg.is_active,
        'smtp_user': cfg.smtp_user,
    })


@staff_or_admin_required
def manager_test_email(request):
    """Send a single test email to verify Store Gmail / SMTP configuration."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    test_email = (data.get('test_email') or '').strip()
    if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', test_email):
        return JsonResponse({'status': 'error', 'message': 'Please enter a valid test email ID.'}, status=400)

    base = _base_url(request)
    html = render_offer_preview_html(
        badge='SMTP TEST',
        headline='Your Sadguru Krupa Email System is Connected!',
        message='This is a test verification email from your Promotions Dashboard. Automatic order confirmations, status updates, and promotional offer campaigns are ready to send.',
        coupon_code='SKF10',
        cta_text='Visit Storefront',
        cta_url='/products/',
        base_url=base,
        recipient_name='Store Owner',
    )
    status, err = send_branded_email(
        test_email,
        'Store Owner',
        'Test Email: Sadguru Krupa Menswear Notifications',
        html,
        f'Test email from Sadguru Krupa Menswear ({base}).',
        'TEST',
    )
    if status == 'FAILED':
        return JsonResponse({'status': 'error', 'message': f'SMTP Delivery Failed: {err}'}, status=400)
    if status == 'SIMULATED':
        return JsonResponse({'status': 'success', 'message': f'Logged test email for {test_email} (SMTP is not active yet — save Gmail + App Password to send live).', 'delivery_status': status})
    return JsonResponse({'status': 'success', 'message': f'Live test email sent to {test_email}! Check inbox/spam.', 'delivery_status': status})


@staff_or_admin_required
def manager_send_offer_campaign(request):
    """Send an offer email campaign to selected customer audience anytime."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    title = (data.get('title') or '').strip()
    badge = (data.get('badge') or 'EXCLUSIVE OFFER').strip()
    headline = (data.get('headline') or '').strip()
    message = (data.get('message') or '').strip()
    coupon_code = (data.get('coupon_code') or '').strip().upper()
    cta_text = (data.get('cta_text') or 'Shop Offer Now').strip()
    cta_url = (data.get('cta_url') or '/products/').strip()
    audience = (data.get('audience') or 'ALL').strip().upper()
    test_email = (data.get('test_email') or '').strip()
    selected_emails_raw = data.get('selected_emails') or []

    if not title or not headline or not message:
        return JsonResponse({'status': 'error', 'message': 'Subject, Headline, and Offer Message are required.'}, status=400)

    if audience not in dict(OfferCampaign.AUDIENCE_CHOICES):
        audience = 'ALL'

    if audience == 'SELECTED':
        if not isinstance(selected_emails_raw, list) or len(selected_emails_raw) == 0:
            return JsonResponse({'status': 'error', 'message': 'Please select at least one email address to send to.'}, status=400)
        known_map = {p['email']: p['name'] for p in collect_audience_emails(audience='ALL')}
        seen = set()
        recipients = []
        for raw_em in selected_emails_raw:
            em = str(raw_em or '').strip().lower()
            if em and re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', em) and em not in seen:
                seen.add(em)
                recipients.append({'email': em, 'name': known_map.get(em, 'Valued Customer')})
    else:
        recipients = collect_audience_emails(audience=audience, test_email=test_email)

    if not recipients:
        return JsonResponse({'status': 'error', 'message': 'No valid customer email IDs found for the selected audience.'}, status=400)

    campaign = OfferCampaign.objects.create(
        title=title,
        badge=badge,
        headline=headline,
        message=message,
        coupon_code=coupon_code,
        cta_text=cta_text,
        cta_url=cta_url,
        audience=audience,
    )
    send_offer_campaign(campaign, recipients, base_url=_base_url(request))

    mode_label = 'live via SMTP' if campaign.delivery_mode == 'SMTP' else 'in Preview Log mode (configure SMTP to send to real inboxes)'
    return JsonResponse({
        'status': 'success',
        'message': f"Offer campaign '{campaign.title}' processed for {campaign.sent_count}/{campaign.recipient_count} emails ({mode_label}).",
        'campaign_id': campaign.id,
        'sent_count': campaign.sent_count,
        'failed_count': campaign.failed_count,
        'recipient_count': campaign.recipient_count,
        'delivery_mode': campaign.delivery_mode,
    })


@staff_or_admin_required
def manager_create_coupon(request):
    """Create a promotional coupon directly from the Promotions Dashboard."""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST

    code = (data.get('code') or '').strip().upper().replace(' ', '')
    description = (data.get('description') or '').strip()
    try:
        discount_pct = int(data.get('discount_percentage') or 10)
        min_order = float(data.get('min_order_amount') or 499)
    except (ValueError, TypeError):
        return JsonResponse({'status': 'error', 'message': 'Invalid discount percentage or minimum order amount.'}, status=400)

    if not code or discount_pct < 1 or discount_pct > 90:
        return JsonResponse({'status': 'error', 'message': 'Enter a valid coupon code and discount between 1% and 90%.'}, status=400)

    coupon, created = Coupon.objects.update_or_create(
        code=code,
        defaults={
            'discount_percentage': discount_pct,
            'min_order_amount': max(0, min_order),
            'description': description or f'{discount_pct}% OFF on orders above ₹{int(min_order)}',
            'is_active': True,
        }
    )
    return JsonResponse({
        'status': 'success',
        'message': f"Coupon {coupon.code} ({coupon.discount_percentage}% OFF) {'created' if created else 'updated'}!",
        'coupon': {
            'id': coupon.id,
            'code': coupon.code,
            'discount_percentage': coupon.discount_percentage,
            'min_order_amount': float(coupon.min_order_amount),
            'description': coupon.description,
            'is_active': coupon.is_active,
        }
    })


@staff_or_admin_required
def manager_toggle_coupon(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST
    coupon = get_object_or_404(Coupon, id=data.get('coupon_id'))
    coupon.is_active = not coupon.is_active
    coupon.save(update_fields=['is_active'])
    return JsonResponse({
        'status': 'success',
        'is_active': coupon.is_active,
        'message': f"Coupon {coupon.code} {'activated' if coupon.is_active else 'paused'}.",
    })


@staff_or_admin_required
def manager_add_subscriber(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid request method.'}, status=400)
    try:
        data = json.loads(request.body)
    except Exception:
        data = request.POST
    email = (data.get('email') or '').strip().lower()
    name = (data.get('name') or '').strip()
    if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
        return JsonResponse({'status': 'error', 'message': 'Enter a valid email address.'}, status=400)
    sub = register_email_subscriber(email, name, 'MANUAL')
    if sub and not sub.is_active:
        sub.is_active = True
        sub.save(update_fields=['is_active'])
    return JsonResponse({'status': 'success', 'message': f'Added {email} to offer mailing list!'})

