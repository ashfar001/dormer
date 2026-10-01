from django import forms

from guests.countries import COUNTRIES
from guests.models import Guest
from properties.models import Room

from .models import Booking


class BookingForm(forms.ModelForm):
    # Lets staff register a brand-new guest right on the booking instead of
    # leaving the form to create them elsewhere first. Only the essentials are
    # asked for here; ID and address are captured at check-in as usual.
    GUEST_MODE_EXISTING = 'existing'
    GUEST_MODE_NEW = 'new'
    guest_mode = forms.ChoiceField(
        choices=[(GUEST_MODE_EXISTING, 'Existing guest'), (GUEST_MODE_NEW, 'New guest')],
        initial=GUEST_MODE_EXISTING,
        widget=forms.RadioSelect,
        required=False,
    )
    new_guest_name = forms.CharField(label='Full name', max_length=140, required=False)
    new_guest_mobile = forms.CharField(label='Mobile number', max_length=20, required=False)
    new_guest_gender = forms.ChoiceField(label='Gender', choices=Guest.Gender.choices, initial=Guest.Gender.MALE, required=False)
    new_guest_nationality = forms.ChoiceField(label='Nationality', choices=COUNTRIES, initial='India', required=False)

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
        if self.is_new_guest:
            name = (cleaned_data.get('new_guest_name') or '').strip()
            mobile = (cleaned_data.get('new_guest_mobile') or '').strip()
            if not name:
                self.add_error('new_guest_name', 'Enter the guest\'s name.')
            if not mobile:
                self.add_error('new_guest_mobile', 'Enter the guest\'s mobile number.')
            elif Guest.objects.filter(mobile_number=mobile).exists():
                existing = Guest.objects.filter(mobile_number=mobile).first()
                self.add_error(
                    'new_guest_mobile',
                    f'{existing.name} ({existing.ticket_code}) is already registered with this number. '
                    'Choose them under "Existing guest" instead.',
                )
            cleaned_data['guest'] = None
        return cleaned_data

    @property
    def is_new_guest(self):
        mode = self.data.get(self.add_prefix('guest_mode')) if self.is_bound else self.initial.get('guest_mode')
        return mode == self.GUEST_MODE_NEW

    def create_new_guest(self):
        """Register the guest typed into the booking form (call after is_valid)."""
        nationality = self.cleaned_data.get('new_guest_nationality') or 'India'
        return Guest.objects.create(
            name=self.cleaned_data['new_guest_name'].strip(),
            mobile_number=self.cleaned_data['new_guest_mobile'].strip(),
            gender=self.cleaned_data.get('new_guest_gender') or Guest.Gender.MALE,
            nationality=nationality,
            is_foreign_national=nationality != 'India',
        )
