'''A stand-in for SourceFish's OAuth authorization server, and for the browser on it.'''
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlparse
import base64
import hashlib

from flask import request
import requests

from test_claude_code import fake_token


ACCESS_TOKEN = fake_token(email='ada@example.com', sub='ada')


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()


class AuthServer:
    '''Hands out tokens for what the stand-in browser authorized, refresh tokens
    once each, as the real one does.'''

    def __init__(self):
        self.location = None
        self.challenges = {}        # code -> code challenge
        self.refresh_tokens = set()
        self.issued = 0
        self.revoked = []
        self.authorize_requests = []

    @property
    def issuer(self):
        return f'{self.location}/oauth'

    def add_routes(self, app):
        @app.route('/.well-known/oauth-authorization-server/oauth')
        def oauth_metadata():
            return {
                'issuer': self.issuer,
                'authorization_endpoint': f'{self.issuer}/auth',
                'token_endpoint': f'{self.issuer}/token',
                'revocation_endpoint': f'{self.issuer}/token/revocation',
            }

        @app.route('/oauth/token', methods=['POST'])
        def oauth_token():
            form = request.form
            assert form['client_id'] == 'sourcefish-cli'
            if form['grant_type'] == 'authorization_code':
                if self.challenges.pop(form['code'], None) != s256(form['code_verifier']):
                    return {'error': 'invalid_grant'}, 400
            elif form['grant_type'] == 'refresh_token':
                if form['refresh_token'] not in self.refresh_tokens:
                    return {'error': 'invalid_grant'}, 400
                self.refresh_tokens.discard(form['refresh_token'])
            self.issued += 1
            refresh_token = f'refresh-{self.issued}'
            self.refresh_tokens.add(refresh_token)
            return {'access_token': ACCESS_TOKEN, 'token_type': 'Bearer', 'expires_in': 3600,
                    'refresh_token': refresh_token, 'scope': 'repos code:upload code:read'}

        @app.route('/oauth/token/revocation', methods=['POST'])
        def oauth_revoke():
            self.revoked.append(request.form['token'])
            self.refresh_tokens.discard(request.form['token'])
            return ''

    def browser(self, deny=False, state=None):
        '''Stands in for the browser: the user authorizes (or not), and the
        authorization server sends the browser back to the command.'''
        def open_browser(url):
            query = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
            self.authorize_requests.append(query)
            code = f'code-{len(self.authorize_requests)}'
            self.challenges[code] = query['code_challenge']
            answer = {'error': 'access_denied'} if deny else {'code': code}
            answer.update(state=query['state'] if state is None else state, iss=self.issuer)
            target = query['redirect_uri'] + '?' + urlencode(answer)
            Thread(target=lambda: requests.get(target, timeout=10), daemon=True).start()
            return True
        return open_browser
