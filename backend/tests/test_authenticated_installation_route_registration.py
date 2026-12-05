from app.main import app


def test_authenticated_installation_routes_registered():
    paths = app.openapi()["paths"]
    for action in ("challenge", "confirm", "rotate", "detach"):
        assert "post" in paths[f"/push/installations/{action}"]
