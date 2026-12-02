"""Namenska Django podešavanja za PostgreSQL testove (konkurentnost).

Koristi isključivo lokalnu/CI test bazu preko env promenljivih.
Ne menja podrazumevani SQLite backend u settings.py.

Obavezno:
  HASAP_PG_TEST_PASSWORD

Opciono:
  HASAP_PG_TEST_NAME (default: hasap_pg_test)
  HASAP_PG_TEST_USER (default: hasap_pg_test)
  HASAP_PG_TEST_HOST (default: 127.0.0.1)
  HASAP_PG_TEST_PORT (default: 5432)
  HASAP_PG_TEST_DB_NAME — ime baze koju Django kreira/uništava za test run
                         (default: test_hasap_pg_concurrency)
"""

from __future__ import annotations

import os

from .settings import *  # noqa: F403

# Test client ne sme da ide u HTTPS redirect zbog produkcionog .env
# (DJANGO_DEBUG=0 / DJANGO_SECURE_SSL_REDIRECT=1).
DEBUG = True
SECURE_SSL_REDIRECT = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
SECURE_PROXY_SSL_HEADER = None

_password = os.environ.get('HASAP_PG_TEST_PASSWORD', '').strip()
if not _password:
    raise RuntimeError(
        'HASAP_PG_TEST_PASSWORD nije postavljen. '
        'Pokreni PostgreSQL testove samo sa namenskim test kredencijalima.'
    )

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.environ.get('HASAP_PG_TEST_NAME', 'hasap_pg_test').strip() or 'hasap_pg_test',
        'USER': os.environ.get('HASAP_PG_TEST_USER', 'hasap_pg_test').strip() or 'hasap_pg_test',
        'PASSWORD': _password,
        'HOST': os.environ.get('HASAP_PG_TEST_HOST', '127.0.0.1').strip() or '127.0.0.1',
        'PORT': os.environ.get('HASAP_PG_TEST_PORT', '5432').strip() or '5432',
        # Test niti moraju eksplicitno da zatvore konekciju; persistent
        # connections bi samo otežale destroy_test_db.
        'CONN_MAX_AGE': 0,
        'TEST': {
            'NAME': (
                os.environ.get('HASAP_PG_TEST_DB_NAME', 'test_hasap_pg_concurrency').strip()
                or 'test_hasap_pg_concurrency'
            ),
        },
    }
}
