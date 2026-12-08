from unittest.mock import Mock

import firebase_admin
from firebase_admin import messaging

from app.push.firebase_admin_push_sender import FirebaseAdminPushSender
from app.push.push_delivery_models import PushNotificationMessage
from app.push.push_device import PushDevice


def test_default_messaging_resolves_real_sdk():
    assert FirebaseAdminPushSender()._resolve_messaging() is messaging


def test_default_sender_reaches_sdk_without_injected_messaging(monkeypatch):
    get_app = Mock(return_value=object())
    send = Mock(return_value="synthetic-message-id")
    monkeypatch.setattr(firebase_admin, "get_app", get_app)
    monkeypatch.setattr(messaging, "send", send)
    device = PushDevice(
        installation_id="test-installation",
        fcm_token="synthetic-token",
        firebase_installation_id=None,
        platform="android",
        enabled=True,
    )
    result = FirebaseAdminPushSender().send(
        device=device,
        message=PushNotificationMessage(
            title="CryptoRadar",
            body="Teste controlado",
            data={"type": "push_validation"},
        ),
    )
    assert result.delivered is True
    get_app.assert_called_once_with()
    send.assert_called_once()
    message = send.call_args.args[0]
    assert message.token == "synthetic-token"
    assert message.notification.title == "CryptoRadar"
    assert message.data == {"type": "push_validation"}
