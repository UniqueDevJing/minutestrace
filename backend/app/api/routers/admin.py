"""Administration: models, prompts, departments, employees, observability."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...application.authorization import hash_password
from ...application.read_models import observability_payload
from ...application.serializers import model_config_dict, prompt_dict
from ...workspaces import workspace_of
from ...database import get_db
from ...infrastructure.search.index import corpus_stats
from ...models import (
    AiModelConfig,
    Department,
    EmployeeProfile,
    PromptTemplate,
    User,
)
from ...schemas import (
    AiModelConfigUpdate,
    DepartmentCreate,
    EmployeeCreate,
    EmployeeUpdate,
    PromptTemplateCreate,
)
from ...settings import settings
from ...url_policy import validate_provider_url
from ...utils import json_dumps
from ..dependencies import require_admin

router = APIRouter()


@router.get("/admin/observability")
def observability(db: Session = Depends(get_db), user: User = Depends(require_admin)) -> dict[str, Any]:
    payload = observability_payload(db, user)
    # The retrieval corpus is part of the operational picture: an
    # operator must be able to see whether the index is current.
    payload["corpus"] = corpus_stats(db, user)
    return payload


@router.get("/admin/models")
def list_model_configs(db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    items = list(db.scalars(select(AiModelConfig).order_by(AiModelConfig.purpose)))
    return {"items": [model_config_dict(item) for item in items]}


@router.put("/admin/models/{purpose}")
def update_model_config(
    purpose: str,
    payload: AiModelConfigUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> dict[str, Any]:
    try:
        validate_provider_url(
            payload.base_url,
            settings.provider_allowed_hosts,
            allow_insecure_local=settings.environment.lower() in {"development", "test"},
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    item = db.scalar(select(AiModelConfig).where(AiModelConfig.purpose == purpose))
    if not item:
        item = AiModelConfig(purpose=purpose)
        db.add(item)
    for field, value in payload.model_dump().items():
        setattr(item, field, value)
    db.commit()
    db.refresh(item)
    return model_config_dict(item)


@router.get("/admin/prompts")
def list_prompts(db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    items = list(db.scalars(select(PromptTemplate).order_by(PromptTemplate.purpose, PromptTemplate.version.desc())))
    return {"items": [prompt_dict(item) for item in items]}


@router.post("/admin/prompts", status_code=201)
def create_prompt(payload: PromptTemplateCreate, db: Session = Depends(get_db), user: User = Depends(require_admin)) -> dict[str, Any]:
    missing = [name for name in payload.variables if "{{" + name + "}}" not in payload.template]
    if missing:
        raise HTTPException(status_code=422, detail=f"Prompt 缺少变量占位符：{', '.join(missing)}")
    latest = db.scalar(select(func.max(PromptTemplate.version)).where(PromptTemplate.purpose == payload.purpose)) or 0
    db.query(PromptTemplate).filter(PromptTemplate.purpose == payload.purpose).update({"enabled": False})
    item = PromptTemplate(
        purpose=payload.purpose,
        version=latest + 1,
        name=payload.name,
        template=payload.template,
        variables_json=json_dumps(payload.variables),
        enabled=True,
        created_by=user.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return prompt_dict(item)


@router.get("/admin/departments")
def list_departments(db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    items = list(db.scalars(select(Department).order_by(Department.name)))
    return {"items": [{"id": item.id, "name": item.name, "code": item.code, "enabled": item.enabled} for item in items]}


@router.post("/admin/departments", status_code=201)
def create_department(payload: DepartmentCreate, db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    if db.scalar(select(Department).where((Department.name == payload.name) | (Department.code == payload.code))):
        raise HTTPException(status_code=409, detail="部门名称或编码已存在")
    item = Department(name=payload.name, code=payload.code)
    db.add(item)
    db.commit()
    db.refresh(item)
    return {"id": item.id, "name": item.name, "code": item.code, "enabled": item.enabled}


@router.get("/admin/employees")
def list_employees(db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    profiles = {item.user_id: item for item in db.scalars(select(EmployeeProfile))}
    departments = {item.id: item for item in db.scalars(select(Department))}
    items = []
    for user in db.scalars(select(User).order_by(User.created_at.desc())):
        profile = profiles.get(user.id)
        department = departments.get(profile.department_id) if profile and profile.department_id else None
        items.append(
            {
                "id": user.id,
                "username": user.username,
                "display_name": user.display_name,
                "role": user.role,
                "enabled": user.enabled,
                "title": profile.title if profile else "",
                "department_id": profile.department_id if profile else None,
                "department_name": department.name if department else "",
            }
        )
    return {"items": items}


@router.post("/admin/employees", status_code=201)
def create_employee(payload: EmployeeCreate, db: Session = Depends(get_db), admin: User = Depends(require_admin)) -> dict[str, Any]:
    if db.scalar(select(User).where(User.username == payload.username)):
        raise HTTPException(status_code=409, detail="用户名已存在")
    user = User(
        workspace_id=workspace_of(admin),
        username=payload.username,
        display_name=payload.display_name,
        password_hash=hash_password(payload.password),
        role=payload.role,
    )
    db.add(user)
    db.flush()
    db.add(EmployeeProfile(user_id=user.id, department_id=payload.department_id, title=payload.title))
    db.commit()
    return {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role, "enabled": user.enabled}


@router.patch("/admin/employees/{user_id}")
def update_employee(user_id: int, payload: EmployeeUpdate, db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict[str, Any]:
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="员工不存在")
    values = payload.model_dump(exclude_unset=True)
    profile_values = {key: values.pop(key) for key in ("department_id", "title") if key in values}
    for field, value in values.items():
        setattr(user, field, value)
    profile = db.scalar(select(EmployeeProfile).where(EmployeeProfile.user_id == user.id))
    if not profile:
        profile = EmployeeProfile(user_id=user.id)
        db.add(profile)
    for field, value in profile_values.items():
        setattr(profile, field, value)
    db.commit()
    return {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role, "enabled": user.enabled}
