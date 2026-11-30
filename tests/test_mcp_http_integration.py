"""Real Streamable HTTP SDK handshake, signed JWT, RBAC and grant revocation."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import time
import jwt
import psycopg
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from src.config import Settings
from src.platform_db import MIGRATION, password_hash
from src.storage import Store
from src.mcp_server import create_mcp_server
from test_database_core import isolated_postgres


def test_http_oauth_handshake_rbac_and_revocation(tmp_path, isolated_postgres):
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    jwk=json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid='local-integration',alg='RS256',use='sig')
    class JWKS(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers()
            self.wfile.write(json.dumps({'keys':[jwk]}).encode())
        def log_message(self,*_): pass
    issuer_server=ThreadingHTTPServer(('127.0.0.1',0),JWKS)
    issuer=f'http://127.0.0.1:{issuer_server.server_port}'
    issuer_thread=threading.Thread(target=issuer_server.serve_forever,daemon=True); issuer_thread.start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
    resource=f'http://127.0.0.1:{port}/mcp'
    cfg=isolated_postgres
    settings=Settings(workspace=tmp_path,platform_enabled=True,platform_db_host=cfg['host'],
        platform_db_port=cfg['port'],platform_db_name=cfg['dbname'],platform_db_user=cfg['user'],
        mcp_issuer_url=issuer,mcp_jwks_url=issuer+'/jwks',mcp_resource_url=resource,mcp_port=port)
    with psycopg.connect(**cfg) as conn:
        conn.execute(MIGRATION)
        conn.execute("INSERT INTO ds_platform.workspaces VALUES ('default','Test','[]')")
        conn.execute("INSERT INTO ds_platform.users(id,username,password_hash) VALUES ('reader','reader',%s)",(password_hash('Synthetic-test-password'),))
        conn.execute("INSERT INTO ds_platform.memberships VALUES ('default','reader','viewer')")
        conn.execute("INSERT INTO ds_platform.oauth_bindings VALUES (%s,'external-reader','default','reader')",(issuer,))
    store=Store(settings); sid=store.new_session('Authorized visible session')['session_id']
    server=uvicorn.Server(uvicorn.Config(create_mcp_server(settings,remote=True).streamable_http_app(),
        host='127.0.0.1',port=port,log_level='error',lifespan='on'))
    thread=threading.Thread(target=server.run,daemon=True); thread.start()
    def token(scope='ds:read ds:run'):
        return jwt.encode(dict(iss=issuer,sub='external-reader',aud=resource,exp=int(time.time())+120,
            scope=scope,workspace_id='default'),key,algorithm='RS256',headers={'kid':'local-integration'})
    async def exercise():
        import httpx
        async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token()}) as client:
            async with streamable_http_client(resource,http_client=client) as (read,write,_):
                async with ClientSession(read,write) as session:
                    await session.initialize()
                    listing=await session.call_tool('list_sessions',{})
                    assert not listing.isError and sid in str(listing.content)
                    denied=await session.call_tool('run_analysis',{'session_id':sid,'request':'compute'})
                    assert denied.isError  # ds:run scope cannot override viewer RBAC
                    with psycopg.connect(**cfg) as conn:
                        conn.execute("DELETE FROM ds_platform.memberships WHERE user_id='reader'")
                    revoked=await session.call_tool('list_sessions',{})
                    assert revoked.isError  # same valid token, live grant rechecked
        async with httpx.AsyncClient() as client:
            unauth=await client.post(resource,json={'jsonrpc':'2.0','id':1,'method':'initialize','params':{}})
            assert unauth.status_code==401
    try:
        deadline=time.monotonic()+10
        while not server.started and time.monotonic()<deadline: time.sleep(.05)
        assert server.started
        asyncio.run(exercise())
    finally:
        server.should_exit=True; thread.join(10)
        issuer_server.shutdown(); issuer_server.server_close(); issuer_thread.join(5)
