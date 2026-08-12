from django import forms
from django.core.exceptions import ValidationError

from properties.models import Bed

from .models import Guest, GuestDocument, GuestStay, GuestStayNote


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
            'address',
            'nationality',
            'gender',
            'id_type',
            'id_number',
        ]
        widgets = {
            'name': forms.TextInput(attrs={'autocomplete': 'name', 'placeholder': 'Full name as on ID'}),
            'mobile_number': forms.TextInput(attrs={'inputmode': 'tel', 'autocomplete': 'tel'}),
            'address': forms.Textarea(attrs={'rows': 3, 'placeholder': 'House name, street, city, state, PIN'}),
            'nationality': forms.TextInput(attrs={'placeholder': 'Indian'}),
            'id_number': forms.TextInput(attrs={'placeholder': 'ID number exactly as shown'}),
        }

    def clean(self):
        cleaned = super().clean()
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

    def clean_file(self):
        file = self.cleaned_data['file']
        if file.size > 10 * 1024 * 1024:
            raise ValidationError('Maximum upload size is 10MB.')
        return file


class ApprovalForm(forms.Form):
    bed = forms.ModelChoiceField(queryset=Bed.objects.none())
    payment_status = forms.ChoiceField(choices=GuestStay.PaymentStatus.choices, initial=GuestStay.PaymentStatus.UNPAID)
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 3}))

    def __init__(self, *args, property=None, guest=None, **kwargs):
        super().__init__(*args, **kwargs)
        queryset = Bed.objects.filter(room__property=property, status=Bed.Status.AVAILABLE)
        if guest:
            queryset = queryset.filter(room__dorm_gender__in=[guest.gender, 'mixed'])
        self.fields['bed'].queryset = queryset.select_related('room')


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
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 3}))


class RoomChangeForm(forms.Form):
    to_bed = forms.ModelChoiceField(queryset=Bed.objects.none())
    reason = forms.CharField(max_length=220)

    def __init__(self, *args, property=None, guest=None, **kwargs):
        super().__init__(*args, **kwargs)
        queryset = Bed.objects.filter(room__property=property, status=Bed.Status.AVAILABLE)
        if guest:
            queryset = queryset.filter(room__dorm_gender__in=[guest.gender, 'mixed'])
        self.fields['to_bed'].queryset = queryset.select_related('room')


class GuestFilesReauthForm(forms.Form):
    password = forms.CharField(
        label='Confirm your password',
        widget=forms.PasswordInput(attrs={'autocomplete': 'current-password', 'autofocus': True}),
    )


class StayNoteForm(forms.ModelForm):
    class Meta:
        model = GuestStayNote
        fields = ['note_type', 'body']
        widgets = {'body': forms.Textarea(attrs={'rows': 3})}
