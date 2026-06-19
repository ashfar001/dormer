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
            self.fields['stay'].queryset = GuestStay.objects.filter(property=property)


class ExpenseForm(forms.ModelForm):
    class Meta:
        model = Expense
        fields = ['category', 'amount', 'paid_to', 'method', 'notes']


class DailyClosingForm(forms.ModelForm):
    class Meta:
        model = DailyClosing
        fields = ['business_date', 'cash_total', 'upi_total', 'card_total', 'expense_total', 'notes']
        widgets = {'business_date': forms.DateInput(attrs={'type': 'date'})}
