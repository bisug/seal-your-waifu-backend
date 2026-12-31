from fastapi import APIRouter

from .auth import router as auth_router
from .harem import router as harem_router
from .progression import router as progression_router
from .shop import router as shop_router
from .social import router as social_router
from .staff import router as staff_router
from .upload import router as upload_router
from .users import router as users_router

router = APIRouter()


router.include_router(auth_router, tags=["auth"])
router.include_router(users_router, tags=["users"])
router.include_router(harem_router, tags=["harem"])
router.include_router(progression_router, tags=["progression"])
router.include_router(shop_router, tags=["shop"])
router.include_router(social_router, tags=["social"])
router.include_router(staff_router, tags=["staff"])
router.include_router(upload_router, tags=["upload"])
