import csv
import json
import re
import zipfile
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import TextIOWrapper
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

from django.contrib import messages
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.exceptions import ValidationError
from django.db import transaction as db_transaction
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.permissions import Role, role_required, scope_queryset
from audit.utils import log_action
from core.navigation import came_from
from core.pagination import paginate
from properties.models import Property

from . import services as pos_services
from .barcodes import code128_svg
from .forms import ExcelImportForm, InventoryItemForm, InventoryTransactionForm, SupplierForm
from .models import GuestPurchase, InventoryItem, InventoryTransaction, Supplier


REUSABLE_ASSET_KEYWORDS = [
    'bedsheet', 'bed sheet', 'blanket', 'pillow', 'mattress', 'towel',
    'furniture', 'locker', 'linen', 'curtain', 'chair', 'table', 'bed frame',
    'room equipment',
]

# Inventory management is admin-only; role_required() with no extra roles
# means ADMIN_ROLES (super_admin/property_admin) only. On top of that role
# check, Stock In/Out (inventory/forms.py's StockActionPasswordMixin) also
# requires the property's shared stock action password, set under
# Settings > System. Add/edit product and POS/guest purchases are untouched.
INVENTORY_ROLES = ()
# The POS is also operated by reception staff selling to guests at the desk.
POS_ROLES = (Role.RECEPTIONIST,)


def _convenience_products(queryset):
    asset_filter = Q()
    for keyword in REUSABLE_ASSET_KEYWORDS:
        asset_filter |= Q(name__icontains=keyword)
    return queryset.exclude(asset_filter)


PRODUCT_IMAGE_MAP = {
    'biscuit': 'biscuits.png',
    'cookie': 'biscuits.png',
    'hide': 'biscuits.png',
    'chip': 'chips.png',
    'lays': 'chips.png',
    'water': 'water.png',
    'bottle': 'water.png',
    'pad': 'pads.png',
    'whisper': 'pads.png',
    'sanitizer': 'sanitizer.png',
    'tissue': 'tissue.png',
    'soap': 'soap.png',
    'dettol': 'soap.png',
    'shampoo': 'shampoo.png',
    'head': 'shampoo.png',
    'toothpaste': 'toothpaste.png',
    'colgate': 'toothpaste.png',
    'oil': 'oil.png',
    'eucalyptus': 'oil.png',
}


def _product_image_url(product):
    # Trust the DB field rather than a storage.exists() stat call per
    # product — that's a filesystem/network round trip on every dashboard
    # and POS load. A stale reference (file manually deleted from disk)
    # just 404s the <img>, same as any other broken image.
    if product.image:
        return product.image.url
    name = product.name.lower()
    filename = 'generic.png'
    for keyword, mapped in PRODUCT_IMAGE_MAP.items():
        if re.search(rf'\b{keyword}s?\b', name):  # whole words: a padlock is not a pad
            filename = mapped
            break
    return staticfiles_storage.url(f'resources/products/{filename}')


def _attach_product_images(products):
    for product in products:
        product.pos_image_url = _product_image_url(product)
        product.has_own_picture = 'products/generic.' not in product.pos_image_url
    return products


@role_required(*INVENTORY_ROLES)
def dashboard(request):
    items = _convenience_products(
        InventoryItem.objects.select_related('property', 'supplier')
        .annotate(
            total_sales=Sum('sale_items__quantity'),
            sales_today=Sum('sale_items__quantity', filter=Q(sale_items__purchase__created_at__date=timezone.localdate())),
            sales_month=Sum(
                'sale_items__quantity',
                filter=Q(
                    sale_items__purchase__created_at__year=timezone.localdate().year,
                    sale_items__purchase__created_at__month=timezone.localdate().month,
                ),
            ),
        )
    )
    items = scope_queryset(request, items)
    transactions = scope_queryset(request, InventoryTransaction.objects.select_related('item', 'supplier', 'created_by', 'property'))
    query = request.GET.get('q', '')
    category = request.GET.get('category', '')
    stock_status = request.GET.get('stock_status', '')
    supplier_filter = request.GET.get('supplier', '')
    archive_filter = request.GET.get('archive', 'active')
    if archive_filter == 'archived':
        items = items.filter(is_archived=True)
    elif archive_filter == 'all':
        pass
    else:
        items = items.filter(is_archived=False)
    if query:
        items = items.filter(
            Q(name__icontains=query)
            | Q(sku__icontains=query)
            | Q(barcode__icontains=query)
            | Q(category__icontains=query)
            | Q(supplier__name__icontains=query)
        ).distinct()
    if category:
        items = items.filter(category=category)
    if supplier_filter.isdigit():
        items = items.filter(supplier_id=supplier_filter)
    if stock_status == 'healthy':
        items = items.filter(current_stock__gt=F('low_stock_threshold'))
    elif stock_status == 'low':
        items = items.filter(current_stock__gt=0, current_stock__lte=F('low_stock_threshold'))
    elif stock_status == 'out':
        items = items.filter(current_stock__lte=0)

    today = timezone.localdate()
    low_stock_items = items.filter(current_stock__gt=0, current_stock__lte=F('low_stock_threshold'))
    today_transactions = transactions.filter(created_at__date=today)
    stock_out_today = today_transactions.filter(movement_type__in=[InventoryTransaction.MovementType.STOCK_OUT, InventoryTransaction.MovementType.SALE])
    stock_value = ExpressionWrapper(F('current_stock') * F('selling_price'), output_field=DecimalField(max_digits=14, decimal_places=2))
    category_data = {
        row['category']: row
        for row in items.values('category').annotate(
            item_count=Count('id'),
            stock_total=Sum('current_stock'),
            low_count=Count('id', filter=Q(current_stock__lte=F('low_stock_threshold'))),
            value_total=Sum(stock_value),
        )
    }
    category_rows = []
    for value, label in InventoryItem.Category.choices:
        row = category_data.get(value, {})
        category_rows.append({
            'category': value,
            'label': label,
            'item_count': row.get('item_count', 0),
            'stock_total': row.get('stock_total') or 0,
            'low_count': row.get('low_count', 0),
            'value_total': row.get('value_total') or 0,
        })

    week_start = timezone.now() - timedelta(days=7)
    month_start = timezone.now() - timedelta(days=30)
    weekly_consumption = transactions.filter(
        movement_type=InventoryTransaction.MovementType.STOCK_OUT,
        created_at__gte=week_start,
    ).aggregate(total=Sum('quantity'))['total'] or 0
    monthly_consumption = transactions.filter(
        movement_type=InventoryTransaction.MovementType.STOCK_OUT,
        created_at__gte=month_start,
    ).aggregate(total=Sum('quantity'))['total'] or 0
    sold_rows = transactions.filter(
        movement_type=InventoryTransaction.MovementType.STOCK_OUT,
    ).values('item__name').annotate(total=Sum('quantity')).order_by('-total')
    most_sold_product = sold_rows.first()
    slow_moving_product = sold_rows.order_by('total').first()
    filter_suppliers = scope_queryset(request, Supplier.objects.all())
    suppliers = scope_queryset(request, Supplier.objects.all()).annotate(product_count=Count('products')).order_by('name')[:5]

    total_items_count = items.count()
    item_page = paginate(request, items.order_by('name'), per_page=24)
    _attach_product_images(item_page.object_list)
    return render(request, 'inventory/dashboard.html', {
        'items': item_page,
        'low_stock_items': low_stock_items,
        'transactions': transactions[:20],
        'total_items': total_items_count,
        'total_stock': items.aggregate(total=Sum('current_stock'))['total'] or 0,
        'low_stock_count': low_stock_items.count(),
        'out_of_stock_count': items.filter(current_stock__lte=0).count(),
        'today_sales': stock_out_today.aggregate(total=Sum('quantity'))['total'] or 0,
        'movements_today': today_transactions.count(),
        'inventory_value': items.aggregate(total=Sum(stock_value))['total'] or 0,
        'recent_sales': transactions.filter(movement_type=InventoryTransaction.MovementType.SALE)[:5],
        'category_rows': category_rows,
        'suppliers': suppliers,
        'most_sold_product': most_sold_product,
        'slow_moving_product': slow_moving_product,
        'weekly_consumption': weekly_consumption,
        'monthly_consumption': monthly_consumption,
        'query': query,
        'category': category,
        'stock_status': stock_status,
        'supplier_filter': supplier_filter,
        'archive_filter': archive_filter,
        'categories': InventoryItem.Category.choices,
        'filter_suppliers': filter_suppliers.order_by('name'),
    })


@role_required(*INVENTORY_ROLES)
def item_detail(request, pk):
    items = scope_queryset(request, _convenience_products(InventoryItem.objects.select_related('property', 'supplier')))
    item = get_object_or_404(items, pk=pk)
    item.pos_image_url = _product_image_url(item)
    transactions = item.transactions.select_related('supplier', 'created_by', 'property')[:40]
    stock_in = item.transactions.filter(movement_type=InventoryTransaction.MovementType.STOCK_IN).aggregate(total=Sum('quantity'))['total'] or 0
    stock_out = item.transactions.filter(movement_type=InventoryTransaction.MovementType.STOCK_OUT).aggregate(total=Sum('quantity'))['total'] or 0
    purchases = item.transactions.filter(movement_type=InventoryTransaction.MovementType.STOCK_IN)[:8]
    sales = item.transactions.filter(movement_type=InventoryTransaction.MovementType.SALE)[:8]
    guest_purchase_items = item.sale_items.select_related('purchase', 'purchase__guest', 'purchase__staff')[:12]
    today_sales = item.sale_items.filter(purchase__created_at__date=timezone.localdate()).aggregate(total=Sum('quantity'))['total'] or 0
    monthly_sales = item.sale_items.filter(
        purchase__created_at__year=timezone.localdate().year,
        purchase__created_at__month=timezone.localdate().month,
    ).aggregate(total=Sum('quantity'))['total'] or 0
    total_sales = item.sale_items.aggregate(total=Sum('quantity'))['total'] or 0
    weekly_out = item.transactions.filter(
        movement_type=InventoryTransaction.MovementType.STOCK_OUT,
        created_at__gte=timezone.now() - timedelta(days=7),
    ).aggregate(total=Sum('quantity'))['total'] or 0
    return render(request, 'inventory/item_detail.html', {
        'item': item,
        'transactions': transactions,
        'purchases': purchases,
        'sales': sales,
        'guest_purchase_items': guest_purchase_items,
        'stock_in_total': stock_in,
        'stock_out_total': stock_out,
        'weekly_out': weekly_out,
        'today_sales': today_sales,
        'monthly_sales': monthly_sales,
        'total_sales': total_sales,
    })


@role_required(*INVENTORY_ROLES, require_property=True)
def add_item(request):
    return item_form(request)


@role_required(*INVENTORY_ROLES, require_property=True)
def edit_item(request, pk):
    return item_form(request, pk=pk)


def item_form(request, pk=None):
    property_obj = request.active_property
    queryset = scope_queryset(request, InventoryItem.objects.all())
    item = get_object_or_404(queryset, pk=pk) if pk else None
    initial = {}
    scanned_barcode = request.GET.get('barcode', '')
    if scanned_barcode and not item:
        initial['barcode'] = scanned_barcode
    form = InventoryItemForm(
        request.POST or None, request.FILES or None, property=property_obj, instance=item,
        initial=initial,
    )
    if request.method == 'POST' and form.is_valid():
        item = form.save(commit=False)
        if not item.property_id:
            item.property = property_obj
        if item.is_archived:
            item.is_active = False
            item.archived_at = item.archived_at or timezone.now()
        else:
            item.archived_at = None
        item.save()
        log_action(request, 'inventory.item_updated' if pk else 'inventory.item_created', obj=item, property=item.property)
        messages.success(request, 'Product saved.')
        return redirect('inventory:dashboard')
    return render(request, 'inventory/item_form.html', {'form': form, 'item': item})


@role_required(*INVENTORY_ROLES)
def supplier_list(request):
    suppliers = scope_queryset(request, Supplier.objects.annotate(product_count=Count('products'))).order_by('name')
    return render(request, 'inventory/supplier_list.html', {'suppliers': suppliers})


@role_required(*INVENTORY_ROLES, require_property=True)
def add_supplier(request):
    return supplier_form(request)


@role_required(*INVENTORY_ROLES, require_property=True)
def edit_supplier(request, pk):
    return supplier_form(request, pk=pk)


def supplier_form(request, pk=None):
    property_obj = request.active_property
    queryset = scope_queryset(request, Supplier.objects.all())
    supplier = get_object_or_404(queryset, pk=pk) if pk else None
    form = SupplierForm(request.POST or None, property=property_obj, instance=supplier)
    if request.method == 'POST' and form.is_valid():
        supplier = form.save()
        log_action(request, 'inventory.supplier_updated' if pk else 'inventory.supplier_created', obj=supplier, property=supplier.property)
        messages.success(request, f'Supplier "{supplier.name}" saved.')
        return redirect('inventory:supplier_list')
    return render(request, 'inventory/supplier_form.html', {'form': form, 'supplier': supplier, 'title': f'Edit {supplier.name}' if supplier else 'Add Supplier'})


@role_required(*INVENTORY_ROLES, require_property=True)
def add_transaction(request):
    property_obj = request.active_property
    initial = {}
    movement_type = request.GET.get('type')
    item_id = request.GET.get('item')
    if movement_type:
        initial['movement_type'] = movement_type
    if item_id:
        initial['item'] = item_id
    form = InventoryTransactionForm(request.POST or None, property=property_obj, initial=initial)
    back = came_from(request, 'inventory:dashboard')
    if request.method == 'POST' and form.is_valid():
        transaction = form.save(commit=False)
        transaction.property = property_obj
        transaction.created_by = request.user
        transaction.save()
        if transaction.movement_type == InventoryTransaction.MovementType.STOCK_IN:
            updates = []
            if transaction.purchase_price:
                transaction.item.purchase_price = transaction.purchase_price
                updates.append('purchase_price')
            if transaction.supplier:
                transaction.item.supplier = transaction.supplier
                updates.append('supplier')
            if updates:
                updates.append('updated_at')
                transaction.item.save(update_fields=updates)
        log_action(
            request, 'inventory.stock_moved', obj=transaction, property=property_obj,
            metadata={'authorized_via': 'stock_action_password', 'movement_type': transaction.movement_type},
        )
        messages.success(request, 'Stock movement recorded.')
        return redirect(back)
    return render(request, 'inventory/transaction_form.html', {'form': form, 'back': back})


def _same_barcodes(barcode):
    """One product, two readings: a 12-digit UPC code is a 13-digit EAN code
    without its leading 0, and readers send either."""
    ways = {barcode}
    if barcode.isdigit() and len(barcode) == 12:
        ways.add('0' + barcode)
    elif barcode.isdigit() and len(barcode) == 13 and barcode.startswith('0'):
        ways.add(barcode[1:])
    return ways


@role_required(*INVENTORY_ROLES)
def barcode_lookup(request):
    barcode = request.GET.get('barcode', '').strip()
    if not barcode:
        return JsonResponse({'found': False, 'error': 'Barcode is required.'}, status=400)
    products = scope_queryset(request, InventoryItem.objects.filter(barcode__in=_same_barcodes(barcode), is_archived=False))
    product = products.first()
    if product:
        return JsonResponse({'found': True, 'url': request.build_absolute_uri(product.get_absolute_url())})
    return JsonResponse({'found': False, 'add_url': request.build_absolute_uri(f"{reverse('inventory:add_item')}?{urlencode({'barcode': barcode})}")})


@role_required(*INVENTORY_ROLES)
@require_POST
def generate_barcode(request, pk):
    products = scope_queryset(request, InventoryItem.objects.filter(is_archived=False))
    product = get_object_or_404(products, pk=pk)
    if not product.barcode:
        product.barcode = f'DMR{product.property_id}{product.pk:08d}'
        product.save(update_fields=['barcode', 'updated_at'])
    messages.success(request, 'Barcode generated.')
    return redirect('inventory:item_detail', pk=product.pk)


@role_required(*INVENTORY_ROLES)
@require_POST
def generate_missing_barcodes(request):
    products = scope_queryset(request, InventoryItem.objects.filter(is_archived=False, barcode=''))
    updated = 0
    for product in products:
        product.barcode = f'DMR{product.property_id}{product.pk:08d}'
        product.save(update_fields=['barcode', 'updated_at'])
        updated += 1
    messages.success(request, f'Generated {updated} missing barcode labels.')
    return redirect('inventory:dashboard')


def _label_page(request, products):
    copies = request.GET.get('copies', '1')
    copies = min(max(int(copies), 1), 50) if copies.isdigit() and len(copies) < 5 else 1
    labels = [{'item': item, 'svg': code128_svg(item.barcode)} for item in products if item.barcode]
    return render(request, 'inventory/barcode_labels.html', {
        'labels': [label for label in labels for _ in range(copies)],
        'copies': copies, 'count': len(labels), 'missing': len(products) - len(labels),
    })


@role_required(*INVENTORY_ROLES)
def barcode_label(request, pk):
    products = scope_queryset(request, InventoryItem.objects.filter(is_archived=False))
    return _label_page(request, [get_object_or_404(products, pk=pk)])


@role_required(*INVENTORY_ROLES)
def barcode_labels(request):
    """Labels for everything on sale, on one sheet."""
    return _label_page(request, list(scope_queryset(request, _convenience_products(
        InventoryItem.objects.filter(is_archived=False, is_active=True)))))


@role_required(*INVENTORY_ROLES)
def archive_item(request, pk):
    products = scope_queryset(request, InventoryItem.objects.all())
    product = get_object_or_404(products, pk=pk)
    if request.method == 'POST':
        product.archive()
        log_action(request, 'inventory.item_archived', obj=product, property=product.property)
        messages.success(request, 'Product archived.')
        return redirect('inventory:dashboard')
    return redirect('inventory:item_detail', pk=product.pk)


@role_required(*INVENTORY_ROLES)
def delete_item(request, pk):
    products = scope_queryset(request, InventoryItem.objects.all())
    product = get_object_or_404(products, pk=pk)
    if request.method != 'POST':
        return redirect('inventory:item_detail', pk=product.pk)
    has_history = product.transactions.exists() or product.sale_items.exists()
    if has_history or not request.user.is_superuser:
        product.archive()
        log_action(request, 'inventory.item_archived', obj=product, property=product.property)
        messages.success(request, 'Product has history, so it was archived and hidden from active inventory.')
        return redirect('inventory:dashboard')
    product_label = str(product)
    product_property = product.property
    product.delete()
    log_action(request, 'inventory.item_deleted', property=product_property, metadata={'product': product_label})
    messages.success(request, 'Unused product permanently deleted.')
    return redirect('inventory:dashboard')


@role_required(*INVENTORY_ROLES, require_property=True)
def import_products(request):
    property_obj = request.active_property
    form = ExcelImportForm(request.POST or None, request.FILES or None)
    preview = None
    if request.method == 'POST' and request.POST.get('confirm') == '1':
        rows = request.session.get('inventory_import_rows', [])
        mode = request.session.get('inventory_import_mode', ExcelImportForm.Mode.PRODUCT_IMPORT)
        summary = _apply_stock_update_rows(rows, property_obj, request.user) if mode == ExcelImportForm.Mode.STOCK_UPDATE else _create_import_rows(rows, property_obj)
        request.session.pop('inventory_import_rows', None)
        request.session.pop('inventory_import_mode', None)
        log_action(request, 'inventory.bulk_stock_update' if mode == ExcelImportForm.Mode.STOCK_UPDATE else 'inventory.bulk_import', property=property_obj, metadata=summary)
        messages.success(
            request,
            f"Import complete: {summary.get('created', 0)} created, {summary.get('updated', 0)} updated, "
            f"{summary.get('skipped', 0)} skipped, {summary.get('errors', 0)} errors."
        )
        return redirect('inventory:dashboard')
    if request.method == 'POST' and form.is_valid():
        rows = _read_product_import(form.cleaned_data['file'])
        mode = form.cleaned_data['mode']
        preview = _validate_stock_update_rows(rows, property_obj) if mode == ExcelImportForm.Mode.STOCK_UPDATE else _validate_import_rows(rows, property_obj)
        preview['mode'] = mode
        request.session['inventory_import_rows'] = preview['valid_rows']
        request.session['inventory_import_mode'] = mode
    return render(request, 'inventory/import_products.html', {'form': form, 'preview': preview})


@role_required(*INVENTORY_ROLES)
def sample_import_template(request):
    headers = [
        'product_name', 'category', 'sku', 'barcode', 'current_stock', 'minimum_stock',
        'unit', 'purchase_price', 'selling_price', 'supplier', 'expiry_date', 'notes',
    ]
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="dormer_inventory_import_template.csv"'
    writer = csv.writer(response)
    writer.writerow(headers)
    writer.writerow(['Water Bottles', 'beverages', 'WATER-500ML', '890000000001', '24', '20', 'pcs', '8', '15', 'ABC Traders', '', '500ml bottle'])
    return response


@role_required(*INVENTORY_ROLES)
def sample_stock_update_template(request):
    headers = ['sku', 'barcode', 'product_name', 'category', 'quantity', 'movement_type', 'reason', 'notes']
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="dormer_stock_update_template.csv"'
    writer = csv.writer(response)
    writer.writerow(headers)
    writer.writerow(['WATER-500ML', '890000000001', 'Water Bottles', 'beverages', '20', 'stock_in', InventoryTransaction.Reason.PURCHASE, 'New purchase'])
    writer.writerow(['BIS-HIDESEEK', '', 'Hide & Seek Biscuits', 'food_snacks', '5', 'stock_out', InventoryTransaction.Reason.USED_INTERNALLY, 'Counter adjustment'])
    return response


@role_required(*INVENTORY_ROLES)
def export_report(request):
    products = scope_queryset(request, _convenience_products(
        InventoryItem.objects.select_related('supplier', 'property').annotate(total_sales=Sum('sale_items__quantity'))
    ))
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="dormer_inventory_report.csv"'
    writer = csv.writer(response)
    writer.writerow([
        'product_name', 'category', 'sku', 'barcode', 'current_stock', 'minimum_stock',
        'unit', 'purchase_price', 'selling_price', 'supplier', 'expiry_date', 'sales_count',
        'status', 'is_active', 'is_archived', 'archived_at',
    ])
    for product in products:
        writer.writerow([
            product.name,
            product.category,
            product.sku,
            product.barcode,
            product.current_stock,
            product.low_stock_threshold,
            product.unit,
            product.purchase_price,
            product.selling_price,
            product.supplier.name if product.supplier else '',
            product.expiry_date or '',
            product.total_sales or 0,
            'archived' if product.is_archived else product.stock_status,
            product.is_active,
            product.is_archived,
            product.archived_at or '',
        ])
    return response


def _open_bills_qs(request):
    return scope_queryset(request, (
        GuestPurchase.objects.filter(payment_status=GuestPurchase.PaymentStatus.PENDING, guest__isnull=False)
        .select_related('guest', 'stay__bed__room')
        .annotate(item_count=Count('items'))
        .order_by('-updated_at')
    ))


def _stay_room_label(stay):
    if stay is None or not stay.bed_id:
        return ''
    return f'{stay.bed.room.name} / {stay.bed.label}'


def _open_bill_summaries(request):
    """One row per guest with an open bill (legacy duplicates summed)."""
    rows = {}
    for bill in _open_bills_qs(request):
        row = rows.get(bill.guest_id)
        if row is None:
            rows[bill.guest_id] = {
                'guest_id': bill.guest_id,
                'guest_name': bill.guest.name,
                'ticket': bill.guest.ticket_code,
                'room': _stay_room_label(bill.stay),
                'active_stay': bill.stay is not None and bill.stay.status == bill.stay.Status.APPROVED,
                'bill_number': bill.bill_number,
                'total': bill.total,
                'item_count': bill.item_count,
                'updated_at': bill.updated_at,
            }
        else:
            row['total'] += bill.total
            row['item_count'] += bill.item_count
    return list(rows.values())


def _serialize_open_bill_summary(row):
    return {
        **row,
        'total': str(row['total']),
        'updated_at': timezone.localtime(row['updated_at']).isoformat(),
    }


@role_required(*POS_ROLES)
def guest_purchase(request):
    products = scope_queryset(request, _convenience_products(
        InventoryItem.objects.select_related('supplier', 'property')
        .filter(is_archived=False, is_active=True)
        # What sells most comes first, so the usual things need no searching.
        .annotate(sold_lately=Sum('sale_items__quantity', default=0, filter=Q(
            sale_items__added_at__gte=timezone.now() - timedelta(days=30))))
        .order_by('-sold_lately', 'name')
    ))
    products = _attach_product_images(list(products))
    products.sort(key=lambda product: product.current_stock <= 0)  # sold out goes last
    used = {product.category for product in products}
    recent_purchases = scope_queryset(request, (
        GuestPurchase.objects.select_related('guest', 'staff')
        .annotate(item_count=Count('items'))
        .order_by('-updated_at')
    ))[:20]
    categories = [choice for choice in InventoryItem.Category.choices if choice[0] in used]
    preselect_guest = None
    guest_param = request.GET.get('guest', '')
    if guest_param.isdigit():
        preselect_guest = _pos_guest_payload(request, int(guest_param))
    return render(request, 'inventory/guest_purchase.html', {
        'products': products,
        'categories': categories,
        'recent_purchases': recent_purchases,
        'open_bills': _open_bill_summaries(request),
        'preselect_guest': preselect_guest,
    })


@role_required(*POS_ROLES)
def pos_product_search(request):
    query = request.GET.get('q', '').strip()
    category = request.GET.get('category', '').strip()
    products = scope_queryset(request, _convenience_products(
        InventoryItem.objects.filter(is_archived=False, is_active=True)
    ))
    if query:
        products = products.filter(
            Q(name__icontains=query)
            | Q(sku__icontains=query)
            | Q(barcode__icontains=query)
        )
    if category:
        products = products.filter(category=category)
    data = []
    for p in products[:60]:
        data.append({
            'id': p.pk,
            'name': p.name,
            'sku': p.sku,
            'barcode': p.barcode,
            'image': _product_image_url(p),
            'price': str(p.selling_price),
            'stock': str(p.current_stock),
            'stock_status': p.stock_status,
            'category': p.category,
        })
    return JsonResponse({'products': data})


@role_required(*POS_ROLES)
def pos_barcode_add(request):
    barcode = request.GET.get('barcode', '').strip()
    if not barcode:
        return JsonResponse({'found': False, 'error': 'Barcode required.'}, status=400)
    products = scope_queryset(request, _convenience_products(
        InventoryItem.objects.filter(barcode__in=_same_barcodes(barcode), is_archived=False, is_active=True)
    ))
    product = products.first()
    if not product:
        return JsonResponse({'found': False, 'error': 'Product not found.'})
    return JsonResponse({
        'found': True,
        'product': {
            'id': product.pk,
            'name': product.name,
            'sku': product.sku,
            'barcode': product.barcode,
            'image': _product_image_url(product),
            'price': str(product.selling_price),
            'stock': str(product.current_stock),
            'stock_status': product.stock_status,
            'category': product.category,
        },
    })


def _scoped_guests(request):
    from guests.models import Guest
    return scope_queryset(request, Guest.objects.all(), field='stays__property').distinct()


def _guest_payload(guest, active_stays, open_totals):
    stay = active_stays.get(guest.pk)
    return {
        'id': guest.pk,
        'name': guest.name,
        'ticket': guest.ticket_code,
        'phone': guest.mobile_number,
        'id_number': guest.id_number,
        'active_stay': stay is not None,
        'room': _stay_room_label(stay),
        'open_bill_total': str(open_totals.get(guest.pk, Decimal('0'))),
    }


def _active_stays_and_open_totals(request, guest_ids):
    from guests.models import GuestStay
    stays = scope_queryset(request, (
        GuestStay.objects.filter(guest_id__in=guest_ids, status=GuestStay.Status.APPROVED)
        .select_related('bed__room')
        .order_by('approved_at', 'pk')
    ))
    active_stays = {stay.guest_id: stay for stay in stays}  # latest approval wins
    open_totals = dict(
        scope_queryset(request, GuestPurchase.objects.filter(
            guest_id__in=guest_ids, payment_status=GuestPurchase.PaymentStatus.PENDING,
        ))
        .order_by().values_list('guest_id').annotate(total=Sum('total'))
    )
    return active_stays, open_totals


def _pos_guest_payload(request, guest_id):
    guest = _scoped_guests(request).filter(pk=guest_id).first()
    if guest is None:
        return None
    active_stays, open_totals = _active_stays_and_open_totals(request, [guest.pk])
    return _guest_payload(guest, active_stays, open_totals)


@role_required(*POS_ROLES)
def pos_guest_search(request):
    from guests.models import GuestStay

    query = request.GET.get('q', '').strip()
    guests = _scoped_guests(request)
    if query:
        from guests.models import ticket_q
        guests = guests.filter(
            Q(name__icontains=query)
            | ticket_q(query)
            | Q(mobile_number__icontains=query)
            | Q(id_number__icontains=query)
            | Q(stays__bed__room__name__icontains=query)
            | Q(stays__bed__label__icontains=query)
        ).distinct()
    else:  # nothing typed yet: the people who can buy on a bill, newest first
        guests = guests.filter(pk__in=scope_queryset(
            request, GuestStay.objects.filter(status=GuestStay.Status.APPROVED)).values('guest')).order_by('-pk')
    guests = list(guests[:30])
    active_stays, open_totals = _active_stays_and_open_totals(request, [g.pk for g in guests])
    data = [_guest_payload(g, active_stays, open_totals) for g in guests]
    # Checked-in guests first — they're the ones who can run an open bill.
    data.sort(key=lambda g: not g['active_stay'])
    return JsonResponse({'guests': data[:15]})


@role_required(*POS_ROLES)
def pos_open_bills(request):
    return JsonResponse({'bills': [_serialize_open_bill_summary(row) for row in _open_bill_summaries(request)]})


@role_required(*POS_ROLES)
def pos_open_bill_detail(request, guest_id):
    bills = list(
        _open_bills_qs(request).filter(guest_id=guest_id)
        .prefetch_related('items__product', 'items__added_by')
    )
    if not bills:
        return JsonResponse({'bill': None})
    rounds = []
    for bill in bills:
        for rnd in bill.item_rounds():
            rounds.append({
                'time': rnd['time'].isoformat(),
                'total': str(rnd['total']),
                'items': [
                    {
                        'name': item.product.name,
                        'quantity': str(item.quantity.normalize()),
                        'unit_price': str(item.unit_price),
                        'total': str(item.total_price),
                    }
                    for item in rnd['items']
                ],
            })
    rounds.sort(key=lambda r: r['time'])
    newest = bills[0]
    return JsonResponse({'bill': {
        'id': newest.pk,
        'bill_number': newest.bill_number,
        'subtotal': str(sum((b.subtotal for b in bills), Decimal('0'))),
        'total': str(sum((b.total for b in bills), Decimal('0'))),
        'rounds': rounds,
    }})


def _parse_discount(value):
    try:
        discount = Decimal(str(value or 0))
    except InvalidOperation:
        raise ValidationError('Invalid discount.')
    if discount < 0:
        raise ValidationError('Discount cannot be negative.')
    return discount


def _check_total(body, total):
    """The screen says what was collected. If a price or the bill changed
    meanwhile, stop: recording another amount than was paid is worse."""
    expected = body.get('expected_total')
    if expected is not None and _parse_discount(expected) != total:
        raise ValidationError(f'The total is now ₹{total}, because a price or the bill changed. Reload the page and check again.')


def _pos_guest_for_property(guest_id, property_obj):
    from guests.models import Guest
    guest = Guest.objects.filter(pk=guest_id, stays__property=property_obj).distinct().first()
    if guest is None:
        raise ValidationError('Guest not found for this property.')
    return guest


@role_required(*POS_ROLES, require_property=True)
@require_POST
def pos_api_sale(request):
    property_obj = request.active_property
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({'error': 'Invalid JSON.'}, status=400)
    cart = body.get('cart') or []
    include_open_bill = bool(body.get('settle_open_bill'))
    if not cart and not include_open_bill:
        return JsonResponse({'error': 'Cart is empty.'}, status=400)
    payment_method = body.get('payment_method', 'cash')
    if payment_method not in dict(GuestPurchase.PaymentMethod.choices):
        payment_method = 'cash'
    notes = body.get('notes', '')
    quantities = {}
    try:
        discount = _parse_discount(body.get('discount'))
        guest = _pos_guest_for_property(body['guest_id'], property_obj) if body.get('guest_id') else None
        for item in cart:
            try:
                qty = Decimal(str(item.get('quantity', 1)))
            except InvalidOperation:
                raise ValidationError('Invalid quantity.')
            if qty <= 0:
                raise ValidationError('Quantity must be greater than zero.')
            product_id = item.get('product_id')
            quantities[product_id] = quantities.get(product_id, Decimal('0')) + qty
        with db_transaction.atomic():
            lines = pos_services.lock_sale_lines(property_obj, quantities) if quantities else []
            if payment_method == GuestPurchase.PaymentMethod.ROOM_BILL:
                purchase = pos_services.add_to_open_bill(property_obj, guest, lines, request.user)
            else:
                purchase = pos_services.sell_now(
                    property_obj, guest, lines, payment_method, discount, notes, request.user,
                    include_open_bill=include_open_bill,
                )
                _check_total(body, purchase.total)
    except ValidationError as exc:
        return JsonResponse({'error': exc.messages[0]}, status=400)
    if purchase.is_open:
        log_action(request, 'inventory.open_bill_add', obj=purchase, property=property_obj,
                   metadata={'items': len(lines), 'bill_total': str(purchase.total)})
    elif include_open_bill and purchase.stay_id:
        log_action(request, 'inventory.open_bill_settled', obj=purchase, property=property_obj,
                   metadata={'total': str(purchase.total), 'method': purchase.payment_method})
    else:
        log_action(request, 'inventory.guest_purchase', obj=purchase, property=property_obj)
    return JsonResponse({
        'success': True,
        'open': purchase.is_open,
        'bill_number': purchase.bill_number,
        'total': str(purchase.total),
        'redirect': reverse('inventory:purchase_bill', args=[purchase.pk]),
    })


@role_required(*POS_ROLES, require_property=True)
@require_POST
def pos_settle_open_bill(request, guest_id):
    property_obj = request.active_property
    try:
        body = json.loads(request.body or '{}')
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({'error': 'Invalid JSON.'}, status=400)
    try:
        discount = _parse_discount(body.get('discount'))
        guest = _pos_guest_for_property(guest_id, property_obj)
        with db_transaction.atomic():
            bill = pos_services.settle_open_bill(
                property_obj, guest, body.get('payment_method', 'cash'), discount,
                body.get('notes', ''), request.user,
            )
            _check_total(body, bill.total)
    except ValidationError as exc:
        return JsonResponse({'error': exc.messages[0]}, status=400)
    log_action(request, 'inventory.open_bill_settled', obj=bill, property=property_obj,
               metadata={'total': str(bill.total), 'method': bill.payment_method})
    return JsonResponse({
        'success': True,
        'bill_number': bill.bill_number,
        'total': str(bill.total),
        'redirect': reverse('inventory:purchase_bill', args=[bill.pk]),
    })


@role_required(*POS_ROLES)
def purchase_bill(request, pk):
    purchases = scope_queryset(request, GuestPurchase.objects.select_related('guest', 'property', 'staff', 'settled_by', 'stay__bed__room').prefetch_related('items__product', 'items__added_by'))
    purchase = get_object_or_404(purchases, pk=pk)
    return render(request, 'inventory/purchase_bill.html', {'purchase': purchase})


def _read_product_import(file):
    if file.name.lower().endswith('.csv'):
        wrapper = TextIOWrapper(file.file, encoding='utf-8-sig')
        return list(csv.DictReader(wrapper))
    return _read_xlsx(file)


def _read_xlsx(file):
    ns = {'main': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with zipfile.ZipFile(file) as archive:
        shared = []
        if 'xl/sharedStrings.xml' in archive.namelist():
            root = ET.fromstring(archive.read('xl/sharedStrings.xml'))
            for item in root.findall('main:si', ns):
                shared.append(''.join(text.text or '' for text in item.findall('.//main:t', ns)))
        sheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
        rows = []
        for row in sheet.findall('.//main:row', ns):
            values = []
            for cell in row.findall('main:c', ns):
                value_node = cell.find('main:v', ns)
                value = value_node.text if value_node is not None else ''
                if cell.attrib.get('t') == 's' and value:
                    value = shared[int(value)]
                values.append(value)
            rows.append(values)
    if not rows:
        return []
    headers = [str(value).strip() for value in rows[0]]
    return [dict(zip(headers, row)) for row in rows[1:] if any(str(value).strip() for value in row)]


def _validate_import_rows(rows, property_obj):
    required = ['product_name', 'category', 'current_stock', 'minimum_stock', 'unit', 'selling_price']
    valid_rows = []
    result_rows = []
    seen_skus = set()
    seen_barcodes = set()
    create_count = 0
    update_count = 0
    for index, row in enumerate(rows, start=2):
        normalized = {key: str(value).strip() for key, value in row.items()}
        errors = []
        for field in required:
            if not normalized.get(field):
                errors.append(f'{field} missing')
        category = normalized.get('category', '')
        if category not in dict(InventoryItem.Category.choices):
            errors.append('category invalid')
        for field in ['current_stock', 'minimum_stock', 'purchase_price', 'selling_price']:
            if normalized.get(field):
                try:
                    Decimal(normalized[field])
                except InvalidOperation:
                    errors.append(f'{field} invalid')
        sku = normalized.get('sku', '')
        barcode = normalized.get('barcode', '')
        if sku and sku in seen_skus:
            errors.append('SKU repeated in file')
        if barcode and barcode in seen_barcodes:
            errors.append('barcode repeated in file')
        if sku:
            seen_skus.add(sku)
        if barcode:
            seen_barcodes.add(barcode)
        target, match_label = _find_import_product(property_obj, normalized)
        normalized['row_number'] = index
        normalized['errors'] = errors
        normalized['error_text'] = ', '.join(errors)
        normalized['action'] = f'Update ({match_label})' if target else 'Create'
        normalized['target_id'] = target.pk if target else ''
        result_rows.append(normalized)
        if not errors:
            valid_rows.append(normalized)
            if target:
                update_count += 1
            else:
                create_count += 1
    return {
        'rows': result_rows,
        'valid_rows': valid_rows,
        'valid_count': len(valid_rows),
        'error_count': len(result_rows) - len(valid_rows),
        'create_count': create_count,
        'update_count': update_count,
        'stock_update_count': 0,
    }


def _find_import_product(property_obj, row):
    products = InventoryItem.objects.filter(property=property_obj)
    sku = row.get('sku', '')
    barcode = row.get('barcode', '')
    name = row.get('product_name', '')
    category = row.get('category', '')
    if sku:
        product = products.filter(sku=sku).first()
        if product:
            return product, 'SKU'
    if barcode:
        product = products.filter(barcode=barcode).first()
        if product:
            return product, 'barcode'
    if name and category:
        product = products.filter(name__iexact=name, category=category).first()
        if product:
            return product, 'name/category'
    if name:
        matches = products.filter(name__iexact=name)
        if matches.count() == 1:
            return matches.first(), 'name'
    return None, ''


def _parse_import_date(value):
    if not value:
        return None
    for fmt in ['%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y']:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def _create_import_rows(rows, property_obj):
    created = 0
    updated = 0
    skipped = 0
    for row in rows:
        supplier = None
        if row.get('supplier'):
            supplier, _ = Supplier.objects.get_or_create(property=property_obj, name=row['supplier'])
        expiry = _parse_import_date(row.get('expiry_date', ''))
        product, _ = _find_import_product(property_obj, row)
        values = {
            'name': row['product_name'],
            'category': row['category'],
            'sku': row.get('sku', ''),
            'barcode': row.get('barcode', ''),
            'current_stock': Decimal(row.get('current_stock') or 0),
            'low_stock_threshold': Decimal(row.get('minimum_stock') or 0),
            'unit': row.get('unit') or 'pcs',
            'purchase_price': Decimal(row.get('purchase_price') or 0),
            'selling_price': Decimal(row.get('selling_price') or 0),
            'unit_price': Decimal(row.get('selling_price') or 0),
            'supplier': supplier,
            'expiry_date': expiry,
            'notes': row.get('notes', ''),
            'is_active': True,
            'is_archived': False,
            'archived_at': None,
        }
        if product:
            if not values['sku']:
                values['sku'] = product.sku
            if not values['barcode']:
                values['barcode'] = product.barcode
            for field, value in values.items():
                setattr(product, field, value)
            product.save()
            updated += 1
        else:
            InventoryItem.objects.create(property=property_obj, **values)
            created += 1
    return {'created': created, 'updated': updated, 'skipped': skipped, 'errors': 0}


def _validate_stock_update_rows(rows, property_obj):
    required = ['quantity', 'movement_type']
    valid_rows = []
    result_rows = []
    movement_types = {
        InventoryTransaction.MovementType.STOCK_IN,
        InventoryTransaction.MovementType.STOCK_OUT,
        InventoryTransaction.MovementType.ADJUSTMENT,
    }
    stock_update_count = 0
    for index, row in enumerate(rows, start=2):
        normalized = {key: str(value).strip() for key, value in row.items()}
        errors = []
        for field in required:
            if not normalized.get(field):
                errors.append(f'{field} missing')
        if not any([normalized.get('sku'), normalized.get('barcode'), normalized.get('product_name')]):
            errors.append('sku, barcode, or product_name required')
        product, match_label = _find_import_product(property_obj, {
            'sku': normalized.get('sku', ''),
            'barcode': normalized.get('barcode', ''),
            'product_name': normalized.get('product_name', ''),
            'category': normalized.get('category', ''),
        })
        if not product:
            errors.append('product not found')
        try:
            quantity = Decimal(normalized.get('quantity') or '0')
            if quantity <= 0:
                errors.append('quantity must be greater than zero')
            if product and normalized.get('movement_type') in [InventoryTransaction.MovementType.STOCK_OUT] and product.current_stock < quantity:
                errors.append('stock_out exceeds current stock')
        except InvalidOperation:
            errors.append('quantity invalid')
        if normalized.get('movement_type') not in movement_types:
            errors.append('movement_type invalid')
        normalized['row_number'] = index
        normalized['errors'] = errors
        normalized['error_text'] = ', '.join(errors)
        normalized['action'] = f'Move stock ({match_label})' if product else 'Skipped'
        normalized['target_id'] = product.pk if product else ''
        result_rows.append(normalized)
        if not errors:
            valid_rows.append(normalized)
            stock_update_count += 1
    return {
        'rows': result_rows,
        'valid_rows': valid_rows,
        'valid_count': len(valid_rows),
        'error_count': len(result_rows) - len(valid_rows),
        'create_count': 0,
        'update_count': 0,
        'stock_update_count': stock_update_count,
    }


def _apply_stock_update_rows(rows, property_obj, staff):
    updated = 0
    skipped = 0
    valid_reasons = dict(InventoryTransaction.Reason.choices)
    with db_transaction.atomic():
        for row in rows:
            product = InventoryItem.objects.filter(pk=row.get('target_id'), property=property_obj).first()
            if not product:
                skipped += 1
                continue
            reason = row.get('reason', '')
            InventoryTransaction.objects.create(
                property=property_obj,
                item=product,
                movement_type=row['movement_type'],
                quantity=Decimal(row['quantity']),
                reason=reason if reason in valid_reasons else '',
                notes=row.get('notes') or (f'Reason: {reason}' if reason else 'Bulk stock update'),
                created_by=staff,
            )
            updated += 1
    return {'created': 0, 'updated': updated, 'skipped': skipped, 'errors': 0}
