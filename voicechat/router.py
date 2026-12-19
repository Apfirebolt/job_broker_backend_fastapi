from fastapi import (
    APIRouter,
    WebSocket,
    WebSocketDisconnect,
    status,
)

from .schema import RoomCreate, RoomResponse
from .services import room_manager

router = APIRouter(prefix="/api/voicechat", tags=["VoiceChat"])


@router.post("/rooms", response_model=RoomResponse, status_code=status.HTTP_201_CREATED)
def create_room(request: RoomCreate):
    """Create a new anonymous voice chat room."""
    return room_manager.create_room(request)


@router.get("/rooms", response_model=list[RoomResponse])
def list_rooms():
    """List all active voice chat rooms."""
    return room_manager.list_rooms()


@router.get("/rooms/{room_id}", response_model=RoomResponse)
def get_room(room_id: str):
    """Get details and current participants for a voice chat room."""
    return room_manager.get_room(room_id)


@router.delete("/rooms/{room_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_room(room_id: str):
    """Delete a voice chat room."""
    room_manager.delete_room(room_id)
    return None


@router.websocket("/ws/{room_id}")
async def voice_room_ws(websocket: WebSocket, room_id: str):
    room = room_manager.get_room_or_none(room_id)
    if room is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Room not found")
        return

    if len(room.peers) >= room.max_participants:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Room is full")
        return

    await websocket.accept()
    peer = room_manager.add_peer(room, websocket)

    # Send the joining peer their info + everyone already in the room
    existing_peers = [
        p.to_response().model_dump(mode="json")
        for pid, p in room.peers.items()
        if pid != peer.peer_id
    ]
    await websocket.send_json({
        "type": "joined",
        "peerId": peer.peer_id,
        "displayName": peer.display_name,
        "peers": existing_peers,
    })

    # Notify existing peers that someone new joined
    joined_payload = {
        "type": "peer-joined",
        "peer": peer.to_response().model_dump(mode="json"),
    }
    for other_id, other_peer in list(room.peers.items()):
        if other_id != peer.peer_id:
            await other_peer.websocket.send_json(joined_payload)

    try:
        while True:
            data = await websocket.receive_json()
            target_id = data.get("target")
            if target_id and target_id in room.peers:
                data["sender"] = peer.peer_id
                await room.peers[target_id].websocket.send_json(data)
    except WebSocketDisconnect:
        pass
    finally:
        room_manager.remove_peer(room, peer.peer_id)
        left_payload = {"type": "peer-left", "peerId": peer.peer_id}
        for other_peer in list(room.peers.values()):
            await other_peer.websocket.send_json(left_payload)