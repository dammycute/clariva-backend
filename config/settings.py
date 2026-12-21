from urllib.parse import urlparse
import sys
import os
from pathlib import Path
from decouple import config, Csv

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = config('SECRET_KEY', default=None)
DEBUG = config('DEBUG', default=False, cast=bool)

if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = 'django-insecure-dev-only-key-not-for-production'
    else:
        from django.core.exceptions import ImproperlyConfigured
        raise ImproperlyConfigured('SECRET_KEY environment variable is required in production')

# Keys the fingerprints used to find access codes. Kept apart from SECRET_KEY so that
# changing SECRET_KEY never stops codes from being found.
LOOKUP_HASH_KEY = config('LOOKUP_HASH_KEY', default='')
if not LOOKUP_HASH_KEY:
    if DEBUG or sys.argv[1:2] == ['test']:
        LOOKUP_HASH_KEY = 'dev-only-lookup-key-not-for-production'
    else:
        from django.core.exceptions import ImproperlyConfigured
        raise ImproperlyConfigured('LOOKUP_HASH_KEY environment variable is required in production')

FERNET_KEYS = config('FERNET_KEYS', default=None)
if FERNET_KEYS:
    FERNET_KEYS = [k.strip() for k in FERNET_KEYS.split(',') if k.strip()]
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='localhost,127.0.0.1', cast=Csv())
# A host is a bare name like api.example.com. Forgive a pasted URL: drop the scheme and any path.
ALLOWED_HOSTS = [h.split('://', 1)[-1].split('/', 1)[0] for h in ALLOWED_HOSTS if h]
# Vercel sets these on every deployment (from Vercel itself, not from the request):
# the deployment's own host, the branch host, and the project's production host.
for _name in ('VERCEL_URL', 'VERCEL_BRANCH_URL', 'VERCEL_PROJECT_PRODUCTION_URL'):
    _host = config(_name, default='')
    if _host and _host not in ALLOWED_HOSTS:
        ALLOWED_HOSTS = [*ALLOWED_HOSTS, _host]

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # Third-party
    'rest_framework',
    'corsheaders',
    'rest_framework_simplejwt.token_blacklist',
    'fernet_fields',
    # Local apps
    'apps.accounts',
    'apps.schools.apps.SchoolsConfig',
    'apps.students',
    'apps.classes',
    'apps.imports',
    'apps.messaging',
    'apps.staff',
    'apps.fees',
    'apps.locations',
    'apps.attendance',
    'apps.grades',
    'apps.exams',
    'apps.timetable',
    'apps.results',
    'apps.comms',
    'apps.audit',
    'apps.guardian',
    'apps.leads',
    'apps.billing',
    'apps.practice',
    'apps.liveclass',
    'apps.hub',
]

MIDDLEWARE = [
    # First: the load balancer's health check must be answered before host and HTTPS checks.
    'config.health.HealthCheckMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'apps.audit.signals.RequestMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [{
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'DIRS': [],
    'APP_DIRS': True,
    'OPTIONS': {
        'context_processors': [
            'django.template.context_processors.debug',
            'django.template.context_processors.request',
            'django.contrib.auth.context_processors.auth',
            'django.contrib.messages.context_processors.messages',
        ],
    },
}]

WSGI_APPLICATION = 'config.wsgi.application'

# Database
import re
from urllib.parse import unquote
db_url = config('DATABASE_URL', default='sqlite:///db.sqlite3')
if db_url.startswith('sqlite'):
    DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': BASE_DIR / 'db.sqlite3'}}
else:
    match = re.match(r'postgres(?:ql)?://(.+):(.+)@(.+):(\d+)/(.+)', db_url)
    if not match:
        from django.core.exceptions import ImproperlyConfigured
        raise ImproperlyConfigured('DATABASE_URL must be sqlite:///... or postgres://user:pass@host:port/name')
    if match:
            DATABASES = {
                'default': {
                    'ENGINE': 'django.db.backends.postgresql',
                    'NAME': match.group(5),
                    'USER': unquote(match.group(1)),
                    'PASSWORD': unquote(match.group(2)),
                    'HOST': match.group(3),
                    'PORT': match.group(4),
                    'OPTIONS': {'sslmode': config('DB_SSLMODE', default='prefer' if DEBUG else 'require')},
                    # Set DB_POOLED=true when connecting through a transaction pooler
                    # (for example Supabase port 6543), which cannot keep server-side cursors.
                    'DISABLE_SERVER_SIDE_CURSORS': config('DB_POOLED', default=False, cast=bool),
                }
            }

# Cache. The portal OTP codes and the rate-limit counters live here. The default
# in-memory cache is per process, so on serverless hosts (Vercel) or with several
# workers set CACHE_BACKEND=db to share them through the database instead.
if config('CACHE_BACKEND', default='locmem') == 'db':
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.db.DatabaseCache', 'LOCATION': 'django_cache'}}
else:
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}

# The Django admin site needs static files, which serverless hosts do not serve.
# It is on in development and off in production unless ENABLE_ADMIN=true.
ENABLE_ADMIN = config('ENABLE_ADMIN', default=DEBUG, cast=bool)

# Passwords the system makes for students and parents are random (8 letters and digits). They are hashed with
# fewer rounds than a password a person chooses, so a class of 100 is made in seconds, not minutes. See
# apps/accounts/hashing.py.
GENERATED_PASSWORD_ITERATIONS = config('GENERATED_PASSWORD_ITERATIONS', default=200_000, cast=int)

if 'test' in sys.argv:
    # Hashing is the slowest thing in the test suite. MD5 is listed first only so test users are cheap to make;
    # PBKDF2 stays listed so a real hash still checks.
    PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher', 'django.contrib.auth.hashers.PBKDF2PasswordHasher']
    GENERATED_PASSWORD_ITERATIONS = 1_000

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 8}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Africa/Lagos'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

AUTH_USER_MODEL = 'accounts.User'

AUTHENTICATION_BACKENDS = [
    'apps.accounts.auth_backends.EmailAuthBackend',
    'django.contrib.auth.backends.ModelBackend',
]

# Production hardening
if not DEBUG:
    SECURE_SSL_REDIRECT = config('SECURE_SSL_REDIRECT', default=True, cast=bool)
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'

# Demo requests from the landing page are emailed through Resend. Without the key the
# request is still saved; only the email is skipped. DEMO_NOTIFY_EMAIL takes a
# comma-separated list; when it is empty the platform admins are emailed instead.
RESEND_API_KEY = config('RESEND_API_KEY', default='')
DEMO_NOTIFY_EMAIL = config('DEMO_NOTIFY_EMAIL', default='')
DEMO_FROM_EMAIL = config('DEMO_FROM_EMAIL', default='Clarriva <onboarding@resend.dev>')

# Billing (apps.billing). Ship dark: BILLING_ENFORCE stays false until every existing
# school has been covered, then it is switched on per environment.
BILLING_ENFORCE = config('BILLING_ENFORCE', default=False, cast=bool)
PAYSTACK_SECRET_KEY = config('PAYSTACK_SECRET_KEY', default='')
PAYSTACK_PUBLIC_KEY = config('PAYSTACK_PUBLIC_KEY', default='')
# The webhook signing secret (whsec_...). Separate from the secret key on purpose.
PAYSTACK_SIGNING_SECRET = config('PAYSTACK_SIGNING_SECRET', default='')
PAYSTACK_CALLBACK_URL = config('PAYSTACK_CALLBACK_URL', default='')
BILLING_CRON_SECRET = config('BILLING_CRON_SECRET', default='')
CRON_SECRET = config('CRON_SECRET', default='')     # the name Vercel's scheduler uses
BILLING_FROM_EMAIL = config('BILLING_FROM_EMAIL', default=DEMO_FROM_EMAIL)

# The domain the product runs on. A school's own portal is
# <subdomain>.<PLATFORM_DOMAIN>, so staff sign in at their school's address
# instead of coming through the base site first.
PLATFORM_DOMAIN = config('PLATFORM_DOMAIN', default='clarriva.com')

# Messaging: email through Resend (D15) and text messages and one-time codes through Termii (D16).
# Every key comes from the environment and is empty by default, so nothing is sent until they are set.
MESSAGING_BACKEND = config('MESSAGING_BACKEND', default='resend')      # 'memory' keeps messages in a list (tests)
WEB_BASE_URL = config('WEB_BASE_URL', default='')                       # where links in platform email point
SUPPORT_EMAIL = config('SUPPORT_EMAIL', default='')                     # reply-to for platform mail, when set
PLATFORM_ALERT_EMAIL = config('PLATFORM_ALERT_EMAIL', default=DEMO_NOTIFY_EMAIL)
TERMII_API_KEY = config('TERMII_API_KEY', default='')
TERMII_SENDER_ID = config('TERMII_SENDER_ID', default='')               # 3 to 11 characters, approved by Termii
TERMII_BASE_URL = config('TERMII_BASE_URL', default='https://api.ng.termii.com')
TERMII_CHANNEL = config('TERMII_CHANNEL', default='dnd')                # codes must use the DND route
TERMII_WEBHOOK_SECRET = config('TERMII_WEBHOOK_SECRET', default='')
TERMII_DAILY_CAP = config('TERMII_DAILY_CAP', default=200, cast=int)    # most text messages sent in one day

# Live classes (apps.liveclass) on LiveKit. Empty = live classes are switched off.
# Web push alerts. Make the pair with: python manage.py makevapidkeys. Blank switches push off.
VAPID_PUBLIC_KEY = config('VAPID_PUBLIC_KEY', default='')
VAPID_PRIVATE_KEY = config('VAPID_PRIVATE_KEY', default='')
VAPID_CONTACT = config('VAPID_CONTACT', default='mailto:info@clarriva.com')

LIVEKIT_URL = config('LIVEKIT_URL', default='')                  # wss://<project>.livekit.cloud
LIVEKIT_API_KEY = config('LIVEKIT_API_KEY', default='')
LIVEKIT_API_SECRET = config('LIVEKIT_API_SECRET', default='')
LIVECLASS_MAX_STUDENTS = config('LIVECLASS_MAX_STUDENTS', default=50, cast=int)
LIVECLASS_DAILY_MINUTES = config('LIVECLASS_DAILY_MINUTES', default=120, cast=int)   # per centre per day
# Everyone's minutes in a month across the platform; new classes stop at this (LiveKit's free plan is 5,000). 0 = no limit.
LIVECLASS_MONTHLY_MINUTES = config('LIVECLASS_MONTHLY_MINUTES', default=4500, cast=int)
LIVECLASS_RECORDING_DAYS = config('LIVECLASS_RECORDING_DAYS', default=60, cast=int)
# Cloudflare R2: class recordings (and backups). All four empty = classes are not recorded.
R2_ACCOUNT_ID = config('R2_ACCOUNT_ID', default='')
R2_ACCESS_KEY_ID = config('R2_ACCESS_KEY_ID', default='')
R2_SECRET_ACCESS_KEY = config('R2_SECRET_ACCESS_KEY', default='')
R2_BUCKET = config('R2_BUCKET', default='')
# Past-question pictures live in their own public R2 bucket, not in git. The URL is that bucket's public address;
# empty = the web app serves them from /practice/ (local development).
PRACTICE_FIGURES_URL = config('PRACTICE_FIGURES_URL', default='').rstrip('/')
# The bucket's S3 API address (https://<account>.r2.cloudflarestorage.com/<bucket>) gives the account and bucket.
_bucket_url = urlparse(config('CLOUDFLARE_BUCKET_URL', default=''))
PRACTICE_FIGURES_BUCKET = config('PRACTICE_FIGURES_BUCKET', default=_bucket_url.path.strip('/').split('/')[0])
if not R2_ACCOUNT_ID and (_bucket_url.hostname or '').endswith('.r2.cloudflarestorage.com'):
    R2_ACCOUNT_ID = _bucket_url.hostname.split('.')[0]

# The hub installer a school admin downloads from Clarriva (hub/installer.py). The file sits in a private R2 bucket;
# the admin is given a link that works for a few minutes. Empty key = no installer to offer.
HUB_INSTALLER_KEY = config('HUB_INSTALLER_KEY', default='')
# A bucket name, or its address (https://<account>.r2.cloudflarestorage.com/<bucket>). Its own key pair is used when set.
HUB_INSTALLER_BUCKET = config('HUB_INSTALLER_BUCKET', default=PRACTICE_FIGURES_BUCKET)
HUB_INSTALLER_KEY_ID = config('HUB_INSTALLER_KEY_ID', default='')
HUB_R2_SECRET_ACCESS_KEY = config('HUB_R2_SECRET_ACCESS_KEY', default='')
HUB_INSTALLER_VERSION = config('HUB_INSTALLER_VERSION', default='')
HUB_INSTALLER_SHA256 = config('HUB_INSTALLER_SHA256', default='')

# CORS
CORS_ALLOWED_ORIGINS = config('CORS_ALLOWED_ORIGINS', default='http://localhost:3000', cast=Csv())
# The platform's own site is allowed whatever CORS_ALLOWED_ORIGINS says: the website at https://<PLATFORM_DOMAIN> (and www)
# signs people in. The pattern below covers a school's address, which always has a name in front, so it cannot match the
# bare domain. Without this a test server on test.example.com is refused by its own API.
CORS_ALLOWED_ORIGINS = list(CORS_ALLOWED_ORIGINS)
for _origin in ((f'https://{PLATFORM_DOMAIN}', f'https://www.{PLATFORM_DOMAIN}') if PLATFORM_DOMAIN else ()):
    if _origin not in CORS_ALLOWED_ORIGINS:
        CORS_ALLOWED_ORIGINS.append(_origin)
CORS_ALLOW_CREDENTIALS = True
# Every school address under the platform domain, such as https://queens.clarriva.com.
CORS_ALLOWED_ORIGIN_REGEXES = (
    [r'^https://[a-z0-9-]+\.' + PLATFORM_DOMAIN.replace('.', r'\.') + r'$'] if PLATFORM_DOMAIN else []
)

# A test run must never send real email or call Paystack, whatever is in .env.
if len(sys.argv) > 1 and sys.argv[1] == 'test':
    RESEND_API_KEY = PAYSTACK_SECRET_KEY = PAYSTACK_SIGNING_SECRET = ''
    BILLING_ENFORCE = False                   # tests that need the gate switch it on themselves
    MESSAGING_BACKEND = 'memory'              # nothing leaves the computer
    TERMII_API_KEY = TERMII_SENDER_ID = TERMII_WEBHOOK_SECRET = ''

# DRF
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'apps.accounts.authentication.SessionJWTAuthentication',
    ),
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
    'DEFAULT_PAGINATION_CLASS': 'apps.mixins.CustomPagination',
    'PAGE_SIZE': 200,
    'DEFAULT_RENDERER_CLASSES': (
        'rest_framework.renderers.JSONRenderer',
    ),
    'DEFAULT_THROTTLE_CLASSES': (
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle',
    ),
    'DEFAULT_THROTTLE_RATES': {
        'anon': '30/minute',
        # One signed-in person. High enough for fast screen work; still stops a flood.
        'user': '300/minute',
        'otp': '5/minute',
        # LiveKit's signed calls: a busy class sends many joins at once.
        'livekit_webhook': '600/minute',
        # One-time codes: few per number or address, and a ceiling per place.
        'code_target': '5/hour',
        'code_addr': '30/hour',
        'code_check': '20/hour',
        'demo': '5/hour',
        # Sign-in and sign-up. Several keys, because a school lab shares one address:
        # one name from one address is tight; one address is generous; one name from
        # any address is high. See apps/accounts/throttling.py.
        'auth_name': '5/minute',
        'auth_name_hour': '20/hour',
        'auth_addr': '200/minute',
        'auth_name_all': '30/hour',
        # New-school sign-up: a school registers once.
        'signup_addr': '5/hour',
        # School lookup and token refresh: a lab loads these together.
        'public': '300/minute',
        # Hub Lite: pairing codes tried from one address, and calls from one paired hub.
        'hub_pair': '10/hour',
        'hub': '600/minute',
        'hub_time': '60/minute',
    },
    # Number of trusted reverse proxies, so throttles see the real client IP.
    'NUM_PROXIES': config('NUM_PROXIES', default=0, cast=int),
    'EXCEPTION_HANDLER': 'config.exceptions.custom_exception_handler',
}

# SimpleJWT
from datetime import timedelta
SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(hours=2),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'AUTH_HEADER_TYPES': ('Bearer',),
    'TOKEN_OBTAIN_SERIALIZER': 'apps.accounts.serializers.EmailTokenObtainPairSerializer',
}

# Logging
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {message}',
            'style': '{',
        },
        'simple': {
            'format': '{levelname} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'simple',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'WARNING',
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': 'WARNING' if not DEBUG else 'INFO',
            'propagate': False,
        },
        'apps': {
            'handlers': ['console'],
            'level': 'DEBUG' if DEBUG else 'INFO',
            'propagate': False,
        },
    },
}

# Hub mode: offline CBT on a school's own laptop.
# HUB_MODE=true runs the exam engine on a laptop on a closed Wi-Fi with no internet. It uses its own
# SQLite file (never the cloud database), plain HTTP, and serves the exported exam pages itself
# (web: HUB_EXPORT=1 next build, into web/.next-hub). Every other setting is unchanged.
HUB_MODE = config('HUB_MODE', default=False, cast=bool)
if HUB_MODE:
    DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3',
                             'NAME': config('HUB_DB', default=str(BASE_DIR / 'hub.sqlite3'))}}
    # Phones reach the hub by the laptop's numeric address, which changes from router to router.
    ALLOWED_HOSTS = ['*']
    # A closed network has no certificates: no HTTPS redirect and no secure-only cookies.
    SECURE_SSL_REDIRECT = False
    SESSION_COOKIE_SECURE = False
    CSRF_COOKIE_SECURE = False
    SECURE_HSTS_SECONDS = 0
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
    # The hub has no billing records. Payment is checked in the cloud when the school downloads an exam pack.
    BILLING_ENFORCE = False
    # Clarriva's address, filled in on the hub's pairing page (the installer can set it in hub.env).
    HUB_CLOUD_URL = config('HUB_CLOUD_URL', default='')
    HUB_WEB_DIR = Path(config('HUB_WEB_DIR', default=str(BASE_DIR.parent / 'web' / '.next-hub')))
    # Question pictures from opened packs. The Windows app keeps them with the database under AppData.
    HUB_MEDIA_DIR = Path(config('HUB_MEDIA_DIR', default=str(BASE_DIR / 'hub-media')))
