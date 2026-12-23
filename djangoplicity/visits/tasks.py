# -*- coding: utf-8 -*-


from __future__ import unicode_literals
from datetime import datetime, date, timedelta
import pytz
from smtplib import SMTPException

from django.conf import settings
from celery.task import task
from celery.utils.log import get_task_logger

from djangoplicity.visits.models import Reservation, get_multiple_reservations_email_delay


logger = get_task_logger(__name__)


@task
def reservation_reminder():
    """
    Send a reminder for all visits happening the next day
    Send a reminder for all visits the day after last modification
    """

    # Only in prod
    if settings.SITE_ENVIRONMENT != 'prod':
        return

    if not getattr(settings, 'DP_VISITS_SEND_REMINDERS', True):
        return

    reservations = []
    # Set the filter date for sending reminders by default to 1 day (tomorrow)
    days_reminder = getattr(settings, 'SEND_RESERVATION_REMINDER_IN_DAYS', 1)

    if days_reminder >= 1:
        # Get reservations that start within a specified day
        day_to_start = date.today() + timedelta(days=days_reminder)
        reservations = Reservation.objects.filter(
            showing__start_time__date=day_to_start
        ).exclude(showing__private=True)

    # Get the reservations that were modified yesterday
    yesterday = date.today() - timedelta(days=1)
    reservations_yesterday = Reservation.objects.filter(
        last_modified__date=yesterday
    ).exclude(showing__private=True)

    for reservation in reservations:
        reservation.send_reminder_email()
    for reservation in reservations_yesterday:
        reservation.send_reminder_email()


@task
def check_multiple_reservations(reservation_pk):
    """
    Check if the reservation email has too many reservations in the same showing
    """
    reservation = Reservation.objects.filter(pk=reservation_pk).select_related('showing__activity').first()
    if reservation and reservation.check_multiple_reservations():
        # Wait so the emails are not sent right after the confirmation email
        send_multiple_reservations_emails.apply_async(
            args=[reservation.pk], countdown=get_multiple_reservations_email_delay()
        )


@task(bind=True, max_retries=3, default_retry_delay=60)
def send_multiple_reservations_emails(self, reservation_pk):
    """
    Notify the visitor about the multiple reservations, retried if the SMTP
    server fails. Separated from the check so a retry doesn't depend on the
    block list entry
    """
    reservation = Reservation.objects.filter(pk=reservation_pk).select_related('showing__activity').first()
    if not reservation:
        return

    try:
        reservation.send_multiple_reservations_email()
    except SMTPException as e:
        logger.warning(
            f"Error sending multiple reservations email to the visitor, reservation {reservation_pk} "
            f"(retry {self.request.retries + 1}/{self.max_retries}): {e}"
        )
        raise self.retry(exc=e)

    logger.info(f"Multiple reservations email sent to {reservation.email} (showing {reservation.showing_id})")

    # Separated task so a retry doesn't send the visitor email again
    send_multiple_reservations_team_email.apply_async(
        args=[reservation.pk], countdown=get_multiple_reservations_email_delay()
    )


@task(bind=True, max_retries=3, default_retry_delay=60)
def send_multiple_reservations_team_email(self, reservation_pk):
    """
    Notify the visits team about the multiple reservations, retried if the
    SMTP server fails
    """
    reservation = Reservation.objects.filter(pk=reservation_pk).select_related('showing__activity').first()
    if not reservation:
        return

    try:
        reservation.send_multiple_reservations_team_email(reservation.get_same_email_reservations())
    except SMTPException as e:
        logger.warning(
            f"Error sending multiple reservations email to the visits team, reservation {reservation_pk} "
            f"(retry {self.request.retries + 1}/{self.max_retries}): {e}"
        )
        raise self.retry(exc=e)

    logger.info(f"Multiple reservations email sent to the visits team for {reservation.email} "
                f"(showing {reservation.showing_id})")
