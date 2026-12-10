from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict

from app.dependencies import db_dependency, user_dependency
from app.limiter import limiter
from app.models import Users
from app.routers.password_reset import discard_reset_tokens, queue_password_changed_email
from app.security import NewPassword, hash_password, verify_password

router = APIRouter(prefix="/user", tags=["user"])


class UserResponse(BaseModel):
    id: int
    email: str
    username: str
    first_name: str
    last_name: str
    is_active: bool
    role: str
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class UserVerification(BaseModel):
    password: str
    new_password: NewPassword


@router.get("/", status_code=status.HTTP_200_OK, response_model=UserResponse)
async def user_info(user: user_dependency, db: db_dependency):
    user_model = db.query(Users).filter(Users.id == user.get("id")).first()
    if user_model is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user_model


@router.put("/password", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("5/minute")
async def update_password(
    request: Request,
    user: user_dependency,
    db: db_dependency,
    user_verification: UserVerification,
    background_tasks: BackgroundTasks,
):
    user_model = db.query(Users).filter(Users.id == user.get("id")).first()
    if user_model is None:
        raise HTTPException(status_code=404, detail="User not found")
    if not verify_password(user_verification.password, user_model.hashed_password):
        raise HTTPException(status_code=401, detail="Error on password verification")
    user_model.hashed_password = hash_password(user_verification.new_password)
    user_model.token_version += 1
    discard_reset_tokens(db, user_model.id)
    db.commit()
    queue_password_changed_email(background_tasks, user_model)
