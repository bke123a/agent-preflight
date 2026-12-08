from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text

from preflight.auth import Principal
from preflight.investigation.documents import parse_document
from preflight.investigation.memory import IncidentMemory, RevisionConflict

VISIBLE = """
    (scope = '' AND :shared)
    OR :all_services
    OR scope = ANY(CAST(:scopes AS text[]))
    OR (split_part(scope, '/', 1) || '/*') = ANY(CAST(:scopes AS text[]))
"""


class Entry(BaseModel):
    source: str
    version: str
    title: str
    service: str
    scope: str
    available_at: datetime
    expires_at: datetime | None
    deleted_at: datetime | None
    deleted_by: str | None


class Upload(BaseModel):
    scope: str
    markdown: str = Field(min_length=1, max_length=50_000)


class Search(BaseModel):
    scope: str
    query: str = Field(min_length=1, max_length=300)


def library_router(memory: IncidentMemory, principal, targets: dict) -> APIRouter:
    router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])

    def visible(user: Principal) -> dict:
        scopes = user.scopes("read")
        return {"shared": bool(scopes), "all_services": "*" in scopes, "scopes": list(scopes)}

    def target(scope: str, user: Principal, permission: str):
        if scope not in targets:
            raise HTTPException(404, "找不到该服务。")
        namespace, service = scope.split("/", 1)
        user.require(permission, namespace, service)
        return service, targets[scope]

    @router.get("/targets")
    def list_targets(user: Principal = Depends(principal)):
        return [
            {"scope": scope, "writable": user.allows("review", *scope.split("/", 1))}
            for scope in sorted(targets)
            if user.allows("read", *scope.split("/", 1))
        ]

    @router.get("/documents")
    def documents(
        offset: int = Query(0, ge=0), user: Principal = Depends(principal)
    ) -> list[Entry]:
        with memory.sessions() as db:
            return [
                Entry.model_validate(row)
                for row in db.execute(
                    text(f"""
                        SELECT source, version, title, service, scope, available_at,
                               expires_at, deleted_at, deleted_by
                        FROM incident_documents WHERE ({VISIBLE})
                        ORDER BY (deleted_at IS NOT NULL), available_at DESC, source, version
                        LIMIT 25 OFFSET :offset
                    """),
                    {**visible(user), "offset": offset},
                ).mappings()
            ]

    @router.get("/documents/{source}/{version}")
    def document(source: str, version: str, user: Principal = Depends(principal)):
        with memory.sessions() as db:
            markdown = db.scalar(
                text(f"""
                    SELECT markdown FROM incident_documents
                    WHERE source = :source AND version = :version AND ({VISIBLE})
                """),
                {**visible(user), "source": source, "version": version},
            )
        if markdown is None:
            raise HTTPException(404, "找不到该文档版本。")
        return {"markdown": markdown}

    def parsed(payload: Upload, user: Principal):
        service, _ = target(payload.scope, user, "review")
        try:
            doc = parse_document(payload.markdown)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if doc.metadata.service != service:
            raise HTTPException(422, f"Markdown 的 service 必须为 {service}。")
        return doc

    @router.post("/preview")
    def preview(payload: Upload, user: Principal = Depends(principal)):
        doc = parsed(payload, user)
        return {"metadata": doc.metadata, "sections": doc.sections}

    @router.post("/documents")
    def upload(payload: Upload, user: Principal = Depends(principal)):
        doc = parsed(payload, user)
        with memory.sessions.begin() as db:
            try:
                created = memory.store(db, doc, payload.scope)
            except RevisionConflict as error:
                raise HTTPException(409, "该文档版本已被使用，请修改版本号。") from error
            if not created and db.scalar(
                text("""
                    SELECT deleted_at FROM incident_documents
                    WHERE source = :source AND version = :version
                """),
                {"source": doc.metadata.source, "version": doc.metadata.version},
            ):
                raise HTTPException(409, "该版本已删除。请使用新版本号重新入库。")
        return {"created": created, "source": doc.metadata.source, "version": doc.metadata.version}

    @router.delete("/documents/{source}/{version}")
    def remove(source: str, version: str, user: Principal = Depends(principal)):
        with memory.sessions.begin() as db:
            scope = db.scalar(
                text(f"""
                    SELECT scope FROM incident_documents
                    WHERE source = :source AND version = :version AND ({VISIBLE})
                """),
                {**visible(user), "source": source, "version": version},
            )
            if scope is None:
                raise HTTPException(404, "找不到该文档版本。")
            if scope:
                user.require("review", *scope.split("/", 1))
            elif "*" not in user.scopes("review") or "*" not in user.scopes("read"):
                raise HTTPException(403, "共享文档需要全局知识库管理权限。")
            db.execute(
                text("""
                    UPDATE incident_documents
                    SET deleted_at = clock_timestamp(), deleted_by = :actor
                    WHERE source = :source AND scope = :scope AND deleted_at IS NULL
                """),
                {"actor": user.actor, "source": source, "scope": scope},
            )
        return {"deleted": True}

    @router.post("/search")
    def search(payload: Search, user: Principal = Depends(principal)):
        service, dependencies = target(payload.scope, user, "read")
        return memory.find(
            service, [], query=payload.query.strip(), scope=payload.scope, dependencies=dependencies
        )

    return router
