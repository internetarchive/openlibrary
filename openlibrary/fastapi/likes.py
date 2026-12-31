"""
FastAPI endpoints for likes.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from openlibrary.core.likes import Likes
from openlibrary.fastapi.auth import AuthenticatedUser, get_authenticated_user

router = APIRouter()


class LikesResponse(BaseModel):
    likes: int
    dislikes: int
    patron_liked: bool


@router.get("/api/likes", response_model=LikesResponse)
@router.get("/api/likes.json", response_model=LikesResponse)
@router.head("/api/likes", include_in_schema=False)
@router.head("/api/likes.json", include_in_schema=False)
def get_likes(
    user: Annotated[AuthenticatedUser | None, Depends(get_authenticated_user)],
    key: str = "",
) -> LikesResponse:
    """Get the like and dislike counts for a key."""
    if not key:
        raise HTTPException(status_code=400, detail="key is required")
    count = Likes.get_count(key)
    patron_liked = Likes.patron_liked(user.username, key) if user else False
    return LikesResponse(likes=count["likes"], dislikes=count["dislikes"], patron_liked=patron_liked)
