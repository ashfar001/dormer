import csv
import json
import zipfile
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import TextIOWrapper
from xml.etree import ElementTree as ET

from django.contrib import messages
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.exceptions import ValidationError
from django.db import transaction as db_transaction
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.permissions import Role, role_required, scope_queryset
from audit.utils import log_action
from core.pagination import paginate
from finance.models import Payment
from properties.models import Property

from .forms import ExcelImportForm, GuestPurchaseForm, InventoryItemForm, InventoryTransactionForm, SupplierForm
from .models import GuestPurchase, GuestPurchaseItem, InventoryItem, InventoryTransaction, Supplier


REUSABLE_ASSET_KEYWORDS = [
    'bedsheet', 'bed sheet', 'blanket', 'pillow', 'mattress', 'towel',
    'furniture', 'locker', 'linen', 'curtain', 'chair', 'table', 'bed frame',
    'room equipment',
]

# Inventory management is admin-only; role_required() with no extra roles
# means ADMIN_ROLES (super_admin/property_admin) only. On top of that role
# check, Add Product and Stock In/Out (inventory/forms.py's
# StockActionPasswordMixin) also require the property's shared stock action
# password, set under Settings > System. POS/guest purchases are untouched.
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
        if keyword in name:
            filename = mapped
            break
    return staticfiles_storage.url(f'resources/products/{filename}')


def _attach_product_images(products):
    for product in products:
        product.pos_image_url = _product_image_url(product)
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
    if supplier_filter:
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
    return item_form(request, require_stock_password=True)


@role_required(*INVENTORY_ROLES, require_property=True)
def edit_item(request, pk):
    # Editing an existing product's price/category/photo/etc. isn't gated —
    # only creating one is. (current_stock is still editable here; see the
    # note on inventory.forms.StockActionPasswordMixin if that changes.)
    return item_form(request, pk=pk)


def item_form(request, pk=None, require_stock_password=False):
    property_obj = request.active_property
    queryset = scope_queryset(request, InventoryItem.objects.all())
    item = get_object_or_404(queryset, pk=pk) if pk else None
    initial = {}
    scanned_barcode = request.GET.get('barcode', '')
    if scanned_barcode and not item:
        initial['barcode'] = scanned_barcode
    form = InventoryItemForm(
        request.POST or None, request.FILES or None, property=property_obj, instance=item,
        initial=initial, require_stock_password=require_stock_password,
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
        metadata = {'authorized_via': 'stock_action_password'} if require_stock_password else {}
        log_action(request, 'inventory.item_updated' if pk else 'inventory.item_created', obj=item, property=item.property, metadata=metadata)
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
        return redirect('inventory:dashboard')
    return render(request, 'inventory/transaction_form.html', {'form': form})


@role_required(*INVENTORY_ROLES)
def barcode_lookup(request):
    barcode = request.GET.get('barcode', '').strip()
    if not barcode:
        return JsonResponse({'found': False, 'error': 'Barcode is required.'}, status=400)
    products = scope_queryset(request, InventoryItem.objects.filter(barcode=barcode, is_archived=False))
    product = products.first()
    if product:
        return JsonResponse({'found': True, 'url': request.build_absolute_uri(product.get_absolute_url())})
    return JsonResponse({'found': False, 'add_url': request.build_absolute_uri(f'/inventory/items/add/?barcode={barcode}')})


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


@role_required(*INVENTORY_ROLES)
def barcode_label(request, pk):
    products = scope_queryset(request, InventoryItem.objects.filter(is_archived=False))
    product = get_object_or_404(products, pk=pk)
    html = f"""
    <html><head><title>{product.name} Label</title><style>
    body{{font-family:Arial,sans-serif;padding:24px}}.label{{width:260px;border:1px solid #111;padding:18px;text-align:center}}
    .bars{{font-size:42px;letter-spacing:2px;margin:10px 0}}strong{{display:block;font-size:18px}}small{{color:#555}}
    </style></head><body onload="window.print()"><div class="label"><strong>{product.name}</strong><div class="bars">||||||||||</div><code>{product.barcode or 'NO-BARCODE'}</code><small>₹{product.selling_price}</small></div></body></html>
    """
    return HttpResponse(html)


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


@role_required(*POS_ROLES)
def guest_purchase(request):
    products = scope_queryset(request, _convenience_products(
        InventoryItem.objects.select_related('supplier', 'property')
        .filter(is_archived=False, is_active=True)
    ))
    products = _attach_product_images(list(products))
    recent_purchases = scope_queryset(request, (
        GuestPurchase.objects.select_related('guest', 'staff')
        .prefetch_related('items__product')
        .order_by('-created_at')
    ))[:20]
    categories = InventoryItem.Category.choices
    return render(request, 'inventory/guest_purchase.html', {
        'products': products,
        'categories': categories,
        'recent_purchases': recent_purchases,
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
        InventoryItem.objects.filter(barcode=barcode, is_archived=False, is_active=True)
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


@role_required(*POS_ROLES)
def pos_guest_search(request):
    from guests.models import Guest
    query = request.GET.get('q', '').strip()
    guests = scope_queryset(request, Guest.objects.all(), field='stays__property').distinct()
    if query:
        guests = guests.filter(
            Q(name__icontains=query)
            | Q(mobile_number__icontains=query)
            | Q(id_number__icontains=query)
            | Q(stays__bed__room__name__icontains=query)
            | Q(stays__bed__label__icontains=query)
        ).distinct()
    data = [
        {
            'id': g.pk,
            'name': g.name,
            'phone': g.mobile_number,
            'id_number': g.id_number,
        }
        for g in guests[:15]
    ]
    return JsonResponse({'guests': data})


def _create_pos_payment(property_obj, guest, total, payment_method, notes, staff):
    """Record the finance-side payment for a POS sale, with model validation."""
    finance_method = {
        GuestPurchase.PaymentMethod.CASH: Payment.Method.CASH,
        GuestPurchase.PaymentMethod.UPI: Payment.Method.UPI,
        GuestPurchase.PaymentMethod.CARD: Payment.Method.CARD,
    }.get(payment_method, Payment.Method.CASH)
    payment = Payment(
        property=property_obj,
        guest=guest,
        amount=total,
        method=finance_method,
        status=Payment.Status.COLLECTED,
        reference='Inventory sale',
        notes=notes or 'Guest convenience product purchase',
        collected_by=staff,
    )
    payment.full_clean()
    payment.save()
    return payment


def _record_sale_lines(purchase, lines, property_obj, guest, payment, staff):
    """Create purchase line items and stock movements for locked products.

    Callers must hold ``select_for_update`` locks on the products and run
    inside a transaction; quantities are re-checked here under the lock.
    """
    for product, quantity in lines:
        if product.current_stock < quantity:
            raise ValidationError(f'Only {product.current_stock} {product.unit} of {product.name} in stock.')
        GuestPurchaseItem.objects.create(
            purchase=purchase,
            product=product,
            quantity=quantity,
            unit_price=product.selling_price,
            total_price=product.selling_price * quantity,
        )
        InventoryTransaction.objects.create(
            property=property_obj,
            item=product,
            movement_type=InventoryTransaction.MovementType.SALE,
            quantity=quantity,
            reason=InventoryTransaction.Reason.SOLD_TO_GUEST,
            guest=guest,
            payment=payment,
            created_by=staff,
            notes=f'Sale bill {purchase.bill_number}',
        )


@role_required(*POS_ROLES, require_property=True)
@require_POST
def pos_api_sale(request):
    property_obj = request.active_property
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({'error': 'Invalid JSON.'}, status=400)
    cart = body.get('cart', [])
    if not cart:
        return JsonResponse({'error': 'Cart is empty.'}, status=400)
    guest_id = body.get('guest_id')
    payment_method = body.get('payment_method', 'cash')
    try:
        discount = Decimal(str(body.get('discount', 0)))
    except InvalidOperation:
        return JsonResponse({'error': 'Invalid discount.'}, status=400)
    if discount < 0:
        return JsonResponse({'error': 'Discount cannot be negative.'}, status=400)
    notes = body.get('notes', '')
    guest = None
    if guest_id:
        from guests.models import Guest
        guest = Guest.objects.filter(pk=guest_id, stays__property=property_obj).distinct().first()
        if guest is None:
            return JsonResponse({'error': 'Guest not found for this property.'}, status=400)
    quantities = {}
    for item in cart:
        try:
            qty = Decimal(str(item.get('quantity', 1)))
        except InvalidOperation:
            return JsonResponse({'error': 'Invalid quantity.'}, status=400)
        if qty <= 0:
            return JsonResponse({'error': 'Quantity must be greater than zero.'}, status=400)
        product_id = item.get('product_id')
        quantities[product_id] = quantities.get(product_id, Decimal('0')) + qty
    valid_methods = dict(GuestPurchase.PaymentMethod.choices)
    if payment_method not in valid_methods:
        payment_method = 'cash'
    try:
        with db_transaction.atomic():
            products = list(
                InventoryItem.objects.select_for_update().filter(
                    pk__in=quantities.keys(), property=property_obj, is_archived=False, is_active=True,
                )
            )
            if len(products) != len(quantities):
                found = {p.pk for p in products}
                missing = next(pk for pk in quantities if pk not in found)
                raise ValidationError(f'Product ID {missing} not found.')
            lines = [(product, quantities[product.pk]) for product in products]
            subtotal = sum((p.selling_price * q for p, q in lines), Decimal('0'))
            total = max(subtotal - discount, Decimal('0'))
            payment = None
            if payment_method != GuestPurchase.PaymentMethod.ROOM_BILL and total > 0:
                payment = _create_pos_payment(property_obj, guest, total, payment_method, notes, request.user)
            purchase = GuestPurchase.objects.create(
                property=property_obj,
                guest=guest,
                staff=request.user,
                payment=payment,
                bill_number=GuestPurchase.next_bill_number(),
                subtotal=subtotal,
                discount=discount,
                total=total,
                payment_method=payment_method,
                payment_status=(
                    GuestPurchase.PaymentStatus.PENDING
                    if payment_method == GuestPurchase.PaymentMethod.ROOM_BILL
                    else GuestPurchase.PaymentStatus.COLLECTED
                ),
            )
            _record_sale_lines(purchase, lines, property_obj, guest, payment, request.user)
    except ValidationError as exc:
        return JsonResponse({'error': exc.messages[0]}, status=400)
    log_action(request, 'inventory.guest_purchase', obj=purchase, property=property_obj)
    return JsonResponse({
        'success': True,
        'bill_number': purchase.bill_number,
        'redirect': f'/inventory/purchase/{purchase.pk}/bill/',
    })


@role_required(*POS_ROLES)
def purchase_bill(request, pk):
    purchases = scope_queryset(request, GuestPurchase.objects.select_related('guest', 'property', 'staff').prefetch_related('items__product'))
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


def _create_guest_purchase(form, property_obj, staff):
    quantities = {}
    for product, quantity in form.line_items():
        quantities[product.pk] = quantities.get(product.pk, Decimal('0')) + quantity
    discount = form.cleaned_data.get('discount') or Decimal('0')
    payment_method = form.cleaned_data['payment_method']
    guest = form.cleaned_data.get('guest')
    with db_transaction.atomic():
        products = list(
            InventoryItem.objects.select_for_update().filter(pk__in=quantities.keys(), property=property_obj)
        )
        lines = [(product, quantities[product.pk]) for product in products]
        subtotal = sum((product.selling_price * quantity for product, quantity in lines), Decimal('0'))
        total = max(subtotal - discount, Decimal('0'))
        payment = None
        if payment_method != GuestPurchase.PaymentMethod.ROOM_BILL and total > 0:
            payment = _create_pos_payment(property_obj, guest, total, payment_method, '', staff)
        purchase = GuestPurchase.objects.create(
            property=property_obj,
            guest=guest,
            staff=staff,
            payment=payment,
            bill_number=GuestPurchase.next_bill_number(),
            subtotal=subtotal,
            discount=discount,
            total=total,
            payment_method=payment_method,
            payment_status=GuestPurchase.PaymentStatus.PENDING if payment_method == GuestPurchase.PaymentMethod.ROOM_BILL else GuestPurchase.PaymentStatus.COLLECTED,
        )
        _record_sale_lines(purchase, lines, property_obj, guest, payment, staff)
    return purchase
