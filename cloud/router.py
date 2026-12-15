from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from config.db import get_db
from auth.jwt import get_current_user
from auth.schema import TokenData
from . import services
from .schema import NodeCreate, NodeResponse


router = APIRouter(prefix="/api/nodes", tags=["Nodes"])


@router.post("", response_model=NodeResponse, status_code=status.HTTP_201_CREATED)
def launch_node(
    request: NodeCreate,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Launch a new compute node.
    """
    return services.launch_node(db, request, current_user)


@router.get("", response_model=list[NodeResponse])
def list_nodes(
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    List all compute nodes accessible to the current user.
    """
    return services.list_nodes(db, current_user)


@router.get("/{node_id}", response_model=NodeResponse)
def get_node(
    node_id: str,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Get details for a specific compute node
    """
    return services.get_node(db, node_id, current_user)


@router.delete("/all", status_code=status.HTTP_204_NO_CONTENT)
def delete_all_nodes(
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Terminate all compute nodes and jobs (reset button).
    """
    services.delete_all_nodes(db, current_user)
    return None


@router.delete("/terminated", status_code=status.HTTP_204_NO_CONTENT)
def delete_terminated_nodes(
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Delete all terminated compute nodes.
    """
    services.delete_terminated_nodes(db, current_user)
    return None


@router.delete("/{node_id}", response_model=NodeResponse)
def terminate_node(
    node_id: str,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """
    Terminate a compute node.
    """
    return services.terminate_node(db, node_id, current_user)