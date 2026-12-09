"""
Refuses requests to GeoLABEL's servers that don't come from this computer's GeoLABEL: the SSH gateway (ssh_app.py, on this computer) and the
model server (backend_app.py, reached through the gateway's tunnel, in Docker, or run locally). Any program on this computer can reach them,
including a web page in a browser, which can send a POST to 127.0.0.1 without asking first (labeled as plain text, its JSON is read all the
same), so without this check any site visited could run tasks on the cluster as the user, or copy files there. So every request carries the
token the plugin makes each session (TOKEN_HEADER), except the open paths (e.g. /, which only says the server is online). And the Host header
must be this computer: a site's name made to point at 127.0.0.1 (DNS rebinding) would let the page read the answers too. On the cluster, the
model server listens on the compute node's network (the tunnel reaches it from the login node), so this also keeps out the cluster's other users.
"""

# IMPORTS #
from starlette.responses import JSONResponse
import hmac

TOKEN_HEADER = 'X-GeoLABEL-Token'
LOCAL_HOSTS = ('127.0.0.1', 'localhost')

class RequestCheck:
    """
    ASGI middleware. token: the session's token ('' refuses every request but the open ones); open_paths: paths served without it; open_prefixes:
    paths under these served without it, e.g. RemoteRaster's gateway mounted in GeoLABEL's, which checks its own token.
    """

    def __init__(self, app, token, open_paths=('/',), open_prefixes=()):
        self.app = app
        self.token = token
        self.open_paths = tuple(open_paths)
        self.open_prefixes = tuple(open_prefixes)

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http' and (refusal := self.refusal(scope)):
            await JSONResponse({'error': refusal}, status_code=403)(scope, receive, send)
            return

        await self.app(scope, receive, send)

    def refusal(self, scope):
        headers = {name.decode('latin-1').lower(): value.decode('latin-1') for name, value in scope['headers']}
        host = headers.get('host', '').rsplit(':', 1)[0]

        if host not in LOCAL_HOSTS:
            return 'Not a request from this computer'

        path = scope['path']

        if path in self.open_paths or path.startswith(self.open_prefixes):
            return None

        if not self.token or not hmac.compare_digest(headers.get(TOKEN_HEADER.lower(), ''), self.token):
            return 'Missing or wrong token'

        return None
