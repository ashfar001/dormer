from django.conf import settings
from django.db import models


class StaffProfile(models.Model):
    class Role(models.TextChoices):
        SUPER_ADMIN = 'super_admin', 'Super Admin'
        PROPERTY_ADMIN = 'property_admin', 'Property Admin'
        MANAGER = 'manager', 'Manager'
        RECEPTIONIST = 'receptionist', 'Receptionist'
        ACCOUNTANT = 'accountant', 'Accountant'
        STAFF = 'staff', 'Staff'

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='staff_profile')
    role = models.CharField(max_length=32, choices=Role.choices, default=Role.RECEPTIONIST)
    property = models.ForeignKey('properties.Property', on_delete=models.SET_NULL, null=True, blank=True)
    phone_number = models.CharField(max_length=20, blank=True)
    # Off by default for roles that aren't on-site every shift (e.g. an
    # accountant working remotely/part-time) — an admin can flip this per
    # staff member instead of attendance being mandatory for everyone.
    attendance_enabled = models.BooleanField(default=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    last_action = models.CharField(max_length=220, blank=True)
    device_info = models.TextField(blank=True)

    def __str__(self):
        return f'{self.user.get_username()} - {self.get_role_display()}'


class StaffPreset(models.Model):
    name = models.CharField(max_length=80)
    role = models.CharField(max_length=32, choices=StaffProfile.Role.choices)
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, null=True, blank=True, related_name='staff_presets')
    description = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name
