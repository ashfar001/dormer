import re

from django import forms


class OtpVerifyForm(forms.Form):
    otp = forms.CharField(
        max_length=6,
        min_length=6,
        widget=forms.TextInput(attrs={
            'inputmode': 'numeric',
            'pattern': '[0-9]{6}',
            'autocomplete': 'one-time-code',
            'placeholder': '••••••',
        }),
    )

    def clean_otp(self):
        value = self.cleaned_data['otp'].strip()
        if not re.fullmatch(r'\d{6}', value):
            raise forms.ValidationError('Enter exactly 6 digits.')
        return value
