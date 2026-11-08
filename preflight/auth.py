from dataclasses import dataclass
from hashlib import sha256
from urllib.parse import urlsplit

import jwt
from fastapi import HTTPException
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientConnectionError, PyJWTError
from sqlalchemy import false, or_

from preflight.config import Settings
from preflight.models import Release

PERMISSIONS = {"read", "operate", "approve", "configure", "review", "publish"}


@dataclass(frozen=True)
class Principal:
    actor: str
    grants: dict[str, frozenset[str]]

    def scopes(self, permission: str) -> frozenset[str]:
        return self.grants.get(permission, frozenset())

    def allows(self, permission: str, namespace: str, service: str) -> bool:
        return bool(self.scopes(permission) & {"*", f"{namespace}/{service}", f"{namespace}/*"})

    def require(self, permission: str, namespace: str, service: str) -> None:
        if not self.allows("read", namespace, service):
            raise HTTPException(404, "找不到这条记录。")
        if not self.allows(permission, namespace, service):
            raise HTTPException(403, "当前账号没有操作此服务的权限。")

    def filter_releases(self, query):
        scopes = self.scopes("read")
        if "*" in scopes:
            return query
        conditions = []
        for scope in scopes:
            namespace, service = scope.split("/")
            condition = Release.environment == namespace
            if service != "*":
                condition = condition & (Release.service == service)
            conditions.append(condition)
        return query.where(or_(false(), *conditions))


class Authentication:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.jwks = None
        credentials = [settings.oidc_issuer, settings.oidc_audience, settings.oidc_jwks_url]
        if not any(credentials):
            if settings.oidc_grants or settings.oidc_client_id:
                raise ValueError("OIDC issuer, audience and JWKS URL are required")
            return
        if not all(credentials):
            raise ValueError("OIDC issuer, audience and JWKS URL are required")
        for url in (settings.oidc_issuer, settings.oidc_jwks_url):
            if urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
                raise ValueError("OIDC issuer and JWKS endpoints must use HTTPS")
        for grants in settings.oidc_grants.values():
            for permission, scopes in grants.items():
                if permission not in PERMISSIONS or any(
                    scope != "*" and (scope.count("/") != 1 or not all(scope.split("/")))
                    for scope in scopes
                ):
                    raise ValueError("Grant scopes must use namespace/service, namespace/* or *")
        self.jwks = PyJWKClient(settings.oidc_jwks_url, timeout=3, lifespan=300)

    def authenticate(self, authorization: str | None) -> Principal:
        if self.jwks is None:
            return Principal("demo:release-owner", dict.fromkeys(PERMISSIONS, frozenset({"*"})))
        scheme, _, token = (authorization or "").partition(" ")
        invalid = HTTPException(401, "请登录工作台。", headers={"WWW-Authenticate": "Bearer"})
        if scheme.lower() != "bearer" or not token or len(token) > 16384:
            raise invalid
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
                raise invalid
            key = self.jwks.get_signing_key(header["kid"])
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=self.settings.oidc_audience,
                issuer=self.settings.oidc_issuer,
                options={"require": ["sub", "iss", "aud", "exp"]},
            )
        except PyJWKClientConnectionError as error:
            raise HTTPException(503, "身份服务暂时不可用。") from error
        except PyJWTError as error:
            raise invalid from error
        groups = claims.get("groups", [])
        grants: dict[str, set[str]] = {}
        if isinstance(groups, list):
            for group in groups:
                if isinstance(group, str):
                    for permission, scopes in self.settings.oidc_grants.get(group, {}).items():
                        grants.setdefault(permission, set()).update(scopes)
        # Preserve readable OIDC subjects, including provider prefixes, in the existing audit.
        subject = claims["sub"]
        if not subject or not subject.isprintable():
            raise invalid
        actor = "oidc:" + subject
        if len(actor) > 80:
            actor = "oidc:sha256:" + sha256(subject.encode()).hexdigest()
        return Principal(
            actor, {permission: frozenset(scopes) for permission, scopes in grants.items()}
        )
