from django import forms
from django.core.exceptions import ValidationError
from django.contrib.auth.password_validation import validate_password

from .models import Bed, Floor, MaintenanceTicket, Property, Room


class PropertyForm(forms.ModelForm):
    class Meta:
        model = Property
        fields = ['name', 'address', 'phone', 'latitude', 'longitude', 'checkin_radius_meters']


class StockActionPasswordForm(forms.Form):
    """Set or change the shared password that gates Add Product and Stock
    In/Out — see Property.set_stock_action_password. A plain Form, not a
    ModelForm: the raw password is never the thing that gets saved, only
    its hash (via the model's own setter), same as Django's own password
    change form.

    Requires the current password before allowing a change once one is
    already configured — pass the active ``property`` instance in so the
    form knows which mode (set vs. change) it's in and can verify against
    ``Property.check_stock_action_password``.
    """

    current_password = forms.CharField(widget=forms.PasswordInput, label='Current stock password')
    new_password = forms.CharField(
        widget=forms.PasswordInput, label='New stock password',
        help_text='Staff will enter this to add a product or record stock in/out.',
    )
    confirm_password = forms.CharField(widget=forms.PasswordInput, label='Confirm new password')

    def __init__(self, *args, property=None, **kwargs):
        self.property = property
        super().__init__(*args, **kwargs)
        if not (self.property and self.property.has_stock_action_password):
            del self.fields['current_password']

    def clean_current_password(self):
        raw = self.cleaned_data.get('current_password', '')
        if not self.property.check_stock_action_password(raw):
            raise ValidationError('Current stock password is incorrect.')
        return raw

    def clean_new_password(self):
        new_password = self.cleaned_data.get('new_password', '')
        validate_password(new_password)
        return new_password

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('new_password') and cleaned_data.get('new_password') != cleaned_data.get('confirm_password'):
            self.add_error('confirm_password', "Passwords don't match.")
        return cleaned_data


class RoomForm(forms.ModelForm):
    class Meta:
        model = Room
        fields = ['name', 'floor', 'dorm_gender', 'is_active']

    def __init__(self, *args, property=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.property = property
        if property:
            self.fields['floor'].queryset = Floor.objects.filter(property=property)
            self.fields['floor'].required = False
            if not self.instance.pk:
                self.instance.property = property

    def clean_name(self):
        """Enforce Room's (property, name) unique_together by hand.

        `property` is set on the instance rather than exposed as a form
        field, and Django skips any unique_together check that involves an
        excluded field — so without this the duplicate reaches the database
        and surfaces as an IntegrityError 500 instead of a form error.
        """
        name = self.cleaned_data['name'].strip()
        if not self.instance.property_id:
            return name
        duplicates = Room.objects.filter(property_id=self.instance.property_id, name__iexact=name)
        if self.instance.pk:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise ValidationError(f'{self.instance.property.name} already has a room named “{name}”.')
        return name


class BedForm(forms.ModelForm):
    class Meta:
        model = Bed
        fields = ['label', 'status']

    def __init__(self, *args, room=None, **kwargs):
        super().__init__(*args, **kwargs)
        if room and not self.instance.pk:
            self.instance.room = room

    def clean_label(self):
        """Enforce Bed's (room, label) unique_together by hand — see the note
        on RoomForm.clean_name for why Django's own check doesn't fire.

        Matched case-insensitively: "A1" and "a1" in one room are a typo, not
        two beds, and the database constraint would happily allow both.
        """
        label = self.cleaned_data['label'].strip()
        if not self.instance.room_id:
            return label
        duplicates = Bed.objects.filter(room_id=self.instance.room_id, label__iexact=label)
        if self.instance.pk:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise ValidationError(f'{self.instance.room.name} already has a bed labelled “{label}”.')
        return label


class BedStatusForm(forms.Form):
    status = forms.ChoiceField(choices=Bed.Status.choices)


class MaintenanceTicketForm(forms.ModelForm):
    class Meta:
        model = MaintenanceTicket
        fields = ['bed', 'priority', 'description']
        widgets = {
            'priority': forms.RadioSelect,
            'description': forms.Textarea(attrs={'rows': 5, 'placeholder': "What's wrong, e.g. \"AC not cooling, guest reported it noisy too.\""}),
        }

    def __init__(self, *args, bed_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        if bed_queryset is not None:
            self.fields['bed'].queryset = bed_queryset
        self.fields['bed'].label_from_instance = lambda bed: f'{bed.room.name} / {bed.label}'
