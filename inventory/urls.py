from django.urls import path

from . import views

app_name = 'inventory'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('items/<int:pk>/', views.item_detail, name='item_detail'),
    path('items/add/', views.add_item, name='add_item'),
    path('items/<int:pk>/edit/', views.edit_item, name='edit_item'),
    path('items/<int:pk>/barcode/generate/', views.generate_barcode, name='generate_barcode'),
    path('items/<int:pk>/barcode/label/', views.barcode_label, name='barcode_label'),
    path('items/<int:pk>/archive/', views.archive_item, name='archive_item'),
    path('items/<int:pk>/delete/', views.delete_item, name='delete_item'),
    path('suppliers/', views.supplier_list, name='supplier_list'),
    path('suppliers/add/', views.add_supplier, name='add_supplier'),
    path('suppliers/<int:pk>/edit/', views.edit_supplier, name='edit_supplier'),
    path('barcode/lookup/', views.barcode_lookup, name='barcode_lookup'),
    path('barcode/labels/', views.barcode_labels, name='barcode_labels'),
    path('barcode/generate-missing/', views.generate_missing_barcodes, name='generate_missing_barcodes'),
    path('import/', views.import_products, name='import_products'),
    path('import/sample/', views.sample_import_template, name='sample_import_template'),
    path('import/stock-update-sample/', views.sample_stock_update_template, name='sample_stock_update_template'),
    path('export/', views.export_report, name='export_report'),
    path('transactions/add/', views.add_transaction, name='add_transaction'),
    path('purchase/', views.guest_purchase, name='guest_purchase'),
    path('purchase/<int:pk>/bill/', views.purchase_bill, name='purchase_bill'),
    path('purchase/api/search/', views.pos_product_search, name='pos_product_search'),
    path('purchase/api/barcode/', views.pos_barcode_add, name='pos_barcode_add'),
    path('purchase/api/guests/', views.pos_guest_search, name='pos_guest_search'),
    path('purchase/api/sale/', views.pos_api_sale, name='pos_api_sale'),
    path('purchase/api/open-bills/', views.pos_open_bills, name='pos_open_bills'),
    path('purchase/api/open-bills/<int:guest_id>/', views.pos_open_bill_detail, name='pos_open_bill_detail'),
    path('purchase/api/open-bills/<int:guest_id>/settle/', views.pos_settle_open_bill, name='pos_settle_open_bill'),
]
