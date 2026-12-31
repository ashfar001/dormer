from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from finance.models import Payment
from properties.models import Bed

from .countries import COUNTRIES, PURPOSE_OF_VISIT_C_FORM_CHOICES, VISA_TYPE_SUGGESTIONS
from .models import Guest, GuestCheckinSession, GuestDocument, GuestStay, GuestStayNote, GuestTravelDetail


MAX_UPLOAD_SIZE_MB = 15


def _validate_upload_size(file):
    if file.size > MAX_UPLOAD_SIZE_MB * 1024 * 1024:
        size_mb = file.size / (1024 * 1024)
        raise ValidationError(
            f'This file is {size_mb:.1f}MB — maximum allowed is {MAX_UPLOAD_SIZE_MB}MB.'
        )
    return file


class MobileForm(forms.Form):
    mobile_number = forms.CharField(
        max_length=20,
        widget=forms.TextInput(attrs={
            'inputmode': 'tel',
            'autocomplete': 'tel',
            'placeholder': '98765 43210',
        }),
    )

    def clean_mobile_number(self):
        value = self.cleaned_data['mobile_number'].strip()
        digits = ''.join(char for char in value if char.isdigit())
        if len(digits) < 10:
            raise ValidationError('Enter a valid mobile number.')
        if value.startswith('+'):
            return '+' + digits
        if len(digits) == 10:
            return '+91' + digits
        return '+' + digits


class OTPForm(forms.Form):
    otp_code = forms.CharField(
        max_length=6,
        min_length=4,
        widget=forms.TextInput(attrs={
            'inputmode': 'numeric',
            'autocomplete': 'one-time-code',
            'placeholder': 'Enter 6-digit code',
        }),
    )


class GuestDetailsForm(forms.ModelForm):
    check_in_date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}))
    checkout_date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}))
    guest_count = forms.IntegerField(min_value=1, initial=1)
    purpose_of_visit = forms.ChoiceField(choices=[
        ('Business', 'Business'),
        ('Tourism', 'Tourism'),
        ('Education', 'Education'),
        ('Medical', 'Medical'),
        ('Family Visit', 'Family Visit'),
        ('Other', 'Other'),
    ])
    room_preference = forms.CharField(
        max_length=120,
        required=False,
        widget=forms.TextInput(attrs={'placeholder': 'Optional room or bed preference'}),
    )
    # The National / International switch at the top of the form. It only
    # steers `nationality` (see clean) — Guest.is_foreign_national is still
    # derived from the nationality, so there is one source of truth.
    guest_type = forms.ChoiceField(
        choices=[('national', 'National'), ('international', 'International')],
        required=False,
    )
    nationality = forms.ChoiceField(choices=COUNTRIES, required=False)
    id_type = forms.ChoiceField(choices=[
        ('Aadhaar Card', 'Aadhaar Card'),
        ('Driving License', 'Driving License'),
        ('Passport', 'Passport'),
        ('Voter ID', 'Voter ID'),
        ('PAN Card', 'PAN Card'),
        ('Other Government ID', 'Other Government ID'),
    ])

    class Meta:
        model = Guest
        fields = [
            'name',
            'mobile_number',
            'email',
            'address',
            'nationality',
            'gender',
            'id_type',
            'id_number',
        ]
        widgets = {
            'name': forms.TextInput(attrs={'autocomplete': 'name', 'placeholder': 'Full name as on ID'}),
            'mobile_number': forms.TextInput(attrs={'inputmode': 'tel', 'autocomplete': 'tel'}),
            'email': forms.EmailInput(attrs={'autocomplete': 'email', 'placeholder': 'name@example.com'}),
            'address': forms.Textarea(attrs={'rows': 3, 'placeholder': 'House name, street, city, state, PIN'}),
            'id_number': forms.TextInput(attrs={'placeholder': 'ID number exactly as shown'}),
        }

    def __init__(self, *args, require_id_number=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not require_id_number:
            self.fields['id_number'].required = False
        # Required-ness of the mobile number depends on guest type — see clean().
        self.fields['mobile_number'].required = False
        saved_nationality = self.initial.get('nationality') or 'India'
        self.initial.setdefault(
            'guest_type', 'national' if saved_nationality in ('India', 'Indian') else 'international',
        )

    def clean(self):
        cleaned = super().clean()
        guest_type = cleaned.get('guest_type')
        if guest_type == 'national':
            cleaned['nationality'] = 'India'
        elif guest_type == 'international' and cleaned.get('nationality') in ('', None, 'India'):
            self.add_error('nationality', "Select the international guest's country.")
        elif not cleaned.get('nationality') and 'nationality' not in self.errors:
            self.add_error('nationality', 'This field is required.')
        # Indian guests must give a mobile number; international guests may
        # give either a mobile number or an email address.
        nationality = cleaned.get('nationality')
        has_mobile = bool(cleaned.get('mobile_number')) or 'mobile_number' in self.errors
        has_email = bool(cleaned.get('email')) or 'email' in self.errors
        if nationality and nationality != 'India':
            if not has_mobile and not has_email:
                self.add_error('email', 'Enter a mobile number or an email address.')
        elif not has_mobile:
            self.add_error('mobile_number', 'This field is required.')
        check_in = cleaned.get('check_in_date')
        checkout = cleaned.get('checkout_date')
        if check_in and checkout and checkout <= check_in:
            raise ValidationError('Checkout date must be after check-in date.')
        return cleaned


class GuestDocumentForm(forms.ModelForm):
    class Meta:
        model = GuestDocument
        fields = ['file']
        widgets = {
            'file': forms.FileInput(attrs={
                'accept': '.jpg,.jpeg,.png,.webp,.pdf,image/*,application/pdf',
            }),
        }

    def __init__(self, *args, require_file=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not require_file:
            self.fields['file'].required = False

    def clean_file(self):
        file = self.cleaned_data.get('file')
        return _validate_upload_size(file) if file else file


class TravelPassportForm(forms.ModelForm):
    date_of_birth = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}))

    class Meta:
        model = GuestTravelDetail
        fields = ['passport_number', 'passport_place_of_issue', 'passport_issue_date', 'passport_expiry_date']
        widgets = {
            'passport_number': forms.TextInput(attrs={'style': 'text-transform:uppercase', 'placeholder': 'Passport number'}),
            'passport_place_of_issue': forms.TextInput(attrs={'placeholder': 'Issuing country/city'}),
            'passport_issue_date': forms.DateInput(attrs={'type': 'date'}),
            'passport_expiry_date': forms.DateInput(attrs={'type': 'date'}),
        }

    def __init__(self, *args, stay=None, **kwargs):
        self.stay = stay
        super().__init__(*args, **kwargs)
        for name in ('passport_number', 'passport_place_of_issue', 'passport_issue_date', 'passport_expiry_date'):
            self.fields[name].required = True

    def clean_date_of_birth(self):
        dob = self.cleaned_data['date_of_birth']
        if dob > timezone.localdate():
            raise ValidationError('Date of birth cannot be in the future.')
        return dob

    def clean_passport_number(self):
        value = self.cleaned_data['passport_number'].strip().upper().replace(' ', '')
        import re
        if not re.match(r'^[A-Z0-9]{6,12}$', value):
            raise ValidationError('Enter a valid passport number.')
        return value

    def clean(self):
        cleaned = super().clean()
        issue = cleaned.get('passport_issue_date')
        expiry = cleaned.get('passport_expiry_date')
        if issue and expiry and issue > expiry:
            self.add_error('passport_expiry_date', 'Expiry date must be after the issue date.')
        elif expiry:
            if expiry <= timezone.localdate():
                self.add_error('passport_expiry_date', 'This passport has already expired.')
            elif self.stay and expiry <= self.stay.checkout_date:
                self.add_error('passport_expiry_date', 'Passport must remain valid beyond the checkout date.')
        return cleaned


class TravelVisaForm(forms.ModelForm):
    class Meta:
        model = GuestTravelDetail
        fields = ['visa_number', 'visa_issue_date', 'visa_expiry_date', 'visa_type', 'visa_place_of_issue']
        widgets = {
            'visa_number': forms.TextInput(attrs={'placeholder': 'Visa number'}),
            'visa_issue_date': forms.DateInput(attrs={'type': 'date'}),
            'visa_expiry_date': forms.DateInput(attrs={'type': 'date'}),
            'visa_type': forms.TextInput(attrs={'list': 'visa-type-options', 'placeholder': 'e.g. Tourist'}),
            'visa_place_of_issue': forms.TextInput(attrs={'placeholder': 'Place of issue'}),
        }

    visa_type_suggestions = VISA_TYPE_SUGGESTIONS

    def __init__(self, *args, stay=None, **kwargs):
        self.stay = stay
        super().__init__(*args, **kwargs)
        for name in self.fields:
            self.fields[name].required = True

    def clean(self):
        cleaned = super().clean()
        issue = cleaned.get('visa_issue_date')
        expiry = cleaned.get('visa_expiry_date')
        if issue and expiry and issue > expiry:
            self.add_error('visa_expiry_date', 'Expiry date must be after the issue date.')
        elif expiry and self.stay and expiry < self.stay.checkout_date:
            self.add_error('visa_expiry_date', 'Visa must remain valid through the checkout date.')
        return cleaned


class TravelAddressForm(forms.ModelForm):
    purpose_of_visit_c_form = forms.ChoiceField(choices=PURPOSE_OF_VISIT_C_FORM_CHOICES, label='Purpose of visit')
    employed_in_india = forms.BooleanField(required=False, label='Are you employed in India?')

    class Meta:
        model = GuestTravelDetail
        fields = ['india_reference_address', 'arrived_from', 'date_of_arrival_in_india', 'employed_in_india', 'purpose_of_visit_c_form', 'next_destination']
        widgets = {
            'india_reference_address': forms.Textarea(attrs={'rows': 2, 'placeholder': 'Optional — leave blank to use the property address'}),
            'arrived_from': forms.TextInput(attrs={'placeholder': 'City/country arrived from'}),
            'date_of_arrival_in_india': forms.DateInput(attrs={'type': 'date'}),
            'next_destination': forms.TextInput(attrs={'placeholder': 'Optional'}),
        }

    def __init__(self, *args, stay=None, **kwargs):
        self.stay = stay
        super().__init__(*args, **kwargs)
        self.fields['arrived_from'].required = True
        self.fields['date_of_arrival_in_india'].required = True
        self.fields['india_reference_address'].required = False
        self.fields['next_destination'].required = False

    def clean(self):
        cleaned = super().clean()
        arrival = cleaned.get('date_of_arrival_in_india')
        if arrival and self.stay and arrival > self.stay.check_in_date:
            self.add_error('date_of_arrival_in_india', 'Arrival in India cannot be after arrival at the hotel.')
        return cleaned


class PassportVisaDocumentForm(forms.Form):
    passport_file = forms.FileField(
        required=False,
        widget=forms.FileInput(attrs={'accept': '.jpg,.jpeg,.png,.webp,.pdf,image/*,application/pdf'}),
    )
    visa_file = forms.FileField(
        required=False,
        widget=forms.FileInput(attrs={'accept': '.jpg,.jpeg,.png,.webp,.pdf,image/*,application/pdf'}),
    )

    def clean_passport_file(self):
        file = self.cleaned_data.get('passport_file')
        return _validate_upload_size(file) if file else file

    def clean_visa_file(self):
        file = self.cleaned_data.get('visa_file')
        return _validate_upload_size(file) if file else file


class ApprovalForm(forms.Form):
    booking_source = forms.ChoiceField(choices=GuestCheckinSession.BookingSource.choices)
    booking_source_other = forms.CharField(max_length=120, required=False, label='Booking source name')
    room_price = forms.DecimalField(label='Price per night', max_digits=10, decimal_places=2, min_value=0, required=False)
    bed = forms.ModelChoiceField(queryset=Bed.objects.none(), label='Primary bed')
    extra_beds = forms.ModelMultipleChoiceField(
        queryset=Bed.objects.none(), required=False, label='Additional beds for this party',
        widget=forms.CheckboxSelectMultiple,
    )
    payment_status = forms.ChoiceField(
        label='Payment now', initial=GuestStay.PaymentStatus.UNPAID,
        choices=[('unpaid', 'Pays later'), ('paid', 'Paid in full'), ('partial', 'Part paid')])
    amount_paid = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=0, required=False, label='Amount collected',
        help_text='Leave empty when marking Paid to record the full room charge.',
    )
    payment_method = forms.ChoiceField(choices=Payment.Method.choices, initial=Payment.Method.CASH, required=False)
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 2}))

    def __init__(self, *args, property=None, guest=None, guest_count=1, **kwargs):
        super().__init__(*args, **kwargs)
        self.guest_count = guest_count or 1
        from .services import release_expired_bed_locks
        release_expired_bed_locks(property)
        queryset = Bed.objects.filter(room__property=property, status=Bed.Status.AVAILABLE)
        if guest:
            queryset = queryset.filter(room__dorm_gender__in=[guest.gender, 'mixed'])
        queryset = queryset.select_related('room')
        label_from_instance = lambda bed: f'{bed.room.name} / {bed.label}'
        self.fields['bed'].queryset = queryset
        self.fields['bed'].label_from_instance = label_from_instance
        self.fields['extra_beds'].queryset = queryset
        self.fields['extra_beds'].label_from_instance = label_from_instance
        if self.guest_count > 1:
            self.fields['extra_beds'].help_text = (
                f'This party is {self.guest_count} guests — select {self.guest_count - 1} more '
                'bed(s) here besides the primary bed above.'
            )

    def clean(self):
        cleaned = super().clean()
        source = cleaned.get('booking_source')
        price = cleaned.get('room_price')
        if source == GuestCheckinSession.BookingSource.WALK_IN and price is None:
            self.add_error('room_price', 'Room price is required for walk-in guests.')
        if cleaned.get('payment_status') == GuestStay.PaymentStatus.PARTIAL and not cleaned.get('amount_paid'):
            self.add_error('amount_paid', 'Enter how much the guest paid.')

        bed = cleaned.get('bed')
        extra_beds = cleaned.get('extra_beds')
        if bed is not None and extra_beds is not None:
            if bed in extra_beds:
                self.add_error('extra_beds', 'The primary bed can\'t also be selected as an additional bed.')
            else:
                total_selected = 1 + extra_beds.count()
                if total_selected != self.guest_count:
                    self.add_error(
                        'extra_beds',
                        f'This stay is for {self.guest_count} guest{"s" if self.guest_count != 1 else ""} — '
                        f'{self.guest_count} bed{"s" if self.guest_count != 1 else ""} total must be selected '
                        f'(currently {total_selected}).'
                    )
        return cleaned


class RejectForm(forms.Form):
    notes = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}))


class CheckoutForm(forms.Form):
    bed_status = forms.ChoiceField(
        choices=[
            (Bed.Status.CLEANING, 'Cleaning'),
            (Bed.Status.AVAILABLE, 'Available'),
            (Bed.Status.MAINTENANCE, 'Maintenance'),
        ],
        initial=Bed.Status.CLEANING,
    )
    room_price = forms.DecimalField(max_digits=10, decimal_places=2, required=False)
    payment_method = forms.ChoiceField(
        choices=[
            ('cash', 'Cash'),
            ('upi', 'UPI'),
            ('card', 'Card'),
            ('online', 'Online'),
        ],
        required=False,
    )
    amount_paid = forms.DecimalField(max_digits=10, decimal_places=2, required=False, initial=0)
    reference = forms.CharField(max_length=120, required=False)
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 3}))


class RoomChangeForm(forms.Form):
    to_bed = forms.ModelChoiceField(queryset=Bed.objects.none(), label='Primary bed')
    to_extra_beds = forms.ModelMultipleChoiceField(
        queryset=Bed.objects.none(), required=False, label='Additional beds for this party',
        widget=forms.CheckboxSelectMultiple,
    )
    reason = forms.CharField(max_length=220)

    def __init__(self, *args, property=None, guest=None, required_bed_count=1, **kwargs):
        super().__init__(*args, **kwargs)
        self.required_bed_count = required_bed_count or 1
        queryset = Bed.objects.filter(room__property=property, status=Bed.Status.AVAILABLE)
        if guest:
            queryset = queryset.filter(room__dorm_gender__in=[guest.gender, 'mixed'])
        queryset = queryset.select_related('room')
        label_from_instance = lambda bed: f'{bed.room.name} / {bed.label}'
        self.fields['to_bed'].queryset = queryset
        self.fields['to_bed'].label_from_instance = label_from_instance
        self.fields['to_extra_beds'].queryset = queryset
        self.fields['to_extra_beds'].label_from_instance = label_from_instance

    def clean(self):
        cleaned = super().clean()
        to_bed = cleaned.get('to_bed')
        to_extra_beds = cleaned.get('to_extra_beds')
        if to_bed is not None and to_extra_beds is not None:
            if to_bed in to_extra_beds:
                self.add_error('to_extra_beds', 'The primary bed can\'t also be selected as an additional bed.')
            else:
                total_selected = 1 + to_extra_beds.count()
                if total_selected != self.required_bed_count:
                    self.add_error(
                        'to_extra_beds',
                        f'This stay has {self.required_bed_count} bed{"s" if self.required_bed_count != 1 else ""} — '
                        f'select {self.required_bed_count} new bed{"s" if self.required_bed_count != 1 else ""} in '
                        f'total (currently {total_selected}).'
                    )
        return cleaned


class StayPaymentForm(forms.Form):
    amount = forms.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal('0.01'))
    method = forms.ChoiceField(choices=Payment.Method.choices)
    reference = forms.CharField(max_length=120, required=False)


class ExtendStayForm(forms.Form):
    new_checkout_date = forms.DateField()


class StayNoteForm(forms.ModelForm):
    class Meta:
        model = GuestStayNote
        fields = ['note_type', 'body']
        widgets = {'body': forms.Textarea(attrs={'rows': 3})}


class GuestFilesReauthForm(forms.Form):
    password = forms.CharField(
        label='Confirm your password',
        widget=forms.PasswordInput(attrs={'autocomplete': 'current-password', 'autofocus': True}),
    )
