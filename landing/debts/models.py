from datetime import time
from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone


class Debtor(models.Model):
    name = models.CharField('Имя', max_length=150)
    company = models.CharField('Компания', max_length=200)
    email = models.EmailField('Электронная почта', blank=True)
    phone = models.CharField('Телефон', max_length=50, blank=True)
    telegram = models.CharField('Telegram', max_length=100, blank=True)
    whatsapp = models.CharField('WhatsApp', max_length=100, blank=True)
    max_contact = models.CharField('MAX', max_length=100, blank=True)
    recipients = models.CharField('Адреса для писем', max_length=1000, blank=True)
    automatic = models.BooleanField('Отправлять напоминания', default=False)
    send_at = models.TimeField('Время по Москве', default=time(10))
    interval = models.PositiveSmallIntegerField('Повторять', default=0, choices=[
        (0, 'Один раз по каждому долгу'), (1, 'Каждый день'), (3, 'Каждые 3 дня'),
        (7, 'Раз в неделю'), (14, 'Раз в две недели'), (30, 'Каждые 30 дней'),
    ])
    revision = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['company', 'name', 'pk']
        permissions = [('manage_debts', 'Ведение долгов и отправка писем')]

    @property
    def addresses(self):
        return [address.strip().lower() for address in (self.recipients or self.email).split(',') if address.strip()]

    def __str__(self):
        return f'{self.company} · {self.name}'


class Debt(models.Model):
    class Currency(models.TextChoices):
        RUB = 'RUB', '₽ · Рубли'
        USD = 'USD', '$ · Доллары'
        USDT = 'USDT', 'USDT'
        CNY = 'CNY', '¥ · Юани'

    debtor = models.ForeignKey(Debtor, related_name='debts', on_delete=models.CASCADE)
    subject = models.CharField('Предмет долга', max_length=500)
    signed_on = models.DateField('Дата сделки')
    due_on = models.DateField('Срок оплаты', db_index=True)
    amount = models.DecimalField('Сумма', max_digits=15, decimal_places=2,
                                 validators=[MinValueValidator(Decimal('0.01'))])
    currency = models.CharField('Валюта', max_length=4, choices=Currency.choices, default=Currency.RUB)
    paid = models.BooleanField('Долг погашен', default=False)
    revision = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['due_on', 'pk']
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name='debt_positive'),
            models.CheckConstraint(condition=models.Q(due_on__gte=models.F('signed_on')), name='debt_dates'),
        ]

    @property
    def money(self):
        value = f'{self.amount:,.2f}'.replace(',', '\u00a0').replace('.', ',').removesuffix(',00')
        return f"{value}\u00a0{self.currency if self.currency != 'RUB' else '₽'}"


class Letter(models.Model):
    # No owner means the common template. A specific debt overrides its debtor.
    debtor = models.OneToOneField(Debtor, null=True, on_delete=models.CASCADE, related_name='letter')
    debt = models.OneToOneField(Debt, null=True, on_delete=models.CASCADE, related_name='letter')
    body = models.JSONField()
    filename = models.CharField(max_length=180, blank=True)
    document = models.BinaryField(blank=True, default=bytes)
    revision = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(debtor=None) | models.Q(debt=None), name='one_letter_owner'),
            models.UniqueConstraint(models.Value(1), condition=models.Q(debtor=None, debt=None),
                                    name='one_default_letter'),
        ]


class Mailbox(models.Model):
    email = models.EmailField('Адрес Gmail')
    encrypted_password = models.BinaryField()
    enabled = models.BooleanField('Разрешить автоотправку', default=False)


class Delivery(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Отправка не подтверждена'
        SENT = 'sent', 'Отправлено'
        FAILED = 'failed', 'Не отправлено'

    debtor = models.ForeignKey(Debtor, related_name='deliveries', on_delete=models.CASCADE)
    debts = models.ManyToManyField(Debt, related_name='deliveries')
    recipient = models.EmailField()
    day = models.DateField(db_index=True)
    created_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    detail = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['-created_at', '-pk']
