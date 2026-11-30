import asyncio
import time
from unittest.mock import patch
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from src.mcp_auth import JWTVerifier, validate_endpoint


@pytest.fixture
def credentials():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    claims = dict(iss='https://issuer.example', sub='alice', aud='https://studio.example/mcp',
                  exp=int(time.time())+120, scope='ds:read ds:run')
    verifier = JWTVerifier(claims['iss'], 'https://issuer.example/jwks', claims['aud'])
    return key, claims, verifier


def test_signed_token_validates_identity_audience_and_scopes(credentials):
    key, claims, verifier = credentials
    with patch.object(verifier.keys, 'get_signing_key_from_jwt', return_value=type('Key', (), {'key':key.public_key()})()):
        result = asyncio.run(verifier.verify_token(jwt.encode(claims, key, algorithm='RS256')))
    assert result.subject == 'alice' and 'ds:run' in result.scopes
    assert result.resource == claims['aud']


@pytest.mark.parametrize('changes', [dict(aud='https://wrong.example'), dict(iss='https://wrong.example'),
                                  dict(exp=0), dict(sub=None)])
def test_invalid_token_is_not_authorized(credentials, changes):
    key, claims, verifier = credentials
    claims.update(changes)
    with patch.object(verifier.keys, 'get_signing_key_from_jwt', return_value=type('Key', (), {'key':key.public_key()})()):
        assert asyncio.run(verifier.verify_token(jwt.encode(claims,key,algorithm='RS256'))) is None


def test_non_loopback_http_auth_endpoints_are_rejected():
    with pytest.raises(ValueError):
        validate_endpoint('http://external.example/jwks')


def test_remote_mcp_cannot_start_without_account_platform(tmp_path):
    from src.mcp_server import create_mcp_server
    from src.config import Settings
    with pytest.raises(ValueError, match='account platform'):
        create_mcp_server(Settings(workspace=tmp_path), remote=True)
