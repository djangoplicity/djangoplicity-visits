from smtplib import SMTPDataError
from unittest import mock

from celery.exceptions import Retry
from django.core import mail
from django.test import TransactionTestCase, override_settings

from djangoplicity.visits.models import BlockList, Language
from djangoplicity.visits.tasks import (
    check_multiple_reservations, send_multiple_reservations_emails, send_multiple_reservations_team_email
)
from .factories import factory_activity, factory_showing, factory_reservation

EMAIL = 'group@mail.com'


@override_settings(
    VISITS_MAX_RESERVATIONS_PER_EMAIL=10,
    VISITS_MULTIPLE_RESERVATIONS_NOTIFY_EMAILS=['visits@noirlab.edu'],
    VISITS_MULTIPLE_RESERVATIONS_EMAIL_DELAY=0,
)
class TestMultipleReservations(TransactionTestCase):
    fixtures = ['visits']

    def setUp(self):
        self.activity = factory_activity({'check_multiple_reservations': True})
        self.showing = factory_showing(self.activity, {
            'private': False,
            'total_spaces': 100,
            'max_spaces_per_reservation': 4,
        })
        self.showing.save()
        self.language = Language.objects.get(code='en')

        # Run the emails task synchronously instead of sending it to the broker
        patcher = mock.patch(
            'djangoplicity.visits.tasks.send_multiple_reservations_emails.apply_async',
            side_effect=lambda args, countdown: send_multiple_reservations_emails(*args),
        )
        self.mock_send_delay = patcher.start()
        self.addCleanup(patcher.stop)
        team_patcher = mock.patch(
            'djangoplicity.visits.tasks.send_multiple_reservations_team_email.apply_async',
            side_effect=lambda args, countdown: send_multiple_reservations_team_email(*args),
        )
        team_patcher.start()
        self.addCleanup(team_patcher.stop)

    def create_reservations(self, n, showing=None, email=EMAIL):
        reservations = []
        for dummy in range(n):
            reservation = factory_reservation(showing or self.showing, {
                'email': email,
                'n_spaces': 1,
                'language': self.language,
            })
            reservation.save()
            reservations.append(reservation)
        return reservations

    def test_below_threshold_no_emails_no_block(self):
        reservations = self.create_reservations(9)
        check_multiple_reservations(reservations[-1].pk)

        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(BlockList.is_blocked(EMAIL))

    def test_threshold_sends_emails_and_blocks(self):
        reservations = self.create_reservations(10)
        check_multiple_reservations(reservations[-1].pk)

        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[0].to, [EMAIL])
        self.assertEqual(mail.outbox[1].to, ['visits@noirlab.edu'])
        self.assertIn(EMAIL, mail.outbox[1].body)

        entry = BlockList.objects.get(email=EMAIL)
        self.assertEqual(entry.showing, self.showing)
        self.assertEqual(entry.reservations_count, 10)

    def test_email_is_case_insensitive(self):
        reservations = self.create_reservations(5) + self.create_reservations(5, email=EMAIL.upper())
        check_multiple_reservations(reservations[-1].pk)

        self.assertEqual(len(mail.outbox), 2)
        self.assertTrue(BlockList.is_blocked(EMAIL.upper()))

    def test_emails_sent_only_once(self):
        reservations = self.create_reservations(11)
        check_multiple_reservations(reservations[9].pk)
        check_multiple_reservations(reservations[10].pk)

        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(BlockList.objects.count(), 1)

    def test_reservations_in_other_showing_not_counted(self):
        other_showing = factory_showing(self.activity, {'private': False, 'total_spaces': 100})
        other_showing.save()
        self.create_reservations(5, showing=other_showing)
        reservations = self.create_reservations(5)
        check_multiple_reservations(reservations[-1].pk)

        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(BlockList.is_blocked(EMAIL))

    def test_visitor_email_has_activity_date_and_time(self):
        reservations = self.create_reservations(10)
        check_multiple_reservations(reservations[-1].pk)

        start = self.showing.start_date_tz
        # Use the HTML version, the text version is wrapped by html2text
        body = mail.outbox[0].alternatives[0][0]
        self.assertIn(self.activity.name, body)
        self.assertIn('{} {} {}'.format(start.day, start.strftime('%B'), start.year), body)
        self.assertIn('Your reservations will be deleted', body)


    def test_smtp_error_keeps_block_and_retries(self):
        reservations = self.create_reservations(10)

        with mock.patch(
            'djangoplicity.visits.models.send_mail',
            side_effect=SMTPDataError(550, b'Too many emails per second'),
        ):
            with self.assertRaises((Retry, SMTPDataError)):
                check_multiple_reservations(reservations[-1].pk)

        self.assertTrue(BlockList.is_blocked(EMAIL))
        self.assertEqual(len(mail.outbox), 0)

        # The retry sends the emails even if the email is already blocked
        send_multiple_reservations_emails(reservations[-1].pk)
        self.assertEqual(len(mail.outbox), 2)


    def test_team_email_smtp_error_retries_without_resending_visitor(self):
        reservations = self.create_reservations(10)

        with mock.patch(
            'djangoplicity.visits.tasks.send_multiple_reservations_team_email.apply_async',
            side_effect=lambda args, countdown: None,
        ):
            check_multiple_reservations(reservations[-1].pk)
        self.assertEqual(len(mail.outbox), 1)

        with mock.patch(
            'djangoplicity.visits.models.send_mail',
            side_effect=SMTPDataError(550, b'Too many emails per second'),
        ):
            with self.assertRaises((Retry, SMTPDataError)):
                send_multiple_reservations_team_email(reservations[-1].pk)

        # The retry only sends the team email
        send_multiple_reservations_team_email(reservations[-1].pk)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].to, ['visits@noirlab.edu'])


@override_settings(VISITS_MAX_RESERVATIONS_PER_EMAIL=10)
class TestMultipleReservationsView(TransactionTestCase):
    fixtures = ['visits']

    def setUp(self):
        self.activity = factory_activity({'check_multiple_reservations': True})
        self.showing = factory_showing(self.activity, {
            'private': False,
            'total_spaces': 100,
        })
        self.showing.save()
        self.create_url = '/visits/booking/{}/'.format(self.showing.id)
        self.data = {
            'showing': self.showing.id,
            'name': 'Jhon Doe',
            'phone': '091 123 4356',
            'email': EMAIL,
            'email_confirm': EMAIL,
            'country': 'japan',
            'language': 'en',
            'n_spaces': 1,
            'submit': 'Submit',
            'accept_safety_form': 'on',
            'accept_disclaimer_form': 'on',
            'accept_conduct_form': 'on',
        }

    def create_reservations(self, n):
        for dummy in range(n):
            factory_reservation(self.showing, {
                'email': EMAIL,
                'n_spaces': 1,
                'language': Language.objects.get(code='en'),
            }).save()

    @mock.patch('djangoplicity.visits.views.check_multiple_reservations.delay')
    def test_create_up_to_max_allowed(self, mock_delay):
        self.create_reservations(9)
        self.client.post(self.create_url, data=self.data)

        self.assertEqual(self.showing.reservation_set.count(), 10)
        mock_delay.assert_not_called()

    @mock.patch('djangoplicity.visits.views.check_multiple_reservations.delay')
    def test_exceed_max_rejects_and_triggers_task(self, mock_delay):
        self.create_reservations(10)
        count_emails = len(mail.outbox)
        response = self.client.post(self.create_url, data=self.data)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.showing.reservation_set.count(), 10)
        # No confirmation email for the rejected reservation
        self.assertEqual(len(mail.outbox), count_emails)
        self.assertContains(response, 'You have reached the maximum number of reservations')
        last = self.showing.reservation_set.latest('created')
        mock_delay.assert_called_once_with(last.pk)

    @mock.patch('djangoplicity.visits.views.check_multiple_reservations.delay')
    def test_exceed_max_without_flag_allowed(self, mock_delay):
        self.activity.check_multiple_reservations = False
        self.activity.save()
        self.create_reservations(10)
        self.client.post(self.create_url, data=self.data)

        self.assertEqual(self.showing.reservation_set.count(), 11)
        mock_delay.assert_not_called()

    def test_blocked_email_cannot_create(self):
        BlockList.objects.create(email=EMAIL)
        response = self.client.post(self.create_url, data=self.data)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.showing.reservation_set.count(), 0)
        self.assertContains(response, 'We cannot accept new reservations from this email address')

    def test_blocked_email_allowed_without_flag(self):
        self.activity.check_multiple_reservations = False
        self.activity.save()
        BlockList.objects.create(email=EMAIL)
        self.client.post(self.create_url, data=self.data)

        self.assertEqual(self.showing.reservation_set.count(), 1)

    def test_blocked_email_can_update(self):
        reservation = factory_reservation(self.showing, {
            'code': 'blk12',
            'email': EMAIL,
            'n_spaces': 1,
            'language': Language.objects.get(code='en'),
        })
        reservation.save()
        BlockList.objects.create(email=EMAIL)

        data = self.data.copy()
        data['n_spaces'] = 2
        self.client.post('/visits/update/blk12/', data)

        reservation.refresh_from_db()
        self.assertEqual(reservation.n_spaces, 2)
