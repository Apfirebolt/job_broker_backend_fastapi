import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException, WebSocket, status

from .schema import ParticipantResponse, RoomCreate, RoomResponse


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class ConnectedPeer:
    peer_id: str
    display_name: str
    websocket: WebSocket
    joined_at: datetime = field(default_factory=utcnow)

    def to_response(self) -> ParticipantResponse:
        return ParticipantResponse(
            peer_id=self.peer_id,
            display_name=self.display_name,
            joined_at=self.joined_at,
        )


@dataclass
class VoiceRoom:
    id: str
    name: str
    max_participants: int
    created_at: datetime = field(default_factory=utcnow)
    peers: dict[str, ConnectedPeer] = field(default_factory=dict)

    def to_response(self) -> RoomResponse:
        return RoomResponse(
            id=self.id,
            name=self.name,
            max_participants=self.max_participants,
            participant_count=len(self.peers),
            participants=[p.to_response() for p in self.peers.values()],
            created_at=self.created_at,
        )


class VoiceRoomManager:
    def __init__(self) -> None:
        self.rooms: dict[str, VoiceRoom] = {}

    def create_room(self, request: RoomCreate) -> RoomResponse:
        room_id = str(uuid.uuid4())[:8]
        room = VoiceRoom(
            id=room_id,
            name=request.name.strip(),
            max_participants=request.max_participants,
        )
        self.rooms[room_id] = room
        return room.to_response()

    def list_rooms(self) -> list[RoomResponse]:
        return [room.to_response() for room in self.rooms.values()]

    def get_room(self, room_id: str) -> RoomResponse:
        room = self.rooms.get(room_id)
        if not room:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Voice room not found.",
            )
        return room.to_response()

    def delete_room(self, room_id: str) -> None:
        room = self.rooms.pop(room_id, None)
        if not room:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Voice room not found.",
            )

    def get_room_or_none(self, room_id: str) -> Optional[VoiceRoom]:
        return self.rooms.get(room_id)

    def add_peer(
        self,
        room: VoiceRoom,
        websocket: WebSocket,
        display_name: str,
    ) -> ConnectedPeer:
        peer_id = str(uuid.uuid4())[:8]
        peer = ConnectedPeer(
            peer_id=peer_id,
            display_name=display_name,
            websocket=websocket,
        )
        room.peers[peer_id] = peer
        return peer

    def remove_peer(self, room: VoiceRoom, peer_id: str) -> None:
        room.peers.pop(peer_id, None)


# Singleton instance for the FastAPI worker process
room_manager = VoiceRoomManager()