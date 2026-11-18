from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.models import ColdSpot, ColdSpotThresholdAudit, TemperatureReading
from ops.temperatures import (
    ensure_cold_spots,
    limits_for_spot,
    open_alerts,
    record_temperature,
    update_cold_spot_config,
)
from organizations.models import Industry, Organization, OrganizationSettings


class ColdSpotConfigTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='coldspot-cfg', name='ColdSpot Cfg')
        cls.org_a = Organization.objects.create(name='Objekt A', industry=industry)
        cls.org_b = Organization.objects.create(name='Objekt B', industry=industry)
        OrganizationSettings.objects.create(
            organization=cls.org_a,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
            alarms_enabled=True,
        )
        OrganizationSettings.objects.create(
            organization=cls.org_b,
            temp_min_c=Decimal('0.0'),
            temp_max_c=Decimal('4.0'),
            alarms_enabled=True,
        )
        cls.owner_a = User.objects.create_user(
            username='cfg-owner-a',
            password='test-pass',
            organization=cls.org_a,
            role=User.Role.OWNER,
        )
        cls.staff_a = User.objects.create_user(
            username='cfg-staff-a',
            password='test-pass',
            organization=cls.org_a,
            role=User.Role.STAFF,
        )
        cls.owner_b = User.objects.create_user(
            username='cfg-owner-b',
            password='test-pass',
            organization=cls.org_b,
            role=User.Role.OWNER,
        )
        cls.admin = User.objects.create_user(
            username='cfg-platform',
            password='test-pass',
            role=User.Role.PLATFORM_ADMIN,
        )
        ensure_cold_spots(cls.org_a)
        ensure_cold_spots(cls.org_b)
        cls.spot_a1, cls.spot_a2 = list(
            ColdSpot.objects.filter(organization=cls.org_a).order_by('sort_order', 'pk')[:2]
        )
        cls.spot_b1 = ColdSpot.objects.filter(organization=cls.org_b).order_by('sort_order', 'pk').first()

    def _spot_payload(self, spot, **fields):
        prefix = f's{spot.pk}-'
        payload = {
            'action': 'save_spot',
            'spot_id': str(spot.pk),
            f'{prefix}expected_interval_minutes': str(
                fields.pop('expected_interval_minutes', spot.expected_interval_minutes)
            ),
            f'{prefix}alarm_tolerance_minutes': str(
                fields.pop('alarm_tolerance_minutes', spot.alarm_tolerance_minutes)
            ),
            f'{prefix}recovery_good_readings': str(
                fields.pop('recovery_good_readings', spot.recovery_good_readings)
            ),
            f'{prefix}missing_reading_threshold_minutes': str(
                fields.pop(
                    'missing_reading_threshold_minutes',
                    spot.missing_reading_threshold_minutes,
                )
            ),
        }
        if fields.get('monitoring_enabled', spot.monitoring_enabled):
            payload[f'{prefix}monitoring_enabled'] = 'on'
        if 'temp_min_c' in fields:
            if fields['temp_min_c'] is not None:
                payload[f'{prefix}temp_min_c'] = str(fields['temp_min_c'])
        elif spot.temp_min_c is not None:
            payload[f'{prefix}temp_min_c'] = str(spot.temp_min_c)
        if 'temp_max_c' in fields:
            if fields['temp_max_c'] is not None:
                payload[f'{prefix}temp_max_c'] = str(fields['temp_max_c'])
        elif spot.temp_max_c is not None:
            payload[f'{prefix}temp_max_c'] = str(spot.temp_max_c)
        for key, value in fields.items():
            if key in (
                'temp_min_c',
                'temp_max_c',
                'monitoring_enabled',
                'expected_interval_minutes',
                'alarm_tolerance_minutes',
                'recovery_good_readings',
                'missing_reading_threshold_minutes',
            ):
                continue
            payload[f'{prefix}{key}'] = value
        return payload

    def test_different_limits_for_two_spots_same_org(self):
        update_cold_spot_config(
            self.org_a,
            self.owner_a,
            self.spot_a1,
            temp_min_c=Decimal('-18.0'),
            temp_max_c=Decimal('-15.0'),
        )
        update_cold_spot_config(
            self.org_a,
            self.owner_a,
            self.spot_a2,
            temp_min_c=Decimal('0.0'),
            temp_max_c=Decimal('4.0'),
        )
        self.assertEqual(
            limits_for_spot(self.org_a, self.spot_a1)[:2],
            (Decimal('-18.0'), Decimal('-15.0')),
        )
        self.assertEqual(
            limits_for_spot(self.org_a, self.spot_a2)[:2],
            (Decimal('0.0'), Decimal('4.0')),
        )
        cold = record_temperature(self.org_a, self.staff_a, self.spot_a1, Decimal('-16.0'))
        chill = record_temperature(self.org_a, self.staff_a, self.spot_a2, Decimal('2.0'))
        self.assertTrue(cold.is_within_limits)
        self.assertEqual(cold.min_c, Decimal('-18.0'))
        self.assertEqual(cold.max_c, Decimal('-15.0'))
        self.assertTrue(chill.is_within_limits)
        self.assertEqual(chill.min_c, Decimal('0.0'))
        self.assertEqual(chill.max_c, Decimal('4.0'))

    def test_fallback_to_organization_settings(self):
        self.assertIsNone(self.spot_a1.temp_min_c)
        self.assertIsNone(self.spot_a1.temp_max_c)
        self.assertEqual(
            limits_for_spot(self.org_a, self.spot_a1)[:2],
            (Decimal('2.0'), Decimal('8.0')),
        )
        reading = record_temperature(self.org_a, self.staff_a, self.spot_a1, Decimal('5.0'))
        self.assertTrue(reading.is_within_limits)
        self.assertEqual(reading.min_c, Decimal('2.0'))
        self.assertEqual(reading.max_c, Decimal('8.0'))

    def test_invalid_limits_rejected(self):
        with self.assertRaises(ValidationError):
            update_cold_spot_config(
                self.org_a,
                self.owner_a,
                self.spot_a1,
                temp_min_c=Decimal('8.0'),
                temp_max_c=Decimal('2.0'),
            )
        self.spot_a1.refresh_from_db()
        self.assertIsNone(self.spot_a1.temp_min_c)
        self.assertIsNone(self.spot_a1.temp_max_c)

        with self.assertRaises(ValidationError):
            update_cold_spot_config(
                self.org_a,
                self.owner_a,
                self.spot_a1,
                temp_min_c=Decimal('3.0'),
                temp_max_c=None,
            )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ColdSpot.objects.filter(pk=self.spot_a1.pk).update(
                    temp_min_c=Decimal('10.0'),
                    temp_max_c=Decimal('1.0'),
                )

    def test_staff_cannot_change_thresholds(self):
        with self.assertRaises(PermissionDenied):
            update_cold_spot_config(
                self.org_a,
                self.staff_a,
                self.spot_a1,
                temp_min_c=Decimal('-2.0'),
                temp_max_c=Decimal('2.0'),
            )
        self.client.force_login(self.staff_a)
        response = self.client.post(
            reverse('settings_section', args=['temperatura']),
            self._spot_payload(
                self.spot_a1,
                temp_min_c=Decimal('-2.0'),
                temp_max_c=Decimal('2.0'),
            ),
        )
        self.assertEqual(response.status_code, 403)
        self.spot_a1.refresh_from_db()
        self.assertIsNone(self.spot_a1.temp_min_c)

    def test_owner_and_platform_admin_can_configure(self):
        update_cold_spot_config(
            self.org_a,
            self.owner_a,
            self.spot_a1,
            temp_min_c=Decimal('1.0'),
            temp_max_c=Decimal('5.0'),
        )
        self.spot_a1.refresh_from_db()
        self.assertEqual(self.spot_a1.temp_min_c, Decimal('1.0'))

        self.client.force_login(self.admin)
        session = self.client.session
        session['platform_org_id'] = self.org_a.pk
        session.save()
        response = self.client.post(
            reverse('settings_section', args=['temperatura']) + f'?objekat={self.org_a.pk}',
            self._spot_payload(
                self.spot_a2,
                temp_min_c=Decimal('-20.0'),
                temp_max_c=Decimal('-10.0'),
                expected_interval_minutes=10,
                monitoring_enabled=True,
            ),
        )
        self.assertEqual(response.status_code, 302)
        self.spot_a2.refresh_from_db()
        self.assertEqual(self.spot_a2.temp_min_c, Decimal('-20.0'))
        self.assertEqual(self.spot_a2.temp_max_c, Decimal('-10.0'))
        self.assertTrue(self.spot_a2.monitoring_enabled)
        self.assertEqual(self.spot_a2.expected_interval_minutes, 10)

    def test_tenant_isolation(self):
        with self.assertRaises(ValidationError):
            update_cold_spot_config(
                self.org_a,
                self.owner_a,
                self.spot_b1,
                temp_min_c=Decimal('1.0'),
                temp_max_c=Decimal('3.0'),
            )
        with self.assertRaises(PermissionDenied):
            update_cold_spot_config(
                self.org_b,
                self.owner_a,
                self.spot_b1,
                temp_min_c=Decimal('1.0'),
                temp_max_c=Decimal('3.0'),
            )
        self.client.force_login(self.owner_a)
        response = self.client.post(
            reverse('settings_section', args=['temperatura']),
            self._spot_payload(
                self.spot_b1,
                temp_min_c=Decimal('1.0'),
                temp_max_c=Decimal('3.0'),
            ),
        )
        self.assertEqual(response.status_code, 404)
        self.spot_b1.refresh_from_db()
        self.assertIsNone(self.spot_b1.temp_min_c)

    def test_threshold_audit_trail(self):
        update_cold_spot_config(
            self.org_a,
            self.owner_a,
            self.spot_a1,
            temp_min_c=Decimal('-5.0'),
            temp_max_c=Decimal('0.0'),
        )
        audit = ColdSpotThresholdAudit.objects.get(cold_spot=self.spot_a1)
        self.assertIsNone(audit.old_min_c)
        self.assertIsNone(audit.old_max_c)
        self.assertEqual(audit.new_min_c, Decimal('-5.0'))
        self.assertEqual(audit.new_max_c, Decimal('0.0'))
        self.assertEqual(audit.changed_by_id, self.owner_a.pk)
        self.assertEqual(audit.organization_id, self.org_a.pk)
        self.assertIsNotNone(audit.changed_at)

        before_count = ColdSpotThresholdAudit.objects.count()
        update_cold_spot_config(
            self.org_a,
            self.owner_a,
            self.spot_a1,
            expected_interval_minutes=7,
        )
        self.assertEqual(ColdSpotThresholdAudit.objects.count(), before_count)

        update_cold_spot_config(
            self.org_a,
            self.owner_a,
            self.spot_a1,
            temp_min_c=Decimal('-4.0'),
            temp_max_c=Decimal('1.0'),
        )
        latest = ColdSpotThresholdAudit.objects.filter(cold_spot=self.spot_a1).order_by('-pk').first()
        self.assertEqual(latest.old_min_c, Decimal('-5.0'))
        self.assertEqual(latest.old_max_c, Decimal('0.0'))
        self.assertEqual(latest.new_min_c, Decimal('-4.0'))
        self.assertEqual(latest.new_max_c, Decimal('1.0'))

    def test_historical_readings_preserved_after_limit_change(self):
        reading = record_temperature(self.org_a, self.staff_a, self.spot_a1, Decimal('5.0'))
        self.assertEqual(reading.min_c, Decimal('2.0'))
        self.assertEqual(reading.max_c, Decimal('8.0'))
        self.assertTrue(reading.is_within_limits)

        update_cold_spot_config(
            self.org_a,
            self.owner_a,
            self.spot_a1,
            temp_min_c=Decimal('6.0'),
            temp_max_c=Decimal('10.0'),
        )
        reading.refresh_from_db()
        self.assertEqual(reading.min_c, Decimal('2.0'))
        self.assertEqual(reading.max_c, Decimal('8.0'))
        self.assertTrue(reading.is_within_limits)
        self.assertEqual(reading.value_c, Decimal('5.0'))

        newer = record_temperature(self.org_a, self.staff_a, self.spot_a1, Decimal('5.0'))
        self.assertFalse(newer.is_within_limits)
        self.assertEqual(newer.min_c, Decimal('6.0'))
        self.assertEqual(newer.max_c, Decimal('10.0'))

    def test_monitoring_config_does_not_create_false_offline_alarms(self):
        update_cold_spot_config(
            self.org_a,
            self.owner_a,
            self.spot_a1,
            monitoring_enabled=True,
            expected_interval_minutes=1,
            alarm_tolerance_minutes=0,
            recovery_good_readings=1,
            missing_reading_threshold_minutes=1,
        )
        # Bez današnjih merenja: samo postojeći „Nema današnjeg merenja“, bez IoT offline tipa.
        alerts = open_alerts(self.org_a)
        missing = [a for a in alerts if a['open'] and a.get('reading_id') is None]
        self.assertTrue(missing)
        self.assertTrue(all(a['title'] == 'Nema današnjeg merenja' for a in missing))
        self.assertFalse(any('offline' in (a['title'] + a['detail']).lower() for a in alerts))
        self.assertFalse(any('IoT' in a['title'] or 'IoT' in a['detail'] for a in alerts))
        # monitoring_* polja se ne koriste u open_alerts
        self.assertFalse(any('interval' in a['detail'].lower() for a in alerts))

    def test_settings_page_shows_spot_forms_for_owner(self):
        self.client.force_login(self.owner_a)
        page = self.client.get(reverse('settings_section', args=['temperatura']))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'csrfmiddlewaretoken')
        self.assertContains(page, 'Merne pozicije')
        self.assertContains(page, self.spot_a1.group_name)
        self.assertContains(page, 'Sačuvaj poziciju')
        self.assertContains(page, 'Automatski monitoring')
