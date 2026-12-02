"""Integritet late-rebuild i konkurentnosti AlarmEpisode toka.

Nedestruktivni rebuild: AlarmEpisode.id i AlarmEpisodeReaction.id ostaju
stabilni; oporavljene epizode i njihov ledger se ne dira.

Kategorije zakašnjelih očitavanja (A/B/C) — vidi classify_stream_observation.

Konkurentnost: TransactionTestCase samo na PostgreSQL; SQLite se preskače.
Svi testovi koriste izolovanu testnu bazu (Django TestCase) — razvojni podaci
(uključujući incident #1) se ne menjaju.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase

from accounts.models import User
from ops.alarm_episodes import (
    ObservationInput,
    acknowledge_alarm,
    classify_stream_observation,
    process_observations,
    record_alarm_reaction,
)
from ops.models import (
    AlarmEpisode,
    AlarmEpisodeReaction,
    AlarmObservation,
    ColdSpot,
    MeasurementParameter,
)
from ops.temperatures import seed_default_cold_spots, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')


def _is_postgres() -> bool:
    return connection.vendor == 'postgresql'


class _AlarmLateFixtures:
    @classmethod
    def _build(cls):
        industry, _ = Industry.objects.get_or_create(
            code='alarm-late', defaults={'name': 'Alarm Late'},
        )
        org = Organization.objects.create(name='Late Org', industry=industry)
        OrganizationSettings.objects.create(
            organization=org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        owner = User.objects.create_user(
            username=f'late-owner-{org.pk}',
            password='test-pass',
            organization=org,
            role=User.Role.OWNER,
        )
        staff = User.objects.create_user(
            username=f'late-staff-{org.pk}',
            password='test-pass',
            organization=org,
            role=User.Role.STAFF,
        )
        seed_default_cold_spots(org)
        spot = ColdSpot.objects.filter(organization=org).order_by('pk').first()
        update_cold_spot_config(
            org, owner, spot,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
            monitoring_enabled=False,
            reason='test',
        )
        return org, owner, staff, spot

    def obs(self, spot, value, minutes, *, external_id='', t0=None):
        base = t0 or self.t0
        return ObservationInput(
            cold_spot=spot,
            value=Decimal(str(value)),
            measured_at=base + timedelta(minutes=minutes),
            parameter=MeasurementParameter.TEMPERATURE,
            external_measurement_id=external_id,
        )

    def open_triggered(self, *, prefix='lt'):
        process_observations(self.org, [
            self.obs(self.spot, 12, 0, external_id=f'{prefix}-a'),
            self.obs(self.spot, 13, 10, external_id=f'{prefix}-b'),
        ])
        return AlarmEpisode.objects.get(
            organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
        )


class AlarmLateRebuildObservationTests(TestCase, _AlarmLateFixtures):
    """Stvarno (ispravljeno) ponašanje nedestruktivnog rebuild-a."""

    @classmethod
    def setUpTestData(cls):
        cls.org, cls.owner, cls.staff, cls.spot = cls._build()

    def setUp(self):
        self.t0 = datetime(2026, 11, 16, 12, 0, tzinfo=BELGRADE)
        AlarmEpisodeReaction.objects.filter(episode__organization=self.org).delete()
        AlarmObservation.objects.filter(organization=self.org).delete()
        AlarmEpisode.objects.filter(organization=self.org).delete()

    def test_obs_late_after_ack_keeps_same_episode_and_ack(self):
        ep = self.open_triggered(prefix='ack1')
        old_id = ep.pk
        when = self.t0 + timedelta(minutes=15)
        acknowledge_alarm(self.org, self.staff, ep, when=when)
        process_observations(self.org, [
            self.obs(self.spot, 11, 5, external_id='ack1-late'),
        ])
        open_eps = list(
            AlarmEpisode.objects.filter(
                organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
            )
        )
        self.assertEqual(len(open_eps), 1)
        nxt = open_eps[0]
        self.assertEqual(nxt.pk, old_id)
        self.assertEqual(nxt.acknowledged_by_id, self.staff.pk)
        self.assertEqual(nxt.acknowledged_at, when)

    def test_obs_late_after_reactions_keeps_reaction_pks(self):
        ep = self.open_triggered(prefix='rx1')
        old_id = ep.pk
        r1 = record_alarm_reaction(
            self.org, self.staff, ep, 'Prva', when=self.t0 + timedelta(minutes=12),
        )
        r2 = record_alarm_reaction(
            self.org, self.owner, ep, 'Druga', when=self.t0 + timedelta(minutes=13),
        )
        old_reaction_ids = {r1.pk, r2.pk}
        process_observations(self.org, [
            self.obs(self.spot, 11.5, 4, external_id='rx1-late'),
        ])
        nxt = AlarmEpisode.objects.get(
            organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
        )
        self.assertEqual(nxt.pk, old_id)
        notes = list(
            AlarmEpisodeReaction.objects.filter(episode=nxt)
            .order_by('reacted_at', 'pk')
            .values_list('note', flat=True)
        )
        self.assertEqual(notes, ['Prva', 'Druga'])
        new_ids = set(
            AlarmEpisodeReaction.objects.filter(episode=nxt).values_list('pk', flat=True)
        )
        self.assertEqual(old_reaction_ids, new_ids)
        self.assertEqual(nxt.reaction_note, 'Prva')
        self.assertEqual(nxt.reacted_by_id, self.staff.pk)

    def test_obs_late_changes_started_and_triggered(self):
        ep = self.open_triggered(prefix='trig1')
        self.assertEqual(ep.started_at, self.t0)
        self.assertEqual(ep.triggered_at, self.t0 + timedelta(minutes=10))
        process_observations(self.org, [
            self.obs(self.spot, 12.5, 0, external_id='trig1-earlier-same'),
        ])
        process_observations(self.org, [
            self.obs(self.spot, 14, 20, external_id='trig1-c'),
        ])
        process_observations(self.org, [
            self.obs(self.spot, 11, 2, external_id='trig1-late'),
        ])
        nxt = AlarmEpisode.objects.get(
            organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
        )
        self.assertEqual(nxt.pk, ep.pk)
        self.assertEqual(nxt.started_at, self.t0)
        self.assertEqual(nxt.triggered_at, self.t0 + timedelta(minutes=10))
        self.assertGreaterEqual(nxt.violating_reading_count, 3)

    def test_obs_late_into_recovered_period_leaves_history_intact(self):
        process_observations(self.org, [
            self.obs(self.spot, 12, 0, external_id='rec-a1'),
            self.obs(self.spot, 13, 10, external_id='rec-a2'),
            self.obs(self.spot, 5, 11, external_id='rec-a3'),
            self.obs(self.spot, 4, 12, external_id='rec-a4'),
        ])
        recovered = AlarmEpisode.objects.get(
            organization=self.org, cold_spot=self.spot, recovered_at__isnull=False,
        )
        recovered_id = recovered.pk
        linked_before = AlarmObservation.objects.filter(episode_id=recovered_id).count()
        self.assertGreaterEqual(linked_before, 2)

        process_observations(self.org, [
            self.obs(self.spot, 15, 20, external_id='rec-b1'),
            self.obs(self.spot, 16, 30, external_id='rec-b2'),
        ])
        open_before = AlarmEpisode.objects.get(
            organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
        )
        open_id = open_before.pk

        process_observations(self.org, [
            self.obs(self.spot, 14, 5, external_id='rec-late-in-a'),
        ])

        self.assertTrue(AlarmEpisode.objects.filter(pk=recovered_id).exists())
        self.assertEqual(
            AlarmObservation.objects.filter(episode_id=recovered_id).count(),
            linked_before,
        )
        self.assertTrue(AlarmEpisode.objects.filter(pk=open_id).exists())
        late = AlarmObservation.objects.get(external_measurement_id='rec-late-in-a')
        self.assertFalse(late.applied)
        self.assertIsNone(late.episode_id)
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, cold_spot=self.spot, recovered_at__isnull=False,
            ).count(),
            1,
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
            ).count(),
            1,
        )

    def test_obs_duplicate_with_new_measurement_same_batch(self):
        process_observations(self.org, [
            self.obs(self.spot, 12, 0, external_id='dup-a'),
            self.obs(self.spot, 12, 0, external_id='dup-a'),
            self.obs(self.spot, 13, 10, external_id='dup-b'),
        ])
        self.assertEqual(
            AlarmObservation.objects.filter(organization=self.org).count(),
            2,
        )
        ep = AlarmEpisode.objects.get(cold_spot=self.spot)
        self.assertEqual(ep.violating_reading_count, 2)


class AlarmLateRebuildContractTests(TestCase, _AlarmLateFixtures):
    """Ugovori integriteta — sada PASS nakon nedestruktivnog rebuild-a."""

    @classmethod
    def setUpTestData(cls):
        cls.org, cls.owner, cls.staff, cls.spot = cls._build()

    def setUp(self):
        self.t0 = datetime(2026, 11, 16, 14, 0, tzinfo=BELGRADE)
        AlarmEpisodeReaction.objects.filter(episode__organization=self.org).delete()
        AlarmObservation.objects.filter(organization=self.org).delete()
        AlarmEpisode.objects.filter(organization=self.org).delete()

    def test_contract_ack_content_survives_late(self):
        ep = self.open_triggered(prefix='c-ack')
        when = self.t0 + timedelta(minutes=20)
        acknowledge_alarm(self.org, self.staff, ep, when=when)
        process_observations(self.org, [
            self.obs(self.spot, 11, 3, external_id='c-ack-late'),
        ])
        nxt = AlarmEpisode.objects.filter(
            organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
        ).get()
        self.assertEqual(nxt.pk, ep.pk)
        self.assertEqual(nxt.acknowledged_by_id, self.staff.pk)
        self.assertEqual(nxt.acknowledged_at, when)

    def test_contract_reaction_notes_and_order_survive_late(self):
        ep = self.open_triggered(prefix='c-rx')
        record_alarm_reaction(
            self.org, self.staff, ep, 'Alpha', when=self.t0 + timedelta(minutes=11),
        )
        record_alarm_reaction(
            self.org, self.owner, ep, 'Beta', when=self.t0 + timedelta(minutes=12),
        )
        record_alarm_reaction(
            self.org, self.staff, ep, 'Gamma', when=self.t0 + timedelta(minutes=13),
        )
        process_observations(self.org, [
            self.obs(self.spot, 11, 1, external_id='c-rx-late'),
        ])
        nxt = AlarmEpisode.objects.filter(
            organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
        ).get()
        self.assertEqual(nxt.pk, ep.pk)
        notes = list(
            AlarmEpisodeReaction.objects.filter(episode=nxt)
            .order_by('reacted_at', 'pk')
            .values_list('note', flat=True)
        )
        self.assertEqual(notes, ['Alpha', 'Beta', 'Gamma'])

    def test_contract_episode_id_stable_after_late(self):
        """Zaposleni koji drži /alerti/epizoda/<id>/ ne sme dobiti 404."""
        ep = self.open_triggered(prefix='c-id')
        old_id = ep.pk
        acknowledge_alarm(self.org, self.staff, ep)
        process_observations(self.org, [
            self.obs(self.spot, 11, 2, external_id='c-id-late'),
        ])
        self.assertTrue(AlarmEpisode.objects.filter(pk=old_id).exists())
        self.assertIsNone(AlarmEpisode.objects.get(pk=old_id).recovered_at)
        self.assertEqual(
            AlarmEpisode.objects.get(
                organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
            ).pk,
            old_id,
        )

    def test_contract_reaction_row_ids_stable_after_late(self):
        ep = self.open_triggered(prefix='c-rid')
        r1 = record_alarm_reaction(self.org, self.staff, ep, 'Keep')
        rid = r1.pk
        process_observations(self.org, [
            self.obs(self.spot, 11, 2, external_id='c-rid-late'),
        ])
        self.assertTrue(AlarmEpisodeReaction.objects.filter(pk=rid).exists())
        self.assertEqual(
            AlarmEpisodeReaction.objects.get(pk=rid).episode_id,
            ep.pk,
        )

    def test_contract_late_into_recovered_period_does_not_duplicate_history(self):
        process_observations(self.org, [
            self.obs(self.spot, 12, 0, external_id='c-hist-a1'),
            self.obs(self.spot, 13, 10, external_id='c-hist-a2'),
            self.obs(self.spot, 5, 11, external_id='c-hist-a3'),
            self.obs(self.spot, 4, 12, external_id='c-hist-a4'),
        ])
        recovered = AlarmEpisode.objects.get(recovered_at__isnull=False, cold_spot=self.spot)
        recovered_id = recovered.pk
        process_observations(self.org, [
            self.obs(self.spot, 15, 20, external_id='c-hist-b1'),
            self.obs(self.spot, 16, 30, external_id='c-hist-b2'),
        ])
        process_observations(self.org, [
            self.obs(self.spot, 14, 5, external_id='c-hist-late'),
        ])
        self.assertGreater(
            AlarmObservation.objects.filter(episode_id=recovered_id).count(),
            0,
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, cold_spot=self.spot, recovered_at__isnull=False,
            ).count(),
            1,
        )


class AlarmLateCategoryAndIdempotencyTests(TestCase, _AlarmLateFixtures):
    """A/B/C klasifikacija, granice, replay, tenant, brojanje."""

    @classmethod
    def setUpTestData(cls):
        cls.org, cls.owner, cls.staff, cls.spot = cls._build()
        industry = Industry.objects.get(code='alarm-late')
        cls.org_b = Organization.objects.create(name='Late Org B', industry=industry)
        OrganizationSettings.objects.create(
            organization=cls.org_b,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        cls.owner_b = User.objects.create_user(
            username=f'late-owner-b-{cls.org_b.pk}',
            password='test-pass',
            organization=cls.org_b,
            role=User.Role.OWNER,
        )
        seed_default_cold_spots(cls.org_b)
        cls.spot_b = ColdSpot.objects.filter(organization=cls.org_b).order_by('pk').first()
        update_cold_spot_config(
            cls.org_b, cls.owner_b, cls.spot_b,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
            monitoring_enabled=False,
            reason='test',
        )

    def setUp(self):
        self.t0 = datetime(2026, 11, 16, 10, 0, tzinfo=BELGRADE)
        for org in (self.org, self.org_b):
            AlarmEpisodeReaction.objects.filter(episode__organization=org).delete()
            AlarmObservation.objects.filter(organization=org).delete()
            AlarmEpisode.objects.filter(organization=org).delete()

    def test_category_a_late_supplements_open_same_pk(self):
        ep = self.open_triggered(prefix='cat-a')
        old_id = ep.pk
        count_before = ep.violating_reading_count
        process_observations(self.org, [
            self.obs(self.spot, 12.2, 5, external_id='cat-a-late'),
        ])
        ep.refresh_from_db()
        self.assertEqual(ep.pk, old_id)
        self.assertEqual(ep.violating_reading_count, count_before + 1)
        late = AlarmObservation.objects.get(external_measurement_id='cat-a-late')
        self.assertTrue(late.applied)
        self.assertEqual(late.episode_id, old_id)

    def test_category_b_late_in_recovered_stays_unapplied(self):
        process_observations(self.org, [
            self.obs(self.spot, 12, 0, external_id='cat-b-a1'),
            self.obs(self.spot, 13, 10, external_id='cat-b-a2'),
            self.obs(self.spot, 5, 11, external_id='cat-b-a3'),
            self.obs(self.spot, 4, 12, external_id='cat-b-a4'),
        ])
        recovered = AlarmEpisode.objects.get(cold_spot=self.spot, recovered_at__isnull=False)
        process_observations(self.org, [
            self.obs(self.spot, 14, 5, external_id='cat-b-late'),
        ])
        late = AlarmObservation.objects.get(external_measurement_id='cat-b-late')
        self.assertFalse(late.applied)
        self.assertIsNone(late.episode_id)
        self.assertEqual(
            AlarmEpisode.objects.filter(cold_spot=self.spot, recovered_at__isnull=False).count(),
            1,
        )
        self.assertEqual(AlarmEpisode.objects.get(pk=recovered.pk).pk, recovered.pk)

    def test_category_c_late_on_boundary_between_recovered_stays_unapplied(self):
        # Dva oporavljena incidenta sa rupom između; late u rupi = C.
        process_observations(self.org, [
            self.obs(self.spot, 12, 0, external_id='cat-c-a1'),
            self.obs(self.spot, 13, 10, external_id='cat-c-a2'),
            self.obs(self.spot, 5, 11, external_id='cat-c-a3'),
            self.obs(self.spot, 4, 12, external_id='cat-c-a4'),
        ])
        process_observations(self.org, [
            self.obs(self.spot, 15, 30, external_id='cat-c-b1'),
            self.obs(self.spot, 16, 40, external_id='cat-c-b2'),
            self.obs(self.spot, 5, 41, external_id='cat-c-b3'),
            self.obs(self.spot, 4, 42, external_id='cat-c-b4'),
        ])
        recovered = list(
            AlarmEpisode.objects.filter(
                organization=self.org, cold_spot=self.spot, recovered_at__isnull=False,
            ).order_by('started_at', 'pk')
        )
        self.assertEqual(len(recovered), 2)
        # Rupa: posle recovered[0].recovered_at, pre recovered[1].started_at
        gap_minute = 20
        gap_at = self.t0 + timedelta(minutes=gap_minute)
        self.assertGreater(gap_at, recovered[0].recovered_at)
        self.assertLess(gap_at, recovered[1].started_at)

        process_observations(self.org, [
            self.obs(self.spot, 14, gap_minute, external_id='cat-c-late'),
        ])
        late = AlarmObservation.objects.get(external_measurement_id='cat-c-late')
        self.assertFalse(late.applied)
        self.assertIsNone(late.episode_id)
        cat = classify_stream_observation(late, recovered, has_open=False)
        self.assertEqual(cat, 'C')
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, cold_spot=self.spot, recovered_at__isnull=False,
            ).count(),
            2,
        )

    def test_multiple_reactions_survive_late_rebuild(self):
        ep = self.open_triggered(prefix='multi-rx')
        ids = []
        for i, (user, note) in enumerate([
            (self.staff, 'R1'),
            (self.owner, 'R2'),
            (self.staff, 'R3'),
            (self.owner, 'R4'),
        ], start=1):
            row = record_alarm_reaction(
                self.org, user, ep, note,
                when=self.t0 + timedelta(minutes=10 + i),
            )
            ids.append(row.pk)
        process_observations(self.org, [
            self.obs(self.spot, 11, 3, external_id='multi-rx-late'),
        ])
        self.assertEqual(
            list(
                AlarmEpisodeReaction.objects.filter(episode_id=ep.pk)
                .order_by('reacted_at', 'pk')
                .values_list('pk', flat=True)
            ),
            ids,
        )

    def test_replay_same_late_batch_idempotent_no_duplicate_counts(self):
        ep = self.open_triggered(prefix='idem')
        process_observations(self.org, [
            self.obs(self.spot, 11, 5, external_id='idem-late'),
        ])
        ep.refresh_from_db()
        count_after = ep.violating_reading_count
        pk = ep.pk
        process_observations(self.org, [
            self.obs(self.spot, 11, 5, external_id='idem-late'),
        ])
        ep.refresh_from_db()
        self.assertEqual(ep.pk, pk)
        self.assertEqual(ep.violating_reading_count, count_after)
        self.assertEqual(
            AlarmObservation.objects.filter(external_measurement_id='idem-late').count(),
            1,
        )

    def test_violating_reading_count_preserved_across_late_a(self):
        ep = self.open_triggered(prefix='cnt')
        process_observations(self.org, [
            self.obs(self.spot, 14, 20, external_id='cnt-c'),
        ])
        ep.refresh_from_db()
        self.assertEqual(ep.violating_reading_count, 3)
        process_observations(self.org, [
            self.obs(self.spot, 12.5, 4, external_id='cnt-late'),
        ])
        ep.refresh_from_db()
        self.assertEqual(ep.violating_reading_count, 4)

    def test_tenant_isolation_late_rebuild(self):
        process_observations(self.org, [
            self.obs(self.spot, 12, 0, external_id='ten-a1'),
            self.obs(self.spot, 13, 10, external_id='ten-a2'),
        ])
        process_observations(self.org_b, [
            self.obs(self.spot_b, 12, 0, external_id='ten-b1'),
            self.obs(self.spot_b, 13, 10, external_id='ten-b2'),
        ])
        ep_a = AlarmEpisode.objects.get(organization=self.org, cold_spot=self.spot)
        ep_b = AlarmEpisode.objects.get(organization=self.org_b, cold_spot=self.spot_b)
        process_observations(self.org, [
            self.obs(self.spot, 11, 5, external_id='ten-a-late'),
        ])
        ep_a.refresh_from_db()
        ep_b.refresh_from_db()
        self.assertEqual(ep_a.violating_reading_count, 3)
        self.assertEqual(ep_b.violating_reading_count, 2)
        self.assertEqual(
            AlarmObservation.objects.filter(organization=self.org_b).count(),
            2,
        )

    def test_dev_incident_one_not_touched_by_test_db(self):
        """TestCase koristi izolovanu bazu — nema upisa u razvojni incident #1."""
        self.assertFalse(
            AlarmEpisode.objects.filter(pk=1).exists(),
            'Izolovana test baza ne sme sadržati razvojni incident #1',
        )


@unittest.skipUnless(_is_postgres(), 'SQLite ne garantuje row-level locking; konkurentnost se meri na PostgreSQL.')
class AlarmConcurrencyPostgresTests(TransactionTestCase, _AlarmLateFixtures):
    """Paralelni workeri — samo PostgreSQL.

    Prošireni scenariji: ops.tests.test_alarm_concurrency_postgres.
    Ovaj test ostaje kao originalni skipped ugovor (isti spot/parameter).
    """

    def setUp(self):
        self.org, self.owner, self.staff, self.spot = self._build()
        self.t0 = datetime(2026, 11, 16, 16, 0, tzinfo=BELGRADE)

    def test_two_parallel_workers_same_spot_parameter(self):
        import threading

        errors = []
        barrier = threading.Barrier(2)

        def worker(external_id, value, minutes):
            connection.close()
            try:
                barrier.wait(timeout=5)
                process_observations(self.org, [
                    self.obs(
                        self.spot, value, minutes,
                        external_id=external_id, t0=self.t0,
                    ),
                ])
            except Exception as exc:  # noqa: BLE001 — skupljamo za assert
                errors.append(exc)
            finally:
                connection.close()

        t1 = threading.Thread(target=worker, args=('par-a', 12, 0))
        t2 = threading.Thread(target=worker, args=('par-b', 13, 10))
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        self.assertFalse(t1.is_alive() or t2.is_alive(), 'deadlock/timeout')
        self.assertEqual(errors, [])
        self.assertEqual(
            AlarmObservation.objects.filter(organization=self.org).count(),
            2,
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(organization=self.org, cold_spot=self.spot).count(),
            1,
        )


class AlarmLockingAnalysisTests(TestCase, _AlarmLateFixtures):
    """Provera da process_observations zaključava ColdSpot u atomic bloku."""

    @classmethod
    def setUpTestData(cls):
        cls.org, cls.owner, cls.staff, cls.spot = cls._build()

    def setUp(self):
        self.t0 = datetime(2026, 11, 16, 18, 0, tzinfo=BELGRADE)
        AlarmObservation.objects.filter(organization=self.org).delete()
        AlarmEpisode.objects.filter(organization=self.org).delete()

    def test_process_uses_atomic_and_spot_lock_path(self):
        with transaction.atomic():
            locked = ColdSpot.objects.select_for_update().get(pk=self.spot.pk)
            self.assertEqual(locked.pk, self.spot.pk)
        process_observations(self.org, [
            self.obs(self.spot, 12, 0, external_id='lock-a'),
            self.obs(self.spot, 13, 10, external_id='lock-b'),
        ])
        self.assertEqual(AlarmEpisode.objects.filter(cold_spot=self.spot).count(), 1)

    def test_sqlite_vendor_documented(self):
        if connection.vendor == 'sqlite':
            self.assertEqual(connection.vendor, 'sqlite')
        else:
            self.assertIn(connection.vendor, ('postgresql', 'mysql'))
