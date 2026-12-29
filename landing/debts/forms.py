import re
import zipfile
from pathlib import Path

from django import forms
from django.core.validators import validate_email

from landing.forms import RussianDateField

from .letters import validate_body
from .models import Debt, Debtor


class DebtorForm(forms.ModelForm):
    class Meta:
        model = Debtor
        fields = ['name', 'company', 'email', 'phone', 'telegram', 'whatsapp', 'max_contact',
                  'automatic', 'recipients', 'send_at', 'interval', 'revision']
        widgets = {
            'revision': forms.HiddenInput,
            'send_at': forms.TimeInput(format='%H:%M', attrs={'type': 'time'}),
            'recipients': forms.TextInput(attrs={'placeholder': 'По умолчанию — почта из карточки'}),
        }

    def clean_recipients(self):
        addresses = {}
        for value in re.split(r'[,;\s]+', self.cleaned_data['recipients']):
            if value:
                validate_email(value)
                addresses[value.lower()] = None
        if len(addresses) > 10:
            raise forms.ValidationError('Укажите до 10 адресов.')
        return ', '.join(addresses)

    def clean(self):
        data = super().clean()
        if data.get('automatic') and not (data.get('email') or data.get('recipients')):
            self.add_error('recipients', 'Укажите почту для напоминаний.')
        return data


class DebtForm(forms.ModelForm):
    signed_on = RussianDateField(label='Дата сделки')
    due_on = RussianDateField(label='Срок оплаты')
    amount = forms.DecimalField(label='Сумма', max_digits=15, decimal_places=2, localize=True,
                                widget=forms.TextInput(attrs={'inputmode': 'decimal'}))

    class Meta:
        model = Debt
        fields = ['subject', 'signed_on', 'due_on', 'amount', 'currency', 'paid', 'revision']
        widgets = {'revision': forms.HiddenInput, 'subject': forms.Textarea(attrs={'rows': 2})}

    def clean(self):
        data = super().clean()
        if data.get('signed_on') and data.get('due_on') and data['due_on'] < data['signed_on']:
            self.add_error('due_on', 'Срок оплаты не может быть раньше даты сделки.')
        return data


class MailboxForm(forms.Form):
    email = forms.EmailField(label='Адрес Gmail', max_length=254)
    password = forms.CharField(label='Пароль приложения Google', max_length=32,
                               widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}))

    def clean_password(self):
        password = ''.join(self.cleaned_data['password'].split())
        if not re.fullmatch('[a-zA-Z0-9]{16}', password):
            raise forms.ValidationError('Введите 16 символов пароля приложения.')
        return password


def _document_matches(file):
    suffix = Path(file.name).suffix.lower()
    header = file.read(8)
    if suffix == '.pdf':
        return header.startswith(b'%PDF-')
    if suffix in ('.doc', '.xls'):
        return header == bytes.fromhex('d0cf11e0a1b11ae1')
    marker = {'.docx': 'word/document.xml', '.xlsx': 'xl/workbook.xml',
              '.odt': 'content.xml', '.ods': 'content.xml'}.get(suffix)
    if marker and header.startswith(b'PK\x03\x04'):
        try:
            with zipfile.ZipFile(file) as package:
                return marker in package.namelist() and not any(
                    path.lower().endswith('vbaproject.bin') for path in package.namelist())
        except (zipfile.BadZipFile, ValueError, UnicodeError):
            return False
    return False


class LetterForm(forms.Form):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    body = forms.JSONField(widget=forms.HiddenInput, validators=[validate_body])
    document = forms.FileField(required=False, max_length=180, label='Прикрепить документ',
                               widget=forms.FileInput(attrs={'accept': '.pdf,.doc,.docx,.xls,.xlsx,.odt,.ods'}))
    remove = forms.BooleanField(required=False, label='Убрать вложение')

    def clean_document(self):
        file = self.cleaned_data['document']
        if file:
            if file.size > 5 * 1024 * 1024:
                raise forms.ValidationError('Максимальный размер файла — 5 МБ.')
            if any(ord(c) < 32 for c in file.name) or not _document_matches(file):
                raise forms.ValidationError('Выберите документ PDF, Word, Excel, ODT или ODS.')
            file.seek(0)
        return file
