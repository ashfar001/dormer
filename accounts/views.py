from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from audit.utils import log_action
from properties.models import Property

from .forms import ProfileContactForm, StaffCreateForm, StaffPresetForm, StaffUpdateForm
from .models import StaffPreset, StaffProfile
from .permissions import is_global_admin, role_required, scope_queryset

User = get_user_model()


def _property_queryset(request):
    """Property admins may only assign staff to their own property; global
    admins may assign to any property."""
    if is_global_admin(request.user):
        return Property.objects.all()
    return Property.objects.filter(pk=request.active_property.pk)


def _editable_profile(request, pk):
    """A staff member this admin may change. A property admin can't touch the
    people who run every property."""
    profiles = scope_queryset(request, StaffProfile.objects.select_related('user'))
    if not is_global_admin(request.user):
        profiles = profiles.exclude(role=StaffProfile.Role.SUPER_ADMIN).exclude(user__is_superuser=True)
    return get_object_or_404(profiles, pk=pk)


def _visible_presets(request):
    """Presets scoped to the active property, plus org-wide (property=None)
    templates; global admins with no active property see everything."""
    qs = StaffPreset.objects.select_related('property')
    if is_global_admin(request.user) and request.active_property is None:
        return qs
    return qs.filter(Q(property=request.active_property) | Q(property__isnull=True))


@role_required()
def add_staff(request):
    form = StaffCreateForm(request.POST or None, property_queryset=_property_queryset(request), allow_super_admin=is_global_admin(request.user))
    if request.method == 'POST' and form.is_valid():
        user = form.save()
        metadata = {}
        preset_id = request.POST.get('preset')
        if preset_id:
            metadata['preset_id'] = preset_id
        log_action(request, 'staff.created', obj=user.staff_profile, property=user.staff_profile.property, metadata=metadata)
        messages.success(request, f'Staff account created for {user.username}.')
        return redirect('core:staff')
    presets = _visible_presets(request).filter(is_active=True).order_by('name')
    return render(request, 'accounts/staff_form.html', {'form': form, 'title': 'Add Staff', 'presets': presets})


@role_required()
def edit_staff(request, pk):
    profile = _editable_profile(request, pk)
    form = StaffUpdateForm(
        request.POST or None,
        property_queryset=_property_queryset(request), allow_super_admin=is_global_admin(request.user),
        initial={'role': profile.role, 'property': profile.property_id, 'attendance_enabled': profile.attendance_enabled},
    )
    if request.method == 'POST' and form.is_valid():
        profile.role = form.cleaned_data['role']
        profile.property = form.cleaned_data['property']
        profile.attendance_enabled = form.cleaned_data['attendance_enabled']
        profile.save(update_fields=['role', 'property', 'attendance_enabled'])
        log_action(request, 'staff.updated', obj=profile, property=profile.property)
        messages.success(request, f'Staff account updated for {profile.user.username}.')
        return redirect('core:staff')
    return render(request, 'accounts/staff_form.html', {'form': form, 'title': f'Edit Staff — {profile.user.username}'})


@role_required()
@require_POST
def deactivate_staff(request, pk):
    profile = _editable_profile(request, pk)
    if profile.user_id == request.user.id:
        messages.error(request, "You can't deactivate your own account.")
        return redirect('core:staff')
    profile.user.is_active = False
    profile.user.save(update_fields=['is_active'])
    log_action(request, 'staff.deactivated', obj=profile, property=profile.property)
    messages.success(request, f'{profile.user.username} deactivated.')
    return redirect('core:staff')


@role_required()
@require_POST
def reactivate_staff(request, pk):
    profile = _editable_profile(request, pk)
    profile.user.is_active = True
    profile.user.save(update_fields=['is_active'])
    log_action(request, 'staff.reactivated', obj=profile, property=profile.property)
    messages.success(request, f'{profile.user.username} can sign in again.')
    return redirect('core:staff')


@role_required()
def staff_presets(request):
    presets = _visible_presets(request).order_by('name')
    return render(request, 'accounts/staff_preset_list.html', {'presets': presets})


@role_required()
def add_staff_preset(request):
    form = StaffPresetForm(request.POST or None, property_queryset=_property_queryset(request), allow_super_admin=is_global_admin(request.user))
    if request.method == 'POST' and form.is_valid():
        preset = form.save(commit=False)
        preset.created_by = request.user
        preset.save()
        log_action(request, 'staff_preset.created', obj=preset, property=preset.property)
        messages.success(request, f'Preset "{preset.name}" created.')
        return redirect('accounts:staff_presets')
    return render(request, 'accounts/staff_preset_form.html', {'form': form, 'title': 'Add Staff Preset'})


@role_required()
def edit_staff_preset(request, pk):
    preset = get_object_or_404(_visible_presets(request), pk=pk)
    form = StaffPresetForm(request.POST or None, instance=preset, property_queryset=_property_queryset(request), allow_super_admin=is_global_admin(request.user))
    if request.method == 'POST' and form.is_valid():
        form.save()
        log_action(request, 'staff_preset.updated', obj=preset, property=preset.property)
        messages.success(request, f'Preset "{preset.name}" updated.')
        return redirect('accounts:staff_presets')
    return render(request, 'accounts/staff_preset_form.html', {'form': form, 'title': f'Edit Preset — {preset.name}'})


@role_required()
@require_POST
def deactivate_staff_preset(request, pk):
    preset = get_object_or_404(_visible_presets(request), pk=pk)
    preset.is_active = False
    preset.save(update_fields=['is_active'])
    log_action(request, 'staff_preset.deactivated', obj=preset, property=preset.property)
    messages.success(request, f'Preset "{preset.name}" deactivated.')
    return redirect('accounts:staff_presets')


@login_required
def my_profile(request):
    profile = getattr(request.user, 'staff_profile', None)
    contact_form = ProfileContactForm(initial={'email': request.user.email, 'phone_number': profile.phone_number if profile else ''})
    password_form = PasswordChangeForm(request.user)

    if request.method == 'POST' and request.POST.get('form') == 'contact':
        contact_form = ProfileContactForm(request.POST)
        if contact_form.is_valid():
            contact_form.save(request.user, profile)
            log_action(request, 'staff.contact_updated', obj=profile, property=getattr(profile, 'property', None))
            messages.success(request, 'Contact details updated.')
            return redirect('accounts:my_profile')
    elif request.method == 'POST' and request.POST.get('form') == 'password':
        password_form = PasswordChangeForm(request.user, request.POST)
        if password_form.is_valid():
            user = password_form.save()
            update_session_auth_hash(request, user)
            log_action(request, 'staff.password_changed', obj=profile, property=getattr(profile, 'property', None))
            messages.success(request, 'Password changed.')
            return redirect('accounts:my_profile')

    return render(request, 'accounts/my_profile.html', {
        'profile': profile,
        'contact_form': contact_form,
        'password_form': password_form,
    })
