import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path):
    """Učitaj .env bez dodatnog paketa. Već postojeće env vrednosti imaju prednost."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding='utf-8').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


_load_dotenv(BASE_DIR / '.env')


def _env_flag(name, default='0'):
    return os.environ.get(name, default).strip().lower() in {'1', 'true', 'yes', 'on'}


def _env_list(name, default=''):
    raw = os.environ.get(name, default)
    return [part.strip() for part in raw.split(',') if part.strip()]


DEBUG = _env_flag('DJANGO_DEBUG', '1')

SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY', '').strip()
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = 'django-insecure-haccp-local-test-only-not-for-production'
    else:
        raise ImproperlyConfigured(
            'Postavi DJANGO_SECRET_KEY u okruženju pre produkcijskog pokretanja.'
        )

ALLOWED_HOSTS = _env_list(
    'DJANGO_ALLOWED_HOSTS',
    'localhost,127.0.0.1',
)

CSRF_TRUSTED_ORIGINS = _env_list(
    'DJANGO_CSRF_TRUSTED_ORIGINS',
    'http://127.0.0.1:8002,http://localhost:8002,http://127.0.0.1:8000,http://localhost:8000',
)

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'accounts',
    'organizations',
    'documents',
    'ops',
    'core',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'accounts.middleware.ImpersonationMiddleware',
    'accounts.middleware.ViewAsReadOnlyMiddleware',
    'organizations.middleware.TenantMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'organizations.archive_middleware.ArchiveReadOnlyMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'haccp.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'accounts.context_processors.access',
            ],
        },
    },
]

WSGI_APPLICATION = 'haccp.wsgi.application'
ASGI_APPLICATION = 'haccp.asgi.application'

def _database_from_env():
    """Lokalni default: SQLite. Produkcija: DATABASE_URL ili HASAP_PG_* (ne test nalog)."""
    database_url = os.environ.get('DATABASE_URL', '').strip()
    if database_url.startswith('postgres://') or database_url.startswith('postgresql://'):
        # Minimalan parser bez ekstra zavisnosti: postgresql://user:pass@host:port/dbname
        from urllib.parse import unquote, urlparse

        parsed = urlparse(database_url)
        if not parsed.path or parsed.path == '/':
            raise ImproperlyConfigured('DATABASE_URL mora uključivati ime baze.')
        return {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': unquote(parsed.path.lstrip('/')),
            'USER': unquote(parsed.username or ''),
            'PASSWORD': unquote(parsed.password or ''),
            'HOST': parsed.hostname or '',
            'PORT': str(parsed.port or '5432'),
            'CONN_MAX_AGE': int(os.environ.get('DJANGO_DB_CONN_MAX_AGE', '60') or '60'),
            'OPTIONS': {'connect_timeout': 10},
        }

    pg_name = os.environ.get('HASAP_PG_NAME', '').strip()
    if pg_name:
        return {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': pg_name,
            'USER': os.environ.get('HASAP_PG_USER', '').strip(),
            'PASSWORD': os.environ.get('HASAP_PG_PASSWORD', '').strip(),
            'HOST': os.environ.get('HASAP_PG_HOST', '127.0.0.1').strip() or '127.0.0.1',
            'PORT': os.environ.get('HASAP_PG_PORT', '5432').strip() or '5432',
            'CONN_MAX_AGE': int(os.environ.get('DJANGO_DB_CONN_MAX_AGE', '60') or '60'),
            'OPTIONS': {'connect_timeout': 10},
        }

    db_path = os.environ.get('DJANGO_DB_PATH', '').strip()
    return {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': Path(db_path) if db_path else (BASE_DIR / 'db.sqlite3'),
    }


DATABASES = {'default': _database_from_env()}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

AUTH_USER_MODEL = 'accounts.User'

LANGUAGE_CODE = 'sr-latn'
TIME_ZONE = 'Europe/Belgrade'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATIC_ROOT.mkdir(parents=True, exist_ok=True)

MEDIA_URL = '/media/'
MEDIA_ROOT = Path(os.environ.get('DJANGO_MEDIA_ROOT', '').strip() or (BASE_DIR / 'media'))
MEDIA_ROOT.mkdir(parents=True, exist_ok=True)

STORAGES = {
    'default': {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': (
            'django.contrib.staticfiles.storage.StaticFilesStorage'
            if DEBUG
            else 'whitenoise.storage.CompressedStaticFilesStorage'
        ),
    },
}

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# B8B: hard wipe HACCP istorije — samo eksplicitni test/dev cleanup, nikad DEBUG sam.
HASAP_ALLOW_DESTRUCTIVE_WIPE = _env_flag('HASAP_ALLOW_DESTRUCTIVE_WIPE', '0')

LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'today'
LOGOUT_REDIRECT_URL = 'home'

# SAMEORIGIN: pregled dokumenata u iframe-u na istoj domeni.
X_FRAME_OPTIONS = 'SAMEORIGIN'

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = _env_flag('DJANGO_SECURE_SSL_REDIRECT', '1')
    SECURE_CONTENT_TYPE_NOSNIFF = True
