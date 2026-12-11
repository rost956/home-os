"""Installation-wide Home AI access, independent of personal permissions."""

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import settings
from app.database import get_db
from app.models import AIModuleState, User


def can_manage_ai(user: User) -> bool:
    return settings.home_ai_enabled and bool(settings.ai_admin_user_id) and user.id == settings.ai_admin_user_id


def module_enabled(db: Session) -> bool:
    if not settings.home_ai_enabled:
        return False
    state = db.get(AIModuleState, 1)
    # Keep the installation's explicit HOME_AI_ENABLED opt-in on first start.
    return state is None or state.enabled


def require_ai_module(_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> None:
    if not module_enabled(db):
        raise HTTPException(status_code=403, detail="Помощник выключен администратором")
