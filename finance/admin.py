from django.contrib import admin

from .models import DailyClosing, Expense, Payment


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ('property', 'guest', 'amount', 'method', 'status', 'collected_by', 'paid_at')
    list_filter = ('property', 'method', 'status', 'paid_at')
    search_fields = ('guest__name', 'guest__mobile_number', 'reference')


@admin.register(Expense)
class ExpenseAdmin(admin.ModelAdmin):
    list_display = ('property', 'category', 'amount', 'paid_to', 'method', 'recorded_by', 'spent_at')
    list_filter = ('property', 'category', 'method', 'spent_at')
    search_fields = ('paid_to', 'notes')


@admin.register(DailyClosing)
class DailyClosingAdmin(admin.ModelAdmin):
    list_display = ('property', 'business_date', 'cash_total', 'upi_total', 'card_total', 'expense_total', 'net_total', 'closed_by')
    list_filter = ('property', 'business_date')
