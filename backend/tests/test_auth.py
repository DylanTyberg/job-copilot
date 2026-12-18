def test_missing_token_is_rejected(client):
    assert client.get("/api/me").status_code == 401


def test_health_is_public(client):
    assert client.get("/api/health").json() == {"ok": True, "service": "api"}


def test_owner_maps_to_default_profile(client, auth):
    body = client.get("/api/me", headers=auth()).json()
    assert body["profileId"] == "me"


def test_demo_maps_to_demo_profile(client, auth):
    body = client.get("/api/me", headers=auth(groups=("demo",))).json()
    assert body["profileId"] == "demo"


def test_no_group_is_forbidden(client, auth):
    assert client.get("/api/me", headers=auth(groups=())).status_code == 403


def test_expired_token_is_rejected(client, auth):
    assert client.get("/api/me", headers=auth(exp=1)).status_code == 401


def test_wrong_client_is_rejected(client, auth):
    assert client.get("/api/me", headers=auth(client_id="someone-else")).status_code == 401


def test_id_token_is_rejected(client, auth):
    assert client.get("/api/me", headers=auth(token_use="id")).status_code == 401


def test_wrong_issuer_is_rejected(client, auth):
    assert client.get("/api/me", headers=auth(iss="https://evil.example.com")).status_code == 401


def test_token_signed_with_another_key_is_rejected(client, auth, other_key):
    assert client.get("/api/me", headers=auth(key=other_key)).status_code == 401
