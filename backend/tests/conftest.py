import time
from types import SimpleNamespace

import boto3
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from moto import mock_aws

from app import store
from app.auth import TokenVerifier, get_verifier

POOL = "us-east-1_TestPool"
CLIENT = "test-client"
ISSUER = f"https://cognito-idp.us-east-1.amazonaws.com/{POOL}"


@pytest.fixture(autouse=True)
def aws(monkeypatch):
    for name, value in {
        "AWS_ACCESS_KEY_ID": "test",
        "AWS_SECRET_ACCESS_KEY": "test",
        "AWS_DEFAULT_REGION": "us-east-1",
        "FACTS_TABLE": "facts",
        "PIPELINE_TABLE": "pipeline",
        "POSTINGS_TABLE": "postings",
        "SCOUT_FUNCTION_NAME": "scout-fn",
        "BEDROCK_MODEL_ID": "test-model",
        "PROFILE_DEFAULT": "me",
        "COGNITO_USER_POOL_ID": POOL,
        "COGNITO_CLIENT_ID": CLIENT,
    }.items():
        monkeypatch.setenv(name, value)

    with mock_aws():
        client = boto3.client("dynamodb")
        client.create_table(
            TableName="facts",
            KeySchema=[
                {"AttributeName": "profileId", "KeyType": "HASH"},
                {"AttributeName": "factId", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "profileId", "AttributeType": "S"},
                {"AttributeName": "factId", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        client.create_table(
            TableName="pipeline",
            KeySchema=[
                {"AttributeName": "profileId", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "profileId", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        client.create_table(
            TableName="postings",
            KeySchema=[
                {"AttributeName": "profileId", "KeyType": "HASH"},
                {"AttributeName": "postingKey", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "profileId", "AttributeType": "S"},
                {"AttributeName": "postingKey", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        store._dynamodb.cache_clear()
        yield
        store._dynamodb.cache_clear()


@pytest.fixture(scope="session")
def private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def other_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeJwks:
    def __init__(self, public_key):
        self._public_key = public_key

    def get_signing_key_from_jwt(self, token):
        return SimpleNamespace(key=self._public_key)


@pytest.fixture
def make_token(private_key):
    def _make(groups=("owner",), key=None, **overrides):
        now = int(time.time())
        claims = {
            "sub": "user-123",
            "username": "someone",
            "iss": ISSUER,
            "token_use": "access",
            "client_id": CLIENT,
            "iat": now,
            "exp": now + 3600,
            "cognito:groups": list(groups),
        }
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, key or private_key, algorithm="RS256")

    return _make


@pytest.fixture
def client(private_key):
    from app.api import app

    verifier = TokenVerifier(ISSUER, CLIENT, FakeJwks(private_key.public_key()))
    app.dependency_overrides[get_verifier] = lambda: verifier
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def auth(make_token):
    def _headers(**kwargs):
        return {"Authorization": f"Bearer {make_token(**kwargs)}"}

    return _headers


FACT = {
    "type": "achievement",
    "title": "Cut API latency",
    "text": "Reduced p95 latency of the checkout API by 40%.",
    "details": "Moved hot reads to DynamoDB with caching.",
    "org": "Acme",
    "startDate": "2023-02",
    "endDate": "2023-06",
    "tags": ["AWS", " dynamodb ", "aws"],
}
