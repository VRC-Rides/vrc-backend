from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from vrcrides.access import is_admin

from .models import User
from .permissions import IsAdminOrSelfForUserViewSet
from .serializers import UserSerializer


class UserViewSet(ModelViewSet):
    queryset = User.objects.none()
    serializer_class = UserSerializer
    permission_classes = [IsAdminOrSelfForUserViewSet]

    def get_queryset(self):
        user = self.request.user
        queryset = User.objects.all().order_by('-created_at')
        if is_admin(user):
            return queryset
        return queryset.filter(id=user.id)

    @action(detail=False, methods=['get', 'patch'], permission_classes=[IsAuthenticated])
    def me(self, request):
        """GET/PATCH /api/users/me/: your own account. Phone and country are asked when a booking or a listing
        needs them (short sign-up), so they can be filled in here."""
        if request.method == 'PATCH':
            form = MeUpdateSerializer(request.user, data=request.data, partial=True)
            form.is_valid(raise_exception=True)
            form.save()
        return Response(UserSerializer(request.user, context={'request': request}).data)


class MeUpdateSerializer(serializers.ModelSerializer):
    country = serializers.ChoiceField(choices=[User.Country.US, User.Country.CA], required=False)

    class Meta:
        model = User
        fields = ['first_name', 'last_name', 'phone_number', 'country']
