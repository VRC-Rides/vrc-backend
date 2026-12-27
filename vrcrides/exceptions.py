"""API error replies. Rate-limit and not-found replies are rewritten into plain words for people."""
import math
import re

from rest_framework.exceptions import Throttled
from rest_framework.views import exception_handler as drf_exception_handler


def throttle_message(wait):
    if wait is None:
        return 'Too many attempts. Please try again later.'
    minutes = max(1, math.ceil(wait / 60))
    if minutes > 120:
        hours = math.ceil(minutes / 60)
        return f'Too many attempts. Please try again in {hours} hours.'
    unit = 'minute' if minutes == 1 else 'minutes'
    return f'Too many attempts. Please try again in {minutes} {unit}.'


NOT_FOUND_MESSAGE = 'We could not find this. It may have been removed, or it is not yours.'
# Django's get_object_or_404 says "No Booking matches the given query.", which names a database model.
_MODEL_NOT_FOUND = re.compile(r'^No \w+ matches the given query\.?$')


def exception_handler(exc, context):
    response = drf_exception_handler(exc, context)
    if response is not None and isinstance(exc, Throttled):
        response.data = {'detail': throttle_message(exc.wait), 'code': 'throttled'}
    elif response is not None and response.status_code == 404 and isinstance(response.data, dict):
        if _MODEL_NOT_FOUND.match(str(response.data.get('detail', ''))):
            response.data = {'detail': NOT_FOUND_MESSAGE}
    return response
