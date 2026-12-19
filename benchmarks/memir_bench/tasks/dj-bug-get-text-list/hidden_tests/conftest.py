import django
from django.conf import settings

if not settings.configured:
    settings.configure(USE_I18N=False, USE_TZ=True, SECRET_KEY="bench")
    django.setup()
