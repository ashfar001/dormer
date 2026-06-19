from django import forms
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.db.models import Q
from PIL import Image
from io import BytesIO

from guests.models import Guest

from .models import GuestPurchase, InventoryItem, InventoryTransaction, Supplier


REUSABLE_ASSET_KEYWORDS = [
    'bedsheet', 'bed sheet', 'blanket', 'pillow', 'mattress', 'towel',
    'furniture', 'locker', 'linen', 'curtain', 'chair', 'table', 'bed frame',
    'room equipment',
]


def convenience_product_queryset(queryset):
    query = None
    for keyword in REUSABLE_ASSET_KEYWORDS:
        condition = Q(name__icontains=keyword)
        query = condition if query is None else query | condition
    return queryset.exclude(query) if query is not None else queryset


class InventoryItemForm(forms.ModelForm):
    class Meta:
        model = InventoryItem
        fields = [
            'image', 'name', 'category', 'sku', 'barcode', 'current_stock',
            'low_stock_threshold', 'unit', 'purchase_price', 'selling_price',
            'supplier', 'expiry_date', 'notes', 'is_active', 'is_archived',
        ]
        widgets = {
            'expiry_date': forms.DateInput(attrs={'type': 'date'}),
            'notes': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, property=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.property = property or getattr(self.instance, 'property', None)
        for field_name in ['sku', 'barcode', 'supplier', 'expiry_date', 'notes']:
            self.fields[field_name].required = False
        if property:
            self.fields['supplier'].queryset = property.suppliers.all()

    def clean_sku(self):
        sku = self.cleaned_data.get('sku', '').strip()
        if sku and self.property:
            duplicate = InventoryItem.objects.filter(property=self.property, sku=sku)
            if self.instance.pk:
                duplicate = duplicate.exclude(pk=self.instance.pk)
            if duplicate.exists():
                raise ValidationError('SKU already exists for this property.')
        return sku

    def clean_barcode(self):
        barcode = self.cleaned_data.get('barcode', '').strip()
        if barcode and self.property:
            duplicate = InventoryItem.objects.filter(property=self.property, barcode=barcode)
            if self.instance.pk:
                duplicate = duplicate.exclude(pk=self.instance.pk)
            if duplicate.exists():
                raise ValidationError('Barcode already exists for this property.')
        return barcode

    def clean_image(self):
        image = self.cleaned_data.get('image')
        if not image:
            if self.instance and self.instance.pk and self.instance.image:
                return image
            raise ValidationError('Product photo is required.')
        if image.size > 5 * 1024 * 1024:
            raise ValidationError('Product photo must be under 5 MB.')
        if hasattr(image, 'content_type') and image.content_type not in ['image/jpeg', 'image/png', 'image/webp']:
            raise ValidationError('Upload a JPG, PNG, or WEBP product photo.')
        return self._compress_image(image)

    def _compress_image(self, image):
        img = Image.open(image)
        img = img.convert('RGB')
        img.thumbnail((900, 900))
        buffer = BytesIO()
        img.save(buffer, format='JPEG', quality=78, optimize=True)
        buffer.seek(0)
        name = f'{getattr(image, "name", "product").rsplit(".", 1)[0]}.jpg'
        return InMemoryUploadedFile(buffer, 'ImageField', name, 'image/jpeg', buffer.getbuffer().nbytes, None)

    def save(self, commit=True):
        item = super().save(commit=False)
        item.unit_price = item.selling_price
        if commit:
            item.save()
            self.save_m2m()
        return item


class InventoryTransactionForm(forms.ModelForm):
    class Meta:
        model = InventoryTransaction
        fields = ['item', 'movement_type', 'quantity', 'purchase_price', 'supplier', 'invoice_number', 'reason', 'notes', 'movement_date']
        widgets = {
            'movement_date': forms.DateTimeInput(attrs={'type': 'datetime-local'}),
            'notes': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, property=None, **kwargs):
        super().__init__(*args, **kwargs)
        for field_name in ['purchase_price', 'supplier', 'invoice_number', 'reason', 'notes']:
            self.fields[field_name].required = False
        if property:
            self.fields['item'].queryset = InventoryItem.objects.filter(property=property, is_active=True)
            self.fields['supplier'].queryset = property.suppliers.all()
            self.fields['item'].queryset = convenience_product_queryset(self.fields['item'].queryset)


class SupplierForm(forms.ModelForm):
    class Meta:
        model = Supplier
        fields = ['name', 'phone', 'email', 'address', 'notes']
        widgets = {
            'address': forms.Textarea(attrs={'rows': 2}),
            'notes': forms.Textarea(attrs={'rows': 2}),
        }


class ExcelImportForm(forms.Form):
    class Mode:
        PRODUCT_IMPORT = 'product_import'
        STOCK_UPDATE = 'stock_update'

    MODE_CHOICES = [
        (Mode.PRODUCT_IMPORT, 'Product import / update'),
        (Mode.STOCK_UPDATE, 'Stock update only'),
    ]

    mode = forms.ChoiceField(choices=MODE_CHOICES, initial=Mode.PRODUCT_IMPORT)
    file = forms.FileField(help_text='Upload .xlsx or .csv with Dormer product columns.')

    def clean_file(self):
        file = self.cleaned_data['file']
        if not file.name.lower().endswith(('.xlsx', '.csv')):
            raise ValidationError('Upload an .xlsx or .csv file.')
        if file.size > 3 * 1024 * 1024:
            raise ValidationError('Import file must be under 3 MB.')
        return file


class GuestPurchaseForm(forms.Form):
    guest = forms.ModelChoiceField(queryset=Guest.objects.none(), required=False)
    payment_method = forms.ChoiceField(choices=GuestPurchase.PaymentMethod.choices)
    discount = forms.DecimalField(max_digits=10, decimal_places=2, min_value=0, initial=0, required=False)
    product_1 = forms.ModelChoiceField(queryset=InventoryItem.objects.none(), required=True, label='Product 1')
    quantity_1 = forms.DecimalField(max_digits=10, decimal_places=2, min_value=1, initial=1, label='Quantity 1')
    product_2 = forms.ModelChoiceField(queryset=InventoryItem.objects.none(), required=False, label='Product 2')
    quantity_2 = forms.DecimalField(max_digits=10, decimal_places=2, min_value=1, required=False, label='Quantity 2')
    product_3 = forms.ModelChoiceField(queryset=InventoryItem.objects.none(), required=False, label='Product 3')
    quantity_3 = forms.DecimalField(max_digits=10, decimal_places=2, min_value=1, required=False, label='Quantity 3')
    product_4 = forms.ModelChoiceField(queryset=InventoryItem.objects.none(), required=False, label='Product 4')
    quantity_4 = forms.DecimalField(max_digits=10, decimal_places=2, min_value=1, required=False, label='Quantity 4')
    product_5 = forms.ModelChoiceField(queryset=InventoryItem.objects.none(), required=False, label='Product 5')
    quantity_5 = forms.DecimalField(max_digits=10, decimal_places=2, min_value=1, required=False, label='Quantity 5')

    def __init__(self, *args, property=None, **kwargs):
        super().__init__(*args, **kwargs)
        products = InventoryItem.objects.filter(is_active=True, is_archived=False, current_stock__gt=0)
        guests = Guest.objects.all()
        if property:
            products = products.filter(property=property)
            guests = guests.filter(stays__property=property).distinct()
        products = convenience_product_queryset(products)
        for index in range(1, 6):
            self.fields[f'product_{index}'].queryset = products
        self.fields['guest'].queryset = guests

    def clean(self):
        cleaned = super().clean()
        selected = []
        for index in range(1, 6):
            product = cleaned.get(f'product_{index}')
            quantity = cleaned.get(f'quantity_{index}')
            if product and quantity:
                if product.current_stock < quantity:
                    self.add_error(f'quantity_{index}', f'Only {product.current_stock} {product.unit} available.')
                selected.append(product.pk)
            elif product and not quantity:
                self.add_error(f'quantity_{index}', 'Enter quantity.')
            elif quantity and not product:
                self.add_error(f'product_{index}', 'Select product.')
        if len(selected) != len(set(selected)):
            raise ValidationError('Each product can be selected only once per bill.')
        return cleaned

    def line_items(self):
        for index in range(1, 6):
            product = self.cleaned_data.get(f'product_{index}')
            quantity = self.cleaned_data.get(f'quantity_{index}')
            if product and quantity:
                yield product, quantity
