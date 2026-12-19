from datetime import datetime
from pydantic import BaseModel, Field


class RoomCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    max_participants: int = Field(default=6, ge=2, le=10)


class ParticipantResponse(BaseModel):
    peer_id: str
    display_name: str
    joined_at: datetime


class RoomResponse(BaseModel):
    id: str
    name: str
    max_participants: int
    participant_count: int
    participants: list[ParticipantResponse] = []
    created_at: datetime