from django import forms

from guests.models import Guest, GuestStay

from .models import DailyClosing, Expense, Payment


class PaymentForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = ['guest', 'stay', 'amount', 'method', 'reference', 'notes']

    def __init__(self, *args, property=None, **kwargs):
        super().__init__(*args, **kwargs)
        if property:
            self.fields['guest'].queryset = Guest.objects.filter(stays__property=property).distinct()
            # A stay that was turned away can't be paid for.
            self.fields['stay'].queryset = GuestStay.objects.filter(
                property=property).exclude(status=GuestStay.Status.REJECTED).select_related('guest')
            self.fields['guest'].help_text = 'Leave the stay empty and it goes to the guest\'s current one.'
            # Payment.clean() checks stay.property_id against self.property_id;
            # the instance needs it set before is_valid() runs full_clean().
            if not self.instance.pk:
                self.instance.property = property


class ExpenseForm(forms.ModelForm):
    class Meta:
        model = Expense
        fields = ['category', 'amount', 'paid_to', 'method', 'notes']
        widgets = {
            'amount': forms.NumberInput(attrs={'step': '0.01', 'min': '0', 'placeholder': '0.00', 'inputmode': 'decimal'}),
            'paid_to': forms.TextInput(attrs={'placeholder': 'Vendor or person paid'}),
            'notes': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Optional details about this expense'}),
        }


class DailyClosingForm(forms.ModelForm):
    """Cash/UPI/card/expense totals are computed from the ledger in the
    view, not entered here — the only hand-keyed figure is the till count."""

    class Meta:
        model = DailyClosing
        fields = ['business_date', 'counted_cash_total', 'notes']
        widgets = {'business_date': forms.DateInput(attrs={'type': 'date'})}
        labels = {'counted_cash_total': 'Cash counted in till'}


class VoidPaymentForm(forms.Form):
    reason = forms.CharField(max_length=220, widget=forms.Textarea(attrs={'rows': 2}))
