from html import escape
from itertools import groupby

from django.conf import settings
from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.utils.safestring import mark_safe

from .models import Letter


TAGS = {
    'name': 'Имя', 'company': 'Компания', 'amount': 'Сумма', 'signed': 'Дата сделки',
    'due': 'Срок оплаты', 'subject': 'Предмет долга',
}
DEBT_TAGS = {'amount', 'signed', 'due', 'subject'}
FORMATS = {'bold': 'strong', 'italic': 'em', 'underline': 'u', 'strike': 's'}
SUBJECT = 'Напоминание об оплате · Техснаб-Холдинг'
DEFAULT_BODY = [
    {'insert': 'Добрый день, '},
    {'insert': {'field': 'name'}, 'attributes': {'bold': True}},
    {'insert': '!\n\n'},
    {'insert': {'field': 'signed'}},
    {'insert': ' вы заключили с ООО «Техснаб-Холдинг» сделку на сумму '},
    {'insert': {'field': 'amount'}, 'attributes': {'bold': True}},
    {'insert': '. Предмет сделки — '},
    {'insert': {'field': 'subject'}},
    {'insert': '. Оплату ждали до '},
    {'insert': {'field': 'due'}, 'attributes': {'bold': True}},
    {'insert': ', но пока не получили.\n\nПодскажите, пожалуйста, когда ожидать оплату?'
               '\n\nС уважением,\nООО «Техснаб-Холдинг»\n'},
]


def standard_letter():
    return Letter.objects.filter(debtor=None, debt=None).first() or Letter(body=DEFAULT_BODY)


def validate_body(ops):
    """Only accept text and known Quill embeds. Never store user HTML."""
    invalid = ValidationError('Используйте текст, форматирование и теги из редактора.')
    if not isinstance(ops, list) or len(ops) > 1500:
        raise invalid
    content = False
    size = 0
    for op in ops:
        if not isinstance(op, dict) or set(op) - {'attributes', 'insert'}:
            raise invalid
        attrs = op.get('attributes', {})
        if not isinstance(attrs, dict) or any(k not in FORMATS or v is not True for k, v in attrs.items()):
            raise invalid
        value = op.get('insert')
        if isinstance(value, str):
            if '\x00' in value:
                raise invalid
            size += len(value)
            content |= bool(value.strip())
        elif (isinstance(value, dict) and set(value) == {'field'}
              and isinstance(value['field'], str) and value['field'] in TAGS):
            content = True
        else:
            raise invalid
    if not content:
        raise ValidationError('Введите текст письма.')
    if size > 20000:
        raise ValidationError('Сократите письмо до 20 000 символов.')
    return ops


def _lines(ops):
    line = []
    for op in ops:
        insert = op['insert']
        attrs = op.get('attributes', {})
        if isinstance(insert, dict):
            line.append(('', insert['field'], attrs))
        else:
            for index, text in enumerate(insert.split('\n')):
                if index:
                    yield line
                    line = []
                if text:
                    line.append((text, None, attrs))
    if line:
        yield line


def _values(debtor, debt):
    fields = {'name': debtor.name, 'company': debtor.company}
    if debt:
        fields.update(amount=debt.money, subject=debt.subject,
                      signed=debt.signed_on.strftime('%d.%m.%Y'), due=debt.due_on.strftime('%d.%m.%Y'))
    return fields


def render_letter(ops, debtor, debts, *, logo_url=None):
    """Render the same consecutive debt paragraphs as a unit for each due deal."""
    lines = list(_lines(validate_body(ops)))
    tags = {tag for line in lines for _, tag, _ in line}
    plain, rich = [], []

    def per_debt(line):
        return any(tag in DEBT_TAGS for _, tag, _ in line)

    for repeat, block in groupby(lines, key=per_debt):
        block = list(block)
        for index, debt in enumerate(debts if repeat else [None]):
            if index and len(block) > 1:
                plain.append('')
                rich.append('')
            fields = _values(debtor, debt)
            for line in block:
                text, html = [], []
                for literal, tag, attrs in line:
                    value = fields[tag] if tag else literal
                    if tag == 'amount':
                        if 'signed' not in tags:
                            value += f" · сделка от {fields['signed']}"
                        if 'due' not in tags:
                            value += f" · оплата до {fields['due']}"
                    text.append(value)
                    span = escape(value)
                    for attr, element in FORMATS.items():
                        if attrs.get(attr):
                            span = f'<{element}>{span}</{element}>'
                    html.append(span)
                plain.append(''.join(text))
                rich.append(''.join(html))
    site = settings.SITE
    footer = f"{site['company_full']} · {site['phone']} · {site['url']}"
    html = render_to_string('landing/debts/email.html', {
        'site': site, 'body': mark_safe('<br>'.join(rich)),
        'logo_url': logo_url or static('landing/img/logo.png'),
    })
    return '\n'.join(plain) + '\n\n' + footer, html
