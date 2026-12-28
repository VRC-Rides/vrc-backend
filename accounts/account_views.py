"""Account deletion, deletion check and "download my data"."""

import json

from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .auth_views import _clear_auth_cookies
from .deletion import DeletionBlocked, delete_account, deletion_blockers, export_user_data


class DeletionCheckView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        blockers = deletion_blockers(request.user)
        return Response({'can_delete': not blockers, 'blockers': blockers})


class DeleteAccountView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'account_delete'

    def post(self, request):
        if not request.user.check_password(str(request.data.get('password') or '')):
            return Response({'password': ['Your password is not correct.']}, status=status.HTTP_400_BAD_REQUEST)
        if str(request.data.get('confirm') or '').strip() != 'DELETE':
            return Response({'confirm': ['Type DELETE to confirm.']}, status=status.HTTP_400_BAD_REQUEST)
        address, first_name = request.user.email, request.user.first_name
        try:
            delete_account(request.user)
        except DeletionBlocked as exc:
            return Response({'detail': 'Your account cannot be deleted yet.', 'code': 'deletion_blocked',
                             'blockers': exc.blockers}, status=status.HTTP_409_CONFLICT)
        from .emails import send_account_deleted

        send_account_deleted(address, first_name)
        response = Response({'detail': 'Your account was deleted. We are sorry to see you go.'})
        _clear_auth_cookies(response)
        return response


class ExportDataView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'account_export'

    def get(self, request):
        body = json.dumps(export_user_data(request.user), indent=2, default=str)
        response = HttpResponse(body, content_type='application/json')
        response['Content-Disposition'] = 'attachment; filename="vrc-rides-my-data.json"'
        response['Cache-Control'] = 'private, no-store'
        return response
