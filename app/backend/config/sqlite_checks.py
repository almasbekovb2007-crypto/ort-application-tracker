"""Optional fast checks when Docker is unavailable; not the deployment database."""
from .settings import *
DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
