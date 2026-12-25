"""API error replies. Rate-limit replies are rewritten into plain words for people."""
import math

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


def exception_handler(exc, context):
    response = drf_exception_handler(exc, context)
    if response is not None and isinstance(exc, Throttled):
        response.data = {'detail': throttle_message(exc.wait), 'code': 'throttled'}
    return response
