from django import forms

from guests.models import Guest
from properties.models import Room

from .models import Booking


class BookingForm(forms.ModelForm):
    class Meta:
        model = Booking
        fields = ['guest', 'room', 'booking_type', 'check_in_date', 'checkout_date', 'guest_count', 'price', 'notes']
        widgets = {
            'check_in_date': forms.DateInput(attrs={'type': 'date'}),
            'checkout_date': forms.DateInput(attrs={'type': 'date'}),
        }

    def __init__(self, *args, property=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['guest'].required = False
        self.fields['room'].required = False
        if property:
            self.fields['room'].queryset = Room.objects.filter(property=property, is_active=True)
            if not self.instance.pk:
                self.instance.property = property

    def clean(self):
        cleaned_data = super().clean()
        check_in = cleaned_data.get('check_in_date')
        checkout = cleaned_data.get('checkout_date')
        if check_in and checkout and checkout <= check_in:
            raise forms.ValidationError('Checkout date must be after the check-in date.')
        return cleaned_data
