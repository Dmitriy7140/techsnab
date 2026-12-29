import re
import smtplib
from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, OuterRef, Q, Subquery
from django.http import FileResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from landing.crm import manager_access

from .forms import DebtForm, DebtorForm, LetterForm, MailboxForm
from .letters import SUBJECT, TAGS, render_letter, standard_letter
from .mailer import gmail, password_cipher
from .models import Debt, Debtor, Delivery, Letter, Mailbox


access = manager_access('debts.manage_debts')
form_view = require_http_methods(['GET', 'POST'])
CONFLICT = 'Данные уже изменились. Обновите страницу перед сохранением.'


def page(request, template, **context):
    return render(request, f'landing/debts/{template}.html', {
        'section': 'debts', 'today': timezone.localdate(),
        'mailbox': Mailbox.objects.defer('encrypted_password').first(),
        'mail_enabled': settings.DEBT_MAIL_ENABLED, **context,
    })


@access
def index(request):
    latest = Delivery.objects.filter(debtor=OuterRef('pk'))
    records = Debtor.objects.annotate(
        unpaid=Count('debts', filter=Q(debts__paid=False)),
        due=Count('debts', filter=Q(debts__paid=False, debts__due_on__lte=timezone.localdate())),
        last_status=Subquery(latest.values('status')[:1]),
        last_date=Subquery(latest.values('created_at')[:1]),
    )
    query = request.GET.get('q', '').strip()[:100]
    if query:
        term = re.escape(query)
        records = records.filter(Q(name__iregex=term) | Q(company__iregex=term) | Q(email__iregex=term))
    state = request.GET.get('state')
    if state == 'due':
        records = records.filter(due__gt=0)
    if state == 'active':
        records = records.filter(automatic=True)
    result = Paginator(records.order_by('-due', 'company', 'name', 'pk'), 25).get_page(request.GET.get('page'))
    return page(request, 'list', page=result, q=query, state=state, tab='list')


@access
def detail(request, pk):
    debtor = get_object_or_404(Debtor, pk=pk)
    debts = debtor.debts.select_related('letter').defer('letter__document', 'letter__body').order_by('paid', 'due_on', 'pk')
    history = debtor.deliveries.prefetch_related('debts')
    return page(request, 'detail', debtor=debtor, debts=debts, debts_page=True,
                page=Paginator(history, 15).get_page(request.GET.get('page')))


def _save_card(request, form):
    if request.method != 'POST' or not form.is_valid():
        return False
    with transaction.atomic():
        item = form.instance
        if item.pk and not type(item).objects.select_for_update().filter(pk=item.pk, revision=item.revision).exists():
            form.add_error(None, CONFLICT)
            return False
        item.revision += 1
        form.save()
    messages.success(request, 'Изменения сохранены.')
    return True


@access
@form_view
def debtor_edit(request, pk=None):
    debtor = get_object_or_404(Debtor, pk=pk) if pk else Debtor()
    form = DebtorForm(request.POST if request.method == 'POST' else None, instance=debtor)
    if _save_card(request, form):
        return redirect('landing:debts:detail', debtor.pk)
    return page(request, 'debtor_form', form=form, debtor=debtor)


@access
@form_view
def debt_edit(request, pk, debt_pk=None):
    debtor = get_object_or_404(Debtor, pk=pk)
    debt = get_object_or_404(debtor.debts, pk=debt_pk) if debt_pk else Debt(debtor=debtor)
    form = DebtForm(request.POST if request.method == 'POST' else None, instance=debt)
    if _save_card(request, form):
        return redirect('landing:debts:detail', pk)
    return page(request, 'debt_form', form=form, debtor=debtor, debt=debt)


@access
@form_view
@sensitive_post_parameters('password')
@sensitive_variables('password', 'form')
def mailbox(request):
    current = Mailbox.objects.filter(pk=1).first()
    form = MailboxForm(initial={'email': current.email if current else ''})
    if request.method == 'POST' and settings.DEBT_MAIL_ENABLED:
        action = request.POST.get('action')
        if current and action in ('pause', 'enable', 'disconnect'):
            if action == 'disconnect':
                current.delete()
            else:
                current.enabled = action == 'enable'
                current.save(update_fields=['enabled'])
            messages.success(request, 'Настройки отправки обновлены.')
            return redirect('landing:debts:mailbox')
        form = MailboxForm(request.POST)
        if form.is_valid():
            email, password = form.cleaned_data['email'], form.cleaned_data['password']
            try:
                with gmail(email, password):
                    pass
            except smtplib.SMTPAuthenticationError:
                form.add_error('password', 'Gmail не принял пароль приложения. Проверьте адрес и код.')
            except OSError:
                form.add_error(None, 'Не удалось подключиться к Gmail. Попробуйте позже.')
            else:
                Mailbox.objects.update_or_create(pk=1, defaults={
                    'email': email, 'encrypted_password': password_cipher().encrypt(password.encode()), 'enabled': False,
                })
                messages.success(request, 'Почта подключена. Разрешите автоотправку, когда всё будет готово.')
                return redirect('landing:debts:mailbox')
    return page(request, 'mailbox', form=form, tab='mailbox', active=Debtor.objects.filter(automatic=True).count())


def _preview(body, debtor, debt, selected):
    today = timezone.localdate()
    note = ''
    if not debtor and selected and selected.isdecimal() and len(selected) <= 18:
        debtor = Debtor.objects.filter(pk=selected).first()
        if debtor and hasattr(debtor, 'letter'):
            note = 'У должника своё письмо. Здесь показан стандартный текст.'
    if debt:
        debts = [debt]
        if debt.paid or debt.due_on > today:
            note = 'Пример. Долг погашен или срок оплаты ещё не наступил.'
    elif debtor:
        debts = list(debtor.debts.filter(paid=False, due_on__lte=today, letter=None))
        if not debts:
            debts = list(debtor.debts.filter(paid=False)[:1])
            note = 'Пример. Сейчас нет долгов для отправки по этому шаблону.'
    else:
        debts = []
    if not debts:
        debtor = debtor or Debtor(name='Алексей', company='ООО «Вектор»')
        debts = [Debt(subject='перевозка груза по договору № 12', amount=Decimal('125000'),
                      signed_on=today - timedelta(days=40), due_on=today - timedelta(days=10))]
        note = 'Показан пример с условным долгом.'
    _, html = render_letter(body, debtor, debts)
    return JsonResponse({'html': html, 'note': note, 'count': len(debts)})


@access
@form_view
def letter(request, pk=None, debt_pk=None):
    debtor = get_object_or_404(Debtor, pk=pk) if pk else None
    debt = get_object_or_404(debtor.debts, pk=debt_pk) if debt_pk else None
    scope = {'debt': debt, 'debtor': None if debt else debtor}
    if request.method == 'POST':
        form = LetterForm(request.POST, request.FILES)
        action = request.POST.get('action')
        valid = form.is_valid()
        if action == 'preview':
            if not valid:
                return JsonResponse({'error': next(iter(form.errors.values()))[0]}, status=400)
            return _preview(form.cleaned_data['body'], debtor, debt, request.POST.get('sample'))
        if valid or (action == 'reset' and debtor):
            with transaction.atomic():
                saved = Letter.objects.select_for_update().filter(**scope).first()
                if (saved.revision if saved else 0) != form.cleaned_data.get('revision'):
                    form.add_error(None, CONFLICT)
                elif action == 'reset' and debtor and saved:
                    saved.delete()
                    messages.success(request, 'Индивидуальное письмо отключено.')
                    return redirect('landing:debts:detail', pk)
                elif valid and action == 'save':
                    target = saved or Letter(**scope)
                    target.body = form.cleaned_data['body']
                    target.revision += 1
                    file = form.cleaned_data['document']
                    if file:
                        target.filename, target.document = file.name, file.read()
                    elif form.cleaned_data['remove']:
                        target.filename, target.document = '', b''
                    target.save()
                    messages.success(request, 'Письмо сохранено.')
                    return redirect(request.path)
    current = Letter.objects.defer('document').filter(**scope).first()
    source = current or getattr(debtor, 'letter', None) or standard_letter()
    if request.method == 'POST':
        body = form.cleaned_data.get('body', source.body)
    else:
        body = source.body
        form = LetterForm(initial={'revision': current.revision if current else 0})
    return page(request, 'editor', debtor=debtor, debt=debt, current=current, body=body,
                inherited_filename=source.filename,
                form=form, tags=TAGS, subject=SUBJECT, samples=Debtor.objects.only('name', 'company') if not debtor else [],
                tab='letter' if not debtor else '')


@access
def attachment(request, pk):
    item = get_object_or_404(Letter.objects.exclude(filename=''), pk=pk)
    return FileResponse(BytesIO(item.document), filename=item.filename, as_attachment=True,
                        content_type='application/octet-stream')
