from django import forms

from .models import LoyaltyDiscountTier


class LoyaltyDiscountTierForm(forms.ModelForm):
    class Meta:
        model = LoyaltyDiscountTier
        fields = ['name', 'description', 'condition', 'min_stays', 'min_spend', 'discount_percent', 'priority', 'active']
        widgets = {
            'description': forms.TextInput(attrs={'placeholder': 'Shown to staff, e.g. "Frequent guests"'}),
        }

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('min_stays') is None and cleaned.get('min_spend') is None:
            raise forms.ValidationError('Set at least a minimum stay count or a minimum spend — a tier needs at least one threshold to ever be earned.')
        return cleaned


class VoidRedemptionForm(forms.Form):
    reason = forms.CharField(widget=forms.Textarea(attrs={'rows': 3, 'placeholder': 'Why is this redemption being voided?'}))
