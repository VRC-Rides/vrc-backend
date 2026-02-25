from django.contrib import admin

from .models import Claim, InsurancePolicy

admin.site.register(InsurancePolicy)
admin.site.register(Claim)
