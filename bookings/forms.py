from django import forms

from guests.countries import COUNTRIES
from guests.models import Guest
from guests.phones import same_number
from properties.models import Bed, Room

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
        widget=forms.HiddenInput,
        required=False,
    )
    new_guest_name = forms.CharField(label='Full name', max_length=140, required=False)
    new_guest_mobile = forms.CharField(label='Mobile number', max_length=20, required=False)
    new_guest_gender = forms.ChoiceField(label='Gender', choices=Guest.Gender.choices, initial=Guest.Gender.MALE, required=False)
    new_guest_nationality = forms.ChoiceField(label='Nationality', choices=COUNTRIES, initial='India', required=False)

    # Filled in by the room map; services.assign_beds does the real checking.
    beds = forms.ModelMultipleChoiceField(
        queryset=Bed.objects.none(), required=False, widget=forms.CheckboxSelectMultiple,
        error_messages={'invalid_choice': 'One of the selected beds is not available any more.'},
    )

    class Meta:
        model = Booking
        fields = ['guest', 'room', 'booking_type', 'check_in_date', 'checkout_date', 'guest_count', 'price', 'notes']
        widgets = {
            'guest': forms.HiddenInput,  # picked from the suggestions under the name
            'notes': forms.Textarea(attrs={'rows': 2}),
            'check_in_date': forms.DateInput(attrs={'type': 'date'}),
            'checkout_date': forms.DateInput(attrs={'type': 'date'}),
        }

    def __init__(self, *args, property=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.known_guest = None  # typed as new, but already registered
        self.fields['guest'].required = False
        self.fields['price'].label = 'Price per night'
        self.fields['room'].required = False
        if property:
            self.fields['beds'].queryset = Bed.objects.filter(
                room__property=property, room__is_active=True).select_related('room')
            self.fields['room'].queryset = Room.objects.filter(property=property, is_active=True)
            if not self.instance.pk:
                self.instance.property = property

    def clean(self):
        cleaned_data = super().clean()
        check_in = cleaned_data.get('check_in_date')
        checkout = cleaned_data.get('checkout_date')
        if check_in and checkout and checkout <= check_in:
            raise forms.ValidationError('Checkout date must be after the check-in date.')
        beds, count = cleaned_data.get('beds'), cleaned_data.get('guest_count')
        if count == 0:
            self.add_error('guest_count', 'Enter at least 1 guest.')
        elif beds and count and len(beds) != count:
            self.add_error('beds', f'Select {count} bed(s), one per guest, or none. You selected {len(beds)}.')
        if self.is_new_guest:
            name = (cleaned_data.get('new_guest_name') or '').strip()
            mobile = (cleaned_data.get('new_guest_mobile') or '').strip()
            known = list(Guest.objects.filter(same_number(mobile))[:20]) if mobile else []
            if not name:
                self.add_error('new_guest_name', 'Enter the guest\'s name.')
            if not mobile:
                self.add_error('new_guest_mobile', 'Enter the guest\'s mobile number.')
            elif known:
                self.known_guest = next((guest for guest in known if guest.name.casefold() == name.casefold()), None)
                if name and not self.known_guest:
                    self.add_error(
                        'new_guest_mobile',
                        f'{known[0].name} ({known[0].ticket_code}) is already registered with this number. '
                        'Choose them from the list, or enter another number.',
                    )
            cleaned_data['guest'] = self.known_guest
        return cleaned_data

    @property
    def is_new_guest(self):
        if self.known_guest:
            return False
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
