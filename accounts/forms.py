from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

from properties.models import Property

from .models import StaffPreset, StaffProfile

User = get_user_model()


def _limit_roles(form, allow_super_admin):
    """Only someone who already runs every property may hand that out."""
    if not allow_super_admin:
        form.fields['role'].choices = [
            choice for choice in form.fields['role'].choices if choice[0] != StaffProfile.Role.SUPER_ADMIN]


class StaffCreateForm(forms.Form):
    username = forms.CharField(max_length=150)
    password = forms.CharField(widget=forms.PasswordInput)
    role = forms.ChoiceField(choices=StaffProfile.Role.choices)
    property = forms.ModelChoiceField(queryset=Property.objects.all())
    attendance_enabled = forms.BooleanField(
        required=False, initial=True,
        label='Requires attendance tracking',
        help_text="Turn off for staff who aren't on-site every shift (e.g. a remote or part-time accountant) — they won't be nagged to clock in.",
    )

    def __init__(self, *args, property_queryset=None, allow_super_admin=False, **kwargs):
        super().__init__(*args, **kwargs)
        _limit_roles(self, allow_super_admin)
        if property_queryset is not None:
            self.fields['property'].queryset = property_queryset

    def clean_username(self):
        username = self.cleaned_data['username']
        if User.objects.filter(username=username).exists():
            raise ValidationError('A user with this username already exists.')
        return username

    def clean_password(self):
        password = self.cleaned_data['password']
        validate_password(password)
        return password

    def save(self):
        user = User.objects.create_user(username=self.cleaned_data['username'], password=self.cleaned_data['password'])
        # The post_save signal already created a default StaffProfile; update it.
        profile = user.staff_profile
        profile.role = self.cleaned_data['role']
        profile.property = self.cleaned_data['property']
        profile.attendance_enabled = self.cleaned_data['attendance_enabled']
        profile.save(update_fields=['role', 'property', 'attendance_enabled'])
        return user


class StaffUpdateForm(forms.Form):
    role = forms.ChoiceField(choices=StaffProfile.Role.choices)
    property = forms.ModelChoiceField(queryset=Property.objects.all())
    attendance_enabled = forms.BooleanField(
        required=False,
        label='Requires attendance tracking',
        help_text="Turn off for staff who aren't on-site every shift (e.g. a remote or part-time accountant) — they won't be nagged to clock in.",
    )

    def __init__(self, *args, property_queryset=None, allow_super_admin=False, **kwargs):
        super().__init__(*args, **kwargs)
        _limit_roles(self, allow_super_admin)
        if property_queryset is not None:
            self.fields['property'].queryset = property_queryset


class ProfileContactForm(forms.Form):
    """Self-service contact details — the only fields a staff member may
    change about their own account without an admin's `edit_staff` access."""
    email = forms.EmailField(required=False)
    phone_number = forms.CharField(required=False, max_length=20)

    def save(self, user, profile):
        user.email = self.cleaned_data['email']
        user.save(update_fields=['email'])
        profile.phone_number = self.cleaned_data['phone_number']
        profile.save(update_fields=['phone_number'])


class StaffPresetForm(forms.ModelForm):
    class Meta:
        model = StaffPreset
        fields = ['name', 'role', 'property', 'description']

    def __init__(self, *args, property_queryset=None, allow_super_admin=False, **kwargs):
        super().__init__(*args, **kwargs)
        _limit_roles(self, allow_super_admin)
        self.fields['property'].required = False
        if property_queryset is not None:
            self.fields['property'].queryset = property_queryset
