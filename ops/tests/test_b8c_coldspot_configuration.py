"""B8C: append-only istorija konfiguracije ColdSpot mernih pozicija."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from accounts.models import User
from ops.cold_spot_config import list_configuration_events, snapshot_cold_spot
from ops.models import (
    ColdSpot,
    ColdSpotConfigurationEvent,
    TaskOccurrence,
    TemperatureDutyObligation,
)
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.temperatures import (
    create_measurement_position,
    seed_default_cold_spots,
    record_temperature,
    set_cold_spot_active,
    update_cold_spot_config,
)
from ops.temperature_duty import ensure_temperature_duty_obligations
from organizations.archiving import archive_organization
from organizations.models import Industry, Organization, Room

NOW = datetime(2026, 11, 27, 10, 35, tzinfo=BELGRADE)
TODAY = NOW.date()


class B8CColdSpotConfigurationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='B8C Org',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.other = Organization.objects.create(
            name='B8C Other',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.owner = User.objects.create_user(
            username='b8c-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
            first_name='Odgovorno',
            last_name='Lice',
        )
        self.staff = User.objects.create_user(
            username='b8c-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.other_owner = User.objects.create_user(
            username='b8c-other-owner',
            password='test-pass',
            organization=self.other,
            role=User.Role.OWNER,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        with patch('django.utils.timezone.now', return_value=NOW):
            seed_default_cold_spots(self.org)
            seed_default_cold_spots(self.other)
        self.room = self.org.rooms.order_by('sort_order', 'pk').first()
        self.spot = (
            ColdSpot.objects.filter(organization=self.org, is_active=True)
            .order_by('sort_order', 'pk')
            .first()
        )
        self.other_spot = (
            ColdSpot.objects.filter(organization=self.other, is_active=True)
            .order_by('sort_order', 'pk')
            .first()
        )

    def _events(self, spot=None):
        spot = spot or self.spot
        return list(
            ColdSpotConfigurationEvent.objects.filter(
                organization=self.org,
                cold_spot=spot,
            ).order_by('pk')
        )

    def test_create_position_records_created(self):
        before = ColdSpotConfigurationEvent.objects.filter(organization=self.org).count()
        spot = create_measurement_position(
            self.org,
            self.owner,
            'Nova vitrina',
            room=self.room,
            when=NOW,
        )
        events = ColdSpotConfigurationEvent.objects.filter(
            organization=self.org,
            cold_spot=spot,
            event_type=ColdSpotConfigurationEvent.EventType.CREATED,
        )
        self.assertEqual(events.count(), 1)
        ev = events.get()
        self.assertEqual(ev.actor_id, self.owner.pk)
        self.assertEqual(ev.source, ColdSpotConfigurationEvent.Source.USER)
        self.assertEqual(ev.changes['label']['new'], 'Nova vitrina')
        self.assertIsNone(ev.changes['label']['previous'])
        self.assertEqual(
            ColdSpotConfigurationEvent.objects.filter(organization=self.org).count(),
            before + 1,
        )

    def test_threshold_change_records_diff_and_requires_reason(self):
        with self.assertRaises(ValidationError):
            update_cold_spot_config(
                self.org,
                self.owner,
                self.spot,
                temp_min_c=Decimal('0.0'),
                temp_max_c=Decimal('5.0'),
                when=NOW,
            )
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            temp_min_c=Decimal('0.0'),
            temp_max_c=Decimal('5.0'),
            reason='Usklađivanje sa HACCP planom',
            when=NOW,
        )
        ev = (
            ColdSpotConfigurationEvent.objects
            .filter(
                cold_spot=self.spot,
                event_type=ColdSpotConfigurationEvent.EventType.UPDATED,
            )
            .latest('pk')
        )
        self.assertEqual(ev.reason, 'Usklađivanje sa HACCP planom')
        self.assertIn('temp_max_c', ev.changes)
        self.assertEqual(ev.changes['temp_max_c']['new'], '5.0')
        self.assertNotIn('monitoring_enabled', ev.changes)

    def test_monitoring_change_requires_reason(self):
        with self.assertRaises(ValidationError):
            update_cold_spot_config(
                self.org,
                self.owner,
                self.spot,
                monitoring_enabled=True,
                when=NOW,
            )
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            monitoring_enabled=True,
            reason='Priprema za IoT',
            when=NOW,
        )
        ev = ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).latest('pk')
        self.assertEqual(ev.changes['monitoring_enabled']['previous'], False)
        self.assertEqual(ev.changes['monitoring_enabled']['new'], True)

    def test_deactivate_reactivate(self):
        with self.assertRaises(ValidationError):
            set_cold_spot_active(
                self.org, self.owner, self.spot, is_active=False, when=NOW,
            )
        set_cold_spot_active(
            self.org,
            self.owner,
            self.spot,
            is_active=False,
            when=NOW,
            reason='Servis',
        )
        de = ColdSpotConfigurationEvent.objects.filter(
            cold_spot=self.spot,
            event_type=ColdSpotConfigurationEvent.EventType.DEACTIVATED,
        ).latest('pk')
        self.assertEqual(de.reason, 'Servis')
        set_cold_spot_active(
            self.org, self.owner, self.spot, is_active=True, when=NOW,
        )
        ac = ColdSpotConfigurationEvent.objects.filter(
            cold_spot=self.spot,
            event_type=ColdSpotConfigurationEvent.EventType.ACTIVATED,
        ).latest('pk')
        self.assertEqual(ac.changes['is_active']['new'], True)

    def test_label_and_room_change(self):
        other_room = Room.objects.create(
            organization=self.org,
            name='Magacin B8C',
            sort_order=99,
        )
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            label='Preimenovana',
            room=other_room,
            when=NOW,
        )
        ev = ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).latest('pk')
        self.assertEqual(ev.event_type, ColdSpotConfigurationEvent.EventType.UPDATED)
        self.assertEqual(ev.changes['label']['new'], 'Preimenovana')
        self.assertEqual(ev.changes['room_id']['new'], other_room.pk)
        self.assertIn('room_name', ev.changes)

    def test_multi_field_one_event(self):
        before = ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).count()
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            label='Multi',
            temp_min_c=Decimal('1.0'),
            temp_max_c=Decimal('6.0'),
            monitoring_enabled=True,
            reason='Jedna akcija',
            when=NOW,
        )
        after = ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).count()
        self.assertEqual(after, before + 1)
        ev = ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).latest('pk')
        self.assertIn('label', ev.changes)
        self.assertIn('temp_min_c', ev.changes)
        self.assertIn('monitoring_enabled', ev.changes)

    def test_save_without_changes_no_event(self):
        snap = snapshot_cold_spot(self.spot)
        before = ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).count()
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            label=self.spot.label,
            monitoring_enabled=self.spot.monitoring_enabled,
            expected_interval_minutes=self.spot.expected_interval_minutes,
            when=NOW,
        )
        self.assertEqual(
            ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).count(),
            before,
        )
        self.spot.refresh_from_db()
        self.assertEqual(snapshot_cold_spot(self.spot), snap)

    def test_system_ensure_created_has_no_fake_actor(self):
        org = Organization.objects.create(
            name='B8C System',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        with patch('django.utils.timezone.now', return_value=NOW):
            spots = seed_default_cold_spots(org)
        ev = ColdSpotConfigurationEvent.objects.filter(
            organization=org,
            cold_spot=spots[0],
            event_type=ColdSpotConfigurationEvent.EventType.CREATED,
        ).first()
        self.assertIsNotNone(ev)
        self.assertIsNone(ev.actor_id)
        self.assertEqual(ev.source, ColdSpotConfigurationEvent.Source.SYSTEM)

    def test_tenant_isolation(self):
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            temp_min_c=Decimal('0.0'),
            temp_max_c=Decimal('4.0'),
            reason='granice',
            when=NOW,
        )
        foreign = list_configuration_events(self.other, self.spot)
        self.assertEqual(foreign, [])
        with self.assertRaises(ValidationError):
            update_cold_spot_config(
                self.org,
                self.owner,
                self.other_spot,
                label='hack',
                when=NOW,
            )
        self.client.force_login(self.owner)
        page = self.client.get(reverse('settings_section', args=['temperatura']))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Istorija promena')
        self.assertContains(page, f'history-spot-{self.spot.pk}')
        self.assertNotContains(page, f'history-spot-{self.other_spot.pk}')
        self.assertFalse(
            ColdSpotConfigurationEvent.objects.filter(
                organization=self.other,
                cold_spot=self.spot,
            ).exists()
        )

    def test_staff_cannot_configure(self):
        with self.assertRaises(PermissionDenied):
            update_cold_spot_config(
                self.org,
                self.staff,
                self.spot,
                label='ne',
                when=NOW,
            )

    def test_rollback_keeps_config_unchanged(self):
        original_max = self.spot.temp_max_c
        before = ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).count()
        with patch(
            'ops.cold_spot_config.record_configuration_event',
            side_effect=RuntimeError('audit fail'),
        ):
            with self.assertRaises(RuntimeError):
                update_cold_spot_config(
                    self.org,
                    self.owner,
                    self.spot,
                    temp_min_c=Decimal('0.0'),
                    temp_max_c=Decimal('3.0'),
                    reason='fail',
                    when=NOW,
                )
        self.spot.refresh_from_db()
        self.assertEqual(self.spot.temp_max_c, original_max)
        self.assertEqual(
            ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).count(),
            before,
        )

    def test_append_only_update_delete_blocked(self):
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            label='Zaštita',
            when=NOW,
        )
        ev = ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).latest('pk')
        with self.assertRaises(ValidationError):
            ev.reason = 'izmena'
            ev.save()
        with self.assertRaises(ValidationError):
            ColdSpotConfigurationEvent.objects.filter(pk=ev.pk).update(reason='x')
        with self.assertRaises(ValidationError):
            ColdSpotConfigurationEvent.objects.filter(pk=ev.pk).bulk_update(
                [ev], ['reason'],
            )
        with self.assertRaises(ValidationError):
            ev.delete()
        with self.assertRaises(ValidationError):
            ColdSpotConfigurationEvent.objects.filter(pk=ev.pk).delete()
        self.assertTrue(
            ColdSpotConfigurationEvent.objects.filter(pk=ev.pk).exists()
        )

    def test_history_survives_archive_and_config_blocked(self):
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            label='Pre arhive',
            when=NOW,
        )
        ev_pk = (
            ColdSpotConfigurationEvent.objects
            .filter(cold_spot=self.spot)
            .latest('pk')
            .pk
        )
        ensure_occurrences(self.org, today=TODAY)
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        for spot in ColdSpot.objects.filter(organization=self.org, is_active=True):
            record_temperature(self.org, self.owner, spot, '4.0', when=NOW)
        TaskOccurrence.objects.filter(
            organization=self.org,
            status=TaskOccurrence.Status.OPEN,
        ).update(due_at=NOW + timedelta(hours=8))
        archive_organization(
            self.org, self.owner, reason='Sezona', now=NOW,
        )
        self.org.refresh_from_db()
        self.assertTrue(self.org.is_archived)
        self.assertTrue(
            ColdSpotConfigurationEvent.objects.filter(pk=ev_pk).exists()
        )
        with self.assertRaises(ValidationError):
            update_cold_spot_config(
                self.org,
                self.owner,
                self.spot,
                label='Posle arhive',
                when=NOW,
            )
        rows = list_configuration_events(self.org, self.spot)
        self.assertTrue(any(r.pk == ev_pk for r in rows))

    def test_locked_t1_evidence_preserved_on_limit_change(self):
        ensure_occurrences(self.org, today=TODAY)
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        reading = record_temperature(
            self.org, self.owner, self.spot, Decimal('5.0'), when=NOW,
        )
        obl = TemperatureDutyObligation.objects.get(
            organization=self.org,
            work_date=TODAY,
            cold_spot=self.spot,
        )
        self.assertEqual(obl.satisfied_reading_id, reading.pk)
        frozen_min = obl.evidence_min_c
        frozen_max = obl.evidence_max_c
        frozen_mode = obl.evidence_mode
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            temp_min_c=Decimal('6.0'),
            temp_max_c=Decimal('10.0'),
            monitoring_enabled=True,
            reason='posle dokaza',
            when=NOW,
        )
        obl.refresh_from_db()
        reading.refresh_from_db()
        self.assertEqual(obl.evidence_min_c, frozen_min)
        self.assertEqual(obl.evidence_max_c, frozen_max)
        self.assertEqual(obl.evidence_mode, frozen_mode)
        self.assertEqual(reading.min_c, frozen_min)
        self.assertEqual(reading.max_c, frozen_max)

    def test_deactivate_before_first_ensure_keeps_obligation(self):
        set_cold_spot_active(
            self.org,
            self.owner,
            self.spot,
            is_active=False,
            when=NOW,
            reason='pre ensure',
        )
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(
                organization=self.org,
                work_date=TODAY,
                cold_spot=self.spot,
            ).exists()
        )

    def test_settings_ui_shows_history(self):
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            temp_min_c=Decimal('0.0'),
            temp_max_c=Decimal('5.0'),
            reason='Usklađivanje sa HACCP planom',
            when=NOW,
        )
        self.client.force_login(self.owner)
        page = self.client.get(reverse('settings_section', args=['temperatura']))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Istorija promena')
        self.assertContains(page, 'Izmena konfiguracije')
        self.assertContains(page, 'Usklađivanje sa HACCP planom')
        self.assertContains(page, 'Odgovorno Lice')
        self.assertContains(page, 'Maksimalna temperatura')


class B8CConcurrentConfigTests(TransactionTestCase):
    def setUp(self):
        self.industry, _ = Industry.objects.get_or_create(
            code='kafic',
            defaults={'name': 'Kafić'},
        )
        self.org = Organization.objects.create(
            name='B8C Conc',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.owner = User.objects.create_user(
            username='b8c-conc-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        seed_default_cold_spots(self.org)
        self.spot = ColdSpot.objects.filter(organization=self.org).first()

    def test_repeated_identical_updates_are_idempotent(self):
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            temp_min_c=Decimal('1.0'),
            temp_max_c=Decimal('7.0'),
            reason='prvi',
            when=NOW,
        )
        count = ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).count()
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            temp_min_c=Decimal('1.0'),
            temp_max_c=Decimal('7.0'),
            reason='ponovo',
            when=NOW,
        )
        self.assertEqual(
            ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).count(),
            count,
        )

    def test_atomic_rollback_on_audit_failure(self):
        with patch(
            'ops.cold_spot_config.record_configuration_event',
            side_effect=RuntimeError('boom'),
        ):
            with self.assertRaises(RuntimeError):
                update_cold_spot_config(
                    self.org,
                    self.owner,
                    self.spot,
                    label='Neće ostati',
                    when=NOW,
                )
        self.spot.refresh_from_db()
        self.assertNotEqual(self.spot.label, 'Neće ostati')
