from django import forms
from django.core.exceptions import ValidationError

from accounts.models import StaffProfile

from .models import LeaveRequest, StaffPropertyAssignment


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
