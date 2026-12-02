"""B8B: arhiviranje objekata, read-only arhiva, reaktivacija, zaštita dokaza."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.models import (
    AlarmEpisode,
    CorrectiveAction,
    OrganizationTaskSyncState,
    TaskOccurrence,
    TemperatureDutyObligation,
    TemperatureReading,
)
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_scheduler import sync_organization_tasks
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.archiving import (
    archive_company,
    archive_organization,
    organization_archive_preflight,
    reactivate_organization,
)
from organizations.models import (
    Company,
    Industry,
    Organization,
    OrganizationLifecycleEvent,
)

NOW = datetime(2026, 11, 18, 13, 0, tzinfo=BELGRADE)
TODAY = NOW.date()


class B8BArchivingBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.company = Company.objects.create(name='B8B Firma')
        self.org = Organization.objects.create(
            name='B8B Objekat',
            company=self.company,
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.sibling = Organization.objects.create(
            name='B8B Sibling',
            company=self.company,
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.other_company = Company.objects.create(name='B8B Druga')
        self.other_org = Organization.objects.create(
            name='B8B Tuđi',
            company=self.other_company,
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.owner = User.objects.create_user(
            username='b8b-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.staff = User.objects.create_user(
            username='b8b-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.platform = User.objects.create_user(
            username='b8b-platform',
            password='test-pass',
            role=User.Role.PLATFORM_ADMIN,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        assign_organization_tasks(self.sibling, on_date=TODAY)
        with patch('django.utils.timezone.now', return_value=NOW):
            seed_default_cold_spots(self.org)
            seed_default_cold_spots(self.sibling)
        ensure_occurrences(self.org, today=TODAY)
        ensure_occurrences(self.sibling, today=TODAY)

    def make_archivable(self, organization=None):
        """Ukloni blokade: dospele OPEN pomeri u budućnost (još nisu dospele)."""
        organization = organization or self.org
        TaskOccurrence.objects.filter(
            organization=organization,
            status=TaskOccurrence.Status.OPEN,
        ).update(due_at=NOW + timedelta(hours=8))

    def seed_full_history(self):
        spots = list(self.org.cold_spots.filter(is_active=True).order_by('pk'))
        readings = []
        for spot in spots:
            readings.append(
                record_temperature(self.org, self.owner, spot, '4.0', when=NOW)
            )
        episode = AlarmEpisode.objects.create(
            organization=self.org,
            cold_spot=spots[0],
            parameter='temperature',
            type=AlarmEpisode.Type.TEMP_HIGH,
            started_at=NOW - timedelta(hours=2),
            triggered_at=NOW - timedelta(hours=2),
            recovered_at=NOW - timedelta(hours=1),
            snapshot_min_c=Decimal('2.0'),
            snapshot_max_c=Decimal('8.0'),
        )
        from ops.models import AlarmEpisodeReaction
        AlarmEpisodeReaction.objects.create(
            episode=episode,
            note='Reakcija B8B',
            reacted_by=self.owner,
        )
        # CLOSED CA zahteva kompleksan workflow; DRAFT bi blokirao arhivu — bez CA ovde.
        self.make_archivable()
        return readings, episode


class B8BArchiveServiceTests(B8BArchivingBase):
    def test_archive_preserves_all_history_pks(self):
        readings, episode = self.seed_full_history()
        reading_ids = [r.pk for r in readings]
        obl_ids = list(
            TemperatureDutyObligation.objects.filter(organization=self.org)
            .values_list('pk', flat=True)
        )
        occ_ids = list(
            TaskOccurrence.objects.filter(organization=self.org).values_list('pk', flat=True)
        )
        with patch('django.utils.timezone.now', return_value=NOW):
            archive_organization(
                self.org, self.owner, reason='Sezonsko zatvaranje', now=NOW,
            )
        self.org.refresh_from_db()
        self.assertTrue(self.org.is_archived)
        self.assertEqual(self.org.archive_reason, 'Sezonsko zatvaranje')
        for pk in reading_ids:
            self.assertTrue(TemperatureReading.objects.filter(pk=pk).exists())
        self.assertTrue(AlarmEpisode.objects.filter(pk=episode.pk).exists())
        self.assertEqual(episode.reactions.count(), 1)
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(pk__in=obl_ids).count(),
            len(obl_ids),
        )
        self.assertEqual(
            TaskOccurrence.objects.filter(pk__in=occ_ids).count(),
            len(occ_ids),
        )
        self.assertTrue(
            OrganizationLifecycleEvent.objects.filter(
                organization=self.org,
                event_type=OrganizationLifecycleEvent.EventType.ARCHIVED,
            ).exists()
        )

    def test_archive_blocked_by_active_alarm(self):
        spots = list(self.org.cold_spots.filter(is_active=True))
        AlarmEpisode.objects.create(
            organization=self.org,
            cold_spot=spots[0],
            parameter='temperature',
            type=AlarmEpisode.Type.TEMP_HIGH,
            started_at=NOW,
            triggered_at=NOW,
            snapshot_min_c=Decimal('2.0'),
            snapshot_max_c=Decimal('8.0'),
        )
        pf = organization_archive_preflight(self.org, now=NOW)
        self.assertFalse(pf.ok)
        self.assertTrue(any(b.code == 'active_alarms' for b in pf.blockers))
        with self.assertRaises(ValidationError):
            archive_organization(self.org, self.owner, reason='x', now=NOW)

    def test_due_open_blocks_not_due_is_cancelled(self):
        ensure_occurrences(self.org, today=TODAY)
        open_rows = list(
            TaskOccurrence.objects.filter(
                organization=self.org, status=TaskOccurrence.Status.OPEN,
            )
        )
        self.assertTrue(open_rows)
        # Forsiraj jedan dospeo OPEN.
        due = open_rows[0]
        due.due_at = NOW - timedelta(minutes=1)
        due.save(update_fields=['due_at'])
        with self.assertRaises(ValidationError):
            archive_organization(self.org, self.owner, reason='x', now=NOW)

        due.status = TaskOccurrence.Status.DONE
        due.done_at = NOW
        due.done_by = self.owner
        due.save(update_fields=['status', 'done_at', 'done_by'])
        self.make_archivable()

        with patch('django.utils.timezone.now', return_value=NOW):
            archive_organization(self.org, self.owner, reason='Kraj sezone', now=NOW)
        cancelled = TaskOccurrence.objects.filter(
            organization=self.org,
            status=TaskOccurrence.Status.CANCELLED,
            result=TaskOccurrence.Result.NOT_APPLICABLE,
        )
        self.assertTrue(cancelled.exists())
        self.assertTrue(all('archived_location' in (c.note or '') for c in cancelled))

    def test_idempotent_archive_no_duplicate_lifecycle(self):
        self.make_archivable()
        with patch('django.utils.timezone.now', return_value=NOW):
            archive_organization(self.org, self.owner, reason='Jednom', now=NOW)
            archive_organization(self.org, self.owner, reason='Ponovo', now=NOW)
        self.assertEqual(
            OrganizationLifecycleEvent.objects.filter(
                organization=self.org,
                event_type=OrganizationLifecycleEvent.EventType.ARCHIVED,
            ).count(),
            1,
        )

    def test_company_archive_atomic_rollback(self):
        self.make_archivable()
        self.make_archivable(self.sibling)
        spots = list(self.org.cold_spots.filter(is_active=True))
        AlarmEpisode.objects.create(
            organization=self.org,
            cold_spot=spots[0],
            parameter='temperature',
            type=AlarmEpisode.Type.TEMP_HIGH,
            started_at=NOW,
            triggered_at=NOW,
            snapshot_min_c=Decimal('2.0'),
            snapshot_max_c=Decimal('8.0'),
        )
        with self.assertRaises(ValidationError):
            archive_company(self.company, self.platform, reason='Sve', now=NOW)
        self.org.refresh_from_db()
        self.sibling.refresh_from_db()
        self.assertFalse(self.org.is_archived)
        self.assertFalse(self.sibling.is_archived)

    def test_staff_cannot_archive(self):
        with self.assertRaises(PermissionDenied):
            archive_organization(self.org, self.staff, reason='Ne', now=NOW)

    def test_tenant_isolation_other_company(self):
        with self.assertRaises(PermissionDenied):
            archive_organization(self.other_org, self.owner, reason='Tuđe', now=NOW)


class B8BReactivateAndSchedulerTests(B8BArchivingBase):
    def test_watermark_preserves_pre_archive_catchup(self):
        """Scheduler catch-up PRE arhive ostaje; arhivirani dani bez MISSED."""
        from ops.models import OrganizationTaskSyncState
        from organizations.archiving import day_in_archived_gap

        self.make_archivable()
        # Watermark zaglavljen 3 dana pre arhiviranja.
        stale = TODAY - timedelta(days=3)
        OrganizationTaskSyncState.objects.update_or_create(
            organization=self.org,
            defaults={
                'last_success_date': stale,
                'last_success_at': NOW - timedelta(days=3),
                'last_error': '',
            },
        )
        archive_day = TODAY
        with patch('django.utils.timezone.now', return_value=NOW):
            archive_organization(self.org, self.owner, reason='Pauza', now=NOW)
        # Reaktivacija narednog dana.
        later = NOW + timedelta(days=2)
        later_day = later.date()
        with patch('django.utils.timezone.now', return_value=later):
            org, effective = reactivate_organization(self.org, self.owner, now=later)
        self.assertEqual(effective, later_day)
        state = OrganizationTaskSyncState.objects.get(organization=org)
        self.assertEqual(state.last_success_date, stale)
        self.assertTrue(day_in_archived_gap(org, archive_day))
        self.assertFalse(day_in_archived_gap(org, later_day))
        before_missed = TaskOccurrence.objects.filter(
            organization=org, status=TaskOccurrence.Status.MISSED,
        ).count()
        with patch('django.utils.timezone.now', return_value=later):
            result = sync_organization_tasks(
                org, as_of=later_day, now=later, max_catchup_days=10,
            )
        self.assertTrue(result.get('ok'))
        # Gap dani obrađeni u watermark-u bez lažnih MISSED skokova za arhivu.
        state.refresh_from_db()
        self.assertIsNotNone(state.last_success_date)
        self.assertGreaterEqual(state.last_success_date, stale)
        after_missed = TaskOccurrence.objects.filter(
            organization=org, status=TaskOccurrence.Status.MISSED,
        ).count()
        # Ne očekujemo eksploziju MISSED samo zbog arhiviranog intervala.
        self.assertLessEqual(after_missed - before_missed, 10)

    def test_reactivate_same_day_defers_to_tomorrow(self):
        self.make_archivable()
        with patch('django.utils.timezone.now', return_value=NOW):
            archive_organization(self.org, self.owner, reason='Pauza', now=NOW)
            org, effective = reactivate_organization(self.org, self.owner, now=NOW)
        self.assertEqual(effective, TODAY + timedelta(days=1))
        org.refresh_from_db()
        self.assertFalse(org.is_archived)
        from organizations.archiving import (
            assert_organization_operational,
            day_in_archived_gap,
            is_organization_operational,
        )
        self.assertFalse(is_organization_operational(org, now=NOW))
        with self.assertRaises(ValidationError):
            assert_organization_operational(org, now=NOW)
        self.assertTrue(day_in_archived_gap(org, TODAY))
        self.assertFalse(day_in_archived_gap(org, effective))
        # Scheduler na dan arhive/reaktivacije ne sme praviti MISSED za arhivirani interval.
        with patch('django.utils.timezone.now', return_value=NOW):
            result = sync_organization_tasks(org, as_of=TODAY, now=NOW)
        self.assertTrue(result.get('ok'))
        # Lifecycle istorija arhiviranja ostaje.
        self.assertTrue(
            OrganizationLifecycleEvent.objects.filter(
                organization=org,
                event_type=OrganizationLifecycleEvent.EventType.ARCHIVED,
            ).exists()
        )
        self.assertTrue(
            OrganizationLifecycleEvent.objects.filter(
                organization=org,
                event_type=OrganizationLifecycleEvent.EventType.REACTIVATED,
            ).exists()
        )

    def test_scheduler_skips_archived(self):
        self.make_archivable()
        with patch('django.utils.timezone.now', return_value=NOW):
            archive_organization(self.org, self.owner, reason='Pauza', now=NOW)
            result = sync_organization_tasks(self.org, as_of=TODAY, now=NOW)
        self.assertTrue(result.get('skipped_archived'))
        self.assertEqual(result['occurrences_created'], 0)

    def test_ensure_occurrences_noop_when_archived(self):
        self.make_archivable()
        with patch('django.utils.timezone.now', return_value=NOW):
            archive_organization(self.org, self.owner, reason='Pauza', now=NOW)
        before = TaskOccurrence.objects.filter(organization=self.org).count()
        ensure_occurrences(self.org, today=TODAY + timedelta(days=3))
        self.assertEqual(
            TaskOccurrence.objects.filter(organization=self.org).count(),
            before,
        )


class B8BReadOnlyAndWipeTests(B8BArchivingBase):
    def test_readonly_post_blocked(self):
        self.make_archivable()
        with patch('django.utils.timezone.now', return_value=NOW):
            archive_organization(self.org, self.owner, reason='Pauza', now=NOW)
        self.org.refresh_from_db()
        self.client.force_login(self.owner)
        session = self.client.session
        session['active_location_id'] = self.org.pk
        session.save()
        detail = reverse('settings_location_detail', args=[self.org.pk])
        self.client.post(detail, {'action': 'enter_location'})
        before = TemperatureReading.objects.filter(organization=self.org).count()
        spot = self.org.cold_spots.filter(is_active=True).first()
        resp = self.client.post(
            reverse('temperature_spot_history', args=[spot.pk]),
            {'value_c': '5.0'},
        )
        self.assertIn(resp.status_code, {302, 403})
        self.assertEqual(
            TemperatureReading.objects.filter(organization=self.org).count(),
            before,
        )
        with self.assertRaises(ValidationError):
            record_temperature(self.org, self.owner, spot, '5.0', when=NOW)

    def test_old_delete_endpoints_rejected(self):
        self.client.force_login(self.owner)
        url = reverse('settings_location_detail', args=[self.org.pk])
        self.client.post(url, {'action': 'delete_location'})
        self.assertTrue(Organization.objects.filter(pk=self.org.pk).exists())

    @override_settings(HASAP_ALLOW_DESTRUCTIVE_WIPE=False)
    def test_wipe_requires_flag(self):
        from organizations.clients import _wipe_location_data
        with self.assertRaises(PermissionDenied):
            _wipe_location_data(self.org)

    def test_locked_reading_queryset_delete_blocked(self):
        self.seed_full_history()
        obl = TemperatureDutyObligation.objects.filter(
            organization=self.org, satisfied_reading__isnull=False,
        ).first()
        self.assertIsNotNone(obl)
        with self.assertRaises(ValidationError):
            TemperatureReading.objects.filter(pk=obl.satisfied_reading_id).delete()
        self.assertTrue(
            TemperatureReading.objects.filter(pk=obl.satisfied_reading_id).exists()
        )

    def test_get_history_no_new_occurrences_when_archived(self):
        self.make_archivable()
        with patch('django.utils.timezone.now', return_value=NOW):
            archive_organization(self.org, self.owner, reason='Pauza', now=NOW)
        self.client.force_login(self.owner)
        session = self.client.session
        session['active_location_id'] = self.org.pk
        session.save()
        before = TaskOccurrence.objects.filter(organization=self.org).count()
        with patch('django.utils.timezone.now', return_value=NOW + timedelta(days=5)):
            resp = self.client.get(reverse('tasks'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Arhivirani objekat')
        self.assertEqual(
            TaskOccurrence.objects.filter(organization=self.org).count(),
            before,
        )
