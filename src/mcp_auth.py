"""OAuth resource-server verification; authorization remains in local RBAC."""
import asyncio
from urllib.parse import urlsplit
import jwt
from mcp.server.auth.provider import AccessToken
from src.storage import StoreError


def validate_endpoint(value):
    parsed = urlsplit(value)
    if not parsed.hostname or parsed.username or parsed.password or (
            parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in {'localhost', '127.0.0.1', '::1'})):
        raise ValueError('OAuth endpoints require HTTPS (loopback HTTP only for local testing)')
    return value


class JWTVerifier:
    def __init__(self, issuer, jwks_url, resource):
        self.issuer = validate_endpoint(issuer)
        self.resource = validate_endpoint(resource)
        self.keys = jwt.PyJWKClient(validate_endpoint(jwks_url), cache_keys=True, lifespan=300, timeout=5)

    def decode(self, token):
        key = self.keys.get_signing_key_from_jwt(token).key
        return jwt.decode(token, key, algorithms=['RS256', 'ES256'], audience=self.resource,
            issuer=self.issuer, options={'require': ['exp', 'iss', 'aud', 'sub']}, leeway=5)

    async def verify_token(self, token):
        try:
            claims = await asyncio.to_thread(self.decode, token)
            scopes = claims.get('scope', '')
            scopes = scopes.split() if isinstance(scopes, str) else scopes
            if not isinstance(scopes, list) or any(not isinstance(x, str) for x in scopes):
                return None
            return AccessToken(token=token, client_id=str(claims.get('azp') or claims['sub']),
                scopes=scopes, expires_at=int(claims['exp']), resource=self.resource,
                subject=claims['sub'], claims=claims)
        except (jwt.PyJWTError, ValueError, OSError):
            return None


def authorize_remote(store, settings, operation):
    from mcp.server.auth.middleware.auth_context import get_access_token
    access = get_access_token()
    if access is None or not access.subject or 'ds:read' not in access.scopes:
        raise StoreError('MCP access token required', 401, 'authentication_required')
    write = operation in {'run_analysis', 'query_metric'}
    if write and 'ds:run' not in access.scopes:
        raise StoreError('MCP ds:run scope required', 403, 'insufficient_scope')
    workspace = (access.claims or {}).get('workspace_id', settings.mcp_workspace_id)
    with store.platform.connection() as conn:
        row = conn.execute('SELECT u.id,u.username,u.platform_admin,w.id,w.name,w.sources,m.role '
            'FROM ds_platform.oauth_bindings b JOIN ds_platform.users u ON u.id=b.user_id '
            'JOIN ds_platform.workspaces w ON w.id=b.workspace_id '
            'JOIN ds_platform.memberships m ON m.user_id=u.id AND m.workspace_id=w.id '
            'WHERE b.issuer=%s AND b.subject=%s AND b.workspace_id=%s',
            (settings.mcp_issuer_url, access.subject, workspace)).fetchone()
    if row is None or (write and row[6] not in {'owner', 'analyst'}):
        raise StoreError('MCP identity has no current workspace grant', 403, 'workspace_not_authorized')
    return dict(id=row[0], username=row[1], platform_admin=row[2]), dict(id=row[3], name=row[4], sources=row[5], role=row[6])
