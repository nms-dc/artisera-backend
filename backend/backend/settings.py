"""
Django settings for backend project (Django 5.2 LTS, Python 3.12).

Lines marked  # DISABLED  were commented out (not deleted) because they depend on
packages or apps that are not in the new base.txt. Uncomment them later if needed.
"""

import os
import sys
from pathlib import Path
from corsheaders.defaults import default_headers
from datetime import timedelta

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.append(os.path.join(BASE_DIR, "backend/apps/"))

SECRET_KEY = os.getenv("SECRET_KEY")

# Env
ENV = os.getenv("ENV")
IS_DEV = ENV == "dev"
IS_STAGE = ENV == "stage"
IS_PROD = ENV == "prod"

# Email
DEFAULT_FROM_EMAIL = "BackWater Resources Pvt Ltd <noreply@backwaterglobal.com>"

# FIXED: these were only defined when IS_DEV, so any other ENV crashed on WWW_ROOT.
DOMAIN_NAME = os.getenv("DOMAIN_NAME", "localhost:80")
PROTOCOl_NAME = "http" if IS_DEV else "https"

# FIXED: DEBUG was undefined outside dev/stage.
DEBUG = IS_DEV or IS_STAGE

WWW_ROOT = f"{PROTOCOl_NAME}://{DOMAIN_NAME}"

ALLOWED_HOSTS = ["*"]

# Application definition
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # 'django.contrib.sites',          # DISABLED: only allauth needed it (SITE_ID below)
    "rest_framework",
    "rest_framework.authtoken",  # temporary, until cookie JWT login is added
    "corsheaders",
    "django_filters",
    "accounts",
    "common",
    "inquiries",
    "dashboard",
    "reports",
    "notifications",
    "import_export",
    "gallery",
    "drf_spectacular",
    "rest_framework_simplejwt.token_blacklist",
    "todos",
    "customer_audit",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # FIXED: CorsMiddleware must come before CommonMiddleware (it was last).
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "customer_audit.middleware.CurrentRequestMiddleware",
    # 'allauth.account.middleware.AccountMiddleware',   # DISABLED: re-add with allauth
]

ROOT_URLCONF = "backend.urls"

AUTH_USER_MODEL = "accounts.User"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "backend.wsgi.application"

# Database
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": f"{os.getenv('POSTGRES_DB')}",
        "USER": f"{os.getenv('POSTGRES_USER')}",
        "PASSWORD": f"{os.getenv('POSTGRES_PASSWORD')}",
        "HOST": f"{os.getenv('POSTGRES_HOST')}",
    }
}

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Internationalization
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
# USE_L10N = True                      # REMOVED in Django 5.0 (always on)
USE_TZ = True

# Static / media
FILE_UPLOAD_MAX_MEMORY_SIZE = 4194304  # 4mb

STATIC_URL = "/static/"
STATICFILES_LOCATION = "static"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/uploads/"

MEDIA_ROOT = BASE_DIR / "uploads"

# CHANGED: STATICFILES_STORAGE / DEFAULT_FILE_STORAGE were removed in Django 5.1.

STORAGES = {
    "default": {
        "BACKEND": "common.storage.SeaweedFSMediaStorage"
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}

AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID")
AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY")
AWS_STORAGE_BUCKET_NAME = os.getenv("AWS_STORAGE_BUCKET_NAME")

AWS_S3_ENDPOINT_URL = os.getenv("AWS_S3_URL")
MINIO_ACCESS_URL = os.getenv("MINIO_ACCESS_URL")
AWS_S3_URL_PROTOCOL = "http:"

# SeaweedFS - dedicated storage configuration
SEAWEEDFS_ACCESS_KEY = os.getenv("SEAWEEDFS_ACCESS_KEY")
SEAWEEDFS_SECRET_KEY = os.getenv("SEAWEEDFS_SECRET_KEY")
SEAWEEDFS_BUCKET_NAME = "artisera-dev"
SEAWEEDFS_ENDPOINT_URL = "http://seaweedfs:8333"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# CORS
# CHANGED: old names (CORS_ORIGIN_ALLOW_ALL / CORS_ORIGIN_WHITELIST) were removed
# in django-cors-headers 4.x.
CORS_ALLOW_ALL_ORIGINS = IS_DEV
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOWED_ORIGINS = [
    "http://localhost:80",
    "http://0.0.0.0:80",
]
CORS_ALLOW_METHODS = ["DELETE", "GET", "OPTIONS", "PATCH", "POST", "PUT"]
CORS_ALLOW_HEADERS = default_headers


# simple jwt for artisera
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "change_password_ip": "20/hour",
        "change_password_email": "5/hour",
        "website_inquiry": "30/min",
    },
}

DEFAULT_USER_PASSWORD = os.environ.get("DEFAULT_USER_PASSWORD", "Password@123")
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(days=36500),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=36500),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
}


# celery configurations
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL")
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND")
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE

# Authentication backends
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
]

LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"

# Email
EMAIL_PROVIDER = os.environ.get("EMAIL_PROVIDER", "smtp")  # "smtp" | "mandrill"
MANDRILL_API_KEY = os.environ.get("MANDRILL_API_KEY", "")
EMAIL_MAX_ATTEMPTS = 3
EMAIL_RETRY_DELAYS_MINUTES = (5, 30, 120)
# keep your existing EMAIL_HOST / EMAIL_PORT / EMAIL_HOST_USER / ... / DEFAULT_FROM_EMAIL

# Behind nginx (HTTPS)
CSRF_TRUSTED_ORIGINS = ["https://crm-dev.artisera.com"]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# ====== third web integration creds ======
WEBSITE_INQUIRY_API_KEY = os.environ.get("WEBSITE_INQUIRY_API_KEY", "")
