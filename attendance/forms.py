from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from accounts.models import StaffProfile

from .models import AttendanceRecord, LeaveRequest, StaffPayout, StaffPropertyAssignment


class StaffPropertyAssignmentForm(forms.ModelForm):
    class Meta:
        model = StaffPropertyAssignment
        fields = ['staff', 'property', 'attendance_mode']

    def __init__(self, *args, staff_queryset=None, property_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        if staff_queryset is not None:
            self.fields['staff'].queryset = staff_queryset
        else:
            self.fields['staff'].queryset = StaffProfile.objects.select_related('user')
        if property_queryset is not None:
            self.fields['property'].queryset = property_queryset


class LeaveRequestForm(forms.ModelForm):
    class Meta:
        model = LeaveRequest
        fields = ['leave_type', 'start_date', 'end_date', 'reason']
        widgets = {
            'start_date': forms.DateInput(attrs={'type': 'date'}),
            'end_date': forms.DateInput(attrs={'type': 'date'}),
            'reason': forms.Textarea(attrs={'rows': 3}),
        }

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get('start_date')
        end_date = cleaned_data.get('end_date')
        if start_date and end_date and end_date < start_date:
            raise ValidationError('End date cannot be before the start date.')
        return cleaned_data


class LeaveDecisionForm(forms.Form):
    decision_note = forms.CharField(required=False, max_length=280, widget=forms.TextInput())


class AttendanceRecordForm(forms.ModelForm):
    """Lets a manager/admin correct a clock-in/out punch — e.g. a staff
    member forgot to clock out, or the wrong time was captured. Identity
    fields (staff/property/date) are fixed; only the punch times move."""
    class Meta:
        model = AttendanceRecord
        fields = ['clock_in_at', 'clock_out_at']
        widgets = {
            'clock_in_at': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
            'clock_out_at': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['clock_in_at'].input_formats = ['%Y-%m-%dT%H:%M']
        self.fields['clock_out_at'].input_formats = ['%Y-%m-%dT%H:%M']
        # The stored value is UTC-aware; a datetime-local widget just
        # strftimes whatever datetime it's handed with no timezone
        # conversion, so without this the edit form shows the UTC
        # wall-clock time instead of the local time the punch actually
        # happened at (e.g. a 19:58 IST clock-in showing as 14:28).
        if self.instance.pk:
            if self.instance.clock_in_at:
                self.initial['clock_in_at'] = timezone.localtime(self.instance.clock_in_at)
            if self.instance.clock_out_at:
                self.initial['clock_out_at'] = timezone.localtime(self.instance.clock_out_at)

    def clean(self):
        cleaned_data = super().clean()
        clock_in_at = cleaned_data.get('clock_in_at')
        clock_out_at = cleaned_data.get('clock_out_at')
        if clock_in_at and clock_out_at and clock_out_at <= clock_in_at:
            raise ValidationError('Clock out must be after clock in.')
        return cleaned_data


class StaffPayoutForm(forms.ModelForm):
    class Meta:
        model = StaffPayout
        fields = ['staff', 'period_start', 'period_end', 'amount', 'paid_on', 'note']
        widgets = {
            'period_start': forms.DateInput(attrs={'type': 'date'}),
            'period_end': forms.DateInput(attrs={'type': 'date'}),
            'paid_on': forms.DateInput(attrs={'type': 'date'}),
            'note': forms.TextInput(),
        }

    def __init__(self, *args, staff_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        if staff_queryset is not None:
            self.fields['staff'].queryset = staff_queryset
        else:
            self.fields['staff'].queryset = StaffProfile.objects.select_related('user')

    def clean(self):
        cleaned_data = super().clean()
        start = cleaned_data.get('period_start')
        end = cleaned_data.get('period_end')
        if start and end and end < start:
            raise ValidationError('Period end cannot be before the period start.')
        return cleaned_data
