from django.urls import path

from .views import (
    NotificationDetailView,
    NotificationListCreateView,
    NotificationPreviewView,
    NotificationProviderDetailView,
    NotificationProviderListCreateView,
    NotificationRecipientsListView,
    NotificationTemplateDetailView,
    NotificationTemplateListCreateView,
    SMSBundleListView,
    SMSHistoryView,
    SMSLedgerListView,
    SMSPurchaseListCreateView,
    SMSWalletView,
    SendTestNotificationView,
    InAppNotificationListView,
    InAppNotificationUnreadCountView,
    InAppNotificationMarkReadView,
    InAppNotificationMarkAllReadView,
    InAppNotificationMarkUnreadView,
    InAppNotificationDeleteView,
    InAppNotificationPreferenceListView,
)

urlpatterns = [
    # Providers
    path("providers/", NotificationProviderListCreateView.as_view(), name="provider-list"),
    path("providers/<uuid:pk>/", NotificationProviderDetailView.as_view(), name="provider-detail"),
    path("providers/test/", SendTestNotificationView.as_view(), name="provider-test"),

    # Templates
    path("templates/", NotificationTemplateListCreateView.as_view(), name="template-list"),
    path("templates/<uuid:pk>/", NotificationTemplateDetailView.as_view(), name="template-detail"),

    # Notifications
    path("notifications/", NotificationListCreateView.as_view(), name="notification-list"),
    path(
        "notifications/preview/",
        NotificationPreviewView.as_view(),
        name="notification-preview",
    ),
    path("notifications/<uuid:pk>/", NotificationDetailView.as_view(), name="notification-detail"),
    path(
        "notifications/<uuid:notification_id>/recipients/",
        NotificationRecipientsListView.as_view(),
        name="notification-recipients",
    ),

    # SMS credits & history
    path("sms/wallet/", SMSWalletView.as_view(), name="sms-wallet"),
    path("sms/bundles/", SMSBundleListView.as_view(), name="sms-bundle-list"),
    path(
        "sms/purchases/",
        SMSPurchaseListCreateView.as_view(),
        name="sms-purchase-list",
    ),
    path("sms/history/", SMSHistoryView.as_view(), name="sms-history"),
    path("sms/ledger/", SMSLedgerListView.as_view(), name="sms-ledger"),

    # In-app notification inbox (per authenticated user)
    path("inbox/", InAppNotificationListView.as_view(), name="inapp-notification-list"),
    path("inbox/unread-count/", InAppNotificationUnreadCountView.as_view(), name="inapp-notification-unread-count"),
    path("inbox/read-all/", InAppNotificationMarkAllReadView.as_view(), name="inapp-notification-read-all"),
    path("inbox/preferences/", InAppNotificationPreferenceListView.as_view(), name="inapp-notification-preferences"),
    path("inbox/<uuid:pk>/read/", InAppNotificationMarkReadView.as_view(), name="inapp-notification-read"),
    path("inbox/<uuid:pk>/unread/", InAppNotificationMarkUnreadView.as_view(), name="inapp-notification-unread"),
    path("inbox/<uuid:pk>/", InAppNotificationDeleteView.as_view(), name="inapp-notification-delete"),
]
