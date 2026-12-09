from django.urls import path

from .access_views import StaffAccessView
from .views import (
    ActivateStaffUserAccountView,
    MyStaffProfileView,
    PermissionListView,
    PlatformStaffListView,
    StaffDetailView,
    StaffExportView,
    StaffListCreateView,
    StaffPositionDetailView,
    StaffPositionListCreateView,
    UpdateStaffStatusView,
)

urlpatterns = [
    path("staff/<uuid:pk>/access/", StaffAccessView.as_view(), name="staff-access"),
    # Permission registry
    path(
        "staff/permissions/",
        PermissionListView.as_view(),
        name="permission-list",
    ),

    # Positions
    path(
        "staff/positions/",
        StaffPositionListCreateView.as_view(),
        name="staff-position-list",
    ),
    path(
        "staff/positions/<uuid:pk>/",
        StaffPositionDetailView.as_view(),
        name="staff-position-detail",
    ),

    # Staff profiles
    path(
        "staff/",
        StaffListCreateView.as_view(),
        name="staff-list",
    ),
    path(
        "staff/export/",
        StaffExportView.as_view(),
        name="staff-export",
    ),
    path(
        "staff/me/",
        MyStaffProfileView.as_view(),
        name="staff-me",
    ),
    path(
        "staff/<uuid:pk>/",
        StaffDetailView.as_view(),
        name="staff-detail",
    ),
    path(
        "staff/<uuid:pk>/user/activate/",
        ActivateStaffUserAccountView.as_view(),
        name="activate-staff-user-account",
    ),
    path(
        "staff/<uuid:pk>/status/",
        UpdateStaffStatusView.as_view(),
        name="update-staff-status",
    ),

    # Platform superadmin — cross-school directory
    path(
        "platform/staff/",
        PlatformStaffListView.as_view(),
        name="platform-staff-list",
    ),
]

