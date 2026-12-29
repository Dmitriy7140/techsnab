import json
import smtplib
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from email import policy
from email.parser import BytesParser
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.mail.backends.locmem import EmailBackend
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from landing.tests import STATIC

from .letters import DEFAULT_BODY, render_letter
from .mailer import gmail, password_cipher, send_due
from .models import Debt, Debtor, Delivery, Letter, Mailbox


def url(name, *args):
    return reverse('landing:debts:' + name, args=args)


def field(name, **attrs):
    return {'insert': {'field': name}, 'attributes': attrs}


def deal(owner, subject, due, **kwargs):
    return owner.debts.create(subject=subject, due_on=due, signed_on=due - timedelta(days=14),
                              amount=Decimal('10500.50'), **kwargs)


@override_settings(STORAGES=STATIC, DEBT_MAIL_ENABLED=True)
class DebtPanelTests(TestCase):
    def setUp(self):
        self.manager = get_user_model().objects.create_user('manager', is_staff=True)
        self.manager.user_permissions.add(Permission.objects.get(codename='manage_debts'))
        self.client.force_login(self.manager)
        self.owner = Debtor.objects.create(name='Ирина', company='ООО «Маяк»', email='contact@example.org')
        self.debt = deal(self.owner, 'Поставка соды', timezone.localdate())
        self.letter = {'action': 'save', 'body': json.dumps(DEFAULT_BODY), 'revision': 0}

    def test_staff_permission_csrf_and_attachment_isolation(self):
        letter = Letter.objects.create(filename='акт.pdf', document=b'%PDF-1.6', body=DEFAULT_BODY)
        anon = Client()
        staff = get_user_model().objects.create_user('other', is_staff=True)
        other = Client()
        other.force_login(staff)
        protected = [url('list'), url('standard'), url('mailbox'), url('detail', self.owner.pk),
                     url('attachment', letter.pk), url('add_debt', self.owner.pk)]
        for path in protected:
            self.assertEqual(anon.get(path).status_code, 302)
            self.assertEqual(other.get(path).status_code, 403)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.manager)
        self.assertEqual(strict.post(url('standard'), self.letter).status_code, 403)
        other_owner = Debtor.objects.create(company='А', name='Б')
        self.assertEqual(self.client.get(url('specific', other_owner.pk, self.debt.pk)).status_code, 404)
        response = self.client.get(url('attachment', letter.pk))
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertIn('no-store', response['Cache-Control'])

    def test_create_contacts_dates_money_and_payment(self):
        data = dict(name='Нина', company='Фирма', phone='123', telegram='@N', whatsapp='456', max_contact='789',
                    email='', automatic='on', send_at='09:05', interval=7, revision=0)
        self.assertContains(self.client.post(url('new'), data), 'Укажите почту')
        data['recipients'] = 'pay@example.org; pay@example.org, b@example.org'
        self.assertEqual(self.client.post(url('new'), data).status_code, 302)
        owner = Debtor.objects.get(name='Нина')
        self.assertEqual(owner.addresses, ['pay@example.org', 'b@example.org'])
        self.assertEqual(owner.send_at, time(9, 5))
        self.assertEqual(owner.max_contact, '789')
        new = url('add_debt', owner.pk)
        debt = dict(subject='Доставка', signed_on='23.01.2020', due_on='22.01.2020',
                    amount='10500,50', currency='CNY', revision=0)
        self.assertContains(self.client.post(new, debt), 'раньше даты')
        debt['due_on'] = '25.01.2020'
        self.assertEqual(self.client.post(new, {**debt, 'amount': '-1'}).status_code, 200)
        self.assertEqual(self.client.post(new, debt).status_code, 302)
        item = owner.debts.get()
        self.assertEqual(item.money, '10\u00a0500,50\u00a0CNY')
        self.assertContains(self.client.get(url('list'), {'q': 'фирма', 'state': 'due'}), 'Нина')
        path = url('edit_debt', owner.pk, item.pk)
        self.assertEqual(self.client.post(path, {**debt, 'paid': 'on', 'revision': 1}).status_code, 302)
        self.assertContains(self.client.post(path, debt), 'уже изменились')
        self.assertContains(self.client.get(url('detail', owner.pk)), 'Погашен')
        self.assertNotContains(self.client.get(url('list'), {'state': 'due'}), 'Нина')

    def test_format_escaping_and_automatic_dates(self):
        self.owner.name = '<img src=x>'
        self.owner.company = '<Адрес & Ко>'
        ops = [field('name', italic=True), field('company', underline=True), {'insert': '\n'},
               field('amount', bold=True), {'insert': '<script>alert(1)</script>'}]
        other = deal(self.owner, 'Товар', date(2026, 1, 21), currency='USDT')
        plain, html = render_letter(ops, self.owner, [self.debt, other])
        self.assertIn('<em>&lt;img src=x&gt;</em>', html)
        self.assertIn('<u>&lt;Адрес &amp; Ко&gt;</u>', html)
        self.assertIn('<strong>10\u00a0500,50\u00a0USDT', html)
        self.assertIn('07.01.2026', html)
        self.assertIn('21.01.2026', plain)
        self.assertNotIn('<script>', html)
        self.assertEqual(plain.count(self.owner.name), 1)
        self.assertEqual(plain.count('10\u00a0500'), 2)

    def test_preview_uses_only_applicable_debts_and_never_saves(self):
        today = timezone.localdate()
        deal(self.owner, 'Будущий', today + timedelta(days=1))
        deal(self.owner, 'Погашенный', today, paid=True)
        deal(self.owner, 'Перевозка', today - timedelta(days=1), currency='USD')
        individual = deal(self.owner, 'Отдельное', today)
        Letter.objects.create(debt=individual, body=DEFAULT_BODY)
        data = {**self.letter, 'action': 'preview', 'sample': self.owner.pk}
        result = self.client.post(url('standard'), data).json()
        self.assertEqual(result['count'], 2)
        self.assertIn('Ирина', result['html'])
        self.assertLess(result['html'].index('Перевозка'), result['html'].index('Поставка соды'))
        for name in ['Погашенный', 'Будущий', 'Отдельное']:
            self.assertNotIn(name, result['html'])
        specific = self.client.post(url('specific', self.owner.pk, individual.pk), data).json()
        self.assertIn('Отдельное', specific['html'])
        self.assertNotIn('Перевозка', specific['html'])
        self.assertEqual(Letter.objects.count(), 1)
        self.assertFalse(Delivery.objects.exists())

    def test_standard_personal_and_deal_save_reset_and_file(self):
        for path in [url('standard'), url('personal', self.owner.pk), url('specific', self.owner.pk, self.debt.pk)]:
            self.assertContains(self.client.get(path), 'Предпросмотр')
            file = SimpleUploadedFile('Акт.pdf', b'%PDF-1.6')
            self.assertEqual(self.client.post(path, {**self.letter, 'document': file}).status_code, 302)
            self.assertContains(self.client.get(path), 'Акт.pdf')
            self.assertContains(self.client.post(path, self.letter), 'уже изменились')
            self.assertEqual(self.client.post(path, {**self.letter, 'revision': 1, 'remove': 'on'}).status_code, 302)
        self.assertEqual(Letter.objects.filter(filename='').count(), 3)
        response = self.client.post(url('specific', self.owner.pk, self.debt.pk),
                                    {**self.letter, 'revision': 2, 'action': 'reset'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Letter.objects.count(), 2)

    def test_reject_invalid_attachments_and_unsupported_content(self):
        path = url('standard')
        for filename, body in [('bad.exe', b'MZ'), ('bad.pdf', b'MZ'), ('bad.xlsx', b'PK\x03\x04junk'),
                               ('big.pdf', b'%PDF-' + b'a' * 5242880)]:
            self.client.post(path, {**self.letter, 'document': SimpleUploadedFile(filename, body)})
        for ops in [[field('password')], [field('name', onclick=True)], [{'insert': {'image': 'url'}}], []]:
            self.client.post(path, {**self.letter, 'body': json.dumps(ops)})
        self.assertFalse(Letter.objects.exists())

    @patch('landing.debts.views.gmail')
    def test_verify_then_encrypt_and_pause(self, backend):
        path = url('mailbox')
        data = {'email': 'sender@gmail.com', 'password': 'abcd efgh ijkl mnop'}
        backend.side_effect = smtplib.SMTPAuthenticationError(535, b'Invalid')
        response = self.client.post(path, data)
        self.assertContains(response, 'Gmail не принял')
        self.assertNotContains(response, data['password'])
        self.assertFalse(Mailbox.objects.exists())
        backend.side_effect = None
        self.assertEqual(self.client.post(path, data).status_code, 302)
        backend.assert_called_with('sender@gmail.com', 'abcdefghijklmnop')
        box = Mailbox.objects.get()
        self.assertNotIn(b'abcdefghijklmnop', box.encrypted_password)
        self.assertFalse(box.enabled)
        self.assertNotContains(self.client.get(path), 'abcdefghijklmnop')
        self.client.post(path, {'action': 'enable'})
        self.assertTrue(Mailbox.objects.get().enabled)
        self.client.post(path, {'action': 'pause'})
        self.assertFalse(Mailbox.objects.get().enabled)
        self.client.post(path, {'action': 'disconnect'})
        self.assertFalse(Mailbox.objects.exists())

    @override_settings(DEBT_MAIL_ENABLED=False)
    @patch('landing.debts.views.gmail')
    def test_staging_ignores_credentials(self, backend):
        response = self.client.post(url('mailbox'), {'email': 'a@gmail.com', 'password': 'a' * 16})
        self.assertContains(response, 'отключена')
        backend.assert_not_called()


@override_settings(STORAGES=STATIC, DEBT_MAIL_ENABLED=True)
class ReminderTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 5, 14, 10, 0, tzinfo=ZoneInfo('Europe/Moscow'))
        self.today = self.now.date()
        self.owner = Debtor.objects.create(name='Пётр', company='Тех', automatic=True, email='pay@example.org')
        self.debt = deal(self.owner, 'Перевозка', self.today)
        self.box = Mailbox.objects.create(pk=1, email='info@gmail.com', enabled=True,
                                          encrypted_password=password_cipher().encrypt(b'a' * 16))
        self.backend = self.enterContext(patch('landing.debts.mailer.gmail', return_value=EmailBackend()))
        self.clock = self.enterContext(patch('landing.debts.mailer.timezone.localtime', return_value=self.now))

    def test_gmail_transport_and_due_group_with_logo_and_document(self):
        connection = gmail('a@gmail.com', 'a' * 16)
        self.assertEqual((connection.host, connection.port, connection.use_ssl), ('smtp.gmail.com', 465, True))
        Letter.objects.create(body=DEFAULT_BODY, filename='Акт.pdf', document=b'%PDF-1.6')
        deal(self.owner, 'Услуга', self.today - timedelta(days=2), currency='CNY')
        deal(self.owner, 'Будущий', self.today + timedelta(days=1))
        deal(self.owner, 'Оплаченный', self.today, paid=True)
        self.assertEqual(send_due(), 1)
        self.assertEqual(send_due(), 0)
        self.backend.assert_called_once_with('info@gmail.com', 'a' * 16)
        message = mail.outbox[0]
        self.assertEqual(message.to, ['pay@example.org'])
        self.assertEqual(message.body.count('Добрый день'), 1)
        self.assertIn('Перевозка', message.body)
        self.assertIn('Услуга', message.body)
        self.assertNotIn('Будущий', message.body)
        self.assertNotIn('Оплаченный', message.body)
        self.assertIn('cid:', message.alternatives[0].content)
        self.assertEqual(message.attachments[0].get_content_disposition(), 'inline')
        self.assertEqual(message.attachments[1].filename, 'Акт.pdf')
        self.assertEqual(message.attachments[1].content, b'%PDF-1.6')
        self.assertEqual(Delivery.objects.get().debts.count(), 2)
        self.clock.return_value += timedelta(days=1)
        self.assertEqual(send_due(), 1)
        self.assertIn('Будущий', mail.outbox[-1].body)
        self.assertNotIn('Перевозка', mail.outbox[-1].body)

    def test_debt_overrides_personal_and_each_recipient_is_private(self):
        self.owner.recipients = 'a@example.org, b@example.org'
        self.owner.save()
        extra = deal(self.owner, 'Отдельный', self.today)
        Letter.objects.create(body=[{'insert': 'Общее'}])
        Letter.objects.create(debtor=self.owner, body=[{'insert': 'Личное '}, field('subject')])
        Letter.objects.create(debt=extra, body=[{'insert': 'Разовое '}, field('subject')],
                              filename='акт.pdf', document=b'%PDF-1.6')
        self.assertEqual(send_due(), 4)
        self.assertEqual(send_due(), 0)
        for address in self.owner.addresses:
            a, b = [m for m in mail.outbox if m.to == [address]]
            self.assertIn('Личное Перевозка', a.body)
            self.assertNotIn('Отдельный', a.body)
            self.assertIn('Разовое Отдельный', b.body)
            self.assertEqual(len(a.attachments), 1)
            self.assertEqual(len(b.attachments), 2)

    @patch('smtplib.SMTP_SSL')
    def test_smtp_login_and_wire_message(self, smtp):
        self.backend.side_effect = gmail
        Letter.objects.create(body=DEFAULT_BODY, filename='Договор.pdf', document=b'%PDF-1.6')
        self.assertEqual(send_due(), 1)
        smtp.return_value.login.assert_called_once_with('info@gmail.com', 'a' * 16)
        sender, recipients, raw = smtp.return_value.sendmail.call_args.args
        self.assertEqual((sender, recipients), ('info@gmail.com', ['pay@example.org']))
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        self.assertIn('Перевозка', msg.get_body(('plain',)).get_content())
        logo, doc = msg.iter_attachments()
        self.assertIn('cid:' + logo['Content-ID'][1:-1], msg.get_body(('html',)).get_content())
        self.assertEqual(doc.get_filename(), 'Договор.pdf')
        self.assertEqual(doc.get_content(), b'%PDF-1.6')

    def test_time_repeat_pause_and_paid(self):
        self.owner.interval = 7
        self.owner.save()
        self.clock.return_value = self.now - timedelta(minutes=1)
        self.assertEqual(send_due(), 0)
        self.clock.return_value = self.now
        with self.settings(DEBT_MAIL_ENABLED=False):
            self.assertEqual(send_due(), 0)
        Mailbox.objects.update(enabled=False)
        self.assertEqual(send_due(), 0)
        Mailbox.objects.update(enabled=True)
        Debtor.objects.update(automatic=False)
        self.assertEqual(send_due(), 0)
        Debtor.objects.update(automatic=True)
        self.assertEqual(send_due(), 1)
        self.clock.return_value += timedelta(days=6)
        self.assertEqual(send_due(), 0)
        self.clock.return_value += timedelta(days=1)
        self.assertEqual(send_due(), 1)
        self.clock.return_value += timedelta(days=7)
        Debt.objects.update(paid=True)
        self.assertEqual(send_due(), 0)

    def test_error_is_private_and_never_retried_in_same_run(self):
        self.backend.side_effect = smtplib.SMTPAuthenticationError(535, b'secret')
        self.assertEqual(send_due(), 0)
        self.assertFalse(Mailbox.objects.get().enabled)
        log = Delivery.objects.get()
        self.assertEqual(log.status, Delivery.Status.FAILED)
        self.assertNotIn('secret', log.detail)
        self.backend.side_effect = None
        Mailbox.objects.update(enabled=True)
        self.assertEqual(send_due(), 0)
        self.clock.return_value += timedelta(days=1)
        self.assertEqual(send_due(), 1)

    def test_interrupted_smtp_never_resends_a_one_off_reminder(self):
        self.backend.side_effect = TimeoutError()
        self.assertEqual(send_due(), 0)
        self.assertEqual(Delivery.objects.get().status, Delivery.Status.PENDING)
        self.clock.return_value += timedelta(days=1)
        self.assertEqual(send_due(), 0)
        self.backend.assert_called_once()
