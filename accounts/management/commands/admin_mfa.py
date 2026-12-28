"""Admin two-step login: python manage.py admin_mfa enable|disable|status <email>

`enable` makes a new secret and prints the otpauth link once (add it to an authenticator app, then log in with
the 6-digit code). Run it on the server, by the operator, for each admin of the live site.
"""

from django.core.management.base import BaseCommand, CommandError

from accounts import mfa
from accounts.models import User


class Command(BaseCommand):
    help = 'Enable, disable or check two-step login for an admin.'

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['enable', 'disable', 'status'])
        parser.add_argument('email')

    def handle(self, *args, action, email, **options):
        user = User.objects.filter(email__iexact=email.strip()).first()
        if user is None:
            raise CommandError('No account with that email.')
        if action == 'status':
            self.stdout.write('enabled' if user.mfa_secret else 'not set up')
            return
        if action == 'disable':
            User.objects.filter(pk=user.pk).update(mfa_secret='', mfa_last_step=None)
            self.stdout.write('Two-step login removed for this account.')
            return
        secret = mfa.generate_secret()
        User.objects.filter(pk=user.pk).update(mfa_secret=mfa.encrypt(secret), mfa_last_step=None)
        self.stdout.write('Add this to the authenticator app (shown once):')
        self.stdout.write(mfa.otpauth_uri(secret, user.email))
