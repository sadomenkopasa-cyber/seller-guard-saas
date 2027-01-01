from test_api import client, register


def test_standalone_cookie_and_bearer_login(client):
    credentials=register(client,"bearer")
    response=client.post("/api/auth/login",json=credentials)
    assert "access_token" not in response.json()
    assert client.get("/api/stores").is_success
    assert client.get("/api/stores",headers={"Authorization":"Bearer invalid"}).status_code==401
    bearer=client.post("/api/auth/login",json=credentials,headers={"X-SellerGuard-Auth":"bearer"})
    token=bearer.json()["access_token"]
    client.cookies.clear()
    client.headers["authorization"]="Bearer "+token
    assert client.get("/api/auth/me").json()["email"]==credentials["email"]
    assert client.get("/api/stores").is_success
    assert client.post("/api/auth/logout").is_success
    assert client.get("/api/stores").status_code==401
