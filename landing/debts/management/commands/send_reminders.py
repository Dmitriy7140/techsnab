from pathlib import Path
from tempfile import gettempdir
from time import sleep

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from ...mailer import send_due


class Command(BaseCommand):
    help = 'Отправка запланированных напоминаний'

    def add_arguments(self, parser):
        parser.add_argument('--watch', action='store_true')

    def handle(self, *args, **options):
        while True:
            close_old_connections()
            sent = send_due()
            if sent or not options['watch']:
                self.stdout.write(f'Отправлено писем: {sent}')
            if not options['watch']:
                break
            (Path(gettempdir()) / 'techsnab-reminders.tick').touch()
            sleep(60)
