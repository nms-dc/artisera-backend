from django.conf import settings
from storages.backends.s3boto3 import S3Boto3Storage


class SeaweedFSMediaStorage(S3Boto3Storage):
    location = ""
    bucket_name = settings.SEAWEEDFS_BUCKET_NAME
    access_key = settings.SEAWEEDFS_ACCESS_KEY
    secret_key = settings.SEAWEEDFS_SECRET_KEY
    endpoint_url = settings.SEAWEEDFS_ENDPOINT_URL
    region_name = "us-east-1"
    addressing_style = "path"
    signature_version = "s3v4"
    querystring_auth = True
    default_acl = None
    file_overwrite = False
    custom_domain = None
    use_ssl = False


class SeaweedFSStaticStorage(SeaweedFSMediaStorage):
    location = settings.STATICFILES_LOCATION
    file_overwrite = True
