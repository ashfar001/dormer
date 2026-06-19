from django.contrib import admin

from .models import GuestPurchase, GuestPurchaseItem, InventoryItem, InventoryTransaction, Supplier


@admin.register(Supplier)
class SupplierAdmin(admin.ModelAdmin):
    list_display = ('name', 'property', 'phone', 'email')
    list_filter = ('property',)
    search_fields = ('name', 'phone', 'email')


@admin.register(InventoryItem)
class InventoryItemAdmin(admin.ModelAdmin):
    list_display = ('name', 'property', 'category', 'sku', 'barcode', 'current_stock', 'low_stock_threshold', 'selling_price', 'is_active', 'is_archived')
    list_filter = ('property', 'category', 'is_active', 'is_archived')
    search_fields = ('name', 'sku', 'barcode', 'supplier__name')


@admin.register(InventoryTransaction)
class InventoryTransactionAdmin(admin.ModelAdmin):
    list_display = ('item', 'property', 'movement_type', 'quantity', 'previous_stock', 'new_stock', 'supplier', 'guest', 'created_by', 'created_at')
    list_filter = ('property', 'movement_type', 'created_at')
    search_fields = ('item__name', 'supplier__name', 'guest__name', 'invoice_number', 'notes')


class GuestPurchaseItemInline(admin.TabularInline):
    model = GuestPurchaseItem
    extra = 0


@admin.register(GuestPurchase)
class GuestPurchaseAdmin(admin.ModelAdmin):
    list_display = ('bill_number', 'property', 'guest', 'total', 'payment_method', 'payment_status', 'created_at')
    list_filter = ('property', 'payment_method', 'payment_status', 'created_at')
    search_fields = ('bill_number', 'guest__name', 'guest__mobile_number')
    inlines = [GuestPurchaseItemInline]
