from django.conf import settings
from django.db import models


class StaffProfile(models.Model):
    class Role(models.TextChoices):
        SUPER_ADMIN = 'super_admin', 'Super Admin'
        PROPERTY_ADMIN = 'property_admin', 'Property Admin'
        RECEPTIONIST = 'receptionist', 'Receptionist'
        ACCOUNTANT = 'accountant', 'Accountant'
        INVENTORY_STAFF = 'inventory_staff', 'Inventory Staff'

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='staff_profile')
    role = models.CharField(max_length=32, choices=Role.choices, default=Role.RECEPTIONIST)
    property = models.ForeignKey('properties.Property', on_delete=models.SET_NULL, null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    last_action = models.CharField(max_length=220, blank=True)
    device_info = models.TextField(blank=True)

    def __str__(self):
        return f'{self.user.get_username()} - {self.get_role_display()}'
