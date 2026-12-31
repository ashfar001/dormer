"""Ready-written WhatsApp messages for guests.

These only open WhatsApp with the text filled in; staff read it and press
send, so nothing leaves the app by itself and no paid service is needed.
"""

from urllib.parse import quote

from django.urls import reverse
from django.utils import timezone

from .models import GuestStay
from .phones import full_digits


def chat_url(mobile, text):
    digits = full_digits(mobile)
    return f'https://wa.me/{digits}?text={quote(text)}' if digits else ''


def _money(amount):
    return f'₹{amount:,.2f}'.removesuffix('.00')


def _day(value):
    return f'{value.day} {value:%b %Y}'


def booking_url(booking, site):
    """Confirmation of a reserved booking. ``site`` is this app's address
    (``request.build_absolute_uri('/')``), for the check-in link."""
    if not booking.guest:
        return ''
    place = booking.property
    nights = (booking.checkout_date - booking.check_in_date).days
    lines = [
        f'Hello {booking.guest.name}, your booking at {place.name} is confirmed.', '',
        f'Check-in: {_day(booking.check_in_date)}',
        f'Check-out: {_day(booking.checkout_date)} ({nights} night{"" if nights == 1 else "s"})',
        f'Guests: {booking.guest_count}',
    ]
    if booking.price:
        lines.append(f'Price: {_money(booking.price)} per night')
    if place.address.strip():
        lines.append(f'Address: {" ".join(place.address.split())}')
    link = site.rstrip('/') + reverse('qr:start', args=[place.code])
    lines += ['', f'On the day you arrive, you can check in faster by filling in your details here: {link}']
    if place.phone:
        lines += ['', f'Questions? Call {place.phone}.']
    return chat_url(booking.guest.mobile_number, '\n'.join(lines))


def stay_messages(stay, balance):
    """``[{'label', 'url'}]`` for a stay, the most useful first.

    ``balance`` is what the guest still owes. Nothing is said about money
    while the room has no price, because the bill isn't known yet.
    """
    today = timezone.localdate()
    hello, place = f'Hello {stay.guest.name},', stay.property
    owes = ''
    if balance > 0 and stay.room_price is not None:
        by_upi = f' You can pay by UPI to {place.upi_id} or at reception.' if place.upi_id else ' You can pay at reception.'
        owes = f'Your balance is {_money(balance)}.{by_upi}'

    texts = []
    if stay.status == GuestStay.Status.CHECKED_OUT:
        texts.append(('Thank you', f'{hello} thank you for staying at {place.name}. We hope to see you again.'))
    elif stay.status == GuestStay.Status.APPROVED:
        if stay.checkout_date < today:
            due = (f'{hello} your stay at {place.name} was booked until {_day(stay.checkout_date)}. '
                   'Would you like to stay longer or check out today?')
        elif stay.checkout_date == today:
            due = f'{hello} today is your checkout day at {place.name}. Please see reception before you leave, or tell us if you want to stay longer.'
        else:
            due = f'{hello} your checkout at {place.name} is on {_day(stay.checkout_date)}. Tell us if you want to stay longer.'
        texts.append(('Checkout reminder', f'{due} {owes}'.strip()))
    if owes:
        reminder = ('Balance reminder', f'{hello} this is {place.name}. {owes} Thank you.')
        # On other days the money matters more than a checkout still to come.
        first = stay.status != GuestStay.Status.APPROVED or stay.checkout_date > today
        texts.insert(0 if first else len(texts), reminder)
    texts.append(('Write a message', f'{hello} this is {place.name}. '))
    links = [{'label': label, 'url': chat_url(stay.guest.mobile_number, text)} for label, text in texts]
    return [link for link in links if link['url']]
