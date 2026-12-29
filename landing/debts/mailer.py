import base64
import smtplib
from datetime import timedelta
from email.message import MIMEPart
from email.utils import make_msgid

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.mail.backends.smtp import EmailBackend
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from .letters import SUBJECT, render_letter, standard_letter
from .models import Debtor, Delivery, Letter, Mailbox


def password_cipher():
    key = salted_hmac('debts.gmail.v1', 'app-password', algorithm='sha256').digest()
    return Fernet(base64.urlsafe_b64encode(key))


@sensitive_variables('password')
def gmail(email, password):
    return EmailBackend(host='smtp.gmail.com', port=465, use_ssl=True, use_tls=False,
                        username=email, password=password, timeout=15)


def _batches(debtor, recipient, day):
    # Each recipient has an independent history. An uncertain SMTP outcome
    # counts as an attempt, so a process restart never replays the same batch.
    recent = Q(day=day)
    delivered = Q(status__in=[Delivery.Status.SENT, Delivery.Status.PENDING])
    if debtor.interval:
        delivered &= Q(day__gt=day - timedelta(days=debtor.interval))
    handled = debtor.deliveries.filter(recent | delivered, recipient=recipient).values('debts')
    due = debtor.debts.filter(paid=False, due_on__lte=day).exclude(pk__in=handled)
    groups = {}
    for debt in due.select_related('letter').defer('letter__document', 'letter__body'):
        # None is the debtor's common batch, resolved only when it is claimed.
        letter = getattr(debt, 'letter', None)
        groups.setdefault(letter.pk if letter else None, []).append(debt)
    return groups


@transaction.atomic
def _claim(pk, recipient, now):
    # SQLite uses BEGIN IMMEDIATE here. Commit the reservation before SMTP.
    mailbox = Mailbox.objects.filter(pk=1, enabled=True).first()
    debtor = Debtor.objects.select_for_update().filter(pk=pk, automatic=True, send_at__lte=now.time()).first()
    if not mailbox or not debtor or recipient not in debtor.addresses:
        return None
    for template_id, debts in _batches(debtor, recipient, now.date()).items():
        if template_id:
            letter = Letter.objects.get(pk=template_id)
        else:
            letter = getattr(debtor, 'letter', None) or standard_letter()
        delivery = debtor.deliveries.create(recipient=recipient, day=now.date())
        delivery.debts.set(debts)
        return mailbox, delivery, debtor, letter, debts


@sensitive_variables('password')
def _send(mailbox, delivery, debtor, letter, debts):
    try:
        password = password_cipher().decrypt(bytes(mailbox.encrypted_password)).decode()
        cid = make_msgid(domain='th37.ru')
        plain, html = render_letter(letter.body, debtor, debts, logo_url=f'cid:{cid[1:-1]}')
        message = EmailMultiAlternatives(
            SUBJECT, plain, f'Техснаб-Холдинг <{mailbox.email}>', [delivery.recipient],
            connection=gmail(mailbox.email, password),
        )
        message.attach_alternative(html, 'text/html')
        logo = MIMEPart()
        logo.set_content((settings.BASE_DIR / 'landing/static/landing/img/logo.png').read_bytes(),
                         maintype='image', subtype='png', disposition='inline', cid=cid)
        message.attach(logo)
        if letter.filename:
            message.attach(letter.filename, bytes(letter.document))
        if message.send() != 1:
            raise smtplib.SMTPException()
    except (InvalidToken, smtplib.SMTPAuthenticationError):
        Mailbox.objects.filter(pk=1, encrypted_password=mailbox.encrypted_password).update(enabled=False)
        delivery.status = Delivery.Status.FAILED
        delivery.detail = 'Отправка приостановлена. Подключите Gmail заново.'
    except smtplib.SMTPRecipientsRefused:
        delivery.status = Delivery.Status.FAILED
        delivery.detail = 'Адрес отклонён. Проверьте получателя.'
    except (TimeoutError, smtplib.SMTPServerDisconnected):
        delivery.detail = 'Соединение прервалось. Проверьте отправленные письма в Gmail.'
    except (OSError, ValueError):
        delivery.status = Delivery.Status.FAILED
        delivery.detail = 'Ошибка отправки. Следующая попытка завтра.'
    else:
        delivery.status = Delivery.Status.SENT
    delivery.save(update_fields=['status', 'detail'])
    return delivery.status == Delivery.Status.SENT


def send_due():
    if not settings.DEBT_MAIL_ENABLED or not Mailbox.objects.filter(pk=1, enabled=True).exists():
        return 0
    now = timezone.localtime()
    candidates = Debtor.objects.filter(automatic=True, send_at__lte=now.time(),
                                       debts__paid=False, debts__due_on__lte=now.date()).distinct()
    sent = 0
    for debtor in list(candidates):
        for recipient in debtor.addresses:
            for _ in _batches(debtor, recipient, now.date()):
                batch = _claim(debtor.pk, recipient, timezone.localtime())
                if batch is None:
                    break
                sent += _send(*batch)
    return sent
