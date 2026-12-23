# -*- coding: utf-8 -*-
#
# eso-visits
# Copyright (c) 2007-2017, European Southern Observatory (ESO)
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are met:
#
#    * Redistributions of source code must retain the above copyright
#      notice, this list of conditions and the following disclaimer.
#
#    * Redistributions in binary form must reproduce the above copyright
#      notice, this list of conditions and the following disclaimer in the
#      documentation and/or other materials provided with the distribution.
#
#    * Neither the name of the European Southern Observatory nor the names
#      of its contributors may be used to endorse or promote products derived
#      from this software without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY ESO ``AS IS'' AND ANY EXPRESS OR IMPLIED
# WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF
# MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO
# EVENT SHALL ESO BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL,
# EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO,
# PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR
# BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER
# IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
# ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
# POSSIBILITY OF SUCH DAMAGE

from __future__ import unicode_literals
from __future__ import print_function
import datetime
import logging
import os
import sys
import pytz
from hashids import Hashids
import html2text
from django.conf import settings
from django.core.mail import send_mail, BadHeaderError
from django.db import models, transaction
from django.db.models import Count, Q, Sum
from django.db.models.signals import post_delete, post_save
from django.template import loader
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext_lazy as _
from djangoplicity.archives.translation import TranslationProxyMixin
from djangoplicity.media.models import Image
from djangoplicity.metadata.archives import fields as metadatafields
from djangoplicity.translation.fields import TranslationForeignKey, TranslationManyToManyField
from djangoplicity.translation.models import TranslationModel, translation_reverse
from django.contrib.sites.models import Site
from djangoplicity.products2.models import TechnicalDocument
from datetime import timedelta
from django.core.exceptions import ValidationError


logger = logging.getLogger(__name__)


def eprint(*args, **kwargs):
    print(*args, file=sys.stderr, **kwargs)


def handle_uploaded_file(instance, filename):
    """
    Generate a new name for an uploaded filed.

    Pattern used: <uuid>.<original extension>
    """
    dummy_base, ext = os.path.splitext(filename)
    import uuid
    name = "%s/%s%s" % ('visits', str(uuid.uuid1()), ext.lower())

    return name


def get_default_from_email():
    if hasattr(settings, 'VISITS_DEFAULT_FROM_EMAIL'):
        return settings.VISITS_DEFAULT_FROM_EMAIL
    elif hasattr(settings, 'DEFAULT_FROM_EMAIL'):
        return settings.DEFAULT_FROM_EMAIL
    else:
        return None


def get_max_reservations_per_email():
    return getattr(settings, 'VISITS_MAX_RESERVATIONS_PER_EMAIL', 10)


def get_multiple_reservations_email_delay():
    '''
    Seconds to wait before and between the multiple reservations emails,
    to avoid SMTP rate limits
    '''
    return getattr(settings, 'VISITS_MULTIPLE_RESERVATIONS_EMAIL_DELAY', 5)


TIMEZONES_TZS = [(tz, tz) for tz in pytz.all_timezones]


class RestrictionRecommendation(TranslationModel):
    id = models.SlugField(primary_key=True, max_length=10)
    name = models.CharField(max_length=100)
    icon_name = models.CharField(max_length=30)
    caption = models.CharField(max_length=256, verbose_name=_('Icon Caption'))

    class Translation:
        excludes = []
        fields = ['icon_name', 'caption']

    class Meta:
        ordering = ['name', ]

    def __str__(self):
        return self.name


class RestrictionRecommendationProxy(RestrictionRecommendation, TranslationProxyMixin):
    objects = RestrictionRecommendation.translation_objects

    def clean(self):
        # Note: For some reason it's not possible to
        # to define clean/validate_unique in TranslationProxyMixin
        # so we have to do this trick, where we add the methods and
        # call into translation proxy mixin.
        self.id_clean()

    class Meta:
        proxy = True
        verbose_name = 'Restriction or Recommendation translation'
        verbose_name_plural = 'Restrictions and Recommendations translations'


class Activity(TranslationModel):
    id = metadatafields.AVMIdField(primary_key=True, verbose_name='ID',
                                   help_text='ID of the activity, also used in URLs')
    name = models.CharField(max_length=100)
    title = models.CharField(max_length=100, blank=True, null=True,
                             help_text='title to be displayed in the activity description when the activity is joined with other activities')
    observatory = models.CharField(max_length=50)
    timezone = models.CharField(max_length=40, choices=TIMEZONES_TZS, blank=True, null=True)
    meeting_point = models.CharField(max_length=100)
    meeting_point_link = models.URLField(help_text='Link to Meeting point', blank=True, null=True)
    travel_info_url = models.URLField(help_text='Link to travel info page')
    map_url = models.URLField(help_text='Link to Google Maps')
    offered_languages = models.ManyToManyField('Language')
    duration = models.DurationField(help_text='Format: HH:MM', blank=False, null=False, default=timedelta(minutes=60))
    latest_reservation_time = models.IntegerField(default=24,
                                                  help_text='Until how many hours before the start do we accept reservations')
    min_participants = models.IntegerField(help_text='Min. no of participants',
                                           default=5)
    max_participants = models.IntegerField(help_text='Max. no of participants',
                                           default=150)
    slogan = models.CharField(max_length=255, blank=True)
    description = metadatafields.AVMDescriptionField()
    published = models.BooleanField(default=False)
    required_vehicle_plate = models.BooleanField(
        default=False,
        help_text=_('Vehicle Plate required on the reservation form')
    )
    require_age = models.BooleanField(
        default=False,
        help_text=_('Age range required on the reservation form')
    )
    require_rut_number = models.BooleanField(
        default=False,
        help_text=_('RUT number required on the reservation form')
    )
    require_hawaii_state_id_or_drivers_license_number = models.BooleanField(
        default=False,
        help_text=_('Hawai’i State ID or Drivers License Number required on the reservation form')
    )
    require_zip_code = models.BooleanField(
        default=False,
        help_text=_('Zip Code required on the reservation form')
    )
    show_zip_code = models.BooleanField(
        default=False,
        help_text=_('Zip Code field shown (optional) on the reservation form. '
                    'Ignored if Zip Code is required')
    )

    key_visual_en = TranslationForeignKey(Image, blank=True, null=True,
                                          on_delete=models.SET_NULL, related_name='+',
                                          verbose_name='English poster')
    key_visual_es = TranslationForeignKey(Image, blank=True, null=True,
                                          on_delete=models.SET_NULL, related_name='+',
                                          verbose_name='Spanish poster')

    safety_tech_doc = TranslationForeignKey(TechnicalDocument, blank=True, null=True,
                                            on_delete=models.SET_NULL, related_name='+',
                                            verbose_name='Safety Technical Doc')

    conduct_tech_doc = TranslationForeignKey(TechnicalDocument, blank=True, null=True,
                                             on_delete=models.SET_NULL, related_name='+',
                                             verbose_name='Conduct Technical Doc')

    liability_tech_doc = TranslationForeignKey(TechnicalDocument, blank=True, null=True,
                                               on_delete=models.SET_NULL, related_name='+',
                                               verbose_name='Liability Technical Doc')
    
    photo_release_form = TranslationForeignKey(TechnicalDocument, blank=True, null=True,
                                               on_delete=models.SET_NULL, related_name='+',
                                               verbose_name='Photo and Publication Release Form')

    # Technical Document Spanish versions
    safety_tech_doc_es = TranslationForeignKey(
        TechnicalDocument, blank=True, null=True, on_delete=models.SET_NULL, related_name='+',
        verbose_name='Spanish Safety Technical Doc')

    conduct_tech_doc_es = TranslationForeignKey(
        TechnicalDocument, blank=True, null=True, on_delete=models.SET_NULL, related_name='+',
        verbose_name='Spanish Conduct Technical Doc')

    liability_tech_doc_es = TranslationForeignKey(
        TechnicalDocument, blank=True, null=True, on_delete=models.SET_NULL, related_name='+',
        verbose_name='Spanish Liability Technical Doc')
    
    photo_release_form_es = TranslationForeignKey(
        TechnicalDocument, blank=True, null=True, on_delete=models.SET_NULL, related_name='+',
        verbose_name='Spanish Photo and Publication Release Form')

    group_safety_tech_doc = TranslationForeignKey(
        TechnicalDocument,
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Group Safety Technical Doc'
    )

    group_liability_tech_doc = TranslationForeignKey(
        TechnicalDocument,
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Group Liability Technical Doc'
    )

    # Technical Document Spanish versions
    group_safety_tech_doc_es = TranslationForeignKey(
        TechnicalDocument,
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Spanish Group Safety Technical Doc'
    )

    group_liability_tech_doc_es = TranslationForeignKey(
        TechnicalDocument,
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name='+',
        verbose_name='Spanish Group Liability Technical Doc'
    )

    restrictions_and_recommendations = TranslationManyToManyField(RestrictionRecommendation, blank=True)

    related_activities = models.ManyToManyField('self', verbose_name='Join with Activities', blank=True)

    showing_list_title = models.CharField(max_length=100, blank=True, null=True)
    showing_list_title_es = models.CharField(max_length=100, blank=True, null=True)

    group_enable = models.BooleanField(
        default=False,
        help_text=_('Enable in group registration')
    )

    contact_emails_notify = models.TextField(
        "Contact Emails To Notify About Reservations Updates",
        blank=True,
        help_text="Comma-separated list of emails to notify about reservations updates."
    )

    enable_waiting_list = models.BooleanField(
        default=False,
        help_text=_('Enable waiting list for this activity')
    )

    check_multiple_reservations = models.BooleanField(
        default=False,
        help_text=_('Notify and block emails with too many reservations in the same showing')
    )

    @property
    def timezone_abbreviation(self):
        timezone_name = self.timezone if self.timezone else settings.TIME_ZONE
        tz = pytz.timezone(timezone_name)
        abbr = tz.localize(datetime.datetime.now(), is_dst=None)
        # Workaround to display CLT timezone no appear in pytz list
        # https://en.wikipedia.org/wiki/List_of_tz_database_time_zones
        if abbr.tzname() == '-03' or abbr.tzname() == '-04':
            return 'CLT'
        return abbr.tzname()

    @property
    def pytz_timezone(self):
        return pytz.timezone(self.timezone if self.timezone else settings.TIME_ZONE)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'activities'

    class Translation:
        excludes = []
        fields = ['name', 'title', 'meeting_point', 'slogan', 'description']

    def get_absolute_url(self):
        return translation_reverse('visits-showings-list', args=[str(self.id if self.is_source() else self.source.id)],
                                   lang=self.lang)

    def get_contact_emails(self):
        """
            Returns a list of contact emails configured for this activity.
            The emails are expected to be stored as a comma-separated string.
        """

        if not self.contact_emails_notify:
            return []
        return [email.strip() for email in self.contact_emails_notify.split(",") if email.strip()]


class ActivityProxy(Activity, TranslationProxyMixin):
    objects = Activity.translation_objects

    def clean(self):
        # Note: For some reason it's not possible to
        # to define clean/validate_unique in TranslationProxyMixin
        # so we have to do this trick, where we add the methods and
        # call into translation proxy mixin.
        self.id_clean()

    class Meta:
        proxy = True
        verbose_name = 'Activity translation'
        verbose_name_plural = 'Activity translations'


class Language(models.Model):
    code = models.CharField(primary_key=True, max_length=10)
    name = models.CharField(max_length=100)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ['name']


class Reservation(models.Model):
    RANGE_UNKNOWN = 'Unknown'
    RANGE_6_12 = '6-12'
    RANGE_13_18 = '13-18'
    RANGE_18_PLUS = '18+'

    AGE_RANGES = [
        (RANGE_UNKNOWN, _('Unknown')),
        (RANGE_6_12, _('6-12 years old')),
        (RANGE_13_18, _('13-18 years old')),
        (RANGE_18_PLUS, _('18+ years old')),
    ]

    code = models.CharField(max_length=50, blank=True)
    showing = models.ForeignKey('Showing', on_delete=models.RESTRICT)
    name = models.CharField(max_length=80, verbose_name=_('Full name'))
    phone = models.CharField(max_length=50, verbose_name=_('Phone'))
    alternative_phone = models.CharField(max_length=50, verbose_name=_('Alternative Phone'), blank=True, null=True)
    email = models.EmailField(verbose_name=_('Email'))
    country = models.CharField(max_length=50, verbose_name=_('Country'))
    language = models.ForeignKey(Language, verbose_name=_('Preferred language'), on_delete=models.RESTRICT, blank=True, null=True)
    n_spaces = models.SmallIntegerField(verbose_name=_('Number of places'))
    created = models.DateTimeField(default=timezone.now)
    last_modified = models.DateTimeField(default=timezone.now)
    rut = models.CharField(_('RUT Number'), max_length=50, blank=True, null=True, default='')

    vehicle_plate = models.CharField(_('Vehicle Plate'), max_length=20, blank=True, null=True)
    hawaii_state_id_or_drivers_license_number = models.CharField(
        _('Hawai’i State ID or Drivers License Number'),
        max_length=255,
        blank=True,
        null=True,
        help_text=_('Hawai’i State ID or Drivers License Number')
    )
    zip_code = models.CharField(_('Zip Code'), max_length=20, blank=True, null=True)

    accept_safety_form = models.BooleanField(verbose_name=_('Accept Safety Form'), default=False)
    accept_disclaimer_form = models.BooleanField(verbose_name=_('Accept Disclaimer Form'), default=False)
    accept_conduct_form = models.BooleanField(verbose_name=_('Accept Conduct Form'), default=False)
    accept_photo_release_form = models.BooleanField(verbose_name=_('Accept Photo and Publication Release Form'), default=False)

    age_range = models.CharField(
        max_length=10,
        choices=AGE_RANGES,
        default='Unknown',
    )

    is_waiting_list = models.BooleanField(default=False, verbose_name=_('Waiting List'))

    attendance_confirmed = models.BooleanField(
        default=False,
        verbose_name=_('Attendance confirmed'),
        help_text=_('Checked after calling the visitor. To say no, cancel the reservation')
    )

    # Null for reservations created before the check-in existed (shown as N/A)
    check_in = models.BooleanField(
        null=True,
        default=False,
        verbose_name=_('Check in'),
        help_text=_('Checked when the visitor arrives at the showing')
    )

    def __str__(self):
        return '{}, {} ({} spaces)'.format(self.email, self.showing,
                                           self.n_spaces)

    def get_safety_tech_doc_url(self):
        if self.language.code == 'es' and self.showing.activity.safety_tech_doc_es and self.showing.activity.safety_tech_doc_es.resource_pdf:
            return self.showing.activity.safety_tech_doc_es.resource_pdf.absolute_url
        elif self.showing.activity.safety_tech_doc and self.showing.activity.safety_tech_doc.resource_pdf:
            return self.showing.activity.safety_tech_doc.resource_pdf.absolute_url
        else:
            return '#'

    def get_conduct_tech_doc_url(self):
        if self.language.code == 'es' and self.showing.activity.conduct_tech_doc_es and self.showing.activity.conduct_tech_doc_es.resource_pdf:
            return self.showing.activity.conduct_tech_doc_es.resource_pdf.absolute_url
        elif self.showing.activity.conduct_tech_doc and self.showing.activity.conduct_tech_doc.resource_pdf:
            return self.showing.activity.conduct_tech_doc.resource_pdf.absolute_url
        else:
            return '#'

    def get_liability_tech_doc_url(self):
        if self.language.code == 'es' and self.showing.activity.liability_tech_doc_es and self.showing.activity.liability_tech_doc_es.resource_pdf:
            return self.showing.activity.liability_tech_doc_es.resource_pdf.absolute_url
        elif self.showing.activity.liability_tech_doc and self.showing.activity.liability_tech_doc.resource_pdf:
            return self.showing.activity.liability_tech_doc.resource_pdf.absolute_url
        else:
            return '#'

    def get_map_url(self):
        if self.showing.activity.map_url:
            return self.showing.activity.map_url
        else:
            return '#'

    @classmethod
    def delete_notification(cls, sender, instance, **kwargs):
        transaction.on_commit(instance.showing.update_spaces_count)

    def get_absolute_url(self):
        return reverse('visits-reservation-update', args=[self.code])

    def save(self, **kwargs):
        skip_waiting_list_calc = kwargs.pop("skip_waiting_list_calc", False)
        self.last_modified = timezone.now()
        
        # If language is None, like for forms that doesn't require the language, then assign the default language from settings
        if self.language is None:
            # Get or create the default language
            self.language, created = Language.objects.get_or_create(
                code=settings.LANGUAGE_CODE,
                defaults={'name': dict(settings.LANGUAGES).get(settings.LANGUAGE_CODE, settings.LANGUAGE_CODE)}
            )

        # Save previous value of is_waiting_list (if it already exists in DB)
        old = Reservation.objects.filter(pk=self.pk).first() if self.pk else None
        activity = self.showing.activity
        total_spaces = self.showing.total_spaces

        # Calculate only confirmed reservations
        confirmed = (
            self.showing.reservation_set
            .filter(is_waiting_list=False)
            .exclude(pk=self.pk)
            .aggregate(Sum("n_spaces"))["n_spaces__sum"]
            or 0
        )

        # Calculate total reserved spaces (including waiting list)
        total_reserved = (
            self.showing.reservation_set
            .exclude(pk=self.pk)
            .aggregate(Sum("n_spaces"))["n_spaces__sum"]
            or 0
        )

        if not skip_waiting_list_calc:
            overbooked = (confirmed + self.n_spaces) > total_spaces

            if overbooked:
                if activity.enable_waiting_list:
                    max_with_waiting = total_spaces + int(total_spaces * 0.5)
                    if total_reserved + self.n_spaces > max_with_waiting:
                        raise ValidationError(_("The waiting list for this activity is full."))
                    self.is_waiting_list = True
                else:
                    raise ValidationError(_("This activity is full and does not allow waiting list."))
            else:
                self.is_waiting_list = False

        super(Reservation, self).save(**kwargs)
        transaction.on_commit(self.showing.update_spaces_count)

        # --- Email sent when the waiting list is changed to confirmed ---
        if old and old.is_waiting_list and not self.is_waiting_list:
            self.send_confirmation_email()

    def get_context(self):
        return {
            'base_url': "{}://{}".format(getattr(settings, "URLS_SCHEME", "https"), Site.objects.get_current().domain),
            'MEDIA_URL': settings.MEDIA_URL,
            'STATIC_URL': settings.STATIC_URL,
            'reservation': self,
            'home': 'http://%s' % Site.objects.get_current().domain,
        }

    def send_confirmation_email(self):
        if self.is_waiting_list:
            return

        if self.showing.private:
            return

        template = loader.get_template('visits/emails/reservation-confirm.html')
        translation.activate(self.language.code)

        html_message = template.render(self.get_context())
        txt_message = html2text.html2text(html_message)

        #  print('DEBUG')
        #  print(_('Reservation confirmation'))
        #  print(html_message)
        #  print('DEBUG')

        send_mail(
            _('Reservation confirmation'),
            txt_message,
            get_default_from_email(),
            [self.email],
            html_message=html_message,
        )

        translation.deactivate()

    def send_reminder_email(self):
        if self.is_waiting_list:
            return

        if self.showing.private:
            return

        template = loader.get_template('visits/emails/reservation-reminder.html')

        translation.activate(self.language.code)

        html_message = template.render(self.get_context())
        txt_message = html2text.html2text(html_message)

        #  print('DEBUG')
        #  print(_('Reservation reminder'))
        #  print(html_message)
        #  print('DEBUG')

        send_mail(
            _('Reservation reminder'),
            txt_message,
            get_default_from_email(),
            [self.email],
            html_message=html_message,
        )

        translation.deactivate()

    def send_deleted_email(self):
        template = loader.get_template('visits/emails/reservation-deleted.html')

        translation.activate(self.language.code)

        html_message = template.render(self.get_context())
        txt_message = html2text.html2text(html_message)

        send_mail(
            _('Reservation deleted'),
            txt_message,
            get_default_from_email(),
            [self.email],
            html_message=html_message,
        )

        translation.deactivate()

    def send_cancelled_team_email(self):
        '''
        Notify the visits team (Activity.contact_emails_notify) that the reservation was cancelled
        '''
        activity = self.showing.activity

        try:
            subject = f"Reservation Cancelled - {activity.name}"
            message = (
                f"The reservation for {self.name} "
                f"on {activity.name} has been cancelled.\n\n"
                f"Reservation details:\n"
                f"Name: {self.name}\n"
                f"Email: {self.email}\n"
                f"Phone: {self.phone}\n"
                f"Number of spaces: {self.n_spaces}\n"
                f"Showing date: {self.showing.start_time.strftime('%Y-%m-%d %H:%M')}\n"
            )
            recipients = activity.get_contact_emails()

            if recipients:  # Only send if there are emails configured
                send_mail(
                    subject,
                    message,
                    settings.DEFAULT_FROM_EMAIL,
                    recipients,
                    fail_silently=False
                )

        except BadHeaderError:
            logger.error("Invalid header found when sending visit team email.")
        except Exception as e:
            logger.error(f"Error sending email to the visits team: {e}")

    def cancel(self, cancelled_by, user=None):
        '''
        Cancel the reservation the same way the visitor does it: notify the
        visits team, notify the visitor and delete the reservation
        '''
        self.send_cancelled_team_email()
        self.send_deleted_email()
        self.log_cancellation(cancelled_by, user)
        self.delete()

    def log_cancellation(self, cancelled_by, user=None):
        '''
        Keep a record of the cancelled reservation, must be called before delete()
        '''
        return ReservationCancellation.objects.create(
            cancelled_by=cancelled_by,
            cancelled_by_user=user,
            reservation_id=self.pk,
            code=self.code,
            name=self.name,
            email=self.email,
            phone=self.phone,
            n_spaces=self.n_spaces,
            is_waiting_list=self.is_waiting_list,
            reservation_created=self.created,
            showing=self.showing,
            activity_name=self.showing.activity.name,
            showing_start_time=self.showing.start_time,
        )

    def get_same_email_reservations(self):
        return self.showing.reservation_set.filter(email__iexact=self.email).order_by('created')

    def check_multiple_reservations(self):
        '''
        Block the email when it has the max reservations in the same showing,
        called when the visitor tries to make one more (see ReservationForm).
        Return True only when the email was blocked now, so the caller sends
        the notifications once
        '''
        count = self.get_same_email_reservations().count()

        if count < get_max_reservations_per_email():
            return False

        dummy_entry, created = BlockList.objects.get_or_create(
            email=self.email.lower(),
            defaults={
                'showing': self.showing,
                'reservations_count': count,
            }
        )

        if created:
            logger.info(
                f"Email {self.email} blocked: {count} reservations in showing {self.showing_id} ({self.showing})"
            )

        return created

    def send_multiple_reservations_email(self):
        template = loader.get_template('visits/emails/reservation-multiple.html')

        translation.activate(self.language.code)

        context = self.get_context()
        context['max_reservations'] = get_max_reservations_per_email()
        html_message = template.render(context)
        txt_message = html2text.html2text(html_message)

        send_mail(
            _('Multiple reservations detected'),
            txt_message,
            get_default_from_email(),
            [self.email],
            html_message=html_message,
        )

        translation.deactivate()

    def send_multiple_reservations_team_email(self, reservations):
        '''
        Notify the visits team that the email has too many reservations in the same showing
        '''
        template = loader.get_template('visits/emails/reservation-multiple-team.html')

        context = self.get_context()
        context['reservations'] = reservations
        html_message = template.render(context)
        txt_message = html2text.html2text(html_message)

        recipients = getattr(
            settings, 'VISITS_MULTIPLE_RESERVATIONS_NOTIFY_EMAILS', [get_default_from_email()]
        )

        try:
            send_mail(
                f"Multiple Reservations Detected - {self.showing.activity.name}",
                txt_message,
                get_default_from_email(),
                recipients,
                html_message=html_message,
            )
        except BadHeaderError:
            # SMTP errors are not caught, so the task can retry
            logger.error("Invalid header found when sending multiple reservations email.")

    def send_updated_email(self):
        template = loader.get_template('visits/emails/reservation-updated.html')

        translation.activate(self.language.code)

        html_message = template.render(self.get_context())
        txt_message = html2text.html2text(html_message)

        send_mail(
            _('Reservation updated'),
            txt_message,
            get_default_from_email(),
            [self.email],
            html_message=html_message,
        )

        translation.deactivate()

    class Meta:
        ordering = ('-created',)


class CancelledBy(models.TextChoices):
    USER = 'user', _('Visitor')
    ADMIN = 'admin', _('Admin')


class ReservationCancellation(models.Model):
    cancelled_by = models.CharField(
        max_length=10,
        choices=CancelledBy.choices,
        verbose_name=_('Cancelled by'),
    )
    cancelled_by_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        verbose_name=_('Cancelled by user'),
    )
    cancelled = models.DateTimeField(default=timezone.now, verbose_name=_('Cancelled'))

    reservation_id = models.IntegerField(verbose_name=_('Reservation ID'))
    code = models.CharField(max_length=50, blank=True)
    name = models.CharField(max_length=80, verbose_name=_('Full name'))
    email = models.EmailField(verbose_name=_('Email'))
    phone = models.CharField(max_length=50, verbose_name=_('Phone'))
    n_spaces = models.SmallIntegerField(verbose_name=_('Number of places'))
    is_waiting_list = models.BooleanField(default=False, verbose_name=_('Waiting List'))
    reservation_created = models.DateTimeField(verbose_name=_('Reservation created'))

    showing = models.ForeignKey('Showing', on_delete=models.SET_NULL, null=True, blank=True)
    activity_name = models.CharField(max_length=100, verbose_name=_('Activity Name'))
    showing_start_time = models.DateTimeField(verbose_name=_('Showing start time'))

    def __str__(self):
        return '{}, {} ({} spaces)'.format(self.email, self.activity_name, self.n_spaces)

    class Meta:
        ordering = ('-cancelled',)
        verbose_name = _('Reservation Cancellation')
        verbose_name_plural = _('Reservation Cancellations')


class BlockList(models.Model):
    '''
    Emails not allowed to make new reservations, e.g. emails detected with
    too many reservations in the same showing
    '''
    email = models.EmailField(unique=True, verbose_name=_('Email'))
    showing = models.ForeignKey('Showing', on_delete=models.SET_NULL, null=True, blank=True)
    reservations_count = models.IntegerField(default=0, verbose_name=_('Reservations count'))
    notes = models.TextField(blank=True, verbose_name=_('Notes'))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_('Created at'))
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_('Updated at'))

    def __str__(self):
        return self.email

    def save(self, **kwargs):
        self.email = self.email.lower()
        super(BlockList, self).save(**kwargs)

    @classmethod
    def is_blocked(cls, email):
        return cls.objects.filter(email__iexact=email).exists()

    class Meta:
        ordering = ('-created_at',)
        verbose_name = _('Block List')
        verbose_name_plural = _('Block List')


class Showing(models.Model):
    activity = TranslationForeignKey('Activity', related_name='showings', on_delete=models.RESTRICT)
    start_time = models.DateTimeField()
    end_time = models.DateTimeField(blank=True, null=True,
                                    help_text='If left empty will be calculated from the activity '
                                              'duration')
    private = models.BooleanField(default=False,
                                  help_text='Whether the showing if private.')
    offered_languages = models.ManyToManyField('Language')
    max_spaces_per_reservation = models.SmallIntegerField(default=0,
                                                          help_text='Maximum number of spaces per reservation')

    total_spaces = models.IntegerField(help_text='Total number of seats '
                                                 '(based on selected activity)', blank=True)
    free_spaces = models.IntegerField(help_text='Current number of available '
                                                'seats (based on current resevations)', blank=True)

    @property
    def pytz_timezone(self):
        return self.activity.pytz_timezone

    @property
    def start_date_tz(self):
        return self.start_time.astimezone(self.pytz_timezone)

    @property
    def end_date_tz(self):
        return self.end_time.astimezone(self.pytz_timezone)

    def __str__(self):
        return '{} — {} {}'.format(
            self.activity,
            self.start_date_tz.strftime('%Y-%m-%d %H:%M'),
            self.activity.timezone_abbreviation
        )

    def get_absolute_url(self):
        return reverse('visits-reservation-create', args=[self.pk])

    def get_report_url(self):
        return reverse('visits-showings-reports-detail', args=[self.pk])

    def get_activity(self):
        '''
        Return the activity in the current language
        '''
        return Activity.objects.fallback(translation.get_language()).filter(
            pk=self.activity.pk).get()

    def save(self, **kwargs):
        if self.total_spaces is None:
            self.total_spaces = self.activity.max_participants

        if self.free_spaces is None:
            self.free_spaces = self.total_spaces

        if not self.end_time and self.activity.duration:
            self.end_time = self.start_time + self.activity.duration

        super(Showing, self).save(**kwargs)
        transaction.on_commit(self.update_spaces_count)

    def check_in_count(self):
        '''
        Number of visitors (spaces) that checked in, None if no reservation
        has check-in information (showings created before the check-in existed)
        '''
        result = self.reservation_set.filter(is_waiting_list=False).aggregate(
            with_check_in=Count('pk', filter=Q(check_in__isnull=False)),
            checked_in=Sum('n_spaces', filter=Q(check_in=True)),
        )
        if not result['with_check_in']:
            return None
        return result['checked_in'] or 0

    def update_spaces_count(self):
        '''
        Update the number of free_seats, called in Reservation.save()
        '''
        reserved_spaces = self.reservation_set.filter(is_waiting_list=False).aggregate(
            Sum('n_spaces')
        )['n_spaces__sum'] or 0
        free_spaces = self.total_spaces - reserved_spaces

        # We use "update" so as not to trigger signals
        Showing.objects.filter(pk=self.pk).update(free_spaces=free_spaces)

    class Meta:
        ordering = ('-start_time',)


class GroupReservation(models.Model):
    code = models.CharField(max_length=50, blank=True)
    name = models.CharField(max_length=100, verbose_name=_('Name'))
    email = models.EmailField(verbose_name=_('email address'))
    phone = models.CharField(verbose_name=_('phone'), max_length=15, blank=True, null=True)
    guests = models.TextField(verbose_name=_('guests'), blank=True, null=True)
    location = models.ForeignKey(
        Activity,
        on_delete=models.CASCADE,
        verbose_name=_('Location'),
        # Todo: not allow blank an null
        blank=True,
        null=True
    )
    accept_safety_form = models.BooleanField(verbose_name=_('Accept Safety Form'), default=False)
    accept_disclaimer_form = models.BooleanField(verbose_name=_('Accept Disclaimer Form'), default=False)

    def __str__(self):
        return f"{self.name}"

    class Meta:
        verbose_name = _('Group Reservation')
        verbose_name_plural = _('Group Reservations')


def generate_code(sender, instance, raw, **kwargs):
    '''
    Done as signal in post_save as the PK used is assigned by the DB after
    the save
    '''
    if raw:
        return

    if instance.code == '':
        # Generate code
        hashids = Hashids(alphabet=settings.HASHIDS_ALPHABET,
                          salt=settings.HASHIDS_SALT, min_length=5)
        instance.code = hashids.encrypt(instance.pk)
        instance.save()


post_save.connect(generate_code, sender=Reservation)
post_save.connect(generate_code, sender=GroupReservation)
post_delete.connect(Reservation.delete_notification, sender=Reservation)


def update_showing_timezones():
    # Iterate over all Showing objects
    for showing in Showing.objects.all():
        # Get the timezone associated with the activity of the current showing
        activity_timezone = showing.activity.pytz_timezone

        # If start_time is not None, localize it to the activity's timezone
        if showing.start_time is not None:
            showing.start_time = activity_timezone.localize(showing.start_time)

        # If end_time is not None, localize it to the activity's timezone
        if showing.end_time is not None:
            showing.end_time = activity_timezone.localize(showing.end_time)

        # Save the changes to the Showing object
        showing.save()
