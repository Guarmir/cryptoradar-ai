import pytest
from types import SimpleNamespace
from app.push.firebase_admin_push_sender import FirebaseAdminPushSender
from app.push.push_delivery_models import PushNotificationMessage
from app.push.push_device import PushDevice

class FakeMessaging:
    Notification = Message = AndroidConfig = AndroidNotification = SimpleNamespace
    def send(self, message):
        self.sent = message

@pytest.mark.parametrize("priority,key,title", [
    ("regular", "cr_individual_regular_title", "CryptoRadar — Monitoramento"),
    ("emergency", "cr_individual_emergency_title", "CryptoRadar — Alerta prioritário"),
])
@pytest.mark.parametrize("flag,platform,expected", [
    ("true", "android", True), ("false", "android", False),
    ("true", "ios", False),
])
def test_locale_payload(monkeypatch, priority, key, title, flag, platform, expected):
    monkeypatch.setenv("CRYPTORADAR_ANDROID_ALERT_LOCALIZATION_ENABLED", flag)
    messaging = FakeMessaging()
    sender = FirebaseAdminPushSender(messaging_module=messaging, app_initializer=lambda: None)
    data = {"type": "individual_monitoring", "priority": priority, "event_id": "opaque-id"}
    message = PushNotificationMessage(title, "Abra o aplicativo para conferir o monitoramento.", data)
    assert sender.send(device=PushDevice("installation", "token", platform), message=message).delivered
    sent = messaging.sent
    assert sent.data["event_id"] == "opaque-id"
    assert sent.token == "token"
    assert "alert_locale_version" not in message.data
    if expected:
        assert not hasattr(sent, "notification")
        assert sent.android.notification.title_loc_key == key
        assert sent.android.notification.body_loc_key == "cr_individual_alert_body"
        assert sent.data["alert_locale_version"] == "1"
    else:
        assert not hasattr(sent, "android")
        assert sent.notification.title == title
        assert sent.data == data

@pytest.mark.parametrize("kind,title", [("individual_monitoring", "CryptoRadar - Teste"), ("other", "CryptoRadar — Monitoramento")])
def test_unrelated_notification_unchanged(monkeypatch, kind, title):
    monkeypatch.setenv("CRYPTORADAR_ANDROID_ALERT_LOCALIZATION_ENABLED", "true")
    messaging = FakeMessaging()
    sender = FirebaseAdminPushSender(messaging_module=messaging, app_initializer=lambda: None)
    message = PushNotificationMessage(title, "Abra o aplicativo para conferir o monitoramento.", {"type": kind, "priority": "regular"})
    assert sender.send(device=PushDevice("installation", "token"), message=message).delivered
    assert messaging.sent.notification.title == title
    assert not hasattr(messaging.sent, "android")
