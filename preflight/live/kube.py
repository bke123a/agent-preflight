from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx


class DependencyUnavailable(Exception):
    pass


class TargetMissing(Exception):
    pass


class PatchConflict(Exception):
    pass


@dataclass(frozen=True)
class Resource:
    api: str
    namespace: str
    plural: str
    name: str

    @property
    def path(self) -> str:
        parts = (self.namespace, self.plural, self.name)
        return f"/apis/{self.api}/namespaces/" + "/".join(quote(part, safe="") for part in parts)


class Kubernetes:
    def __init__(self, url: str, credentials: Path, timeout: float) -> None:
        self.token = credentials / "token"
        self.client = httpx.Client(
            base_url=url,
            verify=str(credentials / "ca.crt"),
            timeout=timeout,
            trust_env=False,
        )

    def close(self) -> None:
        self.client.close()

    def get(self, resource: Resource) -> dict:
        return self.request("GET", resource.path)

    def update_status(self, resource: Resource, version: str, patch: dict) -> None:
        self.request(
            "PATCH",
            resource.path + "/status",
            json={
                "metadata": {"resourceVersion": version},
                "status": patch,
            },
            headers={"Content-Type": "application/merge-patch+json"},
        )

    def request(self, method: str, path: str, **kwargs) -> dict:
        headers = kwargs.pop("headers", {})
        try:
            headers["Authorization"] = f"Bearer {self.token.read_text(encoding='utf-8').strip()}"
            response = self.client.request(method, path, headers=headers, **kwargs)
            if response.status_code == 404:
                raise TargetMissing(path)
            if response.status_code == 409:
                raise PatchConflict(path)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, OSError, ValueError) as error:
            raise DependencyUnavailable(
                f"Kubernetes {method} {path}: {type(error).__name__}"
            ) from error
