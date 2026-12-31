from django import forms
from django.core.exceptions import ValidationError
from django.contrib.auth.password_validation import validate_password
from django.db.models.deletion import ProtectedError

from .availability import claimed_beds
from .map_layout import pair_beds, set_bed_style
from .models import Bed, Floor, MaintenanceTicket, Property, Room, RoomType


class PropertyForm(forms.ModelForm):
    class Meta:
        model = Property
        fields = ['name', 'address', 'phone', 'upi_id', 'latitude', 'longitude', 'checkin_radius_meters']
        labels = {'checkin_radius_meters': 'Attendance radius (metres)'}
        help_texts = {
            'upi_id': 'Guests pay to this ID when they scan the QR on a payment screen, for example name@okhdfcbank. '
                      'Leave empty to hide the QR.',
            'checkin_radius_meters': 'Staff must be within this distance to clock in. Below 30 m, phones often '
                                     'misplace people indoors and refuse them; 50 m works for most buildings.',
        }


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
    bed_count = forms.IntegerField(
        min_value=1, max_value=60, label='Number of beds',
        help_text='Beds are created or removed automatically to match this number.',
    )

    new_floor = forms.CharField(
        max_length=80, required=False, label='Or add a new floor',
        help_text='For example “Ground floor” or “First floor”. Leave empty to use the floor chosen above.',
    )
    bed_style = forms.ChoiceField(
        choices=[('single', 'Single beds'), ('bunk', 'Double-decker beds')], label='Bed type', required=False,
        help_text='A double-decker counts as 2 beds: the first is the lower bunk, the next is the upper bunk.',
    )

    field_order = ['name', 'floor', 'new_floor', 'bed_count', 'bed_style', 'dorm_gender', 'room_type', 'is_active']

    class Meta:
        model = Room
        fields = ['name', 'room_type', 'floor', 'dorm_gender', 'is_active']

    def __init__(self, *args, property=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.property = property
        if property:
            self.fields['floor'].queryset = Floor.objects.filter(property=property)
            self.fields['floor'].required = False
            self.fields['room_type'].queryset = RoomType.objects.filter(property=property)
            self.fields['room_type'].required = False
            if not self.instance.pk:
                self.instance.property = property
        self._old_floor_id = self.instance.floor_id
        self.fields['bed_count'].initial = self.instance.beds.count() if self.instance.pk else 1
        self._beds_to_remove = []
        self.fields['floor'].label_from_instance = lambda floor: floor.name
        pairs = pair_beds(self.instance.beds.all()) if self.instance.pk else []
        bunks = sum(upper is not None for _bed, upper in pairs)
        self.fields['bed_style'].initial = 'bunk' if bunks else 'single'
        if bunks and len(pairs) - bunks > 1:
            self.fields['bed_style'].choices += [('mixed', 'Some of each — keep as arranged')]
            self.fields['bed_style'].initial = 'mixed'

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

    def clean(self):
        """When shrinking bed_count on an existing room, only beds that are
        currently AVAILABLE (not occupied/reserved/cleaning/maintenance/
        blocked) are candidates for removal — decided here, before save(),
        so the error surfaces as a form error rather than a partial write.
        """
        cleaned_data = super().clean()
        bed_count = cleaned_data.get('bed_count')
        if bed_count is not None and self.instance.pk:
            current_beds = list(self.instance.beds.order_by('-pk'))
            delta = len(current_beds) - bed_count
            if delta > 0:
                claimed = claimed_beds(current_beds)
                removable = [bed for bed in current_beds if bed.status == Bed.Status.AVAILABLE and bed.pk not in claimed]
                if len(removable) < delta:
                    self.add_error(
                        'bed_count',
                        f'Cannot reduce to {bed_count} bed{"s" if bed_count != 1 else ""} — only '
                        f'{len(removable)} of the {len(current_beds)} existing beds are free to '
                        'remove (the rest have a guest, booking or lock, or are out of use). '
                        'Free them up first, or remove beds one by one on the Room Map.'
                    )
                else:
                    self._beds_to_remove = removable[:delta]
        return cleaned_data

    def save(self, commit=True):
        new_floor = self.cleaned_data.get('new_floor', '').strip()
        if commit and new_floor:
            floors = Floor.objects.filter(property=self.property)
            self.instance.floor = floors.filter(name__iexact=new_floor).first() or Floor.objects.create(
                property=self.property, name=new_floor)
        if self.instance.floor_id != self._old_floor_id:
            # Its old spot may be taken on the new floor; place it afresh.
            self.instance.map_x = self.instance.map_y = None
        room = super().save(commit=commit)
        if commit:
            self._sync_beds(room)
            style = self.cleaned_data.get('bed_style')
            if style in ('single', 'bunk'):  # 'mixed' or not sent: leave the beds as arranged
                set_bed_style(room, bunks=style == 'bunk')
        return room

    def _sync_beds(self, room):
        for bed in self._beds_to_remove:
            try:
                bed.delete()
            except ProtectedError:
                continue
        room.add_beds(self.cleaned_data['bed_count'] - room.beds.count())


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
