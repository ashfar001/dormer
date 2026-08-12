from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import StaffProfile
from bookings.models import Booking
from finance.models import Payment
from guests.models import Guest, GuestCheckinSession, GuestStay
from guests.otp_service import hash_otp
from inventory.models import InventoryItem
from properties.models import Bed, Floor, Property, Room


class Command(BaseCommand):
    help = 'Seed realistic Indian hostel PMS operational demo data.'

    def handle(self, *args, **options):
        prop, _ = Property.objects.get_or_create(
            code='dormer-marina-kochi',
            defaults={'name': 'Dormer Marina Kochi', 'address': 'Fort Kochi, Kerala'},
        )
        floor, _ = Floor.objects.get_or_create(property=prop, name='First Floor', defaults={'sort_order': 1})
        mixed, _ = Room.objects.get_or_create(property=prop, floor=floor, name='M Dorm', defaults={'dorm_gender': Room.DormGender.MIXED})
        female, _ = Room.objects.get_or_create(property=prop, floor=floor, name='F Dorm', defaults={'dorm_gender': Room.DormGender.FEMALE})
        for label in ['M-11', 'M-12', 'M-13', 'M-14']:
            Bed.objects.get_or_create(room=mixed, label=label)
        for label in ['F-05', 'F-06', 'F-07']:
            Bed.objects.get_or_create(room=female, label=label)

        user = get_user_model().objects.filter(username='staff').first()
        if user:
            user.staff_profile.property = prop
            user.staff_profile.role = StaffProfile.Role.RECEPTIONIST
            user.staff_profile.save()

        guests = [
            ('Rahul Sharma', '9876543210', 'Delhi, India', 'Indian', Guest.Gender.MALE, 'Aadhaar', 'XXXX-XXXX-4321'),
            ('Neha Pillai', '9895432109', 'Kozhikode, Kerala', 'Indian', Guest.Gender.FEMALE, 'Passport', 'N8432109'),
            ('Ajmal Hussain', '9967812345', 'Malappuram, Kerala', 'Indian', Guest.Gender.MALE, 'Driving License', 'KL-10-2020-1234567'),
        ]
        today = timezone.localdate()
        for index, data in enumerate(guests):
            guest, _ = Guest.objects.update_or_create(
                mobile_number=data[1],
                id_number=data[6],
                defaults={
                    'name': data[0],
                    'address': data[2],
                    'nationality': data[3],
                    'gender': data[4],
                    'id_type': data[5],
                },
            )
            booking, _ = Booking.objects.get_or_create(
                property=prop,
                guest=guest,
                check_in_date=today,
                defaults={
                    'booking_type': Booking.BookingType.WALK_IN,
                    'status': Booking.Status.RESERVED,
                    'checkout_date': today + timedelta(days=2),
                    'guest_count': 1,
                },
            )
            GuestCheckinSession.objects.get_or_create(
                property=prop,
                guest=guest,
                booking=booking,
                mobile_number=guest.mobile_number,
                status=GuestCheckinSession.Status.PENDING_RECEPTION,
                defaults={
                    'otp_code': hash_otp('123456'),
                    'otp_verified': True,
                    'expires_at': timezone.now() + timedelta(hours=6),
                    'progress': 'id_uploaded',
                    'booking_type': booking.booking_type,
                    'room_preference': 'Lower bed' if index == 0 else 'Any available',
                    'verification_status': 'Pending receptionist verification',
                },
            )

        for name, category, stock, threshold in [
            ('Biscuits', InventoryItem.Category.FOOD_SNACKS, 5, 15),
            ('Water bottles', InventoryItem.Category.BEVERAGES, 10, 25),
            ('Instant noodles', InventoryItem.Category.FOOD_SNACKS, 12, 20),
            ('Toiletries', InventoryItem.Category.PERSONAL_CARE, 7, 20),
            ('Sanitary pads', InventoryItem.Category.WOMENS_ESSENTIALS, 6, 15),
            ('Mosquito repellent', InventoryItem.Category.TRAVEL_ESSENTIALS, 4, 10),
        ]:
            InventoryItem.objects.update_or_create(
                property=prop,
                name=name,
                defaults={'category': category, 'current_stock': stock, 'low_stock_threshold': threshold},
            )

        Payment.objects.get_or_create(
            property=prop,
            guest=Guest.objects.filter(mobile_number='9876543210').first(),
            amount=18450,
            method=Payment.Method.UPI,
            defaults={'status': Payment.Status.COLLECTED},
        )

        self.stdout.write(self.style.SUCCESS('Seeded Dormer Marina Kochi operational demo data.'))
