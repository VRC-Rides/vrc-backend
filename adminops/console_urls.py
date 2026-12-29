from django.urls import path

from . import console as c

urlpatterns = [
    path('counts/', c.CountsView.as_view(), name='admin_counts'),
    path('overview/', c.OverviewView.as_view(), name='admin_overview'),
    path('search/', c.SearchView.as_view(), name='admin_search'),
    path('people/', c.PeopleView.as_view(), name='admin_people'),
    path('people/<uuid:pk>/', c.PersonView.as_view(), name='admin_person'),
    path('people/<uuid:pk>/<str:verb>/', c.PersonActionView.as_view(), name='admin_person_action'),
    path('cars/', c.CarsView.as_view(), name='admin_cars'),
    path('cars/<int:pk>/<str:verb>/', c.CarActionView.as_view(), name='admin_car_action'),
    path('listings/', c.ListingsView.as_view(), name='admin_listings'),
    path('listings/<int:pk>/<str:verb>/', c.ListingActionView.as_view(), name='admin_listing_action'),
    path('suspended-trips/', c.SuspendedTripsView.as_view(), name='admin_suspended_trips'),
    path('bookings/<int:pk>/case/', c.BookingCaseView.as_view(), name='admin_booking_case'),
    path('bookings/<int:pk>/decide/', c.TripDecisionView.as_view(), name='admin_trip_decision'),
    path('payments/<int:pk>/release-payout/', c.ReleasePayoutView.as_view(), name='admin_release_payout'),
    path('history/', c.HistoryView.as_view(), name='admin_history'),
    path('alerts/', c.AlertsView.as_view(), name='admin_alerts'),
    path('alerts/<int:pk>/<str:verb>/', c.AlertActionView.as_view(), name='admin_alert_action'),
    path('team/', c.TeamView.as_view(), name='admin_team'),
    path('team/<uuid:pk>/<str:verb>/', c.TeamMemberView.as_view(), name='admin_team_member'),
]
