from django.test import Client
from django.test import TransactionTestCase
from django.contrib.auth import get_user_model
from django.core import mail
from djangoplicity.visits.models import CancelledBy, Reservation, ReservationCancellation
from .factories import factory_activity, factory_showing, factory_reservation


class TestReservationCancellation(TransactionTestCase):
    fixtures = ['visits']

    def setUp(self):
        self.client = Client()
        self.admin_user = get_user_model().objects.create_superuser(
            username='admin1',
            email='admin1@newsletters.org',
            password='password123'
        )
        self.admin_client = Client()
        self.admin_client.force_login(self.admin_user)

        self.activity = factory_activity({
            'name': 'Cancellation Activity',
            'contact_emails_notify': 'team@visits.org',
        })
        self.showing = factory_showing(self.activity, {'private': False, 'total_spaces': 20})
        self.showing.save()
        # USE_TZ = False, compare against the values stored in the DB
        self.showing.refresh_from_db()

        self.reservation = factory_reservation(self.showing, {
            'code': 'can12',
            'name': 'Jhon Doe',
            'email': 'jdoe@mail.com',
            'n_spaces': 2,
        })
        self.reservation.save()
        self.reservation.refresh_from_db()

        self.call_list_url = '/admin/visits/showing/{}/call-list/'.format(self.showing.pk)

    def assertCopiedData(self, log, reservation):
        self.assertEqual(reservation.pk, log.reservation_id)
        self.assertEqual(reservation.code, log.code)
        self.assertEqual(reservation.name, log.name)
        self.assertEqual(reservation.email, log.email)
        self.assertEqual(reservation.phone, log.phone)
        self.assertEqual(reservation.n_spaces, log.n_spaces)
        self.assertEqual(reservation.is_waiting_list, log.is_waiting_list)
        self.assertEqual(reservation.created, log.reservation_created)
        self.assertEqual(self.showing.pk, log.showing_id)
        self.assertEqual('Cancellation Activity', log.activity_name)
        self.assertEqual(self.showing.start_time, log.showing_start_time)

    # 1. visitor cancels from the public view
    def test_public_cancel_logs_user(self):
        reservation_pk = self.reservation.pk

        response = self.client.post('/visits/delete/can12/')

        self.assertEqual(response.status_code, 302)
        self.assertEqual('/visits/reservation-cancelled/', response.url)
        self.assertFalse(Reservation.objects.filter(pk=reservation_pk).exists())
        # Visits team email + visitor email
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(['team@visits.org'], mail.outbox[0].to)
        self.assertEqual(['jdoe@mail.com'], mail.outbox[1].to)

        self.assertEqual(1, ReservationCancellation.objects.count())
        log = ReservationCancellation.objects.get()
        self.assertEqual(CancelledBy.USER, log.cancelled_by)
        self.assertIsNone(log.cancelled_by_user)
        self.assertIsNotNone(log.cancelled)
        self.assertCopiedData(log, self.reservation)

    # 2. admin cancels from the call list
    def test_call_list_cancel_logs_admin(self):
        cancel_url = '{}cancel/{}/'.format(self.call_list_url, self.reservation.pk)

        # GET only shows the confirmation, nothing is logged
        self.assertEqual(self.admin_client.get(cancel_url).status_code, 200)
        self.assertEqual(0, ReservationCancellation.objects.count())

        response = self.admin_client.post(cancel_url)
        self.showing.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.call_list_url, response.url)
        self.assertFalse(Reservation.objects.filter(pk=self.reservation.pk).exists())
        self.assertEqual(20, self.showing.free_spaces)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(['team@visits.org'], mail.outbox[0].to)
        self.assertEqual(['jdoe@mail.com'], mail.outbox[1].to)

        self.assertEqual(1, ReservationCancellation.objects.count())
        log = ReservationCancellation.objects.get()
        self.assertEqual(CancelledBy.ADMIN, log.cancelled_by)
        self.assertEqual(self.admin_user, log.cancelled_by_user)
        self.assertCopiedData(log, self.reservation)

    # 3. standard admin delete view
    def test_admin_delete_logs_admin_without_emails(self):
        url = '/admin/visits/reservation/{}/delete/'.format(self.reservation.pk)

        response = self.admin_client.post(url, {'post': 'yes'})

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Reservation.objects.filter(pk=self.reservation.pk).exists())
        self.assertEqual(len(mail.outbox), 0)

        self.assertEqual(1, ReservationCancellation.objects.count())
        log = ReservationCancellation.objects.get()
        self.assertEqual(CancelledBy.ADMIN, log.cancelled_by)
        self.assertEqual(self.admin_user, log.cancelled_by_user)
        self.assertCopiedData(log, self.reservation)

    # 3. admin delete_selected action
    def test_admin_delete_selected_logs_each_reservation(self):
        other = factory_reservation(self.showing, {'email': 'other@mail.com', 'n_spaces': 1})
        other.save()
        pks = [self.reservation.pk, other.pk]

        response = self.admin_client.post('/admin/visits/reservation/', {
            'action': 'delete_selected',
            '_selected_action': pks,
            'post': 'yes',
        })

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Reservation.objects.filter(pk__in=pks).exists())
        self.assertEqual(len(mail.outbox), 0)

        logs = ReservationCancellation.objects.all()
        self.assertEqual(2, logs.count())
        self.assertEqual(set(pks), set(logs.values_list('reservation_id', flat=True)))
        for log in logs:
            self.assertEqual(CancelledBy.ADMIN, log.cancelled_by)
            self.assertEqual(self.admin_user, log.cancelled_by_user)
        self.assertEqual('other@mail.com', logs.get(reservation_id=other.pk).email)

    # 4. records persist after deleting the showing
    def test_log_persists_after_showing_deleted(self):
        self.client.post('/visits/delete/can12/')
        start_time = self.showing.start_time

        self.showing.delete()

        log = ReservationCancellation.objects.get()
        self.assertIsNone(log.showing)
        self.assertEqual('Cancellation Activity', log.activity_name)
        self.assertEqual(start_time, log.showing_start_time)
        self.assertEqual('jdoe@mail.com', log.email)

    # 5. admin of the cancellations is read only
    def test_cancellation_admin_read_only(self):
        self.client.post('/visits/delete/can12/')
        log = ReservationCancellation.objects.get()
        base_url = '/admin/visits/reservationcancellation/'

        response = self.admin_client.get(base_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'jdoe@mail.com')

        self.assertEqual(self.admin_client.get('{}add/'.format(base_url)).status_code, 403)
        self.assertEqual(self.admin_client.post('{}add/'.format(base_url), {}).status_code, 403)

        # Detail can be viewed but not changed
        change_url = '{}{}/change/'.format(base_url, log.pk)
        self.assertEqual(self.admin_client.get(change_url).status_code, 200)
        self.assertEqual(self.admin_client.post(change_url, {'name': 'Changed'}).status_code, 403)

        delete_url = '{}{}/delete/'.format(base_url, log.pk)
        self.assertEqual(self.admin_client.post(delete_url, {'post': 'yes'}).status_code, 403)

        # delete_selected action is not available
        self.admin_client.post(base_url, {
            'action': 'delete_selected',
            '_selected_action': [log.pk],
            'post': 'yes',
        })

        log.refresh_from_db()
        self.assertEqual('Jhon Doe', log.name)
        self.assertEqual(1, ReservationCancellation.objects.count())
